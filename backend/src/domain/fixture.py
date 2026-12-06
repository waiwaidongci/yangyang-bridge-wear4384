"""Generate the deterministic synthetic observation batch."""
import numpy as np


def observation(i, rng):
    axles = rng.integers(700, 19500)
    travel = rng.uniform(5, 40)
    wet = rng.uniform(6, 140)
    age = rng.uniform(50, 1300)
    wear = 1.1 + travel * 0.145 + np.sqrt(axles) * 0.041 + wet * 0.021 + age * 0.0014
    wear += 2.6 * (travel > 27 and wet > 100) + rng.normal(0, 0.39)
    return {"axles": axles, "travel_mm": travel, "wet_hours": wet, "age_days": age, "wear_mm": wear}


def sample_rows():
    rng = np.random.default_rng(561)
    rows = []
    for i in range(180):
        measurements = observation(i, rng)
        values = {key: value.item() if isinstance(value, np.generic) else value for key, value in measurements.items()}
        rows.append({"id": f"bridge--{i + 1:03d}", **values})
    return rows
