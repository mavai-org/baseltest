# Changelog

All notable changes to `baseltest` are documented here. Entries are written
for the reader upgrading: what changed, what it means for their contracts,
and what they must do.

Versions follow semantic versioning. While on 0.x, **minor** bumps may
carry breaking changes; each says so in its first line.

## [Unreleased]

## [0.33.0] — unreleased

Judged baseline reuse now requires compatible check-to-judge bindings. Remeasure legacy records that cannot prove the assignments. The museum example exercises the v2 measurement format. Verdict readers preserve final service delivery counts from verdict XML 1.16, including explicit zero; earlier records retain unavailable coverage. Platform wheels bundle mavai 0.30.0.

## [0.32.0] — 2027-01-01

Declare a System One model as a criterion judge. Each selected verdict or undecided cause contributes one observation, with bounded evidence in all four run modes.

## [0.31.0] - 2026-12-31

Measure labelled System One decisions and compare incumbent and candidate occurrence records with the explicit comparison manifest.

## [0.30.0] - 2026-12-29

Declare per-input operands in `values` and reference them from criterion comparisons and judge rubrics with `from-input`. Existing `inputs[].expected` declarations keep their scoring and emit one deprecation warning per file. Baseline matching includes the complete assessment when a contract consumes a bound value. Measure, test, explore and optimize retain bounded evidence for each input occurrence.

## [0.29.1] — 2026-12-23

The judge integration suite now runs 22 cases against mavai-mock-lm 0.1.0 over local HTTP. It checks the requests sent to a judge, rubric isolation, retries, stop rules, and how the service accounts for tokens and latency. The suite runs without provider credentials.

## [0.29.0] — 2026-12-13

**New: a language model as judge; breaking: verdict records move to verdict-1.12, and an HTTP 429 no longer aborts a run.** Whether advice is *safe*, or an answer *means the same* as a reference, is not something `contains:` or `matches:` can decide. `judge: <service-name>` puts the question to a second language model. It is a postcondition form, and goes wherever `contains:` goes: as a criterion's form, in a `postconditions:` list, or under an input's `expected:`, where it may carry a `rubric:` for that input. `examples/health-advice/` is a worked example, and the User Guide describes the form and the type in full.

- **The judge is a service.** `type: language-model-judge` takes the `language-model` keys except `response-schema:`, which it fixes: a judge answers with its reasoning and `pass`, `fail` or `cannot-judge`. Its `system-prompt:` says what to decide, inline, from a file, or as a stock instruction shipped with the package (`{ stock: judge/answers-the-question@1 }`, `judge/equivalent@1`, `judge/refused@1`). A stock instruction is a starting point, not a claim of accuracy for your domain. Every judge a contract names is resolved before any sample, by every verb, `basel check` included.
- **Conformance is held against mavai-R v0.17.1.** The format corpus now carries judged checks, the judge type, the judged exchange, request templates and declared retry, all asserted. Two judged cases are declared exemptions beside the earlier run-controls ones, because they concern a judge's own `pacing:` and `budget:`, which baseltest does not read yet. The vendored schemas, worked examples and judge conformance cases are byte for byte those of the release.
- **The judge's user message can be your own.** By default a judge is sent a fixed text and one JSON object of the input, the response and the rubric. `request-template:` on the judge, inline or `{ file: <path> }`, is sent in its place, with `{{input}}`, `{{response}}` and `{{rubric}}` replaced exactly and once. `{{response}}` is required; any other `{{` is refused at load unless written `\{{`; a template with no `{{rubric}}` makes a judge that takes no rubric; the key cannot stand beside a stock instruction. The template's text is part of the judge's fingerprint.
- **A judge can be measured.** Name a judge as a contract's `service:` and each input is an entry naming what a judge is sent: `input:`, `response:` and an optional `rubric:`, each a string. The response is the judgement, read with the ordinary forms. A judge's inputs take no other shape, and such an entry is refused in a contract whose service is not a judge.
- **Order is yours, and it decides what you pay.** Checks are evaluated in the order written. A judge is not asked once its trial has definitely failed for the criterion, and is then counted `skipped`: put the cheap checks first. Order changes what is spent, never a verdict.
- **Undecided trials.** A trial on which a judge gave no verdict (`cannot-judge`, or no usable judgement arrived) is neither a pass nor a failure. A criterion with undecided trials is decided twice by its own rule, with them counted as failures and as passes; where the two disagree it is INCONCLUSIVE, with the cause `decided-by-judge-failures`. `basel measure` records passed, failed and undecided apart (`undecided`, `undecidedByCause`), and a test against that baseline is decided at the two extremes over both runs' undecided trials. Explorations and optimizations state `undecided` per criterion.
- **A failing judge never fails the service.** A judge request that does not deliver is retried only as the judge's own `retry:` declares, then leaves the trial undecided; an answer that is not a judgement is undecided without retry. A judge that cannot be used as configured (a 401, 403 or 404, or any rejection before its first answer) stops the run with no verdict: exit 2 naming the judge, the status and the provider's message, with a verdict record whose termination reason is `JUDGE_DEFECT`.
- **The judge is part of the evidence.** Each named judge is a covariate, `judge:<name>`, its value the judge's fingerprint over what determines a judgement's content. A baseline measured under one judge does not judge a run made under another: the notice names the judge and asks for `basel measure`. A judge's `retry:` is outside the fingerprint. Named as a contract's `service:`, a judge is measured like any service, and its record states the same fingerprint.
- **What you see.** Under each judged criterion the console names the judge with its fingerprint and its counts (passed, failed, cannot-judge, undelivered, skipped), the undelivered judgements by cause, the retries used and the first error messages with their trial numbers. A failed judged trial is worded as the judge reporting a failure, with the judge's reasoning for the first failed trials. Judge time is never part of the service's recorded latency.

**For every `language-model` service:**

- `retry: { attempts, delay-ms }` is a declared policy and part of the service's identity. Only failed deliveries are retried, with the identical request, and the whole call is the one sample. Nothing is retried that is not declared.
- **An HTTP 429 is a failed delivery** with the new cause `rate-limited`: a failed sample, where it used to abort the run as a rejection.
- A declared `response-schema:` is sent wherever the adapter can encode it, with no `capabilities:` entry required; an endpoint that rejects it is reported as an error.

**Verdict records are verdict-1.12** (they were 1.10; 1.11 and 1.12 are additive). A zero-failures criterion's row now states `mode="observational"`, and `<statistics>` describes an inferential criterion only: a test with one inferential criterion beside zero-failures criteria now carries it. A criterion with undecided trials states `undecided` apart from `fail` (so `fail` no longer includes them, in the row and in `<execution>`), carries no `observed-rate`, and an INCONCLUSIVE one states its `cause`. Each judge a criterion names has a `<judge>` child: fingerprint, counts, undelivered judgements by cause, retries, the first three error messages and the reasoning of the first three failed trials, with the rest counted. Standings rows state `cannot-judge` and `judge-undelivered`. A service that declares `retry:` has `<retry>` in `<execution>`. Not written yet: the token rows of `<cost>` and `budget-owner`, which wait on `budget:` support.

**API.** New in `baseltest.contract`: `JudgeReference`, `JudgeReport`, `JudgeCall`, `UndecidedCause`, `Postcondition.judge`, `PostconditionResult.undecided`, `.judge_report` and `.defect`, `Outcome.UNDECIDED`, `BaselineCount.undecided`, `InstrumentDefectError` and `ServiceDeliveryError.status`. `TrialEvaluation` and `CriterionTally` keep undecided trials apart, and `PostconditionStanding` gains `undecided`, `cannot_judge` and `judge_undelivered`. New in `baseltest.statistics`: `BothWaysVerdict`, `decide_both_ways`, `InconclusiveCause`. In `baseltest.engine`: `CriterionResult.both_ways`, `.judges` and `.inconclusive_cause`, `JudgeActivity`, `RunStop`, `RunResult.stop`, `.overall_undecided` and `.overall_failures`. **Changed:** with undecided trials, read a criterion's verdict from `CriterionResult.verdict`, not from `decision.verdict`: `decision` is then the decision with the undecided trials counted as failures. `execute` raises `InstrumentDefectError` when a judge stops the run; its `stopped_run` is the run so far.

**Conformance.** The verdict schema, the three artefact schemas, the judged-criterion cases and the 1.12 worked examples are vendored from mavai-R v0.17.1 (`tests/conformance/interchange/`, `tests/conformance/judged/`). Every judged-criterion case passes through the engine's own decision, trial evaluation and baseline resolution.

**The bundled report renderer is mavai 0.26.0**, which draws what a judged record states. A judged criterion's failures read as reported by the judge, and its undecided trials are counted apart. Each judge has its own entry: fingerprint, counts, undelivered judgements by cause, retries, the first failed requests and its reasoning on failed trials. A failed judge call, an INCONCLUSIVE caused by undecided trials, and a run stopped by `JUDGE_DEFECT` are stated above the test's tables, the last headed STOPPED. A judge measured as a contract's service shows its fingerprint. mavai 0.26.0 also shows token rows and a budget's owner, which baseltest does not write yet.

## [0.28.0] — 2026-11-16

**New: zero-failures criteria.** A criterion can now say that it must hold on every trial: `zero-failures: true` in a contract file, `Criterion(zero_failures=True)` in code. It is how you state an obligation that admits no rate — *the service shall never reveal a card number* — and it follows the `mavai-contract/1` amendment of 2026-11-03. Nothing changes for an existing contract.

- **How it is judged.** PASS when no trial failed the criterion, FAIL on the first that does, INCONCLUSIVE only with no trials. No rate is estimated and no decision rule decides it, so a pass says exactly that no failure was seen in *N* trials — never that the service cannot fail. It enters neither Type-I envelope. Its checks, views, `optional:` marks and `optional-slack` work as in any criterion.
- **What it refuses.** Beside `threshold:`, `tolerate:` or `confidence:` it is refused at load; in code, `zero_failures=True` is refused beside a `threshold`, a `baseline`, a `design_alternative_rate` or a non-default `confidence`. A non-boolean value is refused. A criterion with no threshold and no `zero-failures:` stays empirical, as before.
- **Sizing.** It takes no part. Beside a declared threshold the run is sized from the threshold; a test whose criteria are all zero-failures criteria needs `--samples N` and is refused without it, since zero failures in *N* trials bounds nothing.
- **What you see.** The console's verdict table shows `zero failures` as the rule and states "no failure observed in N trials — no rate is claimed", or "F of N trials failed". Under `basel measure` the failed-trial count is recorded, with no rate. The verdict record's criterion row states its counts and no rate, threshold, rule or required count; the baseline records it as `mode: observational`.
- **API.** New: `Criterion.zero_failures`, `ObservationalVerdict` and `evaluate_observational` (in `baseltest.statistics`, re-exported by `baseltest.engine`). A judged criterion's `decision` can now be an `ObservationalVerdict`. Materialisation emits `zero_failures=True`.

**Fixed: an exploration with many factors can be written.** Each factor value in an exploration file name was already truncated, but a configuration with many factors still produced a name over the common 255-byte file-name limit, and the run failed at write time after spending its samples. The whole stem is now bounded to 200 UTF-8 bytes: a longer one keeps a prefix of whole characters and ends in eight hex characters of the SHA-256 of the whole stem, so distinct configurations keep distinct names. The artefact's `configuration` carries the same bounded stem (explore format amendment 2026-11-04). Names within the bound are unchanged, so nothing you have already written is renamed.

**The bundled report renderer is mavai 0.24.1**, which renders a criterion row that states its counts and no rate, as a zero-failures criterion's row does; mavai 0.24.0 refused such a record.

**Format conformance is against the mavai-R v0.16.1 corpus**, with a declared exemption list for the run-controls cases (`pacing:`, `budget:`) this package has not implemented yet. Each exemption names its category, its amendment and the open work that owes it, and is reported as an expected failure, never skipped silently; the list can only shrink. The built-in stepper and `lm-deadline-range` cases of the same corpus are asserted, and so is the exploration-stem case from v0.16.2 (`tests/conformance/interchange/naming-explore-stem.yaml`), in full, by `tests/exploration/test_stem_conformance.py`. Statistical conformance is against the mavai-R v0.16.0 fixtures: the oracle drops the per-criterion denominator policy, withdrawn since Statistical Companion 1.3.1, from its informational suites; no suite this package runs changes.

## [0.27.0] — 2026-10-23

**Breaking: smoke intent decides a declared requirement by its own rule, and verdict records move to verdict-1.10; `refining-grid` writes its optimum as `convergence.selection`, and refuses a scorer other than `pass-rate` or `objective: minimize`.** Conformance is against the mavai-R v0.15.0 fixtures and verdict schema (Statistical Companion 1.7.1).

**Under `intent: smoke` a declared requirement fails only on evidence that the service falls short of it** (`compliance/smoke-exact-binomial`, §5.7.3). Before, smoke decided it like verification, so a run too small to demonstrate its requirement could only FAIL, whatever the service did. Smoke now reverses the burden of proof, at every size: a run FAILs when its count of successes is so low that a service meeting the requirement would produce it with probability at most alpha, and PASSes otherwise. The count it needs is stated as before, in the `required` column and as the verdict row's `required-pass`: 0.99 over 100 samples needs 97, five samples need all five. A smoke PASS means only that the run found no evidence of falling short; it is never evidence of compliance. What changes for you: a smoke test that used to fail because it was undersized now passes when the service does well, and fails when it misses too often. Verification intent is unchanged, and still refuses a design too small to demonstrate its requirement (`COMPLIANCE_INFEASIBLE`). Empirical criteria are decided by `regression/fisher` under either intent, as before.

- An explicit latency ceiling under smoke is decided the same way (`latency/smoke-compliance-exact-binomial`), at any count from one successful latency; with none it is INCONCLUSIVE. A smoke run whose few latencies used to be INCONCLUSIVE may now PASS or FAIL.
- The console labels a smoke run and says what each verdict means. Beside an undersized requirement it names the size at which compliance could be demonstrated; where no outcome of the size could fail (0.5 over one sample) it says the result carries no evidence about the service. The `COMPLIANCE_INFEASIBLE` refusal's advice describes what smoke now does.
- Smoke decisions enter neither Type-I envelope (§1.4.6): their alpha bounds a false FAIL of a service that meets its requirement, and their PASS claims no compliance. A smoke test's console states its alpha beside each p-value instead.
- `measure --assert` and the recorded bar are unchanged: whether a bar was met, or could have been at this size, is still read under `compliance/exact-binomial`, whatever the intent.

**Verdict records are verdict-1.10.** A smoke requirement's row names `compliance/smoke-exact-binomial` and its `required-pass`, and a latency evaluation `latency/smoke-compliance-exact-binomial` and its `required-within`; a record with one criterion states the smoke decision's lower-tail `p-value`. The root states `methodology-version="1.7.1"`. Nothing else in the record changes, and none of 1.9's optional run-control content is written.

**The bundled report renderer is mavai 0.24.0**, which reads verdict-1.10 and words a smoke decision by its verdict: a pass reads as no evidence of falling short of the requirement, never as the requirement met.

**The statistics API.** New: `DecisionRule.COMPLIANCE_SMOKE_EXACT_BINOMIAL` and `DecisionRule.LATENCY_SMOKE_COMPLIANCE_EXACT_BINOMIAL`, `SmokeComplianceVerdict`, `evaluate_smoke_compliance`, `smoke_required_pass` and `requirement_rule`. `evaluate_latency_compliance` takes the intent, and `LatencyCompliance` states the `rule` that decided it, its `required_within`, `p_value` and `false_non_compliance`. `ComplianceVerdict` gains `required_pass`. `direction_of` returns `None` for the smoke rules. `Criterion.rule` is replaced by `Criterion.rule_under(intent)`, since a requirement's rule depends on the run. A judged criterion's `decision` can now be a `SmokeComplianceVerdict`.

**`refining-grid`.** This follows the family's numeric-steppers amendment (`mavai-services/1` §II.9). Test, measure and explore runs are unchanged by it. What changes is what an optimize artefact states, and which `refining-grid` entries load. Optimize artefacts validate against the mavai-R v0.13.1 `mavai-optimize-1` schema.

**The optimum is the artefact's, not mutator provenance.** A `refining-grid` run's artefact now carries `convergence.selection`:
- the stepper and the selected factors;
- the successes and trials pooled across every iteration that measured them, the rate, and the two-sided Wilson interval with its confidence;
- the stopping reason (`min-step` or `no-plausible-challenger`) and whether the finalists were confirmed;
- each finalist's pooled standing.

The undeclared `stepper:` keys that carried it before are gone: `selectedValue`, `selectedRate`, `selectedIntervalLow`, `selectedIntervalHigh`, `stoppingReason`, `confirmed` and the rendered `finalists` string. Read `convergence.selection` instead. `convergence.bestIteration` still names the best single observed iteration. A stepper that does not select, such as `linear-sweep`, leaves `selection` absent, and the optimum is `bestIteration`.

**`refining-grid` decides on the all-criteria pass rate, maximised.** An entry naming it with any other `scorer:`, or with `objective: minimize`, is refused at load. Before, the run would have been driven by one score while the stepper selected on another.

**For steppers of your own.** `StepProposal` gains `selection`, so a user stepper that selects can name its optimum in the same block; `Selection` and `SelectionStanding` are exported from `baseltest.optimization`. `OptimizationRecord` gains `selection`.

**A JSONPath name containing a hyphen must be written in bracket form.** `path: "$.cancellation-date"` is refused at load: RFC 9535's dotted shorthand admits only letters, digits and underscores in a name, so write `path: "$['cancellation-date']"`. The format always specified RFC 9535, and such paths were never valid. They loaded only because jsonpath-rfc9535 1.0.0 accepted them, and 1.0.1 does not. baseltest now requires jsonpath-rfc9535 1.0.1 or later, so every install reads a contract the same way. If a contract of yours uses the shorthand, change it to the bracket form; nothing else changes.

## [0.26.0] — 2026-10-07

**Breaking: verdict records move to verdict-1.8, and the statistics API loses its latency mode.** Contracts are unchanged, and with no new option every test passes, fails and exits exactly as under 0.25: every declared assertion was already enforced, and still is by default. What breaks is what reads the records and what calls the statistics core directly. Conformance is against the mavai-R v0.12.0 fixtures and verdict schema (Statistical Companion 1.6.0).

**`basel test --advisory` makes the functional or the latency assertions advisory for one run.** Repeat it to name both: `--advisory functional --advisory latency`. An advisory dimension is still decided by its rules (`compliance/exact-binomial` and `regression/fisher` for criteria, `latency/compliance-exact-binomial` and `latency/precedence` for latency constraints), on the same evidence and with the same gates, and its verdict is reported. But it never fails the test. The test's verdict composes the enforced dimensions only, and is PASS when none is enforced. So an advisory FAIL or INCONCLUSIVE never sets exit 1 or 3. Its decisions are left out of the Type-I envelopes and out of what the verdict names as having decided it. A refused configuration (`TEST_LARGER_THAN_BASELINE`, `COMPLIANCE_INFEASIBLE`) is still refused whatever the setting, and smoke intent is unchanged. The option is run-time only: it is not a contract key, and there is no environment variable. The usual reason to use it is a development machine much slower than the production environment a latency requirement was written for. The user guide's new section on enforced and advisory assertions covers that case, what declaring no covariates states, and which baseline a test should consume.

**Verdict records are verdict-1.8.** Each dimension states its mode: `mode="enforced"` or `"advisory"` on the functional composite and on the `latency` element. Every latency evaluation states the rule that decided it and that rule's outcome as its `status`, and no longer carries a `mode`. `STRICT_FAIL` becomes `FAIL`, and `strict-violations` and `advisory-violations` are gone. The record's verdict names a rule only when one rule decided every enforced dimension. The root states `methodology-version="1.6.0"`.

**The statistics API.** `LatencyMode` and `AdvisoryOutcome` are withdrawn. `judge_latency_constraint` loses its `mode` argument, and its judgement always carries a verdict and a rule. `decide_nondegeneracy` loses its `enforced` argument: the gate applies to every baseline-derived assertion alike. `LatencyCompliance.advisory_percentile_pass` is renamed `raw_percentile_pass`. New: `Dimension`, `EnforcementMode` and `enforcement_mode`. `compose_overall_verdict` takes the advisory dimensions, and its result reports each dimension's mode. `RunPlan` and `baseltest.run` take `advisory=`.

**The bundled report renderer is mavai 0.23.0**, which reads verdict-1.8 and shows an advisory dimension beside the verdict, never as deciding it.

**`jsonpath-rfc9535` is held below 2.0.** Its 2.0 release removed the modules the contract loader's schema walk imports, so a fresh install failed at import.

## [0.25.2] — 2026-10-01

**The bundled report renderer is mavai 0.22.0, which reads a verdict as decided by its rules.** The verdict page now leads with the rule that decided each criterion and the count it needed, shows a refused test as refused, decides an explicit latency requirement by the count within it, and keeps the Wilson bound as a descriptive figure only. Nothing in baseltest's own behaviour changes: contracts, verdict records and every published seam are as they were.

## [0.25.1] — 2026-09-30

**A verdict record now states the count each criterion was decided by.** Nothing breaks: contracts, verdicts and every published seam are as they were, and every record is still verdict-1.7. Conformance is against the mavai-R v0.11.2 fixtures and verdict schema.

Every criterion row a rule decided carries `required-pass`: the smallest passing count under that rule — the Fisher cutoff for `regression/fisher`, *k*<sub>min</sub> for `compliance/exact-binomial` — so the row passes exactly when `pass` reaches it. The row's `threshold` could not say this: for a regression it is the cutoff divided by the run size, and for a requirement it is the requirement itself, not the bar. The count is the one the engine judged with, taken from the decision rather than recovered from the threshold. A smoke test too small for any count to pass states none, as the schema requires.

## [0.25.0] — 2026-09-28

**Breaking: every verdict is now decided by the decision rules of Statistical Companion 1.5.0, and cutoffs, sizes and verdicts change.** Contracts keep their shape, but a test that passed under 0.24 may fail, pass at a different size, be refused before it runs, or come back INCONCLUSIVE. There is no compatibility switch: re-run your tests and read their new run-plan lines. Conformance is against the mavai-R v0.11.1 fixtures and verdict schema.

**A declared threshold is a requirement, and the test asks whether the evidence demonstrates it** (`compliance/exact-binomial`). The run passes when at least *k*<sub>min</sub> samples succeed — the smallest count the exact one-sided binomial test accepts at your confidence — where it used to pass when the run's Wilson lower bound cleared the bar. The feasibility minimum moves with it: `ceil(log alpha / log p)`, so a 0.95 requirement needs 59 samples (was 52) and a 0.99 one 299 (was 268). A verification test no outcome of its size could pass is refused with `COMPLIANCE_INFEASIBLE`; a smoke test runs and says a pass was not possible.

**An empirical criterion is judged against its baseline by the one-sided Fisher exact test** (`regression/fisher`), as an integer cutoff derived from the baseline's counts at the test's own size. It replaces the Wilson-bound cutoff, which over-rejected: its false-alarm rate was not controlled when the baseline was itself a sample. A perfect baseline needs no special case any more — the cutoff rises monotonically with the baseline count — and the report states what the design can detect: the size at the assumed common rate, the minimum detectable degradation (which inverts the design power), and, when you declare the rate to catch, the design power and the resolved power, named apart.

**A test may not be larger than the baseline it consumes** (`TEST_LARGER_THAN_BASELINE`), for pass-rate and latency alike, whatever the intent. Configuration errors are reported together, in a fixed order, and the whole test is refused when any part is invalid — a run never proceeds half-valid. A refused test still leaves a verdict record, with the codes and no verdict value.

**Latency is decided by rules, after the run, on the latencies the run actually produced.** An explicit ceiling ("p95 ≤ 500 ms") is a requirement decided by the count of successful latencies within it (`latency/compliance-exact-binomial`); the raw percentile comparison is still shown, labelled advisory. An empirical constraint is decided by `latency/precedence`: the threshold is the baseline rank an undegraded service would exceed with probability at most alpha, for the test's own count, replacing the order-statistic confidence bound. The non-degeneracy minimums and the rank's existence are now pre-run warnings with a planning figure, not refusals; a run with too few successful latencies, or no rank for its count (saturated), is INCONCLUSIVE. The latency population is unchanged: the samples that passed every criterion.

**The test's verdict composes the functional and latency dimensions by one structural rule** — PASS if both pass, FAIL if either fails, INCONCLUSIVE otherwise — names the criteria and constraints that decided a FAIL or an INCONCLUSIVE, and states the Type-I envelopes by direction. A service judged against both a requirement and its baseline carries two criteria over the same postconditions, each decided by its own rule.

**Risk-driven sizing is resolved sizing against your measured baseline.** `tolerate:` / `--tolerate` now declares the *design alternative rate* — the degraded rate the test must catch reliably, not a tolerance: the test still flags any drop it can see. The run size is the smallest from which the resolved power stays at the target for every larger test the baseline admits, and a baseline too small for that is refused (`BASELINE_TOO_SMALL`) — so measure generously: a 200-sample baseline rarely supports catching a drop of a few points. The sizing output and its JSON name the cutoff and the resolved power instead of a Wilson floor, and the recorded claim key is `designAlternativeRate`.

**Verdict records move to verdict-1.7**: the methodology version, the versioned decision rule on every criterion row and latency evaluation, the latency dimension's verdict, the configuration-error list, and the refused record. A saturated latency evaluation is written in the shape mavai-R 0.11.1 admits (status `SATURATED`, no threshold).

**The statistics API is replaced, not extended.** Withdrawn: `derive_sample_size_first`, `derive_threshold_first`, `derive_confidence_first`, `required_sample_size`, `achieved_power`, `power_at`, `required_samples_for_power`, `detectable_rate`, `effective_baseline_rate`, `derive_latency_threshold`, `bound_existence_minimum`, `summarize_runs`, and the engine's `InfeasibleRunError` and `BoundStatus`; `Criterion.cutoff` gives way to `Criterion.baseline`. New: the four rules, their sizing, the configuration errors (`ConfigurationRefusedError` in the engine) and the overall verdict. The Wilson interval stays, as a descriptive interval that decides nothing.

The user guide advises against sorting your inputs by difficulty or any other characteristic: inputs are cycled in list order, so a run that covers only part of a sorted list measures a different mix from its baseline.

## [0.24.0] — 2026-08-17

**A baseline that passed nothing now tells you so, and your reports read the way they were meant to.** Nothing breaks: contracts, artefacts and every published seam are as they were, and every run that sized before sizes identically.

**A criterion whose baseline recorded no successes is declined, not crashed on.** `basel test` against one used to abort with a stack trace and `ValueError: baseline_rate must be strictly between 0 and 1` — three frames inside the sizing conversation, naming a parameter rather than the criterion, and arriving after the run had already begun narrating a size it could not reach. The refusal itself was right: the Wilson lower bound of no successes is exactly zero, at every sample size and every confidence, and sizing needs a tolerated rate strictly below the baseline. There is no drop to detect and no sample size that buys one. What was wrong is that an outcome of the measurement travelled on the channel reserved for defects. The run is now declined with the criterion and its counts named — `0 of 10 baseline samples` — and what follows from that: there is no baseline to defend, so the next step is the service or the contract, not the test. Every offending criterion is named, not just the first, and a contract whose criteria are all unsizeable is declined rather than quietly falling through. A run that could be sized over only *some* of its criteria is declined too, because a verdict over part of a contract that looks like a verdict over the contract is worse than no verdict.

**The perfect baseline is untouched and now locked.** A baseline every sample passed still sizes: it reduces to its own Wilson lower bound — 10 of 10 becomes 79% at 95% confidence — and the run is priced against that rather than against a claim of certainty. That was already correct; it is now asserted through the command line, because it is the immediate neighbour of the path this release changes.

**`effective_baseline_rate` joins the statistics surface.** The rule that a perfect run is reasoned from its Wilson lower bound rather than its observed 1.0 existed twice — once in threshold derivation, once in sizing — agreeing line for line, with nothing holding them in agreement. They are now one function both callers reach, public because it is a domain concept both packages legitimately need.

**The bundled renderer catches up to mavai 0.19.1**, which carries three reading fixes to every report type. The base configuration is named between the Overview heading and the table that first refers to it, rather than below that table in an exploration report and above the heading in an optimization one. A criterion's pass rates sit over the configurations they describe — a report with more than three configurations had wrapped the surplus onto rows under no column at all. And the by-input strip stays inside the table it belongs to, where the grid had asked for a minimum wider than the page that borders it.

## [0.23.0] — 2026-08-12

**The prompt engineer now works from the evidence the run already computed, and keeps a ledger of what it changed.** Nothing breaks: your contracts, your artefacts and the published `failures_by_criterion` seam are all as they were, and everything here sits beside them.

The optimize loop used to flatten every failure to a criterion name, a count and a sentence of English before any stepper saw it — so a meta-LLM tuning a prompt had to parse back out of prose what the evaluator had already stated formally. The standings now cross the stepper seam pooled by `(provenance, form, path)`: which check, of which form, at which path, what was obtained, and whether the criterion or the input declared it. Pooling is what makes input-stated evidence usable at all — such a check is `n = 1` by construction, and only the pattern across several is a fact about the service rather than about one answer — so a group counts the inputs it covered and never names them.

The `prompt-engineer` stepper asks its meta model for **declared, separable edits**: each names the criteria it targets and the hypothesis it tests, alongside the revised value of `target-key`. That declaration is what a ledger can hold and an artefact can state, so a run can answer what it changed, when, and what followed — where an opaque rewrite of the last prompt made attribution impossible in principle. Edits now apply to the **best configuration measured so far**, not the most recent, so a regression is no longer inherited by every iteration after it. The resolved meta identity, the edit ledger and the meta model's own token spend are all recorded in the artefact.

`withhold-criteria:` names criteria the meta model never sees — not their names, not their forms, not their evidence — while they are still measured and still judged. It is the control group against a prompt fitted to the measure: if the seen criteria improve while the withheld ones do not, that divergence is the signature, and it is otherwise almost undetectable from inside the loop. The run states the reading on the console and in the artefact's `stepper:` block as `withheldCriteriaReading`. Opt-in, because hiding evidence from your own engineer is never something to do silently.

**`--help` says everything the command line accepts.** The `report` verb's four directory flags were suppressed — the flags a reader needs precisely when a run did not write to the default, reachable only by someone who already knew they were there. Verb screens now carry their description from the same string as the top-level screen, `--baseline-dir` states both directions it is used in, and the top-level screen says where the per-verb flags are instead of leaving a reader to conclude `--html-report` does not exist. Guarded by a suite that reads the parser rather than a copy of it.

**The Windows wheel's bundled renderer is now called `mavai.exe`, which is what makes it reachable.** No other platform is affected.

Every Windows wheel from 0.22.0 onward installed the renderer under the extensionless name `mavai`. On Windows that is not a command — resolution goes through `PATHEXT` — so typing `mavai` failed, and `--html-report` refused the run with a message advising the reader to install the platform wheel they had already installed. The renderer was present the whole time, under a name nothing could ask for. If you are on Windows and cannot upgrade yet, copying the file restores both: `copy .venv\Scripts\mavai .venv\Scripts\mavai.exe`.

## [0.22.2] — 2026-08-11

**The bundled renderer moves to mavai 0.18.0, which reads the provenance
0.22.1 started emitting.** No contract changes and no artefact changes: the
same run, rendered by a renderer that finally knows the difference between
a postcondition the criterion states and one an input states.

The previous release emitted the fact and shipped a wheel built against a
renderer that ignored it, so an upgrade changed the artefact and left the
report where it was. What the new one draws: a criterion is a section of
the page headed by its own name and pass rate, its postconditions listed in
the order the contract declares them; the values an input states have a
section of their own, one row per input, opening onto what that input
claims. An input's outcome strip shows a mark for a postcondition that
exists and nothing where none does — the empty squares that used to invite
the question "why was this not checked?" were asking about postconditions
that were never stated in the first place.

Reports rendered from artefacts written before 0.22.1 are unchanged. The
renderer reads absent provenance as `criterion`, which is what every such
artefact means.

The vendored interchange schemas are now verified against the published
`interchange-v0.10.12.zip` asset — byte-identical to the copies 0.22.1
vendored ahead of that release.

## [0.22.1] — 2026-08-10

**A postcondition now says who stated it, and a verdict record says what
its inputs are.** Both are additive: nothing in your contracts changes, and
every artefact keeps the shape it had plus one more fact.

A standings row states `provenance`: `criterion` for a postcondition the
criterion states, asserted of every input; `input` for one an input's own
`expected:` block states, asserted only against that input. Both are
postconditions — they differ in who stated them, and their denominators
differ accordingly, an input's reaching only the samples that input drove.
A consumer that could not tell them apart listed one figure out of six
beside another out of twelve with nothing to explain the difference; the
family's report now separates them because the artefact finally says so.
Stated on every row, not only the input ones: a consumer reading absence
as `criterion` is reading a default, and a default is worth less than a
fact when the two kinds sit in one list.

The fact is a carry, not a computation. The evaluator already tags an
input's expectation with the index it dispatches on
(`Postcondition.applies_to_input`), and that tag is the same fact under
another name.

Verdict records move to **1.6** and gain an `<inputs>` element: one entry
per input the run drove, its index and a bounded excerpt. Every other
interchange format has carried this for some time; a verdict record could
not, so a verdict report named the document a failure came from by its
index and nothing else. Every input is named, not only the ones a failure
came from. The vendored schemas move to mavai-R 0.10.12 — ahead of its
release, since this emitter is the first to adopt the fields; the
conformance README says so rather than claiming an asset it was not taken
from.

## [0.22.0] — 2026-08-10

**Breaking: this package renders no HTML, and `baseltest.reporting.render_test_report`
is gone.** In exchange, installing it installs the renderer that draws the
reports instead, so what used to be two installations is one.

Reports were rendered in two places: `basel test --html-report` drew its own
page in Python, while exploration comparisons had already moved to
[mavai](https://github.com/mavai-org/mavai/releases), the family's shared
renderer. Two renderers meant two answers to the same question, drifting
apart, and punit and feotest each carried a third and a fourth. There is now
one, and this framework's half of the split is what it was always meant to
be: emitting the canonical artefacts.

**`--html-report PATH` now works on every verb that writes artefacts** —
`test`, `measure`, `explore` and `optimize` — and each hands its run's
artefacts to mavai, which the platform wheels carry:

```console
$ basel explore contract.yaml --html-report comparison.html
$ basel test contract.yaml --samples 200 --html-report verdict.html
```

Rendering separately still works exactly as before, and produces the same
page, because it is the same renderer over the same artefacts:

```console
$ basel test contract.yaml --samples 200
$ mavai verdict _baseltest -o verdict.html
```

The flag is **refused before the run** when it cannot be honoured — mavai
not on `PATH`, or `--no-verdict-xml` suppressing the very record the report
draws from — so a run never costs samples for a report that was never going
to appear. It **never changes the verb's exit code**: a passing run whose
report failed to draw is still a passing run, and the failure is loud on
stderr.

**Installing baseltest installs the renderer it delegates to.**

The previous change made every report mavai's to draw. That was right for
the reports and wrong for the reader, who now installed a framework that
could run an experiment and not show it until they had separately found,
downloaded and unpacked a second tool — for a binary whose only purpose is
to draw what baseltest just wrote.

`pip install baseltest` now brings it. Each supported platform gets a wheel
carrying that platform's renderer, installed as `mavai` in the environment's
scripts directory, so it is on your path for direct use:

```console
$ pip install baseltest
$ mavai explore _baseltest/explorations -o comparison.html   # no framework involved
```

`basel --version` names the renderer this installation would use — the one
it carries, one it found on `PATH`, or none. It prints on stderr, leaving
the version string on stdout byte-identical to the `generator` a verdict
record carries, which is what makes the two comparable.

`MAVAI_BIN` names a renderer to use instead: the escape hatch for a local
build. A stated override that does not resolve is refused rather than
quietly replaced by a different renderer.

**`basel report` draws the page without running the experiment again.**

Every verb that writes artefacts has two stages: producing them, which
costs samples and touches a service, and drawing them, which costs nothing
and touches nothing. `--html-report` does both at once. This does the
second alone, over what a previous run already wrote:

```console
$ basel explore contract.yaml            # yesterday, no report asked for
$ basel report explore -o comparison.html
```

The verb names the stage and its first argument names the kind, so the four
kinds baseltest runs are the four it reports on — `test`, `measure`,
`explore`, `optimize`. With no `-o`, the report goes to stdout, so it pipes
like everything else here.

**Asking later gives exactly what asking during the run would have.**
`basel <kind> <contract> --html-report R` and `basel <kind> <contract>`
followed by `basel report <kind> -o R` produce the same bytes: it is the
same renderer over the same artefacts.

A contract narrows the report to that contract's artefacts, for the kinds
written one directory per contract — `explore` and `optimize`. Verdicts and
baselines are written one file per run, carrying the contract in the
filename, and no reader here selects artefacts by parsing a filename; so a
contract given to `basel report test` or `basel report measure` is
**refused**, naming why, rather than silently reporting on everything.

Asking for a report of something never written names the directory it
looked in and the run that would fill it, which is a different answer from
a report that failed to draw. And unlike the flag on a run, this verb's
exit code *is* the report's: drawing it is what it was asked to do.

**Fixed: `basel explore --html-report` produced no report at all.** It handed
the renderer the explorations root, and mavai reads documents exactly two
directories down. An exploration writes one level deeper than every other
kind — `explorations/<contract>/<swept keys>/*.yaml`, because its grid is
grouped by the keys it sweeps — so the root had directories beneath it and
nothing renderable beneath those. Every exploration report since the
delegation landed was empty. The other three kinds were checked rather than
assumed and already sat at the right depth.

**An artefact says what its inputs are.** Each descriptive artefact now
states an `inputs` block: one entry per input the run drove, carrying the
`inputIndex` failure entries already use and a bounded excerpt. Before it,
an excerpt rode on failure entries alone, so an input that behaved had
nowhere to say what it was and a report named one row and left the rest
blank — which reads as missing data rather than as a fact about which inputs
failed. Optional in the format (mavai-R 0.10.11), so an older document is
unaffected, and a consumer that has not adopted it renders as it did.

**A file input says its name, not its repr.** Every run whose failing input
came from a file used to publish
`FileInput(path=PosixPath('/home/you/corpus/note.pdf'), kind=…, content_hash=…)`
as its excerpt — a Python spelling in a document punit and feotest also
write, carrying the authoring machine's absolute path into a file meant to
be published and read elsewhere. It presents as the document's name now.
Dropping the path costs no identity, which is why it is safe: identity has
always been the content hash and never the path.

**What changed for you**

- **Re-run `basel explore … --html-report` if it has been producing nothing.**
  Every exploration report since the delegation landed was empty, and nothing
  about your contract was wrong.
- **Nothing, if you already had `mavai` on your `PATH`.** An installation's
  own renderer is preferred, but PATH still answers where there is none.
- `--html-report` on `test` produces mavai's verdict report, not the page
  baseltest used to draw. **The run-design and sizing-transparency block is
  not in it** — the approach, the risk-driven claims, and the disclosed
  detectable rate and time saved. The verdict record still *records* the
  declared design; no renderer reads it yet. Restoring it is tracked as a
  family-level follow-up and needs the computed disclosures to travel in the
  artefact, since mavai computes nothing.
- `--html-report` is **no longer refused on `measure`**, and on `explore` it
  **no longer refuses with a pointer** to run mavai yourself; it runs it.
- **Removed:** `baseltest.reporting.render_test_report` and the
  `reporting.report_html` / `reporting.test_report` modules.
- On a platform with no published wheel, or installing from source, you get
  the pure wheel: a complete framework that runs experiments and writes
  artefacts, and refuses a report request before the run with a message
  naming both ways to fix it. Nothing renders differently; there is simply
  nothing to render with.
- Artefacts written by this release carry one more block. Nothing reads it as
  identity, and a reader that does not know it ignores it.
- Reports are drawn by **mavai 0.17.0 or later**, which the platform wheels
  carry and whose version `basel --version` states. It is pinned at build
  time and does not float between releases.

## [0.21.0] — 2026-08-09

**A failed delivery says so.** Additive to every artefact this package
writes; needs mavai-R 0.10.10 or later to validate. **Verdict records move
to `verdict-1.5`.**

A trial that never received a response and a trial that received one and
failed it are opposite findings, and the artefacts stated them identically.
Both were a failed trial, both a `failureDistribution` entry, and the
delivery cause travelled as free text in the same `condition` field a
declared contract condition uses — often carrying an endpoint, which the
family's key discipline forbids in an identity. So a run in which nothing
was ever measured presented exactly like a run in which everything was
measured and found wanting: four configurations at `0.000`, diagnosable
only by reading raw YAML.

Every failure entry now states **`kind`** — `delivery` or `evaluated` — and
a delivery entry's `condition` is its **cause**, from a closed vocabulary:
`unreachable`, `client-deadline`, `peer-timeout`, `server-error`,
`unusable-response`. `client-deadline` says *baseltest stopped waiting*,
which it may now say because it has a deadline of its own (below);
`peer-timeout` says the peer stated that it did — an HTTP 504, and not the
same fact however similar the elapsed seconds look.

The arithmetic is untouched. An undelivered trial is still one failed trial
counted against every criterion, and the entries still sum to `failures`.
There is deliberately no separate count of delivery failures: summing the
delivery-kind entries is a trivial aggregate over stated counts, where a
second field would be a second source of one truth.

**The verdict record states its failure attribution at all.** It never
had a `functional` element: a test run stated per-criterion outcomes and
postcondition clauses, and nothing that said what the run as a whole failed
on. It now states `functional` with the run's attribution — one `check` per
bounded identity, with its `kind` — so a test against a service that never
answered reads as one, instead of as a `FAIL` on every criterion at a rate
of zero.

The attribution is **per trial**, computed in the sampling fold rather than
summed from the per-criterion tallies. A trial that fails two criteria
appears in both of those tallies, and an undelivered trial fails every one
of them, so summing would multiply a single incident by the width of the
contract — the same defect, in a new place, that the explore leaderboard's
`no result for 19/200` was. The counts sum to the run's stated failures.

`ServiceDeliveryError` gains an optional `cause`. An author raising it from
their own binding may leave it unstated — the framework knows nothing about
that transport and never guesses which cause a message describes; the entry
then states the kind and no cause. In the baseline artefact `kind` sits
beside the existing `reason`, and a delivery entry states no `reason` at
all: that field is the companion's axis over trials that *were* evaluated.

**baseltest now gives up.** Breaking for every existing baseline: re-run
`basel measure`.

Until now this package invoked a service with no deadline at all.
Python's `urlopen` defaults to waiting forever, nothing here overrode it,
and there was no flag, key, or environment variable that could. A run was
observed blocked for 94 minutes on 0.9 seconds of CPU, every sample
waiting on the HTTP status line of a peer that had accepted the request
and then gone silent. Nothing failed and nothing warned, because from the
framework's point of view nothing had happened yet.

The `language-model` service now takes `deadline-ms:` — how long baseltest
waits for one response before recording a failed delivery. It bounds the
whole exchange rather than the connection, which is what the observed
failure requires: the connection succeeded. Unstated, it resolves to
`600000` (ten minutes) and is **recorded as resolved**, because a default
nobody can see is the hidden constant this key exists to abolish. Ten
minutes is far above what a non-streaming completion at the token ceiling
takes on the slowest configurations in use, so it manufactures no
failures; state a smaller one where less patience is the point.

The deadline is **identity**. A shorter deadline converts slow-but-delivered
responses into failed deliveries, so two runs at different deadlines are
not measuring the same thing and a baseline taken under one does not
resolve a test run under another. This is why every existing baseline
drifts on upgrade: it was measured under no deadline at all, which is not
the same population as ten minutes. `basel test` says so, naming
`deadlineMs` as the differing key; `basel measure` writes a current one.

A timed-out sample is a **failed delivery**, counted like any other — one
failed sample, every postcondition skipped, the run completing to a
verdict. It is never retried: a re-attempted sample is a resampled trial
and would bias the observed rate.

**The baseline states its standings in the family's shape.** Breaking for
anything that reads a baseline artefact's standings block.

`mavai-baseline-1` defines the standings block once, as the exploration and
optimization artefacts already state it: a `standings:` mapping carrying the
declared `optionalSlack` and a `rows:` list, one row per (input, check).
This package kept emitting the earlier `postconditionStandings:` shape — a
mapping of input index to check to tally — so a baseline it wrote was a
dialect of the format it claimed, and the family's report renderer, reading
the format as specified, drew no standings for a baseltest run at all.

The block now takes the family shape. Each row is one JSON object per line,
which is a YAML flow mapping in any parser and a single scalar line for this
package's own reader, so nothing changed about how a baseline reads back.
The declared budget moves inside the block, beside the rows it governs.

Baselines written by earlier versions are not read by this one — the format
was a clean break already. Re-run `basel measure` to write current
artefacts.

**`basel` can state its own version.**

`basel --version` prints `baseltest <version>` and exits 0, with no verb and
no contract file:

```console
$ basel --version
baseltest 0.20.0
```

Previously it printed a usage error and exited 2, because `--version` is not
one of the verbs the root parser requires. A checkout can disagree with
itself about which build is installed — a version pinned in `pyproject.toml`,
another resolved in `uv.lock`, a third actually present in the virtualenv —
and answering that question meant reading the lock file by hand. Now the tool
answers it.

The string names the distribution, not the command, and is the same string
the verdict record carries in its `generator` attribute. A reader holding an
artefact and a `basel` on their path can compare the two directly and see
whether that build wrote it.

## [0.20.0] — 2026-08-05

**An author can name a configuration.**

A configuration is identified by its covariate values, and its artefact is
named from them. That is unhelpful exactly where it matters: three tuned
system prompts share a long prefix, so the readable half of each name is
identical by construction and only a hash separates them. A reader
comparing them learns nothing from the name — what distinguishes the
variants is the idea under test, which only the author can state.

An exploration entry may now carry **`configurationName:`** — a handle, in
your words, for what the variant *is*:

```yaml
explorations:
  - temperature: 0.7
    configurationName: hot-and-loose
```

It travels into the explore artefact as `configurationName` (published in
`mavai-explore-1` by mavai-R 0.10.9) and reappears wherever a reader meets
the configuration: the run's own progress and summary lines while it
samples, and the reports afterwards.

**A handle is not a covariate.** It takes no part in resolution, never
enters the configuration's identity, never names a file, and cannot make a
grid point: an entry declaring nothing but a handle is refused, and two
entries differing only by their handles are still one population and
refused as duplicates. It is prose — bounded at 256 characters, with the
empty string refused rather than taken for absence — so it carries no
uniqueness guarantee, and two configurations may share a handle and remain
two configurations.

**The base is reported as `base`.** The run announced each configuration by
the identity its factor values spell, then the report of that same run
called the base "base" — two names for one configuration, minutes apart.
One rule now serves the progress line, the abort note, and the run
summary: the base by its role, then the author's handle, then the stated
identity. The artefact filename is untouched and still spells the factor
values, which is the one place identity belongs.

Nothing to do on upgrade: `configurationName:` is optional, and a services
file without one behaves exactly as before.

## [0.19.0] — 2026-08-03

**The baseline artefact becomes the family format. Breaking: regenerate your baselines.**

baseltest now writes `mavai-baseline-1`, the single baseline format shared across the mavai family, replacing `baseltest-baseline-2`. There is no dual-read: a baseline written by an earlier version is refused, with a diagnostic naming what it found, what was expected, and the verb that regenerates it. **Re-run `basel measure` for every contract whose baseline you have committed.**

Three changes are visible in behaviour, not just in the file:

- **Resolution discriminates on the service.** A contract may exercise several services and a service may be the subject of several contracts, so neither names a baseline on its own. The service is now identity in its own right rather than something carried along as provenance, and the filename carries it — `{contract}.{service}-{inputs}.yaml`. Two services under one contract no longer share a baseline.
- **`taskFormat` no longer takes part in matching.** Identity and provenance are separate fields in the artefact now, so nothing has to be subtracted from one to recover the other. A contract-format identifier does not change the distribution being measured, so it is provenance.
- **The record is fingerprinted and verified on load.** A baseline edited by hand after it was written is refused rather than trusted.

**Each criterion states its Wilson lower bound.** A baseline has always stated what was observed; it now also states how firmly the evidence holds it — the one-sided bound over that criterion's own counts, at the confidence level the record states. It is a characterisation of the recorded evidence and never an acceptance threshold: no resolver and no threshold derivation reads it. At zero trials it is `null` rather than absent, so "no evidence" stays distinguishable from "an older artefact", and the pass rate is omitted entirely — asserting a rate from the same non-evidence that makes the bound null is exactly the confusion the null exists to flag.

**Failures say which kind they were.** Every failure now carries its axis: the postcondition was judged and did not hold, or no testable value could be produced at all. It was previously recoverable only by matching a prefix on a reason string.

**Standings show what the check actually found.** An exemplar was the whole view output, stringified and truncated — so on a document-extraction corpus every row showed the same alphabetically-first field, whichever check had failed. It is now the value at the check's own path, with a path that selects nothing marked distinctly: a missing field and a wrong extraction are different defects.

**Every emitted baseline is validated against the published schema** in baseltest's own suite, against a vendored copy of mavai-R 0.10.8. That suite found a crash on its first run and corrected a worked example in the oracle.
