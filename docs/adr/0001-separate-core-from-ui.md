# ADR-0001: Separate `core` (pure logic) from `ui` (Streamlit)

- **Status**: Accepted
- **Date**: 2026-07-28
- **Deciders**: FilePulse maintainers

## Context

FilePulse is built on Streamlit, which encourages a scripting style where UI widgets, data loading, business logic, and rendering all live in the same top-level module. That works for quick prototypes but tends to degrade quickly as a project grows:

- **Testing becomes awkward.** Streamlit's execution model reruns the whole script on every interaction and relies on a session-scoped runtime. Anything that calls `st.*` cannot be exercised in isolation without either a Streamlit test harness or extensive mocking.
- **Reuse becomes impossible.** Logic tangled with `st.dataframe` or `st.cache_data` cannot be lifted into a notebook, a batch job, or a CLI without dragging Streamlit along.
- **Change becomes risky.** When a widget, a DuckDB query, and a statistical calculation share a function, a UI tweak can silently break analytical correctness — and there is no unit test to catch it, because there was no unit to test.

We expect FilePulse to accumulate non-trivial logic: DuckDB query builders, column profilers, distribution comparisons, drift detectors, and anomaly scorers. That logic must be correct, and correctness is enforced by tests.

## Decision

We split the application into two packages with a strict import rule:

- **`app/core/`** — Pure Python and SQL. Contains everything analytical: DuckDB connection helpers, query construction, profiling, statistics, drift detection, anomaly scoring, and any I/O against files or the database. **No module in `core` may import `streamlit`.**
- **`app/ui/`** — Streamlit pages and components. Reads user input, calls into `core`, and renders results. May import freely from `core`; may not contain analytical logic beyond trivial formatting.

The rule is one-directional: `ui` depends on `core`, never the reverse. A ruff or import-linter check may be added later to enforce this mechanically; for now it is enforced by review.

## Consequences

### Positive

- **`core` is unit-testable with plain pytest.** No Streamlit runtime, no session state, no widget mocking. Tests can construct a DuckDB connection, feed it fixtures, and assert on returned DataFrames or scalars.
- **`core` is reusable.** The same functions power the Streamlit UI, ad-hoc notebook analysis, and any future CLI or scheduled job. There is one implementation of "profile this column," not three.
- **UI changes are lower-risk.** Rearranging pages, swapping widgets, or restyling components cannot break analytical results, because the analytical results are computed elsewhere and covered by tests.
- **Onboarding is clearer.** New contributors can read `core` to learn what the app *does*, and `ui` to learn how it is *presented*, without untangling the two.

### Negative / trade-offs

- **A small amount of boilerplate.** Passing data between `core` and `ui` sometimes requires an extra function signature or a small dataclass where a one-file script would have used a local variable.
- **The rule must be enforced.** It is tempting, mid-feature, to reach for `st.cache_data` inside a `core` function or to render a chart directly from a query builder. Reviewers must push back on this; otherwise the boundary erodes.
- **Caching lives in `ui`.** Streamlit's caching decorators are UI-layer concerns and wrap `core` calls at the boundary. `core` functions must therefore be safe to call repeatedly (idempotent, no hidden global state) so that caching is a pure optimization.

## Update (Day 18): how the boundary has held

Through v0.3 the rule held as written, with two clarifications from
practice:

- **Enforcement is now mechanical, not only by review.** `tests/test_smoke.py`
  asserts that the `app.core` modules import without Streamlit present, so a
  stray `import streamlit` in `core` fails the suite. (An import-linter check
  is still optional.)
- **Shared presentation lives in `ui`, shared data shapes live in `core`.**
  When rules and drift needed the same result shape, the *data* went to
  `app/core/findings.py` and the *rendering* to `app/ui/findings_view.py`.
  Neither side reaches across: `core` has no idea how a finding is drawn, and
  `ui` computes nothing about it. The "services layer" in Alternatives
  considered has still not been needed; `core` now has `rules/` and `drift/`
  sub-packages, which has been enough structure.

## Alternatives considered

- **Single-module scripts per page.** Simplest, matches most Streamlit tutorials. Rejected because it makes the analytical code untestable and non-reusable, which are core project goals.
- **Three-layer split (`core` / `services` / `ui`).** Cleaner in theory but overkill at the current scope. We can introduce a `services` layer later if `core` grows enough to need internal structure; adding a layer is cheaper than removing one.

## References

- Streamlit execution model: <https://docs.streamlit.io/develop/concepts/architecture/run-your-app>
- The general pattern is sometimes called "humble UI" or "functional core, imperative shell."
