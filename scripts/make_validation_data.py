"""Generate the Day 17 validation datasets (deterministic).

Three CSVs in tests/data/, modelled on a retail "bronze sales" extract:

* sales_baseline.csv  - a normal month (the reference).
* sales_control.csv   - the *next* normal month: same process, fresh random
                        draws, ordinary month-to-month variation. Nothing is
                        wrong with it, so every drift finding on it is a
                        false positive. This is what thresholds are tuned on.
* sales_problem.csv   - the next month with problems seeded on purpose (see
                        docs/validation-log.md for the list).

Run:  python scripts/make_validation_data.py
"""

from pathlib import Path

import numpy as np
import pandas as pd

OUT = Path(__file__).resolve().parent.parent / "tests" / "data"

STORES = [f"Store {n}" for n in (3, 7, 14, 21, 28)]
STORE_WEIGHTS = [0.15, 0.25, 0.30, 0.20, 0.10]
CATEGORIES = ["Furniture", "Electronics", "Office", "Kitchen"]
REGIONS = {
    "Store 3": "North",
    "Store 7": "East",
    "Store 14": "West",
    "Store 21": "East",
    "Store 28": "South",
}
BASE_PRICE = {"Furniture": 180.0, "Electronics": 90.0, "Office": 25.0, "Kitchen": 40.0}


def _month(seed: int, month_start: str, n_rows: int, id_start: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    days = pd.date_range(month_start, periods=28, freq="D")
    # Weekend bump, like real retail traffic.
    day_weights = np.array([1.4 if d.dayofweek >= 5 else 1.0 for d in days])
    day_weights /= day_weights.sum()

    store = rng.choice(STORES, n_rows, p=STORE_WEIGHTS)
    category = rng.choice(CATEGORIES, n_rows, p=[0.15, 0.25, 0.35, 0.25])
    units = rng.integers(1, 6, n_rows)
    price = np.array([BASE_PRICE[c] for c in category]) * rng.lognormal(0, 0.15, n_rows)
    price = price.round(2)
    email = np.array(
        [f"cust{rng.integers(1, 5000)}@example.com" for _ in range(n_rows)], dtype=object
    )
    email[rng.random(n_rows) < 0.02] = None  # ~2% missing is normal here
    return pd.DataFrame(
        {
            "order_id": np.arange(id_start, id_start + n_rows),
            "order_date": rng.choice(days, n_rows, p=day_weights)
            .astype("datetime64[D]")
            .astype(str),
            "store": store,
            "region": [REGIONS[s] for s in store],
            "category": category,
            "units": units,
            "unit_price": price,
            "revenue": (units * price).round(2),
            "customer_email": email,
        }
    )


def build() -> dict[str, pd.DataFrame]:
    baseline = _month(seed=101, month_start="2024-01-01", n_rows=1500, id_start=10_000)

    # Ordinary variation: ~6% different row count, fresh draws.
    control = _month(seed=202, month_start="2024-02-01", n_rows=1410, id_start=20_000)

    problem = _month(seed=202, month_start="2024-02-01", n_rows=1410, id_start=20_000)
    rng = np.random.default_rng(303)
    # 1. Volume: keep ~70% of rows (an upstream feed dropped a chunk)...
    problem = (
        problem.sample(frac=0.70, random_state=1).sort_values("order_id").reset_index(drop=True)
    )
    # 2. Duplicates: 25 order_ids appear twice.
    problem = pd.concat([problem, problem.sample(25, random_state=2)], ignore_index=True)
    # 3. Nulls: customer_email missing jumps from ~2% to ~18%.
    problem.loc[rng.random(len(problem)) < 0.18, "customer_email"] = None
    # 4. Distribution shift + segment: Store 14 Furniture sells at a 55% discount.
    mask = (problem["store"] == "Store 14") & (problem["category"] == "Furniture")
    problem.loc[mask, "unit_price"] = (problem.loc[mask, "unit_price"] * 0.45).round(2)
    problem["revenue"] = (problem["units"] * problem["unit_price"]).round(2)
    # 5. Bad data: a few negative revenues (refunds leaking in).
    problem.loc[problem.sample(6, random_state=3).index, "revenue"] *= -1
    # 6. Cardinality: a new channel-like region value appears; Store 28 vanishes.
    problem.loc[problem.sample(40, random_state=4).index, "region"] = "Online"
    problem = problem[problem["store"] != "Store 28"].reset_index(drop=True)
    # 7. Schema: units renamed to quantity; unit_price turns into "$12.50" text.
    problem = problem.rename(columns={"units": "quantity"})
    problem["unit_price"] = problem["unit_price"].map(lambda v: f"${v:.2f}")
    return {"sales_baseline": baseline, "sales_control": control, "sales_problem": problem}


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for name, df in build().items():
        df.to_csv(OUT / f"{name}.csv", index=False)
        print(f"{name}: {len(df)} rows x {len(df.columns)} cols")
