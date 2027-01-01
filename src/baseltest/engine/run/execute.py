"""The sampling loop: run a plan, judge each criterion, compose the verdict.

Structured as ``preflight → map → reduce → judge → compose``. The **map** is
the pure per-sample unit in :mod:`.sample`; here we drive it over the plan
(:func:`_run_samples`), **reduce** the outcomes into the run's tallies and
ordered records (:func:`_reduce_samples`, folding in ascending sample ordinal
so the result is order-independent), then judge and compose. Because the
per-sample unit is pure and the funnel order-independent, a future
bounded-parallel executor could replace the sequential driver without changing
either. The value model, feasibility, identity, and judgement it composes live
in sibling modules.
"""

import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from baseltest.contract import (
    Criterion,
    CriterionTally,
    FailureKind,
    JudgeCall,
    JudgeReference,
    ObservedValue,
    Outcome,
    Postcondition,
    PostconditionStanding,
    Provenance,
    ServiceContract,
    UndecidedCause,
)
from baseltest.engine.naming import bounded_excerpt
from baseltest.statistics import compose_overall_verdict

from ..latency import evaluate_latency
from ..naming import bounded_key
from .choice_evidence import ChoiceCheck
from .feasibility import _preflight
from .identity import inputs_fingerprint
from .judge import _judge
from .model import (
    CriterionResult,
    FailureAttribution,
    JudgeActivity,
    JudgeError,
    JudgeFailedTrial,
    RunPlan,
    RunResult,
    RunStop,
    SampleRecord,
    StopReason,
)
from .sample import _run_one_sample, _SampleOutcome


def _run_samples(
    contract: ServiceContract[Any],
    plan: RunPlan,
    on_sample: Callable[[int, int], None] | None,
    record_samples: bool,
) -> list[_SampleOutcome]:
    """Map the pure per-sample unit over the plan's samples.

    Sequential today; because ``_run_one_sample`` is pure and the funnel is
    order-independent, a bounded-parallel executor could replace this loop
    without touching either. ``on_sample`` observes completions for progress
    display and can never alter the run.

    A sample on which an instrument of the test could not be used as
    configured is the run's last: no later sample could fare better, so the
    loop stops there rather than spend the service's budget.
    """
    outcomes: list[_SampleOutcome] = []
    next_start = 0.0
    for ordinal in range(plan.samples):
        if contract.pacing_ms:
            remaining = next_start - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)
            next_start = time.monotonic() + contract.pacing_ms / 1000
        outcome = _run_one_sample(contract, ordinal, plan.inputs, record_samples)
        outcomes.append(outcome)
        if on_sample is not None:
            on_sample(ordinal + 1, plan.samples)
        if outcome.defect is not None:
            break
    return outcomes


# A failed trial the run can attribute to nothing it stated: no failing
# check, and no delivery cause because the raiser gave none. The kind is
# still knowable — nothing was judged — so it is stated as a delivery with
# an identity that says exactly that and claims nothing further.
_UNATTRIBUTED_FAILURE = "undelivered"


def _attribute_failures(outcomes: list[_SampleOutcome]) -> tuple[FailureAttribution, ...]:
    """Attribute each failed trial once, to the first thing that failed it.

    Pure and order-independent, folded over the same outcomes the tallies
    are: a trial that never delivered is attributed to its stated cause,
    and any other failed trial to the first check that did not hold, in
    the contract's own order. Trials, not check-evaluations — the unit the
    reader authored and the one every other count on the page is in.

    Deliberately not derived from the per-criterion tallies. A trial that
    fails two criteria appears in both, and an undelivered trial fails
    every one of them, so summing those tallies would multiply a single
    incident by the width of the contract.
    """
    counts: Counter[tuple[str, FailureKind]] = Counter()
    for outcome in sorted(outcomes, key=lambda o: o.ordinal):
        if outcome.trial_passed:
            continue
        # A trial no criterion definitely failed is undecided, not failed:
        # there is no failure to attribute.
        if not any(evaluation.failed for _, evaluation in outcome.evaluations):
            continue
        cause = next(
            (
                evaluation.delivery_cause
                for _, evaluation in outcome.evaluations
                if evaluation.delivery_cause is not None
            ),
            None,
        )
        if cause is not None:
            counts[(str(cause), FailureKind.DELIVERY)] += 1
            continue
        check = next(
            (
                name
                for _, evaluation in outcome.evaluations
                for name, status in evaluation.outcomes
                if status is Outcome.FAILED
            ),
            None,
        )
        # A failed trial with no failing check and no stated cause: an
        # author's own delivery failure, or a transform that yielded
        # nothing. The kind is knowable, the identity is not, and neither
        # is invented.
        if check is None:
            counts[(_UNATTRIBUTED_FAILURE, FailureKind.DELIVERY)] += 1
        else:
            counts[(bounded_key(check), FailureKind.EVALUATED)] += 1
    return tuple(
        FailureAttribution(condition=condition, count=count, kind=kind)
        for (condition, kind), count in sorted(counts.items())
    )


def _later_attempts(outcomes: list[_SampleOutcome]) -> tuple[tuple[int, int], ...]:
    """The trials that needed more than one request, by how many they made.

    ``(attempts, trials)`` pairs in ascending attempts, for attempts of two
    or more only: a run with no retried trial states nothing. The
    first-attempt success rate follows from these and the sample count.
    """
    counts = Counter(outcome.attempts for outcome in outcomes if outcome.attempts > 1)
    return tuple(sorted(counts.items()))


def _reduce_samples(
    contract: ServiceContract[Any], outcomes: list[_SampleOutcome]
) -> tuple[
    dict[str, CriterionTally],
    dict[str, tuple[PostconditionStanding, ...]],
    int,
    tuple[SampleRecord, ...],
    list[int],
    int,
]:
    """Fold sample outcomes into the run's tallies, standings, and records.

    Order-independent by construction: outcomes are folded in ascending
    ordinal, so tallies, standings, per-sample records, and passing
    durations are identical whatever order the outcomes arrive in — serial
    today, and a future reordered or parallel execution produce
    byte-identical artefacts.

    The standings are the per-postcondition aggregation of the evaluations'
    ``outcomes`` — data every trial already computes — keyed per criterion
    by ``(input index, check name)``, rows ordered by input then first
    evaluation. Descriptive only: counts, never inference.
    """
    tallies = {criterion.name: CriterionTally() for criterion in contract.criteria}
    counts: dict[str, dict[tuple[int, str], list[int]]] = {
        criterion.name: {} for criterion in contract.criteria
    }
    descriptors = {
        criterion.name: {pc.name: pc for pc in criterion.postconditions}
        for criterion in contract.criteria
    }
    values: dict[str, dict[tuple[int, str], dict[tuple[str, bool], int]]] = {
        criterion.name: {} for criterion in contract.criteria
    }
    overall_successes = 0
    total_tokens = 0
    sample_records: list[SampleRecord] = []
    passing_durations_ms: list[int] = []
    tick = {Outcome.PASSED: 0, Outcome.FAILED: 1, Outcome.SKIPPED: 2, Outcome.UNDECIDED: 3}
    cause_tick = {UndecidedCause.CANNOT_JUDGE: 4, UndecidedCause.JUDGE_UNDELIVERED: 5}
    for outcome in sorted(outcomes, key=lambda o: o.ordinal):
        for name, evaluation in outcome.evaluations:
            tallies[name].record(evaluation)
            if evaluation.failed and evaluation.reason:
                failed_check = descriptors[name].get(evaluation.reason)
                if failed_check is not None and failed_check.bound_operand:
                    tallies[name].occurrence_failures[(evaluation.reason, outcome.input_index)] += 1
            per_check = counts[name]
            excerpts = dict(evaluation.subjects)
            causes = {call.postcondition: call.undecided_cause for call in evaluation.judge_calls}
            for check, status in evaluation.outcomes:
                row = per_check.setdefault((outcome.input_index, check), [0, 0, 0, 0, 0, 0])
                row[tick[status]] += 1
                cause = causes.get(check)
                if status is Outcome.UNDECIDED and cause in cause_tick:
                    row[cause_tick[UndecidedCause(cause)]] += 1
                excerpt = excerpts.get(check)
                if excerpt is not None and status in (Outcome.PASSED, Outcome.FAILED):
                    value_tally = values[name].setdefault((outcome.input_index, check), {})
                    key = (excerpt, status is Outcome.PASSED)
                    value_tally[key] = value_tally.get(key, 0) + 1
        overall_successes += int(outcome.trial_passed)
        total_tokens += outcome.tokens or 0
        if outcome.trial_passed:
            passing_durations_ms.append(outcome.duration_ms)
        if outcome.record is not None:
            sample_records.append(outcome.record)
    standings = {
        name: tuple(
            _standing(
                input_index,
                check,
                row,
                descriptors[name].get(check),
                values[name].get((input_index, check), {}),
            )
            for (input_index, check), row in sorted(per_check.items(), key=lambda item: item[0][0])
        )
        for name, per_check in counts.items()
    }
    return (
        tallies,
        standings,
        overall_successes,
        tuple(sample_records),
        passing_durations_ms,
        total_tokens,
    )


# Distinct obtained-value exemplars stated per standings row; the remainder
# is elided with its count — bounded documents, deterministic fold.
_EXEMPLAR_CAP = 4


def _standing(
    input_index: int,
    check: str,
    row: list[int],
    descriptor: Postcondition | None,
    value_tally: dict[tuple[str, bool], int],
) -> PostconditionStanding:
    """One standings row: counts, the check's stated structure, and capped
    obtained-value exemplars — failing exemplars first, then descending
    count, then lexical, so a reordered or parallel fold emits
    byte-identical artefacts."""
    if descriptor is not None:
        descriptor = descriptor.for_input(input_index)
    ordered = sorted(value_tally.items(), key=lambda item: (item[0][1], -item[1], item[0][0]))
    exemplars = tuple(
        ObservedValue(excerpt=excerpt, count=count, held=held)
        for (excerpt, held), count in ordered[:_EXEMPLAR_CAP]
    )
    elided = sum(count for _, count in ordered[_EXEMPLAR_CAP:])
    if descriptor is not None and descriptor.bound_operand and descriptor.judge is None:
        elided += row[0] + row[1] - sum(value_tally.values())
    return PostconditionStanding(
        input_index=input_index,
        postcondition=check,
        passed=row[0],
        failed=row[1],
        skipped=row[2],
        # The selection tag the evaluator keeps for dispatch is the same
        # fact a consumer needs to group on: a check tagged for one input
        # was stated by that input, and an untagged one by the criterion.
        provenance=(
            Provenance.INPUT
            if descriptor is not None and descriptor.applies_to_input is not None
            else Provenance.CRITERION
        ),
        optional=descriptor is not None and not descriptor.required,
        path=descriptor.path if descriptor is not None else None,
        form=descriptor.form if descriptor is not None else None,
        expected=descriptor.expected if descriptor is not None else None,
        observed=exemplars,
        elided=elided,
        undecided=row[3],
        cannot_judge=row[4],
        judge_undelivered=row[5],
    )


# How many failed judge requests, and how many trials a judge failed, a
# criterion's record states in full; the remainder is elided with its count.
_JUDGE_ERROR_CAP = 3
_JUDGE_FAILED_TRIAL_CAP = 3


def _judge_activity(
    criterion: Criterion, outcomes: list[_SampleOutcome]
) -> tuple[JudgeActivity, ...]:
    """What each judge the criterion names did over the run.

    Folded in ascending sample ordinal over the same outcomes the tallies
    are, so it is order-independent. A judge's counts cover every trial one
    of its checks applied to, the ones it was not asked about included: a
    check recorded skipped — the trial had already definitely failed, or
    the service delivered nothing — counts ``skipped`` for its judge.
    """
    asked_by = {
        check.name: check.judge for check in criterion.postconditions if check.judge is not None
    }
    judges: dict[str, JudgeReference] = {}
    for reference in asked_by.values():
        judges.setdefault(reference.name, reference)
    if not judges:
        return ()
    checks = {
        check.name: ChoiceCheck(
            check.judge.name, check.judge.fingerprint, index, check.judge.choice_model
        )
        for index, check in enumerate(criterion.postconditions)
        if check.judge and check.judge.choice_model is not None
    }
    counts = {name: Counter[str]() for name in judges}
    by_cause = {name: Counter[str]() for name in judges}
    retries = dict.fromkeys(judges, 0)
    errors: dict[str, list[JudgeError]] = {name: [] for name in judges}
    failed: dict[str, list[JudgeFailedTrial]] = {name: [] for name in judges}
    for outcome in sorted(outcomes, key=lambda o: o.ordinal):
        for criterion_name, evaluation in outcome.evaluations:
            if criterion_name != criterion.name:
                continue
            for check, status in evaluation.outcomes:
                if status is Outcome.SKIPPED and check in asked_by:
                    counts[asked_by[check].name]["skipped"] += 1
                    if check in checks:
                        checks[check].counts["skipped"] += 1
            for call in evaluation.judge_calls:
                name = call.judge.name
                counts[name][_judge_count(call)] += 1
                report = call.report
                if report is None:
                    continue
                retries[name] += report.attempts - 1
                if call.postcondition in checks:
                    checks[call.postcondition].record(
                        outcome.ordinal + 1, outcome.input_index, report
                    )
                if call.outcome is Outcome.FAILED and call.postcondition not in checks:
                    failed[name].append(
                        JudgeFailedTrial(
                            trial=outcome.ordinal,
                            input_index=outcome.input_index,
                            reasoning=bounded_excerpt(report.reasoning or ""),
                        )
                    )
                if call.undecided_cause == UndecidedCause.JUDGE_UNDELIVERED:
                    if report.delivery_cause is not None:
                        by_cause[name][report.delivery_cause] += 1
                    errors[name].append(
                        JudgeError(
                            trial=outcome.ordinal,
                            message=report.message or "no usable judgement arrived",
                            status=report.status,
                        )
                    )
    return tuple(
        JudgeActivity(
            name=name,
            fingerprint=reference.fingerprint,
            choice_checks=tuple(c for c in checks.values() if c.judge == name and c.counts),
            passed=counts[name]["passed"],
            failed=counts[name]["failed"],
            cannot_judge=counts[name]["cannot-judge"],
            undelivered=counts[name]["undelivered"],
            skipped=counts[name]["skipped"],
            retries=retries[name] if reference.declares_retry else None,
            undelivered_by_cause=tuple(sorted(by_cause[name].items())),
            errors=tuple(errors[name][:_JUDGE_ERROR_CAP]),
            errors_elided=max(0, len(errors[name]) - _JUDGE_ERROR_CAP),
            failed_trials=tuple(failed[name][:_JUDGE_FAILED_TRIAL_CAP]),
            failed_elided=max(0, len(failed[name]) - _JUDGE_FAILED_TRIAL_CAP),
        )
        for name, reference in judges.items()
    )


def _judge_count(call: JudgeCall) -> str:
    """Which of a judge's counts one request falls under."""
    if call.outcome is Outcome.PASSED:
        return "passed"
    if call.outcome is Outcome.FAILED:
        return "failed"
    if call.undecided_cause == UndecidedCause.CANNOT_JUDGE:
        return "cannot-judge"
    return "undelivered"


def _stop(outcomes: list[_SampleOutcome]) -> RunStop | None:
    """Why the run stopped early, when its last sample carries a defect.

    The reason names the instrument, the status and the provider's own
    message. Only a judge's defect is recorded as a stop: no other
    instrument makes requests of its own today.
    """
    last = outcomes[-1]
    if last.defect is None:
        return None
    calls = [call for _name, evaluation in last.evaluations for call in evaluation.judge_calls]
    if not calls:
        return None
    call = calls[-1]
    report = call.report
    parts = [f"judge {call.judge.name}"]
    if report is not None and report.status is not None:
        parts.append(f"HTTP {report.status}")
    if report is not None and report.message:
        parts.append(report.message)
    return RunStop(
        reason=StopReason.JUDGE_DEFECT,
        instrument=call.judge.name,
        detail=": ".join(parts),
        samples_executed=len(outcomes),
    )


def execute(
    contract: ServiceContract[Any],
    plan: RunPlan,
    on_sample: Callable[[int, int], None] | None = None,
    record_samples: bool = False,
) -> RunResult:
    """Run the plan: preflight, sample, judge, compose.

    Invocations cycle through the plan's inputs. An exception from the
    contract's invocation is a defect and aborts the run; anticipated bad
    responses are returned by the invocation and judged by the criteria.
    ``on_sample(completed, total)`` — when given — is called after each
    sample purely for progress display; it observes the loop and can never
    alter it. With ``record_samples``, every sample's full observation
    (input index, per-postcondition outcomes, invocation duration,
    response content) lands on the result — the raw material of the
    exploration artefacts' result projections.

    Raises:
        InstrumentDefectError: An instrument of the test — a judge — could
            not be used as configured. The run stopped on that sample, with
            no verdict. The error's ``stopped_run`` is the run so far: every
            criterion's counts, undecided for the sample it stopped on, and
            the reason it stopped.
    """
    _preflight(contract, plan)
    started_at = datetime.now(tz=UTC)
    outcomes = _run_samples(contract, plan, on_sample, record_samples)
    finished_at = datetime.now(tz=UTC)
    (
        tallies,
        standings,
        overall_successes,
        sample_records,
        passing_durations_ms,
        total_tokens,
    ) = _reduce_samples(contract, outcomes)

    overall_undecided = sum(1 for outcome in outcomes if outcome.undecided)
    defect = outcomes[-1].defect
    if defect is not None:
        # A stopped run decides nothing: its criteria carry their counts so
        # far, and the reason it stopped travels on the error that stopped it.
        defect.stopped_run = RunResult(
            contract_id=contract.contract_id,
            kind=plan.kind,
            plan=plan,
            criterion_results=tuple(
                CriterionResult(
                    criterion=criterion,
                    tally=tallies[criterion.name],
                    lower_bound=None,
                    decision=None,
                    standings=standings[criterion.name],
                    judges=_judge_activity(criterion, outcomes),
                )
                for criterion in contract.criteria
            ),
            overall=None,
            started_at=started_at,
            finished_at=finished_at,
            inputs_identity=inputs_fingerprint(plan.inputs),
            overall_successes=overall_successes,
            samples=sample_records,
            total_tokens=total_tokens,
            failure_attribution=_attribute_failures(outcomes),
            later_attempts=_later_attempts(outcomes),
            overall_undecided=overall_undecided,
            stop=_stop(outcomes),
        )
        raise defect

    results = []
    for criterion in contract.criteria:
        tally = tallies[criterion.name]
        bound, decision, power, both_ways = _judge(criterion, tally, plan.intent)
        results.append(
            CriterionResult(
                criterion=criterion,
                tally=tally,
                lower_bound=bound,
                decision=decision,
                standings=standings[criterion.name],
                power=power,
                both_ways=both_ways,
                judges=_judge_activity(criterion, outcomes),
            )
        )
    latency_evaluation = None
    if contract.latency is not None:
        latency_evaluation = evaluate_latency(
            contract.latency, passing_durations_ms, plan.samples, plan.intent
        )

    # The test's verdict composes the functional dimension (the judged
    # criteria) and the latency dimension (its constraints) by the
    # structural rule, over the dimensions the plan leaves enforced
    # (companion §12.3.2, §12.6).
    judged = [(r.name, r.verdict) for r in results if r.verdict is not None]
    constraints = (
        [(f"latency {e.bound.percentile}", e.verdict) for e in latency_evaluation.evaluations]
        if latency_evaluation is not None
        else []
    )
    overall = (
        compose_overall_verdict(judged, constraints, plan.advisory)
        if judged or constraints
        else None
    )

    return RunResult(
        service_name=contract.service_name or contract.contract_id,
        service_model=contract.service_model,
        contract_id=contract.contract_id,
        kind=plan.kind,
        plan=plan,
        criterion_results=tuple(results),
        overall=overall,
        started_at=started_at,
        latency=latency_evaluation,
        finished_at=finished_at,
        inputs_identity=inputs_fingerprint(plan.inputs),
        overall_successes=overall_successes,
        samples=sample_records,
        total_tokens=total_tokens,
        failure_attribution=_attribute_failures(outcomes),
        later_attempts=_later_attempts(outcomes),
        overall_undecided=overall_undecided,
    )
