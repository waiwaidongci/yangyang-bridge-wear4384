"""Handoff criterion for 钢桥伸缩缝磨耗估计."""


RULE = {"metric": 'holdout_mae', "operator": '<=', "threshold": 2.5,
        "success_action": 'schedule_joint_resurvey', "fallback_action": 'request_manual_joint_readings'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value <= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
