"""The run observation: what one configuration's run of samples observed.

Deliberately descriptive: rates, counts, and failure reasons — never a
bound, a threshold, or a verdict. It is the shared unit two descriptive
experiments both produce — an explore run emits one per grid configuration,
an optimize run one per iteration — so it lives here, below both, rather
than in either.
"""

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from baseltest.contract import CriterionTally, FailureKind, PostconditionStanding
from baseltest.engine import LatencyBlock, RunResult, SampleRecord, latency_block
from baseltest.engine.naming import bounded_excerpt, bounded_key, per_input_index
from baseltest.engine.run.choice_evidence import ChoiceCheck

_DELIVERY_FAILURE_CONDITION = "service delivery failed"


@dataclass(frozen=True, slots=True)
class FailureEntry:
    """One failure-distribution entry: a bounded condition identity and its count.

    Attributes:
        condition: The violating condition's bounded identity, as the
            contract declares it — never embedding input or response
            content. A per-input condition carries its input's position
            in the name (``… (input 2)``); the position also travels
            structurally in ``input_index``.
            On a delivery entry it is the delivery cause instead: nothing
            arrived, so there is no declared condition to name.
        kind: Whether these trials were evaluated or never delivered.
            ``None`` where the run cannot say — an author's own
            :class:`~baseltest.contract.ServiceDeliveryError` raised
            without a cause is a delivery failure whose cause is unstated,
            and unstated is what the artefact then says.
        count: Failed trials attributed to this entry — each failed
            trial to its first failing condition, so counts sum to the
            enclosing failure total.
        input_index: The driving input's position in the input list,
            when the condition is per-input.
        input_excerpt: A bounded excerpt of the driving input, for
            human orientation only.
    """

    condition: str
    count: int
    input_index: int | None = None
    input_excerpt: str | None = None
    kind: FailureKind | None = None


def _criterion_failures(tally: CriterionTally) -> tuple[FailureEntry, ...]:
    if not tally.occurrence_failures:
        return ()
    remaining = tally.failure_reasons.copy()
    entries = []
    for (check, index), count in sorted(tally.occurrence_failures.items()):
        remaining[check] -= count
        entries.append(FailureEntry(check, count, index, kind=FailureKind.EVALUATED))
    for reason, count in sorted(remaining.items()):
        if count:
            cause = tally.delivery_causes.get(reason)
            entries.append(
                FailureEntry(
                    str(cause) if cause is not None else bounded_key(reason),
                    count,
                    kind=FailureKind.DELIVERY if cause is not None else FailureKind.EVALUATED,
                )
            )
    return tuple(entries)


@dataclass(frozen=True, slots=True)
class CriterionStatistics:
    """One criterion's descriptive counts over a configuration's samples.

    ``standings`` is the criterion's descriptive per-(input, check) tally,
    stated in the artefact's binding ``standings:`` block; ``optional_slack``
    the criterion's declared optional-check failure budget, verbatim as
    authored (``None`` when undeclared — never ``"0"``). ``undecided``
    counts the trials on which a judge gave no verdict: they are neither
    passes nor fails."""

    passes: int
    fails: int
    standings: tuple[PostconditionStanding, ...] = ()
    failure_distribution: tuple[FailureEntry, ...] = ()
    optional_slack: str | None = None
    undecided: int = 0
    choice_checks: tuple[ChoiceCheck, ...] = ()

    @property
    def observed_rate(self) -> float:
        """The observed pass rate over every trial, undecided trials counted
        as not passed. A recorded criterion has at least one trial."""
        return self.passes / (self.passes + self.fails + self.undecided)


@dataclass(frozen=True, slots=True)
class RunObservation:
    """Everything one configuration's run observed — the descriptive record
    an explore configuration and an optimize iteration both carry.

    Attributes:
        contract_id: The observed contract's identity.
        generated_at: When this configuration's run finished, UTC.
        factors: The configuration's discriminating factor values — the
            grid keys that vary, with this point's resolved values, in
            canonical order. Empty when the grid has a single point; names
            the artefact's file.
        configuration: The full resolved configuration the point ran
            under, constants included — what the artefact's ``factors:``
            block records. Falls back to ``factors`` when empty.
        base_configuration: Whether this configuration is the one the
            sweep was built around — the authored base its siblings
            override. Stated in the artefact so a consumer never has to
            infer it; a balanced sweep offers nothing to infer from.
        configuration_name: The handle the author gave this configuration,
            or ``None``. A reader sees it beside the configuration in a
            report; nothing resolves by it, and it never reaches identity.
        samples_planned: The per-configuration sample count asked for.
        samples_executed: The samples actually run.
        successes: Trials on which every criterion passed.
        undecided: Trials no criterion failed and at least one left
            undecided: neither successes nor failures.
        failure_distribution: Failure entries in deterministic order,
            each failed trial attributed to its first failing condition;
            empty when every trial passed everything.
        criteria: Per-criterion descriptive counts, in declaration order.
        total_time_ms: Wall-clock duration of this configuration's run.
        latency: The gated aggregate-latency summary; ``None`` when no
            sample passed (or no per-sample records exist).
        samples: Per-sample records — the result projection's content.
    """

    contract_id: str
    generated_at: datetime
    factors: tuple[tuple[str, Any], ...]
    samples_planned: int
    samples_executed: int
    successes: int
    failure_distribution: tuple[FailureEntry, ...] = ()
    undecided: int = 0
    criteria: Mapping[str, CriterionStatistics] = field(default_factory=dict)
    total_time_ms: int = 0
    total_tokens: int = 0
    configuration: tuple[tuple[str, Any], ...] = ()
    base_configuration: bool = False
    configuration_name: str | None = None
    latency: LatencyBlock | None = None
    samples: tuple[SampleRecord, ...] = ()
    #: How each input the run drove presents itself, in input order. Stated
    #: for every input, not only for those that failed — a report that names
    #: one row and leaves the rest blank reads as missing data rather than as
    #: a fact about which inputs failed. Informational: identity remains the
    #: inputs fingerprint.
    inputs: tuple[str, ...] = ()
    service_name: str = ""
    service_model: str = "unnamed"

    @property
    def observed_rate(self) -> float:
        """The aggregate observed pass rate. A recorded observation executed
        at least one sample."""
        return self.successes / self.samples_executed

    @staticmethod
    def from_run_result(
        result: RunResult,
        factors: Mapping[str, Any] | None = None,
        configuration: Mapping[str, Any] | None = None,
        base_configuration: bool = False,
        configuration_name: str | None = None,
    ) -> "RunObservation":
        """Build one configuration's observation from its completed run."""
        criteria: dict[str, CriterionStatistics] = {}
        for criterion_result in result.criterion_results:
            tally = criterion_result.tally
            slack = criterion_result.criterion.optional_slack
            criteria[criterion_result.name] = CriterionStatistics(
                passes=tally.successes,
                fails=tally.trials - tally.successes - tally.undecided,
                undecided=tally.undecided,
                failure_distribution=_criterion_failures(tally),
                standings=criterion_result.standings,
                choice_checks=tuple(
                    check for j in criterion_result.judges for check in j.choice_checks
                ),
                optional_slack=slack.declared if slack is not None else None,
            )
        elapsed = (result.finished_at - result.started_at).total_seconds()
        return RunObservation(
            service_name=result.service_name,
            service_model=result.service_model,
            contract_id=result.contract_id,
            generated_at=result.finished_at,
            factors=tuple((factors or {}).items()),
            configuration=tuple((configuration or {}).items()),
            base_configuration=base_configuration,
            configuration_name=configuration_name,
            samples_planned=result.plan.samples,
            samples_executed=result.plan.samples,
            successes=result.overall_successes,
            undecided=result.overall_undecided,
            failure_distribution=_failure_entries(result),
            criteria=criteria,
            total_time_ms=round(elapsed * 1000),
            total_tokens=result.total_tokens,
            latency=latency_block(result.samples),
            # Bound assessments carry selected excerpts on their standings. The
            # optional raw-response projection would disclose the entire payload.
            samples=()
            if any(
                pc.bound_operand or (pc.judge is not None and pc.judge.choice_model is not None)
                for r in result.criterion_results
                for pc in r.criterion.postconditions
            )
            else result.samples,
            inputs=tuple(bounded_excerpt(str(value)) for value in result.plan.inputs),
        )


def _failure_entries(result: RunResult) -> tuple[FailureEntry, ...]:
    """First-failure attribution over the per-sample records.

    Each failed sample contributes one count, to the first postcondition
    that failed it (a delivery failure, which fails a sample with every
    postcondition skipped, is attributed to its own stable identity), so
    the entries' counts sum to the run's failure total. When the run
    recorded no samples, falls back to the per-criterion reason tallies —
    descriptive still, but per-criterion counts, not per-trial.
    """
    if result.samples:
        counts: Counter[tuple[str, int | None, FailureKind | None]] = Counter()
        bound_failures = {r.name: r.tally.occurrence_failures for r in result.criterion_results}
        for sample in result.samples:
            # A sample a judge left undecided did not pass and is not a
            # failure: there is nothing to attribute.
            if sample.passed or sample.undecided:
                continue
            # A failed delivery is identified by its stated cause, not by
            # the first check that did not hold — there is none, every
            # check having been skipped for want of anything to judge.
            if sample.delivery_cause is not None:
                counts[(str(sample.delivery_cause), None, FailureKind.DELIVERY)] += 1
                continue
            condition = next(
                (name for name, status in sample.postconditions if status == "failed"),
                _DELIVERY_FAILURE_CONDITION,
            )
            kind = (
                FailureKind.EVALUATED
                if condition != _DELIVERY_FAILURE_CONDITION
                # A delivery whose cause the raiser did not state: the kind
                # is knowable, the cause is not, and neither is guessed.
                else FailureKind.DELIVERY
            )
            input_index = per_input_index(condition)
            if any(
                (reason, sample.input_index) in bound_failures[name] and reason == condition
                for name, reason in sample.failure_reasons
            ):
                input_index = sample.input_index
            counts[(bounded_key(condition), input_index, kind)] += 1
        inputs = result.plan.inputs
        entries = [
            FailureEntry(
                condition=condition,
                count=count,
                input_index=input_index,
                input_excerpt=(
                    bounded_excerpt(str(inputs[input_index]))
                    if input_index is not None and input_index < len(inputs)
                    else None
                ),
                kind=kind,
            )
            for (condition, input_index, kind), count in counts.items()
        ]
    else:
        distribution: Counter[str] = Counter()
        causes: dict[str, str] = {}
        for criterion_result in result.criterion_results:
            distribution.update(criterion_result.tally.failure_reasons)
            causes.update(
                {
                    reason: str(cause)
                    for reason, cause in criterion_result.tally.delivery_causes.items()
                }
            )
        # Without per-sample records the reasons are all this path has, and
        # a delivery reason is an interpolated message — an endpoint, a
        # provider name, an elapsed deadline. The stated cause replaces it
        # as the entry's identity, which is what keeps this path inside the
        # area's key discipline rather than merely under its length bound.
        entries = [
            FailureEntry(
                condition=causes.get(reason) or bounded_key(reason),
                count=count,
                kind=FailureKind.DELIVERY if reason in causes else FailureKind.EVALUATED,
            )
            for reason, count in distribution.items()
        ]
    return tuple(
        sorted(
            entries,
            key=lambda entry: (
                entry.condition,
                entry.input_index if entry.input_index is not None else -1,
            ),
        )
    )
