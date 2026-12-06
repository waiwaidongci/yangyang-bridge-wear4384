#!/usr/bin/env python3
"""早班选表 · 逐缝共识复核（离线证据管线）。

严格使用仓库自带的“原磨耗模型” src.domain.algorithm.evaluate，不重写模型：
  1. 取确定性车轴表 src.domain.fixture.sample_rows()（seed=561，180 条缝），
     并用与 API 导入完全相同的 DatasetInput/prepare 做契约校验与 SHA-256；
  2. 调度分流方案 = 合同允许的 trees 面板 [12,24,40,64,100]（含默认 40 与上下界），
     对同一张表（同表数、同哈希）逐缝复核；
  3. 按任务书规则：同一表数下各方案判定（review 布尔）完全一致，该缝才算“判清”；
     一致要求量尺 / 一致放行 都算判清；方案间分歧的缝交人工量尺；
  4. 另把原模型各方案一致触发 review 的缝一并列入人工量尺优先清单。

输出到 ../out/：
  canonical_table.csv      导出的车轴表 bridge-joint-w18.csv
  consensus_per_seam.csv   45 条 holdout 缝 × 5 方案判定与共识结论
  manual_ruler_list.csv    人工量尺优先清单（一致量尺 + 分歧缝）
  scheme_summary.json      表哈希、各方案指标、计数与选表依据
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

BACKEND = Path("/workspace/backend")
sys.path.insert(0, str(BACKEND))

from src.domain.contract import Parameters  # noqa: E402
from src.domain.fixture import sample_rows  # noqa: E402
from src.domain import algorithm  # noqa: E402
from src.schemas.datasets import DatasetInput  # noqa: E402
from src.services.datasets import prepare  # noqa: E402

OUT = Path(__file__).resolve().parent / "out"
DATA = OUT / "data"
OUT.mkdir(parents=True, exist_ok=True)
DATA.mkdir(parents=True, exist_ok=True)

SCHEMES = [12, 24, 40, 64, 100]
FIELDS = ["id", "axles", "travel_mm", "wet_hours", "age_days", "wear_mm"]
CRITICAL_WEAR_MM = 13.0  # 与原模型 review 绝对线 b>=13 同源的高磨耗安全关键带


def main() -> int:
    raw_rows = sample_rows()
    payload = DatasetInput(name="bridge-joint-w18", rows=raw_rows)
    rows, checksum = prepare(payload)  # 与 POST /api/joint-surveys 同一校验/哈希
    assert len(rows) == 180, len(rows)

    csv_path = DATA / "bridge-joint-w18.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row[k] for k in FIELDS})

    by_id = {row["id"]: row for row in rows}
    results = {t: algorithm.evaluate(rows, Parameters(trees=t)) for t in SCHEMES}

    holdout_ids = [rec["id"] for rec in results[40]["records"]]
    for t in SCHEMES:  # 固定 split(random_state=19)，各方案复核的是同一批 holdout 缝
        assert [rec["id"] for rec in results[t]["records"]] == holdout_ids

    per_seam_rows = []
    manual_rows = []
    for i, sid in enumerate(holdout_ids):
        recs = {t: results[t]["records"][i] for t in SCHEMES}
        flags = {t: bool(recs[t]["review"]) for t in SCHEMES}
        pattern = "".join("R" if flags[t] else "." for t in SCHEMES)
        unanimous = len(set(flags.values())) == 1
        if unanimous and all(flags.values()):
            disposition = "clear_consensus_review"      # 判清：五方案一致要求量尺
        elif unanimous and not any(flags.values()):
            disposition = "clear_consensus_pass"       # 判清：五方案一致放行
        else:
            disposition = "disputed_manual_ruler"      # 未判清：交人工量尺
        r40 = recs[40]
        src = by_id[sid]
        per_seam_rows.append({
            "id": sid,
            "pattern_t12_t24_t40_t64_t100": pattern,
            "review_t12": int(flags[12]), "review_t24": int(flags[24]),
            "review_t40": int(flags[40]), "review_t64": int(flags[64]),
            "review_t100": int(flags[100]),
            "unanimous": int(unanimous),
            "disposition": disposition,
            "actual_wear_mm": src["wear_mm"],
            "axles": src["axles"], "travel_mm": src["travel_mm"],
            "wet_hours": src["wet_hours"], "age_days": src["age_days"],
            "predicted_wear_t40_mm": r40["predicted_wear_mm"],
            "tree_p10_t40_mm": r40["tree_p10_mm"],
            "tree_p90_t40_mm": r40["tree_p90_mm"],
            "band_width_t40_mm": round(r40["tree_p90_mm"] - r40["tree_p10_mm"], 6),
        })
        if disposition in ("clear_consensus_review", "disputed_manual_ruler"):
            if disposition == "disputed_manual_ruler":
                reason = f"方案间判定分歧（{pattern}），按任务规则交人工量尺"
                priority = 2
            else:
                reason = "五方案一致触发原模型复核线（p90>=13 或 p90-p10>=3）"
                priority = 1
            manual_rows.append({
                "id": sid,
                "priority": priority,
                "disposition": disposition,
                "flag_pattern": pattern,
                "actual_wear_mm": round(src["wear_mm"], 4),
                "predicted_wear_t40_mm": r40["predicted_wear_mm"],
                "tree_p90_t40_mm": r40["tree_p90_mm"],
                "band_width_t40_mm": round(r40["tree_p90_mm"] - r40["tree_p10_mm"], 6),
                "axles": src["axles"],
                "travel_mm": src["travel_mm"],
                "wet_hours": src["wet_hours"],
                "age_days": src["age_days"],
                "reason": reason,
            })

    manual_rows.sort(key=lambda r: (r["priority"], -r["actual_wear_mm"]))

    with (OUT / "consensus_per_seam.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(per_seam_rows[0].keys()))
        writer.writeheader()
        writer.writerows(per_seam_rows)

    with (OUT / "manual_ruler_list.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(manual_rows[0].keys()))
        writer.writeheader()
        writer.writerows(manual_rows)

    n_pass = sum(r["disposition"] == "clear_consensus_pass" for r in per_seam_rows)
    n_flag = sum(r["disposition"] == "clear_consensus_review" for r in per_seam_rows)
    n_dispute = sum(r["disposition"] == "disputed_manual_ruler" for r in per_seam_rows)
    critical = [r for r in per_seam_rows if r["actual_wear_mm"] >= CRITICAL_WEAR_MM]
    critical_unanimous = [r for r in critical if r["unanimous"]]
    top_risk = max(per_seam_rows, key=lambda r: r["actual_wear_mm"])

    # 省电池单方案（trees=12，合同允许的最小树数）相对共识的表现，作为“有限次读表”对照
    t12_flags = {r["id"]: bool(results[12]["records"][i]["review"]) for i, r in enumerate(per_seam_rows)}
    critical_t12_flagged = [r["id"] for r in critical if t12_flags[r["id"]]]

    summary = {
        "table": {"name": "bridge-joint-w18", "rows": len(rows),
                  "sha256": checksum, "csv": str(csv_path)},
        "rule": {"clear_definition": "同一表数下全部调度方案 review 判定一致",
                 "manual_ruler": "一致量尺缝 + 方案分歧缝",
                 "critical_wear_threshold_mm": CRITICAL_WEAR_MM},
        "schemes_trees": SCHEMES,
        "scheme_metrics": {str(t): results[t]["metrics"] for t in SCHEMES},
        "counts": {"holdout_seams": len(holdout_ids),
                   "clear_consensus_pass": n_pass,
                   "clear_consensus_review": n_flag,
                   "disputed": n_dispute,
                   "clear_total": n_pass + n_flag,
                   "manual_ruler_total": len(manual_rows)},
        "disputed_ids": [r["id"] for r in per_seam_rows if r["disposition"] == "disputed_manual_ruler"],
        "consensus_review_ids": [r["id"] for r in per_seam_rows if r["disposition"] == "clear_consensus_review"],
        "critical_seams_actual_wear_ge_13": [r["id"] for r in sorted(critical, key=lambda r: -r["actual_wear_mm"])],
        "critical_unanimous_count": len(critical_unanimous),
        "critical_total": len(critical),
        "top_risk_seam": {"id": top_risk["id"], "actual_wear_mm": top_risk["actual_wear_mm"],
                          "axles": top_risk["axles"], "pattern": top_risk["pattern_t12_t24_t40_t64_t100"],
                          "disposition": top_risk["disposition"]},
        "battery_saving_single_scheme_t12": {
            "review_flags": sum(t12_flags.values()),
            "critical_seams_flagged": critical_t12_flagged,
            "critical_all_flagged": len(critical_t12_flagged) == len(critical),
            "extra_flag_vs_consensus": [sid for sid, f in t12_flags.items()
                                        if f and next(r for r in per_seam_rows if r["id"] == sid)["disposition"] == "disputed_manual_ruler"],
        },
    }
    (OUT / "scheme_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
