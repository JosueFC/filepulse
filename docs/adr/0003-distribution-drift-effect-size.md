# ADR-0003: Distribution drift — combining a statistical test with a practical effect-size threshold

- **Status**: Accepted (default threshold amended Day 17: 0.1 -> 0.07, see the last section)
- **Date**: 2026-08-19
- **Deciders**: FilePulse maintainers

## Context

`app/core/drift/distribution_drift.py` compares a metric column's actual
values between a baseline and a current run using the two-sample
Kolmogorov-Smirnov (KS) test (`scipy.stats.ks_2samp`), which is a natural
fit here: it's non-parametric (no assumption that the data is normally
distributed), it compares whole empirical distributions rather than a
single summary statistic, and it returns both a distance measure (the KS
statistic, `D`) and a p-value.

The problem is that a p-value alone is not a safe drift signal. The KS
test's power — its ability to detect a real difference as "statistically
significant" — grows with sample size. At small `n`, only a substantial
distributional shift produces `p < 0.05`. At large `n` (the FilePulse
scenario: production datasets can easily be tens of thousands of rows or
more), the same test becomes sensitive enough to flag *any* real
difference as significant, including ones with no practical importance —
a mean that moved by a fraction of a percent, well within normal
day-to-day variation. A drift detector that fires on every large dataset,
regardless of whether the shift means anything, trains its users to
ignore it. That defeats the purpose.

## Decision

`detect_distribution_drift()` only reports drift (`has_drift = True`) when
**both** of these hold:

1. **Statistically significant**: `pvalue < alpha` (default `alpha = 0.05`
   — the standard convention; no reason to deviate from it here).
2. **Practically significant**: the KS statistic `D > effect_size_threshold`
   (default `0.1`).

Both conditions are exposed individually on `DistributionDriftResult`
(`is_statistically_significant`, `is_practically_significant`) as well as
combined (`has_drift`), so a caller can distinguish "not significant at
all" from "significant, but too small to matter" — a materially different
message to show a user, even though both cases result in no flag.

### Why the KS statistic itself as the effect size

Some effect-size measures (Cohen's `d`, for instance) need to be computed
separately from the significance test and depend on assumptions the KS
test doesn't share (Cohen's `d` assumes roughly normal, roughly
equal-variance distributions). The KS statistic doesn't have that problem:
`D` is already the maximum distance between the two samples' empirical
CDFs, it's already bounded in `[0, 1]` by construction, and — unlike a
p-value — its magnitude doesn't change with sample size for a fixed true
distributional difference. `ks_2samp` returns it for free alongside the
p-value. Introducing a second, different effect-size metric (say, a
standardized mean difference) would mean computing and reasoning about two
different scales; reusing `D` for both purposes keeps the result to one
number that means the same thing regardless of `n`.

### Why `0.1` for the effect-size threshold

> **Superseded number, intact reasoning.** The default is now `0.07` (see
> "Day 17 update" at the end). The text below is the original Day 14
> rationale and is kept as written: the *structure* (a practical floor on
> top of the p-value) is unchanged; only the value, and the claim below
> that every drift check shares one round number, no longer hold.

There's no universally standard convention for interpreting KS `D` the way
Cohen gives fixed bands for `d` (0.2/0.5/0.8 for small/medium/large), but
the informal convention used by several practical drift-detection
implementations treats `D` below roughly `0.1` as a negligible shift
regardless of sample size — two distributions whose empirical CDFs never
diverge by more than 10 percentage points at any point are, in most
business-data contexts, "close enough." `0.1` was chosen for three
reasons:

- It matches the magnitude of a shift most people would call "basically
  the same distribution" when looking at two overlaid histograms — this
  is ultimately a judgment call, and `0.1` errs toward not crying wolf.
- It's consistent with every other threshold already in this codebase:
  `null_drift.DEFAULT_THRESHOLD`, `volume_drift.DEFAULT_THRESHOLD`, and
  the `null_rate_threshold` rule type's typical usage all default to
  `0.1`. Using the same round number across every drift check means a
  user tuning FilePulse's sensitivity has one consistent number to reason
  about, not four different scales.
- It's conservative enough to still catch genuinely meaningful shifts
  (see the "clear shift" test case, where `D` comes out around `0.6–0.7`
  for a 2-standard-deviation mean shift) while comfortably clearing large,
  practically-irrelevant datasets with a trivial shift (see "What this
  guards against" below) — `D` stayed under `0.035` across 30 different
  random seeds at a shift of about 5% of one standard deviation with
  20,000 rows per sample, well clear of the `0.1` threshold.

Both `alpha` and `effect_size_threshold` are parameters, not hardcoded —
a dataset where even a `D` of `0.05` genuinely matters (a very
tightly-controlled manufacturing metric, say) can lower the threshold; one
where `0.1` is still too noisy can raise it. `0.1`/`0.05` are defaults, not
a ceiling on what's configurable.

### What this guards against, concretely

This is the scenario the "large dataset, trivial shift" test exists to
prove isn't a false alarm: two samples of 20,000 values each, drawn from
normal distributions whose means differ by about 5% of one standard
deviation (a difference indistinguishable by eye on a histogram). At that
sample size, the KS test's p-value comes out far below `0.05` — the test
correctly detects that the two samples are not *identically* distributed,
which is technically true and statistically real. But `D` stays around
`0.02`–`0.03`, far below the `0.1` effect-size threshold. Without the
effect-size gate, this would flag as drift on every sufficiently large
dataset with even trivial day-to-day sampling variation — exactly the
"statistically-significant-but-meaningless" alarm this design exists to
prevent.

## Consequences

### Positive

- Large datasets — which is where FilePulse is explicitly meant to be
  useful (see README's "Why") — don't produce a wall of noise from tiny,
  meaningless fluctuations.
- The two gates are independently inspectable, so a false-negative
  investigation ("why didn't this flag?") has a clear, specific answer
  rather than one opaque boolean.
- Reuses `scipy.stats.ks_2samp`'s own output for both gates — no extra
  statistical machinery, no second library, no separate effect-size
  computation to get wrong.

### Negative / trade-offs

- A genuinely small-but-real shift (say `D = 0.08`) will never flag,
  regardless of how many rows confirm it statistically. This is
  intentional — but it means `distribution_drift` is deliberately
  insensitive to small effects by default, and a user who cares about
  small effects on a specific column needs to know to lower
  `effect_size_threshold` for that check.
- `0.1` is a judgment call, not a mathematically derived optimum. It may
  need revisiting once this runs against real datasets rather than
  synthetic test fixtures.
- No multiple-comparisons correction is applied when checking several
  metric columns at once (`detect_distribution_drift_for_columns`) — each
  column's `alpha` is evaluated independently, so checking many columns
  increases the overall chance of at least one false positive at the
  chosen `alpha`. This is a known limitation, not addressed here: a
  Bonferroni-style correction would need a decision about whether
  "column" is really the right unit to correct across, which is a bigger
  design question than this ADR is trying to settle.

## Alternatives considered

- **p-value only.** Simplest, and the naive first instinct. Rejected for
  exactly the reason this ADR exists: false positives at scale, which is
  the primary failure mode this design is meant to prevent.
- **Effect size only, no significance test.** Rejected because a small
  sample can produce a large-looking `D` purely from sampling noise (two
  tiny samples can easily disagree by `D > 0.1` even when drawn from the
  literal same distribution) — the significance test is what protects
  against *small*-sample false positives, the same way the effect-size
  gate protects against *large*-sample ones. Both directions need a
  guard; that's why both gates exist.
- **A standardized effect size (Cohen's `d`) instead of the KS statistic.**
  Rejected per "Why the KS statistic itself as the effect size" above —
  it would require normality-adjacent assumptions the KS test doesn't
  make, and a second number on a different scale that doesn't share `D`'s
  direct empirical-CDF interpretation.
- **Comparing only summary statistics (mean/std, already on
  `ProfileReport.metric_summaries`) instead of a full distributional
  test.** Rejected because two distributions can have identical mean and
  standard deviation while still being meaningfully different in shape
  (e.g. a shift from unimodal to bimodal) — a full KS comparison catches
  that; comparing two numbers can't.

## Day 17 update: default effect-size threshold lowered from 0.1 to 0.07

Validation against realistic data (see `docs/validation-log.md`, section
"Threshold decisions") showed `0.1` was too conservative: an across-the-board
20% change in revenue produced a mean KS `D` of 0.099, so the guard
suppressed it about half the time (52.5% detection over 200 simulated
month pairs). Clean month-to-month pairs never exceeded `D` = 0.055, so
`0.07` keeps false positives at 0.0% (n = 1,500 per side) while raising
detection of that 20% shift to 98%. The original reasoning above (the guard
exists to ignore statistically-significant-but-trivial differences at large
n) still holds; only the number moved. At small n the p-value, not the guard,
is the limiting factor (false positives stay at about alpha).
