#!/usr/bin/env python3
"""队列领取并发压测：直接调用后端真实的 src.models.runs.claim（PostgreSQL CTE +
FOR UPDATE SKIP LOCKED），模拟多队同时接单，验证每个任务只被领取一次、不重复派读。

插入 12 个 queued 占位运行，用 16 个并发领取线程争抢：
  - 期望恰好 12 个不同 run 被领取，4 次领取返回 None；
  - 每个被领任务 state=running、attempts=1、claim_token 互不相同；
  - 租约有效期内再领取一轮全部返回 None（不会重复派发）。
结束后删除占位运行，不污染正式证据数据。
"""
from __future__ import annotations

import json
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

sys.path.insert(0, "/workspace/backend")
from src.models import runs as runs_model  # noqa: E402

DSN = "postgresql://lab@127.0.0.1:55432/lab"
OUT = Path(__file__).resolve().parent / "out"


def main() -> int:
    with psycopg.connect(DSN, row_factory=dict_row) as conn:
        jia = conn.execute("SELECT id FROM datasets WHERE name='bridge-joint-w18.csv'").fetchone()
        analyst = conn.execute("SELECT id FROM users WHERE username='analyst'").fetchone()
        jia_id, analyst_id = jia["id"], analyst["id"]

        dummy_ids = [uuid.uuid4() for _ in range(12)]
        for rid in dummy_ids:
            conn.execute(
                "INSERT INTO runs(id,dataset_id,created_by,state,parameters,attempts) "
                "VALUES (%s,%s,%s,'queued',%s,0)",
                (rid, jia_id, analyst_id, psycopg.types.json.Jsonb({"trees": 40})),
            )
        conn.commit()

    def claim_once(_i, barrier=None):
        if barrier is not None:
            barrier.wait()
        t0 = time.time()
        try:
            with psycopg.connect(DSN, row_factory=dict_row) as conn:
                job = runs_model.claim(conn)
                conn.commit()
            dt = time.time() - t0
            if job is None:
                return {"thread": _i, "claimed": None, "elapsed_ms": round(dt * 1000, 2)}
            return {"thread": _i, "claimed": str(job["id"]), "token": str(job["claim_token"]),
                    "state": job["state"], "attempts": job["attempts"],
                    "elapsed_ms": round(dt * 1000, 2)}
        except Exception as exc:  # noqa: BLE001
            return {"thread": _i, "error": f"{type(exc).__name__}: {exc}"}

    barrier16 = threading.Barrier(16)
    with ThreadPoolExecutor(max_workers=16) as ex:
        wave1 = list(ex.map(lambda i: claim_once(i, barrier16), range(16)))

    claimed = [r for r in wave1 if r.get("claimed")]
    none_calls = [r for r in wave1 if r.get("claimed") is None and "error" not in r]
    errors = [r for r in wave1 if "error" in r]
    claimed_ids = [r["claimed"] for r in claimed]
    tokens = [r["token"] for r in claimed]

    # 第二轮：租约未过期，不应再领到任何任务
    with ThreadPoolExecutor(max_workers=8) as ex:
        wave2 = list(ex.map(claim_once, range(8)))
    wave2_claimed = [r for r in wave2 if r.get("claimed")]

    with psycopg.connect(DSN, row_factory=dict_row) as conn:
        db_rows = conn.execute(
            "SELECT id, state, attempts, claim_token IS NOT NULL AS has_token, "
            "lease_until > now() AS lease_valid FROM runs WHERE id = ANY(%s)",
            ([str(x) for x in dummy_ids],),
        ).fetchall()
        states = {r["state"] for r in db_rows}
        attempts_ok = all(r["attempts"] == 1 for r in db_rows)
        # 清理占位数据
        conn.execute("DELETE FROM runs WHERE id = ANY(%s)", ([str(x) for x in dummy_ids],))
        conn.commit()
        left = conn.execute("SELECT count(*) AS n FROM runs").fetchone()["n"]

    result = {
        "inserted_dummy_jobs": len(dummy_ids),
        "claim_threads_wave1": 16,
        "wave1_claimed_count": len(claimed),
        "wave1_none_count": len(none_calls),
        "wave1_errors": errors,
        "distinct_claimed_ids": len(set(claimed_ids)),
        "distinct_claim_tokens": len(set(tokens)),
        "all_12_jobs_claimed": set(claimed_ids) == {str(x) for x in dummy_ids},
        "db_states": sorted(states),
        "all_attempts_equal_1": attempts_ok,
        "wave2_claims_during_valid_lease": len(wave2_claimed),
        "runs_remaining_after_cleanup": left,
        "wave1": wave1,
        "wave2": wave2,
        "assertions_pass": (len(claimed) == 12 and len(none_calls) == 4 and not errors
                            and len(set(claimed_ids)) == 12 and len(set(tokens)) == 12
                            and set(claimed_ids) == {str(x) for x in dummy_ids}
                            and states == {"running"} and attempts_ok
                            and len(wave2_claimed) == 0 and left == 6),
    }
    (OUT / "claim_stress.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k not in ("wave1", "wave2")},
                     ensure_ascii=False, indent=2, default=str))
    return 0 if result["assertions_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
