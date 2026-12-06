"""Predict wear with an ensemble and expose inter-tree disagreement."""
import numpy as np
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error
from sklearn.model_selection import train_test_split

from src.domain.numeric import matrix, number


FIELDS = ["axles", "travel_mm", "wet_hours", "age_days"]


def evaluate(rows, params):
    data = matrix(rows, FIELDS)
    target = matrix(rows, ["wear_mm"]).ravel()
    train, test = train_test_split(np.arange(len(rows)), test_size=0.25, random_state=19)
    forest = RandomForestRegressor(n_estimators=params.trees, min_samples_leaf=2, random_state=82, n_jobs=1)
    forest.fit(data[train], target[train])
    trees = np.stack([tree.predict(data[test]) for tree in forest.estimators_])
    estimate = trees.mean(axis=0)
    low, high = np.quantile(trees, [0.1, 0.9], axis=0)
    return {
        "metrics": {"holdout_mae": number(mean_absolute_error(target[test], estimate)), "median_tree_spread": number(np.median(high - low))},
        "diagnostics": {"split_importance": dict(zip(FIELDS, map(number, forest.feature_importances_))),
                        "band_meaning": "10th and 90th percentiles of individual tree predictions"},
        "records": [
            {"id": rows[idx]["id"], "predicted_wear_mm": number(value), "tree_p10_mm": number(a), "tree_p90_mm": number(b),
             "actual_wear_mm": number(target[idx]), "review": bool(b >= 13 or b - a >= 3)}
            for idx, value, a, b in zip(test, estimate, low, high)
        ],
    }
