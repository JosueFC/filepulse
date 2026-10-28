"""Empirical basis for the Day 17 threshold review.

Uses the same synthetic sales process as make_validation_data.py to measure
(a) how much each drift statistic moves between two *clean* months (the
noise floor) and (b) how big a genuine change has to be before each
statistic reacts. Run: python scripts/threshold_study.py

Limitation (also in docs/validation-log.md): the noise is the noise of
*this simulator*. It captures sampling noise honestly but not real-world
business variation, so it can bound thresholds from below, not prove them.
"""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from make_validation_data import _month  # noqa: E402
from scipy.stats import ks_2samp  # noqa: E402

N_MONTHS = 40


def clean_pairs(n_rows_a=1500, n_rows_b=1500):
    for i in range(N_MONTHS):
        yield (
            _month(1000 + 2 * i, "2024-01-01", n_rows_a, 0),
            _month(1001 + 2 * i, "2024-02-01", n_rows_b, 0),
        )


def noise_floor() -> None:
    nulls, ds, ps = [], [], []
    for a, b in clean_pairs():
        nulls.append(abs(b["customer_email"].isna().mean() - a["customer_email"].isna().mean()))
        r = ks_2samp(a["revenue"], b["revenue"])
        ds.append(r.statistic)
        ps.append(r.pvalue)
    print(f"[clean x{N_MONTHS}, n=1500/1500]")
    print(
        f"  null-rate |delta| (customer_email ~2%): max {max(nulls)*100:.2f} pts, mean {np.mean(nulls)*100:.2f}"
    )
    print(
        f"  KS D on revenue: max {max(ds):.3f}, mean {np.mean(ds):.3f}; p<0.05 in {sum(p<0.05 for p in ps)}/{N_MONTHS}"
    )


def small_n_null_noise() -> None:
    print("[null-rate false-positive rate vs sample size, 2000 clean pairs each]")
    rng = np.random.default_rng(7)
    for n in (200, 500, 1500):
        for p in (0.02, 0.30):
            delta = np.abs(rng.binomial(n, p, 2000) / n - rng.binomial(n, p, 2000) / n)
            print(
                f"  n={n:<5} base rate {p:.0%}: flagged at 10pts {np.mean(delta>0.10):.1%}, at 5pts {np.mean(delta>0.05):.1%}"
            )


def ks_power() -> None:
    print("[KS D on revenue when ALL prices scale by x (n=1500/1500, mean of 40 runs)]")
    for scale in (1.00, 1.03, 1.05, 1.08, 1.10, 1.20):
        ds, ps = [], []
        for a, b in clean_pairs():
            b2 = b["revenue"] * scale
            r = ks_2samp(a["revenue"], b2)
            ds.append(r.statistic)
            ps.append(r.pvalue)
        print(
            f"  x{scale:.2f}: D mean {np.mean(ds):.3f} (min {min(ds):.3f}), p<0.05 in {sum(p<0.05 for p in ps)}/{N_MONTHS}"
        )


def localized_shift() -> None:
    print("[ONE segment (Store 14 x Furniture, ~4.5% of rows) priced at 45% of normal]")
    ds, totals = [], []
    for a, b in clean_pairs():
        m = (b["store"] == "Store 14") & (b["category"] == "Furniture")
        rev = b["revenue"].copy()
        rev[m] = rev[m] * 0.45
        ds.append(ks_2samp(a["revenue"], rev).statistic)
        totals.append(rev.sum() / b["revenue"].sum() - 1)
    print(
        f"  KS D mean {np.mean(ds):.3f} (max {max(ds):.3f}); total revenue effect {np.mean(totals):+.1%}"
    )
    clean_tot = [abs(b["revenue"].sum() / a["revenue"].sum() - 1) for a, b in clean_pairs()]
    print(
        f"  natural month-to-month |change in total revenue| (clean): mean {np.mean(clean_tot):.1%}, max {max(clean_tot):.1%}"
    )


def effect_size_choice() -> None:
    """Joint rule used by the pipeline: flag iff p < 0.05 AND D > threshold."""
    thresholds = (0.10, 0.08, 0.07, 0.06)
    print("[distribution drift detection rate (p<0.05 AND D>thr); 200 pairs each, n=1500/1500]")
    print("  scale   " + "  ".join(f"thr={t:.2f}" for t in thresholds))
    for scale in (1.00, 1.05, 1.10, 1.20, 1.30):
        stats = []
        for a, b in clean_pairs_many(200):
            r = ks_2samp(a["revenue"], b["revenue"] * scale)
            stats.append((r.statistic, r.pvalue))
        rates = [np.mean([d > t and p < 0.05 for d, p in stats]) for t in thresholds]
        label = "clean" if scale == 1.0 else f"x{scale:.2f}"
        print(f"  {label:<7} " + "  ".join(f"{r:>8.1%}" for r in rates))
    stats = []
    for a, b in clean_pairs_many(200, 300, 300):
        r = ks_2samp(a["revenue"], b["revenue"])
        stats.append((r.statistic, r.pvalue))
    print(
        "  clean, n=300/300 false positives: "
        + ", ".join(
            f"thr={t:.2f}: {np.mean([d > t and p < 0.05 for d, p in stats]):.1%}"
            for t in thresholds
        )
    )


def clean_pairs_many(count, n_a=1500, n_b=1500):
    for i in range(count):
        yield (
            _month(5000 + 2 * i, "2024-01-01", n_a, 0),
            _month(5001 + 2 * i, "2024-02-01", n_b, 0),
        )


if __name__ == "__main__":
    noise_floor()
    small_n_null_noise()
    ks_power()
    localized_shift()
    effect_size_choice()
