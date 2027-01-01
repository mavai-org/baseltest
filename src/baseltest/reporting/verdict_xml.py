"""The canonical verdict record: the family's test-results schema, emitted.

Test runs emit their results in the mavai family's verdict XML
(``verdict-1.12.xsd``, namespace ``http://mavai.org/verdict/1.0``) — so
every framework's results are readable by the same tooling. baseltest
emits the subset it has data for; every emitted element conforms (1.9's
optional run-control content is not among it, nor 1.12's token rows and
budget owner).
``version="1.12"`` names the decision behind the verdict: the methodology
version on the record, the versioned decision rule on every criterion row
and latency evaluation (and on the verdict when one rule decided every
enforced dimension), the count each criterion row was decided by (when
there is one), each dimension's verdict and whether the run
enforced it or made it advisory, and — for a configuration refused before
any sample ran — the configuration-error list and no verdict value. Every
latency evaluation's status is its rule's outcome, whatever the mode. The
verdict's value is the test's verdict ``V_test``, the structural composite
of the enforced dimensions, and PASS when none is enforced. A requirement
under smoke intent is decided by ``compliance/smoke-exact-binomial``: its
row's ``required-pass`` is one more than the largest failing count, and the
record's sole criterion states its lower-tail ``p-value``. The run's
failure attribution travels in the ``functional`` element, one ``check``
per bounded identity with the kind that says whether those trials were
judged or never delivered anything to judge.
The per-criterion decomposition is always populated, and the descriptive
postcondition standings travel in the first-class
``postcondition-standings`` element — counts, the observed fraction, the
per-row optional flag, and the declared slack verbatim; never an interval
or a per-check verdict. The transitional environment-entry carriage some
1.2 emissions used is gone: a 1.3 record states standings once.

A zero-failures criterion's row states ``mode="observational"`` and its
counts alone, and the ``statistics`` element describes an inferential
criterion only. A criterion with trials a judge left undecided states them
apart from its failures, carries no observed rate, and — where the
undecided trials decide it — the cause of its INCONCLUSIVE. Every judge a
criterion names has a ``judge`` child: its fingerprint, its counts, the
judgements that did not arrive by cause, the retries it used, the first
error messages, and the reasoning of the first trials it failed. A service
under test that declares retry has its policy and use in ``execution``. A
run stopped on a judge that could not be used as configured is recorded
with the termination reason ``JUDGE_DEFECT`` and no verdict value.
"""

import json
from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree

from baseltest._version import __version__
from baseltest.contract import ServiceContract
from baseltest.engine import (
    METHODOLOGY_VERSION,
    BoundEvaluation,
    ConfigurationRefusedError,
    CriterionResult,
    Dimension,
    JudgeActivity,
    ObservationalVerdict,
    RegressionVerdict,
    RunPlan,
    RunResult,
    SmokeComplianceVerdict,
    Verdict,
)
from baseltest.engine.naming import bounded_excerpt, bounded_key
from baseltest.engine.run.choice_evidence import token_rows

from .run_design import RunDesign, ServiceDisclosure

_NAMESPACE = "http://mavai.org/verdict/1.0"
_FORMAT_VERSION = "1.12"

# The run-design facts ride the schema's free-form environment entries —
# the family verdict schema itself is unchanged by the sizing disclosures.
SIZING_APPROACH_KEY = "sizing-approach"
SIZING_GOVERNING_KEY = "sizing-governing"
SIZING_CLAIM_PREFIX = "sizing-claim:"
# A judge under test states its fingerprint, the value the contracts that
# use the judge record it under.
SERVICE_FINGERPRINT_KEY = "service-fingerprint"


def _generator() -> str:
    return f"baseltest {__version__}"


def _origin(result: CriterionResult) -> str:
    return result.criterion.provenance.origin.upper()


def _threshold(result: CriterionResult) -> str:
    """The row's threshold: a requirement as declared, a cutoff as ``c / n_t``."""
    decision = result.decision
    assert decision is not None and not isinstance(decision, ObservationalVerdict)
    if isinstance(decision, RegressionVerdict):
        return str(decision.derivation.threshold_real)
    return str(decision.requirement)


def _required_pass(result: CriterionResult) -> int | None:
    """The smallest count that passes under the row's rule: PASS iff it is reached.

    The Fisher cutoff under ``regression/fisher``, ``k_min`` under
    ``compliance/exact-binomial``, one more than the largest failing count
    under ``compliance/smoke-exact-binomial`` -- the count the engine judged
    with, never one recovered from the threshold. ``None`` when no count
    can pass.
    """
    decision = result.decision
    assert decision is not None and not isinstance(decision, ObservationalVerdict)
    if isinstance(decision, RegressionVerdict):
        return decision.cutoff
    return decision.required_pass


# A latency evaluation's status: its rule's outcome, enforced or advisory.
# A saturated precedence search is the other inconclusive status.
_EVALUATION_STATUS = {
    Verdict.PASS: "PASS",
    Verdict.FAIL: "FAIL",
    Verdict.INCONCLUSIVE: "INFEASIBLE",
}


def _root(timestamp: str) -> ElementTree.Element:
    ElementTree.register_namespace("", _NAMESPACE)
    root = ElementTree.Element(f"{{{_NAMESPACE}}}verdict-record")
    root.set("version", _FORMAT_VERSION)
    root.set("methodology-version", METHODOLOGY_VERSION)
    root.set("timestamp", timestamp)
    root.set("generator", _generator())
    return root


def _child(parent: ElementTree.Element, name: str) -> ElementTree.Element:
    return ElementTree.SubElement(parent, f"{{{_NAMESPACE}}}{name}")


def _document(root: ElementTree.Element) -> str:
    ElementTree.indent(root, space="  ")
    body = ElementTree.tostring(root, encoding="unicode")
    return f'<?xml version="1.0" encoding="UTF-8"?>\n{body}\n'


def _evaluation(parent: ElementTree.Element, outcome: BoundEvaluation, confidence: float) -> None:
    """One latency evaluation, with the rule that decided it.

    A saturated baseline-derived constraint — no baseline rank achieves
    alpha for the test's count — is recorded as ``SATURATED`` with no
    ``threshold-ms`` and no ``baseline-rank``: there is no threshold, and
    none is manufactured. A baseline-derived constraint with no successful
    latency at all has no rank search to report, and no row; its
    INCONCLUSIVE outcome is carried by the latency element's verdict.
    """
    judgement = outcome.judgement
    precedence = judgement.precedence
    saturated = precedence is not None and precedence.saturated
    threshold = judgement.threshold_ms
    if threshold is None and not saturated:
        return
    row = _child(parent, "evaluation")
    row.set("percentile", outcome.bound.percentile)
    if judgement.observed_ms is not None:
        row.set("observed-ms", str(round(judgement.observed_ms)))
    if threshold is not None:
        row.set("threshold-ms", str(round(threshold)))
    row.set("provenance", str(judgement.source))
    row.set("status", "SATURATED" if saturated else _EVALUATION_STATUS[outcome.verdict])
    if precedence is not None:
        row.set("baseline-confidence", str(confidence))
        if precedence.rank is not None:
            row.set("baseline-rank", str(precedence.rank))
        row.set("baseline-n", str(precedence.n))
    rule = judgement.rule
    row.set("decision-rule", rule.value)
    row.set("decision-rule-version", str(rule.version))
    compliance = judgement.compliance
    if compliance is not None:
        row.set("within-threshold", str(compliance.within_threshold))
        if compliance.required_within is not None:
            row.set("required-within", str(compliance.required_within))


def _execution(
    root: ElementTree.Element,
    result: RunResult,
    confidence: float,
    service: ServiceDisclosure | None,
) -> None:
    """The run's counts — and, for a service that declares retry, its policy
    and how many trials were settled only at each later attempt.

    A trial no criterion failed and a judge left undecided is neither a
    success nor a failure, so the two need not sum to the samples executed.
    """
    execution = _child(root, "execution")
    execution.set("planned-samples", str(result.plan.samples))
    execution.set("samples-executed", str(result.samples_executed))
    execution.set("successes", str(result.overall_successes))
    execution.set("failures", str(result.overall_failures))
    elapsed = int((result.finished_at - result.started_at).total_seconds() * 1000)
    execution.set("elapsed-ms", str(elapsed))
    execution.set("intent", result.plan.intent.name)
    execution.set("confidence", str(confidence))
    if service is not None and service.retry_attempts is not None:
        retry = _child(execution, "retry")
        retry.set("attempts", str(service.retry_attempts))
        if service.retry_delay_ms is not None:
            retry.set("delay-ms", str(service.retry_delay_ms))
        for attempt, trials in result.later_attempts:
            needed = _child(retry, "needed")
            needed.set("attempt", str(attempt))
            needed.set("trials", str(trials))


def _inputs(root: ElementTree.Element, result: RunResult) -> None:
    """How each input the run drove presents itself (1.6).

    Every input is named, not only the ones a failure came from: a report
    naming the rows that misbehaved and leaving the rest blank names some
    rows and not others. The excerpt is for orientation and is never
    identity — that stays the inputs fingerprint.
    """
    if not result.plan.inputs:
        return
    inputs = _child(root, "inputs")
    for index, value in enumerate(result.plan.inputs):
        presentation = _child(inputs, "input")
        presentation.set("index", str(index))
        presentation.set("excerpt", bounded_excerpt(str(value)))


def _counts(row: ElementTree.Element, result: CriterionResult) -> None:
    """A criterion row's counts: passed, failed and — apart from both —
    the trials a judge left undecided, stated only when there are any."""
    tally = result.tally
    row.set("pass", str(tally.successes))
    row.set("fail", str(tally.trials - tally.successes - tally.undecided))
    if tally.undecided:
        row.set("undecided", str(tally.undecided))
    row.set("inconclusive", "0")
    row.set("total", str(tally.trials))


def _judge(row: ElementTree.Element, activity: JudgeActivity) -> None:
    """What one judge did within a criterion.

    Written so that a failed judge request cannot be missed and a failed
    trial can be read: the judgements that did not arrive by cause, the
    retries used, the first error messages with their trials, and the
    judge's reasoning for the first trials it failed — a reader sees
    whether the service or the judge was wrong. Both lists are capped,
    with the count beyond the cap stated.
    """
    judge = _child(row, "judge")
    judge.set("name", activity.name)
    judge.set("fingerprint", activity.fingerprint)
    judge.set("passed", str(activity.passed))
    judge.set("failed", str(activity.failed))
    judge.set("cannot-judge", str(activity.cannot_judge))
    judge.set("undelivered", str(activity.undelivered))
    judge.set("skipped", str(activity.skipped))
    if activity.retries is not None:
        judge.set("retries", str(activity.retries))
    if activity.errors_elided:
        judge.set("errors-elided", str(activity.errors_elided))
    if activity.failed_elided:
        judge.set("failed-elided", str(activity.failed_elided))
    for cause, count in activity.undelivered_by_cause:
        undelivered = _child(judge, "undelivered")
        undelivered.set("cause", cause)
        undelivered.set("count", str(count))
    for error in activity.errors:
        element = _child(judge, "error")
        element.set("trial", str(error.trial))
        if error.status is not None:
            element.set("status", str(error.status))
        element.set("message", error.message)
    for check in activity.choice_checks:
        group = _child(judge, "choice-check")
        group.set("check-index", str(check.index))
        group.set("total", str(check.counts.total()))
        for cause, count in check.counts.items():
            item = _child(group, "count")
            item.set("cause", cause)
            item.set("trials", str(count))
        for example in check.examples:
            element = _child(group, "example")
            element.set("trial", str(example["trial"]))
            element.set("input-index", str(example["inputIndex"]))
            evidence = example["evidence"]
            if evidence["cause"] == "selected":
                selected = _child(element, "selected")
                selected.set("label", evidence["label"])
                selected.set("probability", format(evidence["probability"], "f"))
            else:
                _child(element, "undecided").text = evidence["cause"]
    for failed in activity.failed_trials:
        element = _child(judge, "failed-trial")
        element.set("trial", str(failed.trial))
        element.set("input-index", str(failed.input_index))
        _child(element, "reasoning").text = failed.reasoning


def _choice_cost(root: ElementTree.Element, result: RunResult) -> None:
    checks = [c for r in result.criterion_results for j in r.judges for c in j.choice_checks]
    if checks:
        root.set("version", "1.15")
        cost = _child(root, "cost")
        elapsed = round((result.finished_at - result.started_at).total_seconds() * 1000)
        count = result.samples_executed
        for key, value in {
            "total-time-ms": elapsed,
            "total-tokens": result.total_tokens,
            "avg-time-per-sample-ms": round(elapsed / count),
            "avg-tokens-per-sample": round(result.total_tokens / count),
        }.items():
            cost.set(key, str(value))
        for usage in token_rows(
            checks, result.service_name, result.service_model, result.total_tokens
        ):
            item = _child(cost, "tokens")
            for key, n in usage.items():
                item.set(key, str(n))


def _standings(root: ElementTree.Element, results: list[CriterionResult]) -> None:
    """The first-class standings element (1.3): descriptive tallies only,
    the optional flag on every row, the declared slack verbatim and only
    when declared — absence is distinguishable from "0"."""
    with_standings = [r for r in results if r.standings]
    if not with_standings:
        return
    standings_element = _child(root, "postcondition-standings")
    for criterion_result in with_standings:
        block = _child(standings_element, "criterion")
        block.set("name", criterion_result.name)
        slack = criterion_result.criterion.optional_slack
        if slack is not None:
            block.set("optional-slack", slack.declared)
        for standing in criterion_result.standings:
            row = _child(block, "row")
            row.set("input-index", str(standing.input_index))
            row.set("check", bounded_key(standing.postcondition))
            row.set("provenance", standing.provenance)
            row.set("optional", "true" if standing.optional else "false")
            row.set("passed", str(standing.passed))
            row.set("failed", str(standing.failed))
            row.set("skipped", str(standing.skipped))
            row.set("observed-fraction", str(standing.observed_fraction))
            # On a judged check, the trials its judge left undecided, by
            # cause; absent means none.
            if standing.cannot_judge:
                row.set("cannot-judge", str(standing.cannot_judge))
            if standing.judge_undelivered:
                row.set("judge-undelivered", str(standing.judge_undelivered))
            # The check's stated structure and obtained-value exemplars
            # (structured-row amendment): content in values only.
            if standing.path is not None:
                row.set("path", bounded_excerpt(standing.path))
            if standing.form is not None:
                row.set("form", bounded_excerpt(standing.form))
            if standing.expected is not None:
                row.set("expected", bounded_excerpt(standing.expected))
            if standing.elided:
                row.set("elided", str(standing.elided))
            for exemplar in standing.observed:
                observed = _child(row, "observed")
                observed.set("excerpt", exemplar.excerpt)
                observed.set("count", str(exemplar.count))
                observed.set("held", "true" if exemplar.held else "false")


def _bar(row: ElementTree.Element, result: CriterionResult) -> None:
    """An inferential row's rate, threshold, rule and required count.

    With trials a judge left undecided no single count describes the row:
    it states no observed rate, and it states the threshold and the
    required count only where the criterion's two extreme decisions agree
    on them — against a baseline with undecided trials of its own they
    need not.
    """
    decision = result.decision
    assert decision is not None and not isinstance(decision, ObservationalVerdict)
    both_ways = result.both_ways
    threshold: str | None = _threshold(result)
    required_pass = _required_pass(result)
    if both_ways is None:
        row.set("observed-rate", str(result.tally.observed_rate))
    else:
        other = replace(result, decision=both_ways.undecided_as_passes)
        if _threshold(other) != threshold:
            threshold = None
        if _required_pass(other) != required_pass:
            required_pass = None
    if threshold is not None:
        row.set("threshold", threshold)
    row.set("decision-rule", decision.rule.value)
    row.set("decision-rule-version", str(decision.rule.version))
    if required_pass is not None:
        row.set("required-pass", str(required_pass))


def render_verdict_record(
    result: RunResult,
    design: RunDesign | None = None,
    service: ServiceDisclosure | None = None,
) -> str:
    """Render a completed test run as one ``verdict-record`` document.

    ``design`` — when the caller recorded how the run's size came about —
    is carried inside the family schema: the resolved baseline in the
    schema's ``baseline`` element, the approach and any risk-driven claims
    as ``environment`` entries. ``service`` states the service under
    test's declared retry policy and, when the service is itself a judge,
    its fingerprint."""
    root = _root(result.finished_at.isoformat())
    child = _child

    identity = child(root, "identity")
    identity.set("use-case-id", result.contract_id)

    judged = [r for r in result.criterion_results if r.decision is not None]
    confidence = judged[0].criterion.confidence if judged else _latency_confidence(result)
    _execution(root, result, confidence, service)

    overall = result.overall
    assert overall is not None
    if result.latency is not None:
        assert overall.latency_mode is not None
        latency = child(root, "latency")
        latency.set("successful-samples", str(result.latency.contributing_samples))
        latency.set("verdict", result.latency.verdict.value.upper())
        latency.set("mode", str(overall.latency_mode))
        observed = child(latency, "observed")
        for label, value_ms in result.latency.observed:
            percentile = child(observed, "percentile")
            percentile.set("label", label)
            percentile.set("value-ms", str(value_ms))
        evaluations = child(latency, "evaluations")
        for evaluation in result.latency.evaluations:
            _evaluation(evaluations, evaluation, result.latency.bar.confidence)

    # The statistics element describes an inferential criterion only, and
    # never one whose undecided trials leave no single count to describe.
    inferential = [r for r in judged if not isinstance(r.decision, ObservationalVerdict)]
    if len(inferential) == 1 and inferential[0].both_ways is None:
        only = inferential[0]
        assert only.lower_bound is not None
        statistics = child(root, "statistics")
        statistics.set("confidence-level", str(only.criterion.confidence))
        statistics.set("standard-error", str(only.tally.standard_error))
        statistics.set("wilson-lower", str(only.lower_bound))
        statistics.set("threshold", _threshold(only))
        statistics.set("threshold-origin", _origin(only))
        if isinstance(only.decision, SmokeComplianceVerdict):
            statistics.set("p-value", str(only.decision.p_value))
        if isinstance(only.decision, RegressionVerdict):
            size = only.decision.derivation.size_at_assumed_common_rate
            if size is not None:
                statistics.set("size-at-assumed-common-rate", str(size))
            power = only.power
            if power is not None and power.design_alternative_rate is not None:
                statistics.set("design-alternative-rate", str(power.design_alternative_rate))
                statistics.set("design-power", str(power.design_power))
                statistics.set("resolved-test-power", str(power.resolved_power))

    covariates = child(root, "covariates")
    covariates.set("aligned", "true")  # a mismatched baseline never judges (skip w/ reason)

    _inputs(root, result)

    origins = {_origin(r) for r in judged}
    provenance = child(root, "provenance")
    provenance.set("origin", origins.pop() if len(origins) == 1 else "UNSPECIFIED")
    refs = [
        r.criterion.provenance.contract_ref
        for r in judged
        if r.criterion.provenance.contract_ref is not None
    ]
    if refs:
        provenance.set("contract-ref", refs[0])

    # A baseline element needs its full identity; a record missing the
    # measurement timestamp (a pre-timestamp artefact) is not emitted.
    if design is not None and design.baseline is not None and design.baseline.generated_at:
        stored = design.baseline
        baseline = child(root, "baseline")
        baseline.set("source-file", stored.source_file)
        baseline.set("generated-at", stored.generated_at)
        baseline.set("samples", str(stored.samples))
        baseline.set("baseline-rate", str(stored.baseline_rate))
        baseline.set("derived-threshold", str(stored.derived_threshold))

    termination = child(root, "termination")
    termination.set("reason", "COMPLETED")

    fingerprint = service.fingerprint if service is not None else None
    if design is not None or fingerprint is not None:
        environment = child(root, "environment")

        def entry(key: str, value: str) -> None:
            element = child(environment, "entry")
            element.set("key", key)
            element.set("value", value)

        if fingerprint is not None:
            entry(SERVICE_FINGERPRINT_KEY, fingerprint)
    if design is not None:
        entry(SIZING_APPROACH_KEY, design.approach)
        if design.governing is not None:
            entry(SIZING_GOVERNING_KEY, design.governing)
        for claim in design.claims:
            entry(
                f"{SIZING_CLAIM_PREFIX}{claim.criterion}",
                json.dumps(
                    {
                        "baselineRate": claim.baseline_rate,
                        "designAlternativeRate": claim.design_alternative_rate,
                        "confidence": claim.confidence,
                        "targetPower": claim.target_power,
                        "requiredN": claim.required_n,
                    }
                ),
            )

    _choice_cost(root, result)

    # The run's failure attribution: per trial, each counted once against
    # the first thing that failed it, with the bounded identity and the
    # kind. This is what lets a consumer tell a run that measured nothing
    # from a run that measured everything and found it wanting — the two
    # states this record used to spell identically.
    functional = child(root, "functional")
    functional.set("successes", str(result.overall_successes))
    functional.set("failures", str(result.overall_failures))
    functional.set("pass-rate", str(result.observed_rate))
    if result.failure_attribution:
        distribution = child(functional, "failure-distribution")
        for attribution in result.failure_attribution:
            check = child(distribution, "check")
            check.set("name", attribution.condition)
            check.set("count", str(attribution.count))
            check.set("kind", str(attribution.kind))

    reasons: dict[str, int] = {}
    for criterion_result in judged:
        for reason, count in criterion_result.tally.failure_reasons.items():
            reasons[reason] = reasons.get(reason, 0) + count
    if reasons:
        failures = child(root, "postcondition-failures")
        for reason in sorted(reasons):
            clause = child(failures, "clause")
            clause.set("description", reason)
            clause.set("count", str(reasons[reason]))

    if judged:
        per_criterion = child(root, "per-criterion")
        for criterion_result in judged:
            decision = criterion_result.decision
            verdict_value = criterion_result.verdict
            assert decision is not None and verdict_value is not None
            row = child(per_criterion, "criterion")
            row.set("id", criterion_result.name)
            row.set("verdict", verdict_value.value.upper())
            observational = isinstance(decision, ObservationalVerdict)
            if observational:
                row.set("mode", "observational")
            cause = criterion_result.inconclusive_cause
            if cause is not None:
                row.set("cause", cause.value)
            _counts(row, criterion_result)
            # A zero-failures criterion states its counts only: no rate,
            # threshold, rule or required count (§1.4.5).
            if not observational:
                _bar(row, criterion_result)
            for activity in criterion_result.judges:
                _judge(row, activity)
        composite = child(per_criterion, "composite")
        assert overall.rate_verdict is not None and overall.functional_mode is not None
        composite.set("value", overall.rate_verdict.value.upper())
        composite.set("mode", str(overall.functional_mode))

    _standings(root, judged)

    verdict = child(root, "verdict")
    verdict.set("value", overall.verdict.value.upper())
    # The verdict names a rule only when one decided every enforced
    # dimension; an advisory dimension's rules do not count.
    enforced = overall.enforced_dimensions
    rules = {
        r.decision.rule
        for r in judged
        if r.decision is not None
        and not isinstance(r.decision, ObservationalVerdict)
        and Dimension.FUNCTIONAL in enforced
    }
    # A zero-failures criterion is decided by no rule, so with one enforced
    # no single rule decided the test.
    decided_by_observation = Dimension.FUNCTIONAL in enforced and any(
        isinstance(r.decision, ObservationalVerdict) for r in judged
    )
    # Nor did one where the undecided trials decided a criterion: its rule
    # gave two results, and neither is the verdict.
    decided_by_undecided = Dimension.FUNCTIONAL in enforced and any(
        r.inconclusive_cause is not None for r in judged
    )
    if result.latency is not None and Dimension.LATENCY in enforced:
        rules.update(e.judgement.rule for e in result.latency.evaluations)
    if len(rules) == 1 and not decided_by_observation and not decided_by_undecided:
        (rule,) = rules
        verdict.set("decision-rule", rule.value)
        verdict.set("decision-rule-version", str(rule.version))
    return _document(root)


def _latency_confidence(result: RunResult) -> float:
    """The execution confidence of a test with no functional bar: its latency bar's."""
    assert result.latency is not None
    return result.latency.bar.confidence


def write_verdict_record(
    result: RunResult,
    directory: Path,
    design: RunDesign | None = None,
    service: ServiceDisclosure | None = None,
) -> Path:
    """Write the record to ``<directory>/<contract>-<inputs tail>.xml``.

    A run that stopped before its plan was complete is written as a stopped
    record: the reason it stopped, and no verdict value.
    """
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{result.contract_id}-{result.inputs_identity[:12]}.xml"
    document = (
        render_stopped_record(result, service)
        if result.stop is not None
        else render_verdict_record(result, design, service)
    )
    path.write_text(document, encoding="utf-8")
    return path


def render_stopped_record(result: RunResult, service: ServiceDisclosure | None = None) -> str:
    """Render a run that stopped on an instrument it could not use.

    The record states why the run stopped — the termination reason, with
    the instrument, the status and the provider's message — and no verdict
    value: the stop is a fault in the test's own machinery, never
    INCONCLUSIVE and never a failure of the service. Each criterion that
    would have been judged carries its counts so far, the sample the run
    stopped on undecided, and what its judges did.

    Raises:
        ValueError: The run did not stop early.
    """
    stop = result.stop
    if stop is None:
        raise ValueError("the run completed its plan: it has no stopped record")
    root = _root(result.finished_at.isoformat())
    _choice_cost(root, result)
    identity = _child(root, "identity")
    identity.set("use-case-id", result.contract_id)
    judged = [r for r in result.criterion_results if r.criterion.is_judged]
    confidences = [r.criterion.confidence for r in judged]
    _execution(root, result, confidences[0] if confidences else 0.95, service)
    covariates = _child(root, "covariates")
    covariates.set("aligned", "true")
    _inputs(root, result)
    origins = {_origin(r) for r in judged}
    provenance = _child(root, "provenance")
    provenance.set("origin", origins.pop() if len(origins) == 1 else "UNSPECIFIED")
    termination = _child(root, "termination")
    termination.set("reason", stop.reason.value)
    termination.set("detail", stop.detail)
    if judged:
        per_criterion = _child(root, "per-criterion")
        for criterion_result in judged:
            row = _child(per_criterion, "criterion")
            row.set("id", criterion_result.name)
            # Not decided: the run stopped before any rule could be applied.
            row.set("verdict", "INCONCLUSIVE")
            if criterion_result.criterion.zero_failures:
                row.set("mode", "observational")
            _counts(row, criterion_result)
            for activity in criterion_result.judges:
                _judge(row, activity)
        composite = _child(per_criterion, "composite")
        composite.set("value", "INCONCLUSIVE")
        composite.set("mode", str(result.functional_enforcement))
    _standings(root, judged)
    verdict = _child(root, "verdict")
    verdict.set("reason", f"stopped on a judge defect: {stop.instrument}")
    return _document(root)


def render_refused_record(
    contract: ServiceContract[object],
    plan: RunPlan,
    refused: ConfigurationRefusedError,
    timestamp: str,
) -> str:
    """Render a configuration refused before any sample ran.

    The record states every applicable code, in the fixed order, and no
    verdict value — there is no verdict, and a refusal is not INCONCLUSIVE —
    with the termination reason ``CONFIGURATION_REFUSED``.
    """
    root = _root(timestamp)
    identity = _child(root, "identity")
    identity.set("use-case-id", contract.contract_id)
    confidences = [c.confidence for c in contract.criteria if c.is_judged]
    if not confidences and contract.latency is not None:
        confidences.append(contract.latency.confidence)
    execution = _child(root, "execution")
    execution.set("planned-samples", str(plan.samples))
    execution.set("samples-executed", "0")
    execution.set("successes", "0")
    execution.set("failures", "0")
    execution.set("elapsed-ms", "0")
    execution.set("intent", plan.intent.name)
    execution.set("confidence", str(confidences[0] if confidences else 0.95))
    covariates = _child(root, "covariates")
    covariates.set("aligned", "true")
    termination = _child(root, "termination")
    termination.set("reason", "CONFIGURATION_REFUSED")
    termination.set("detail", "; ".join(f"{p.code}: {p.subject}" for p in refused.parts))
    verdict = _child(root, "verdict")
    verdict.set("configuration-error", " ".join(refused.errors))
    return _document(root)


def write_refused_record(
    contract: ServiceContract[object],
    plan: RunPlan,
    inputs_identity: str,
    refused: ConfigurationRefusedError,
    directory: Path,
    timestamp: str,
) -> Path:
    """Write a refused configuration's record beside the run records."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{contract.contract_id}-{inputs_identity[:12]}.xml"
    path.write_text(render_refused_record(contract, plan, refused, timestamp), encoding="utf-8")
    return path
