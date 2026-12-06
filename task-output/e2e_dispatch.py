#!/usr/bin/env python3
"""端到端实证：两队并发接单 / Idempotency-Key 重试不重复派读 / 实读对账剔除表数不符方案 /
分歧缝交人工量尺 / 审核发布。

对正在运行的真实 FastAPI（127.0.0.1:18080）与真实 PostgreSQL+Redis 发请求；
所有原始响应与结论写入 /workspace/task-output/out/e2e_*.json。
"""
from __future__ import annotations

import json
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import psycopg
from psycopg.rows import dict_row

sys.path.insert(0, "/workspace/backend")
from src.domain.fixture import sample_rows  # noqa: E402
from src.security import password_digest  # noqa: E402

BASE = "http://127.0.0.1:18080"
DSN = "postgresql://lab@127.0.0.1:55432/lab"
PASSWORD = "Local-bridge-2026!"
OUT = Path(__file__).resolve().parent / "out"
LOGS = Path(__file__).resolve().parent / "logs"
OUT.mkdir(parents=True, exist_ok=True)

evidence: dict = {"steps": []}


def record(step: str, payload=None):
    entry = {"step": step, "at": time.time()}
    if payload is not None:
        entry["payload"] = payload
    evidence["steps"].append(entry)
    print(f"[step] {step}: {json.dumps(payload, ensure_ascii=False, default=str)[:600]}")


def login(client: httpx.Client, username: str) -> str:
    r = client.post(f"{BASE}/api/auth/login", json={"username": username, "password": PASSWORD}, timeout=20)
    r.raise_for_status()
    return r.json()["access_token"]


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def create_team_users() -> dict:
    created = {}
    with psycopg.connect(DSN, row_factory=dict_row) as conn:
        for username in ("team-jia", "team-yi"):
            uid = uuid.uuid4()
            digest = password_digest(PASSWORD)
            conn.execute(
                "INSERT INTO users(id, username, role, password_hash) VALUES (%s,%s,'analyst',%s) "
                "ON CONFLICT(username) DO NOTHING",
                (uid, username, digest),
            )
            row = conn.execute("SELECT id, username, role FROM users WHERE username=%s", (username,)).fetchone()
            created[username] = str(row["id"])
        conn.commit()
    record("create_team_users", {"users": created})
    return created


def main() -> int:
    # 0) 健康检查
    with httpx.Client(timeout=10) as c:
        h = c.get(f"{BASE}/healthz")
        h.raise_for_status()
        record("health", h.json())

    # 1) 两队账号（直接入库，角色 analyst；演示库只播种了 analyst/reviewer/reader）
    team_ids = create_team_users()

    # 2) 登录：调度分析员、审核员、甲队、乙队
    with httpx.Client(timeout=30) as c:
        analyst_token = login(c, "analyst")
        reviewer_token = login(c, "reviewer")
        jia_token = login(c, "team-jia")
        yi_token = login(c, "team-yi")
    record("logins", {"analyst": True, "reviewer": True, "team-jia": True, "team-yi": True})

    # 3) 定位选中的甲表（调度主表 bridge-joint-w18.csv，180 缝）
    with httpx.Client(timeout=30, headers=auth(analyst_token)) as c:
        batches = c.get(f"{BASE}/api/joint-surveys", params={"limit": 100, "offset": 0}).raise_for_status().json()
    jia = next(b for b in batches if b["name"] == "bridge-joint-w18.csv")
    jia_id = jia["id"]
    record("selected_table_jia", jia)

    # 4) 实读对照：导入一张表数对不上的陈旧 60 行表（调度误绑的方案将在对账时剔除）
    partial = sample_rows()[:60]
    mismatch_name = "bridge-joint-w18-partial60-stale"
    with httpx.Client(timeout=60, headers=auth(analyst_token)) as c:
        r = c.post(f"{BASE}/api/joint-surveys", json={"name": mismatch_name, "rows": partial})
        r.raise_for_status()
        mismatch = r.json()
    mismatch_id = mismatch["id"]
    record("mismatch_table_imported", {"name": mismatch_name, "row_count": mismatch["row_count"],
                                       "checksum": mismatch["checksum"], "id": mismatch_id})

    # 5) 幂等风暴：同一分析员、同一 Idempotency-Key 并发 6 次 + 顺序重试 2 次
    storm_key = "solo-shift-jia-t40"
    storm_body = {"dataset_id": jia_id, "parameters": {"trees": 40}}

    def storm_call(_i):
        with httpx.Client(timeout=60, headers=auth(analyst_token)) as c:
            r = c.post(f"{BASE}/api/runs", json=storm_body,
                       headers={"Idempotency-Key": storm_key})
            return {"i": _i, "status": r.status_code, "id": r.json().get("id"),
                    "state": r.json().get("state"), "detail": r.text[:300]}

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=6) as ex:
        storm_results = list(ex.map(storm_call, range(6)))
    storm_elapsed = time.time() - t0
    retry_results = []
    with httpx.Client(timeout=60, headers=auth(analyst_token)) as c:
        for k in range(2):
            r = c.post(f"{BASE}/api/runs", json=storm_body, headers={"Idempotency-Key": storm_key})
            retry_results.append({"retry": k + 1, "status": r.status_code, "id": r.json().get("id")})
    storm_ids = {x["id"] for x in storm_results}
    retry_ids = {x["id"] for x in retry_results}
    idem_ok = all(x["status"] == 202 for x in storm_results) and len(storm_ids) == 1 and retry_ids == storm_ids
    t40_run_id = next(iter(storm_ids))
    record("idempotency_storm", {"key": storm_key, "concurrent_calls": 6, "elapsed_s": round(storm_elapsed, 3),
                                 "responses": storm_results, "sequential_retries": retry_results,
                                 "unique_run_ids": list(storm_ids), "dedup_ok": idem_ok})
    (OUT / "e2e_idempotency.json").write_text(
        json.dumps({"storm": storm_results, "retries": retry_results, "dedup_ok": idem_ok},
                   ensure_ascii=False, indent=2), encoding="utf-8")

    # 6) 两队并发接单：甲队跑 trees=12、乙队跑 trees=100，都只放行选中的甲表
    def team_submit(token, key, trees, label):
        with httpx.Client(timeout=60, headers=auth(token)) as c:
            r = c.post(f"{BASE}/api/runs", json={"dataset_id": jia_id, "parameters": {"trees": trees}},
                      headers={"Idempotency-Key": key})
            return {"label": label, "key": key, "trees": trees, "status": r.status_code,
                    "id": r.json().get("id"), "state": r.json().get("state"), "body": r.json()}

    with ThreadPoolExecutor(max_workers=2) as ex:
        fut_jia = ex.submit(team_submit, jia_token, "team-jia-scheme-t12", 12, "team-jia-t12")
        fut_yi = ex.submit(team_submit, yi_token, "team-yi-scheme-t100", 100, "team-yi-t100")
        team_runs = [fut_jia.result(), fut_yi.result()]
    record("two_teams_concurrent_dispatch", team_runs)

    # 7) 调度面板补齐 t24/t64；另对表数不符的陈旧表提交一个对照方案
    extra = []
    with httpx.Client(timeout=60, headers=auth(analyst_token)) as c:
        for key, trees in (("dispatch-panel-t24", 24), ("dispatch-panel-t64", 64)):
            r = c.post(f"{BASE}/api/runs", json={"dataset_id": jia_id, "parameters": {"trees": trees}},
                       headers={"Idempotency-Key": key})
            extra.append({"label": f"jia-t{trees}", "key": key, "status": r.status_code, "id": r.json()["id"]})
        r = c.post(f"{BASE}/api/runs", json={"dataset_id": mismatch_id, "parameters": {"trees": 40}},
                   headers={"Idempotency-Key": "dispatch-mismatch60-t40"})
        extra.append({"label": "mismatch60-t40", "key": "dispatch-mismatch60-t40",
                      "status": r.status_code, "id": r.json()["id"]})
    record("panel_and_mismatch_submits", extra)

    label_to_run = {
        "jia-t40": t40_run_id,
        "jia-t12": team_runs[0]["id"],
        "jia-t100": team_runs[1]["id"],
        "jia-t24": extra[0]["id"],
        "jia-t64": extra[1]["id"],
        "mismatch60-t40": extra[2]["id"],
    }

    # 8) 等待全部运行终态（两个 worker 中存活的一个按 SKIP LOCKED 领取）
    run_details = {}
    deadline = time.time() + 240
    pending = set(label_to_run.values())
    with httpx.Client(timeout=30, headers=auth(analyst_token)) as c:
        while pending and time.time() < deadline:
            for label, rid in list(label_to_run.items()):
                if rid in run_details:
                    continue
                d = c.get(f"{BASE}/api/runs/{rid}").json()
                if d["state"] in ("succeeded", "failed"):
                    run_details[label] = d
                    pending.discard(rid)
            if pending:
                time.sleep(1)
    record("run_terminal_states", {k: {"state": v["state"], "attempts": v["attempts"],
                                       "failure": v.get("failure")}
                                    for k, v in run_details.items()})
    assert all(v["state"] == "succeeded" for v in run_details.values()), run_details

    # 9) 实读对账：表数/哈希 + 用 API 持久化报告重建五方案共识，并与离线管线比对
    summary = json.loads((OUT / "scheme_summary.json").read_text(encoding="utf-8"))
    import csv
    offline_flags = {}
    with (OUT / "consensus_per_seam.csv").open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            offline_flags[row["id"]] = {t: int(row[f"review_t{t}"]) for t in (12, 24, 40, 64, 100)}

    reconciliation = {}
    api_panel_flags = {t: {} for t in (12, 24, 40, 64, 100)}
    for label, d in run_details.items():
        rep = d["report"]
        reconciliation[label] = {
            "run_id": d["id"], "parameters": d["parameters"], "attempts": d["attempts"],
            "observations": rep["observations"], "dataset_sha256": rep["dataset_sha256"],
            "metrics": rep["metrics"], "handoff_eligible": rep["handoff"]["eligible"],
            "handoff_action": rep["handoff"]["action"],
        }
        if label.startswith("jia-t"):
            t = d["parameters"]["trees"]
            assert rep["observations"] == 180
            assert rep["dataset_sha256"] == summary["table"]["sha256"]
            assert abs(rep["metrics"]["holdout_mae"] - summary["scheme_metrics"][str(t)]["holdout_mae"]) < 1e-5
            for rec in rep["artifact"]["records"]:
                api_panel_flags[t][rec["id"]] = int(rec["review"])
        else:
            reconciliation[label]["excluded_reason"] = (
                f"表数对不上：实读 observations={rep['observations']}，"
                f"选中甲表为 180；sha256={rep['dataset_sha256'][:16]}… ≠ 甲表 {summary['table']['sha256'][:16]}…")

    # 由 API 报告重建共识
    holdout_ids = list(offline_flags.keys())
    consensus_from_api = []
    for sid in holdout_ids:
        flags = {t: api_panel_flags[t][sid] for t in (12, 24, 40, 64, 100)}
        unanimous = len(set(flags.values())) == 1
        disp = ("clear_consensus_review" if unanimous and all(flags.values())
                else "clear_consensus_pass" if unanimous else "disputed_manual_ruler")
        consensus_from_api.append({"id": sid, "flags": flags, "disposition": disp})
    counts_api = {
        "clear_consensus_pass": sum(r["disposition"] == "clear_consensus_pass" for r in consensus_from_api),
        "clear_consensus_review": sum(r["disposition"] == "clear_consensus_review" for r in consensus_from_api),
        "disputed": [r["id"] for r in consensus_from_api if r["disposition"] == "disputed_manual_ruler"],
    }
    offline_disputed = summary["disputed_ids"]
    consensus_match = (counts_api["disputed"] == offline_disputed
                       and counts_api["clear_consensus_pass"] == summary["counts"]["clear_consensus_pass"]
                       and counts_api["clear_consensus_review"] == summary["counts"]["clear_consensus_review"])
    # 逐缝逐方案与离线一致
    flags_match = all(api_panel_flags[t][sid] == offline_flags[sid][t]
                      for sid in holdout_ids for t in (12, 24, 40, 64, 100))
    reconciliation["_consensus_from_live_api"] = {"counts": counts_api, "matches_offline_pipeline": consensus_match,
                                                  "per_scheme_flags_match_offline": flags_match}
    (OUT / "e2e_reconciliation.json").write_text(json.dumps(reconciliation, ensure_ascii=False, indent=2), encoding="utf-8")
    record("reconciliation", {"consensus_match": consensus_match, "flags_match": flags_match,
                               "counts": counts_api,
                               "excluded": [k for k in reconciliation if k == "mismatch60-t40"]})

    # 10) t40 运行的 triage（系统自带待复核列表）
    t40_id = label_to_run["jia-t40"]
    with httpx.Client(timeout=30, headers=auth(analyst_token)) as c:
        triage = c.get(f"{BASE}/api/runs/{t40_id}/triage", params={"limit": 100, "offset": 0}).json()
    (OUT / "api_triage_t40.json").write_text(json.dumps(triage, ensure_ascii=False, indent=2), encoding="utf-8")
    with (OUT / "api_triage_t40.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["id", "predicted_wear_mm", "tree_p10_mm", "tree_p90_mm",
                                          "actual_wear_mm", "review"])
        w.writeheader()
        w.writerows(triage["items"])
    record("triage_t40", {"total": triage["total"], "next_action": triage["next_action"], "items_saved": len(triage["items"])})

    # 11) 审核员审核通过（holdout_mae 0.6544 <= 2.5 门槛），并取发布清单与 release.csv
    note = ("早班选甲表 bridge-joint-w18(180缝,sha256 8cbb77dd)。五方案(trees12/24/40/64/100)同表逐缝共识："
            "45条holdout中41条判定一致(25放行/16一致量尺)，4条分歧 bridge--137/080/180/024 交人工量尺；"
            "12条实际磨耗>=13mm关键缝(最高 bridge--112=18.84mm)五方案全部一致判复核。t40 holdout_mae=0.6544<=2.5，同意发布，"
            "人工量尺按 task-output/out/manual_ruler_list.csv 执行。")
    with httpx.Client(timeout=30, headers=auth(reviewer_token)) as c:
        rv = c.put(f"{BASE}/api/runs/{t40_id}/review", json={"verdict": "approve", "note": note})
        rv.raise_for_status()
        review = rv.json()
        rel = c.get(f"{BASE}/api/runs/{t40_id}/release").raise_for_status().json()
        rel_csv = c.get(f"{BASE}/api/runs/{t40_id}/release.csv").raise_for_status().text
        aud = c.get(f"{BASE}/api/audit", params={"limit": 100}).raise_for_status().json()
    (OUT / "release_t40.json").write_text(json.dumps(rel, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "release_t40.csv").write_text(rel_csv, encoding="utf-8")
    (OUT / "api_audit.json").write_text(json.dumps(aud, ensure_ascii=False, indent=2), encoding="utf-8")
    record("review_and_release", {"review_verdict": review["verdict"], "reviewer": review["reviewer"],
                                  "release_resource": rel["resource"], "release_records": len(rel["artifact"]["records"]),
                                  "release_csv_bytes": len(rel_csv), "audit_events": len(aud)})

    # 12) 数据库层去重/只派一次核验
    db_checks = {}
    with psycopg.connect(DSN, row_factory=dict_row) as conn:
        analyst_id = conn.execute("SELECT id FROM users WHERE username='analyst'").fetchone()["id"]
        storm_row = conn.execute(
            "SELECT id, state, attempts, request_key FROM runs WHERE created_by=%s AND request_key=%s",
            (analyst_id, storm_key)).fetchone()
        db_checks["storm_key_rows"] = conn.execute(
            "SELECT count(*) AS n FROM runs WHERE created_by=%s AND request_key=%s",
            (analyst_id, storm_key)).fetchone()["n"]
        db_checks["storm_run"] = {k: (str(v) if isinstance(v, uuid.UUID) else v) for k, v in dict(storm_row).items()}
        db_checks["total_runs"] = conn.execute("SELECT count(*) AS n FROM runs").fetchone()["n"]
        db_checks["duplicate_keys"] = conn.execute(
            "SELECT created_by, request_key, count(*) AS n FROM runs "
            "WHERE request_key IS NOT NULL GROUP BY created_by, request_key HAVING count(*)>1").fetchall()
        db_checks["queued_or_running_left"] = conn.execute(
            "SELECT count(*) AS n FROM runs WHERE state IN ('queued','running')").fetchone()["n"]
        db_checks["audit_queued_for_storm"] = conn.execute(
            "SELECT count(*) AS n FROM audit_events WHERE action='run.queued' AND resource=%s",
            (str(t40_run_id),)).fetchone()["n"]
        db_checks["audit_succeeded_for_storm"] = conn.execute(
            "SELECT count(*) AS n FROM audit_events WHERE action='run.succeeded' AND resource=%s",
            (str(t40_run_id),)).fetchone()["n"]
    db_checks["duplicate_keys"] = [dict(x) for x in db_checks["duplicate_keys"]]
    evidence["db_checks"] = db_checks
    record("db_checks", db_checks)

    evidence["decision"] = {
        "selected_table": "甲表 bridge-joint-w18.csv",
        "reason": "关键高风险缝五方案一致判清（12/12，含最高风险 bridge--112）；分歧缝仅4条且全部转人工量尺；"
                  "乙式省电池单方案会产生边界误判（bridge--180 单判），不满足关键缝稳定判清优先的择优规则。",
        "idem_ok": idem_ok,
        "consensus_match_live": consensus_match and flags_match,
    }
    (OUT / "e2e_evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("\n=== E2E SUMMARY ===")
    print(json.dumps(evidence["decision"], ensure_ascii=False, indent=2))
    print("db:", json.dumps(db_checks, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
