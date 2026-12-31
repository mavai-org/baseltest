"""The pure per-sample unit: sample once, judge every criterion.

This is the map half of the sampling loop. :func:`_run_one_sample` is a pure
function of ``(contract, ordinal, inputs)`` and the injected service call, with
no side effect beyond that call: it accumulates nothing, reads no shared run
state, and returns a self-contained :class:`_SampleOutcome`. Its purity is what
leaves bounded-parallel execution unprecluded — the funnel in ``execute`` folds
the outcomes back together, order-independently.
"""

import time
from dataclasses import dataclass
from typing import Any

from baseltest.contract import (
    Criterion,
    DeliveryCause,
    EvaluationContext,
    InstrumentDefectError,
    Outcome,
    ServiceContract,
    ServiceDeliveryError,
    TrialDefectError,
    TrialEvaluation,
    TrialViews,
    evaluate_trial,
)
from baseltest.contract.reply import Reply

from ..defect import DefectDiagnosisError
from ..naming import bounded_excerpt
from .model import SampleRecord


@dataclass(frozen=True, slots=True)
class _SampleOutcome:
    """One sample's fully-computed result, before accumulation.

    The pure per-sample unit's output: everything the funnel needs to fold,
    and nothing shared. ``ordinal`` is the sample's position in the run — its
    sort key, distinct from the cycled input index — so the funnel can restore
    run order regardless of the order samples complete in.
    """

    ordinal: int
    input_index: int
    evaluations: tuple[tuple[str, TrialEvaluation], ...]
    trial_passed: bool
    duration_ms: int
    record: SampleRecord | None
    # Reported token usage for this sample's exchange, when the service
    # replied with a usage-bearing Reply; None for string responses.
    tokens: int | None = None
    # Requests the invocation made: one unless the service declares a retry
    # policy and an earlier attempt failed to deliver.
    attempts: int = 1
    # An instrument of the test could not be used as configured on this
    # sample: the run stops once the sample is recorded.
    defect: InstrumentDefectError | None = None

    @property
    def undecided(self) -> bool:
        """Whether no criterion failed this sample and one left it undecided."""
        return not self.trial_passed and not any(
            evaluation.failed for _name, evaluation in self.evaluations
        )


def _skipped_outcomes(criterion: Criterion, input_index: int) -> tuple[tuple[str, Outcome], ...]:
    """Every check applicable to this input, recorded skipped.

    Applicable checks only: another input's per-input expectation is not
    part of this trial at all, so an undelivered response skips exactly the
    checks a delivered one would have been judged against.
    """
    return tuple((p.name, Outcome.SKIPPED) for p in criterion.postconditions_for(input_index))


def _failed_delivery_record(
    contract: ServiceContract[Any],
    input_index: int,
    duration_ms: int,
    cause: DeliveryCause | None,
    attempts: int,
) -> SampleRecord:
    """The per-sample record of an undelivered response: no content, all skipped."""
    outcomes: list[tuple[str, Outcome]] = []
    for criterion in contract.criteria:
        outcomes.extend(_skipped_outcomes(criterion, input_index))
    return SampleRecord(
        input_index=input_index,
        postconditions=tuple(outcomes),
        execution_time_ms=duration_ms,
        content="",
        passed=False,
        delivery_cause=cause,
        attempts=attempts,
    )


def _failed_delivery_outcome(
    contract: ServiceContract[Any],
    ordinal: int,
    input_index: int,
    duration_ms: int,
    reason: str,
    cause: DeliveryCause | None,
    record_samples: bool,
    attempts: int = 1,
) -> _SampleOutcome:
    """An anticipated failed delivery as a sample outcome: every criterion
    counts it a failure with the delivery cause as its reason.

    The cause travels beside the reason rather than inside it. The reason
    is prose for a person — it names the endpoint, the provider, the
    elapsed deadline — and the artefact needs a bounded identity a
    consumer can group and count, which prose is not.
    """
    evaluations = tuple(
        (
            criterion.name,
            TrialEvaluation(
                passed=False,
                reason=reason,
                delivery_cause=cause,
                outcomes=_skipped_outcomes(criterion, input_index),
            ),
        )
        for criterion in contract.criteria
    )
    record = (
        _failed_delivery_record(contract, input_index, duration_ms, cause, attempts)
        if record_samples
        else None
    )
    return _SampleOutcome(
        ordinal=ordinal,
        input_index=input_index,
        evaluations=evaluations,
        trial_passed=False,
        duration_ms=duration_ms,
        record=record,
        attempts=attempts,
    )


def _run_one_sample(
    contract: ServiceContract[Any],
    ordinal: int,
    inputs: tuple[Any, ...],
    record_samples: bool,
) -> _SampleOutcome:
    """Sample once and judge every criterion — the pure per-sample unit.

    A pure function of ``(contract, ordinal, inputs)`` and the injected
    service call, with no side effect beyond that call: it accumulates
    nothing, reads no shared state, and returns everything the funnel needs.
    An anticipated failed delivery becomes a failed outcome; a genuine defect
    (a bug in the testing machinery) is diagnosed and re-raised to abort.

    The clock runs around the service's invocation alone. Nothing evaluated
    afterwards counts towards the sample's duration: no check, and no
    request a check makes to a judge, with its retries and waits.

    When a check reports that its instrument cannot be used as configured,
    the sample ends there: the criteria after that check's are not
    evaluated, and the outcome carries the defect for the loop to stop on.
    """
    input_index = ordinal % len(inputs)
    context = EvaluationContext(index=input_index, input=inputs[input_index])
    invoked_at = time.perf_counter()
    try:
        response = contract.invoke(context.input)
    except ServiceDeliveryError as failure:
        # An anticipated failed delivery: a failed sample, counted against
        # every criterion with the cause as its reason — the run completes to
        # a verdict, and the reason surfaces where every other failure reason
        # does. Other exceptions remain defects and abort.
        duration_ms = round((time.perf_counter() - invoked_at) * 1000)
        return _failed_delivery_outcome(
            contract,
            ordinal,
            context.index,
            duration_ms,
            str(failure),
            failure.cause,
            record_samples,
            failure.attempts,
        )
    duration_ms = round((time.perf_counter() - invoked_at) * 1000)
    # The usage-bearing reply seam: the text flows on exactly as a bare
    # string response; the token counts land on the sample outcome.
    tokens: int | None = None
    attempts = 1
    reply = response if isinstance(response, Reply) else None
    if isinstance(response, Reply):
        tokens = response.total_tokens
        attempts = response.attempts
        response = response.text
    views = TrialViews(response, contract.views)  # one cache per trial, all criteria
    evaluations: list[tuple[str, TrialEvaluation]] = []
    outcomes: list[tuple[str, Outcome]] = []
    failure_reasons: list[tuple[str, str]] = []
    trial_passed = True
    stopped_by: InstrumentDefectError | None = None
    for criterion in contract.criteria:
        try:
            evaluation = evaluate_trial(
                criterion, views, context, bound_assessment=contract.uses_bound_operands
            )
        except TrialDefectError as defect:
            # A defect (not a TransformError) escaped this trial's transform or
            # postcondition. It is not a countable outcome and not a sample:
            # rather than let a bare traceback unwind the run, enrich it with
            # the driving input's structural context and let it propagate for
            # the orchestration layer to contain at the configuration boundary.
            raise DefectDiagnosisError(
                view=defect.view,
                criterion=defect.criterion,
                postcondition=defect.postcondition,
                exception_type=type(defect.original).__name__,
                exception_text=str(defect.original),
                input_index=context.index,
                input_excerpt=bounded_excerpt(str(context.input)),
            ) from defect.original
        evaluations.append((criterion.name, evaluation))
        trial_passed = trial_passed and evaluation.passed
        outcomes.extend(evaluation.outcomes)
        if evaluation.failed and evaluation.reason:
            failure_reasons.append((criterion.name, evaluation.reason))
        if evaluation.defect is not None:
            stopped_by = evaluation.defect
            break
    record = (
        SampleRecord(
            input_index=context.index,
            postconditions=tuple(outcomes),
            execution_time_ms=duration_ms,
            content=response,
            attempts=attempts,
            input_tokens=reply.input_tokens if reply and attempts == 1 else None,
            output_tokens=reply.output_tokens if reply and attempts == 1 else None,
            criterion_passes=tuple((name, e.passed) for name, e in evaluations),
            passed=trial_passed,
            failure_reasons=tuple(failure_reasons),
            undecided=not trial_passed and not any(e.failed for _name, e in evaluations),
        )
        if record_samples
        else None
    )
    return _SampleOutcome(
        ordinal=ordinal,
        input_index=context.index,
        evaluations=tuple(evaluations),
        trial_passed=trial_passed,
        duration_ms=duration_ms,
        record=record,
        tokens=tokens,
        attempts=attempts,
        defect=stopped_by,
    )
