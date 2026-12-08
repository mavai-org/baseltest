# Vendored conformance fixtures

These JSON files are a pinned copy of the `mavai-R` statistical oracle's
published conformance cases (the `cases-vX.Y.Z.zip` release asset,
upstream `mavai-R/inst/cases/*.json`), used by
`tests/statistics/test_conformance.py` to validate this package against the
reference implementation.

Pinned at `mavai-R` **`v0.17.1`** (a corpus-only release: of the files below only
`manifest.json` changes from `v0.17.0`, in its `fixtureVersion`): Statistical Companion 1.7.1, methodology
1.7.1, fixture schema 2. `v0.17.0` adds the informational suite
`judged_criterion_verdict` (vendored under `../../conformance/judged/`, where
the emitter is held to it); of the files below only `manifest.json` changes
from `v0.16.0`. Every vendored file is byte-identical to the
release asset; the manifest's content hashes are checked by every run.

`v0.16.0` removes the per-criterion denominator policy, withdrawn since
Statistical Companion 1.3.1 (every trial counts, and a trial with no
testable value is a FAIL), from the oracle. Only informational suites change
(`baseline_object`, `criterion_verdict_inferential`,
`criterion_verdict_observational` and
`multi_criteria_scenario_consult_advice`, none vendored here), so of the
files below only `manifest.json` changes. No verdict, count, rule or
methodology version changes.

`v0.15.0` (superseded) clarifies, without changing any verdict, count or
rule, that a criterion decided by a smoke rule enters neither Type-I
envelope. Every suite declares methodology 1.7.1. `composite_verdict`, which
accepts an optional `decision_rule` per criterion and gains three cases on
this, is informational and not run here; the same property is tested
directly against the engine's envelopes.

`v0.14.0` (superseded) gives smoke intent its own rules. Under SMOKE a declared
requirement is decided by `compliance/smoke-exact-binomial`, and an
explicit latency requirement by `latency/smoke-compliance-exact-binomial`,
at every size: the burden of proof is reversed, so a count FAILs iff its
binomial lower tail at the requirement is at most alpha, and the binding
count is one more than the largest failing count (0 when none can FAIL).
VERIFICATION is unchanged. `compliance_decision` gains the binding
`decision_rule` and `required_pass` on every case and thirteen SMOKE cases;
`latency_compliance_decision` gains `decision_rule` and `required_within`
and five SMOKE cases; in `verdict`, `compliance_smoke_50_of_50_threshold_95`
now PASSes and `compliance_smoke_44_of_50_threshold_95` is added. Every
suite declared methodology 1.7.0. `v0.13.1` and `v0.13.0` (not pinned here)
added `regression/fisher` cases at low baseline rates with large samples to
`regression_decision` and `threshold_derivation`, which this pin brings in.

`v0.12.0` (superseded) keeps the decision rules of `v0.11.0` and changes
only which verdicts bind: every assertion is enforced by default, and a
run-time setting makes the functional dimension, the latency dimension or
both advisory, decided by their rules and reported but never failing the
test.
In `v0.12.0` every suite declared methodology 1.6.0. In the `verdict` suite the
`test_verdict` cases gain the input `advisory` (the run's setting: none,
`functional`, `latency` or both) and the binding outputs `functional_mode`
and `latency_mode`; the latency constraints lose their `mode` and
`participates` fields, each being decided by its rule; six cases cover the
settings, and `test_advisory_breach_does_not_change_verdict` is withdrawn.
`latency_percentile_minimums` drops the `enforced` input from its
non-degeneracy decision, which now applies to every baseline-derived
assertion alike (an advisory one below the minimum under VERIFICATION is
INCONCLUSIVE, no longer indicative), and
`latency_compliance_decision` renames `advisory_percentile_pass` to
`raw_percentile_pass`.

`v0.11.2` and `v0.11.1` each change only the manifest's `fixtureVersion`
(both releases are verdict-schema changes: `v0.11.1` admits a saturated
latency evaluation, `v0.11.2` adds a criterion row's `required-pass`); every
case file is as in `v0.11.0`.

`v0.11.0` replaces the decision rules, so nearly every suite changed from
the previous `v0.10.13` pin. Each suite and case now names the versioned
rule it encodes (`decisionRules`, `decisionRule`) and the methodology it
implements (`methodologyVersion`); the conformance run checks both against
what this package implements, reading the version from the manifest rather
than stating it:

- `regression/fisher` (the one-sided Fisher exact test as an integer
  cutoff) replaces the Wilson-bound regression cutoff;
- `compliance/exact-binomial` (the smallest passing count `k_min`) replaces
  the Wilson compliance clearance and the Wilson feasibility gate;
- `latency/precedence` (the precedence rank, decided on the actual number of
  successful latencies) replaces the order-statistic confidence bound;
- `latency/compliance-exact-binomial` decides explicit latency requirements.

Refused configurations carry `configuration_error` as an ordered list
(`TEST_LARGER_THAN_BASELINE`, then `COMPLIANCE_INFEASIBLE`), evaluated here
through the engine's preflight. Several suites carry exact-boundary cases —
a probability equal to alpha exactly — which only an implementation of the
exact-boundary convention (a guard band, then exact rational recomputation)
passes.

The coverage obligation is the manifest's family-mandatory tier plus the
committed `SCOPE.json` beside these fixtures (extend-only; see
`../conformance.py`). Manifest suites outside both tiers — the
informational ones — are printed as unaddressed by every conformance run.
Withdrawn with the 1.4.1 rules and no longer vendored:
`latency_threshold_bootstrap`.

Vendored here:

- family-mandatory: `wilson_ci.json`, `wilson_lower.json`,
  `regression_decision.json`, `compliance_decision.json`,
  `latency_threshold.json`, `feasibility.json`, `power_analysis.json`,
  `verdict.json`
- in scope (`SCOPE.json`): `threshold_derivation.json` (the cutoff and the
  threshold-first inversion), `risk_driven_sizing.json` (design and resolved
  sizing), `latency_percentile.json`, `latency_percentile_minimums.json`
  (also locks the artefact writers' per-percentile emission gate),
  `latency_compliance_decision.json`
- `manifest.json` (case rosters, binding/informational field
  classification, content hashes, the family-mandatory tier, the
  methodology version and the decision rules)

To refresh: download the `cases-vX.Y.Z.zip` asset of the new `mavai-R`
release, copy the files listed above, and update the pin recorded here.
