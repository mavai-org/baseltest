"""The run's value model: how a contract is sampled, and what a run produces.

Pure data — the nouns the sampling loop reads and writes, plus the run
vocabulary (kind and intent). Nothing here executes a run or judges an
outcome; those behaviours live in sibling modules that import these types.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum, StrEnum
from typing import TYPE_CHECKING, Any

from baseltest.contract import (
    Criterion,
    CriterionTally,
    DeliveryCause,
    FailureKind,
    Outcome,
    PostconditionStanding,
)
from baseltest.statistics import (
    BothWaysVerdict,
    ConfigurationError,
    CriterionDecision,
    DecisionRule,
    Dimension,
    EnforcementMode,
    Envelopes,
    InconclusiveCause,
    ObservationalVerdict,
    OverallVerdict,
    Verdict,
    enforcement_mode,
    type_one_envelopes,
)
from baseltest.statistics import (
    Intent as Intent,
)

if TYPE_CHECKING:
    from ..latency import LatencyEvaluation
    from .choice_evidence import ChoiceCheck


class RunKind(Enum):
    """The run mode, chosen at invocation: the family's verb-carries-the-posture rule."""

    TEST = "test"
    MEASURE = "measure"
    EXPLORE = "explore"
    OPTIMIZE = "optimize"


@dataclass(frozen=True, slots=True)
class RunPlan:
    """How a contract is to be sampled.

    Attributes:
        samples: Total number of invocations.
        inputs: The fixed, finite input list; invocations cycle through it.
        kind: The run mode, chosen at invocation.
        intent: Verification (a requirement must be demonstrated, and an
            infeasible design is refused) or smoke (a requirement FAILs only
            on evidence of falling short).
        advisory: The dimensions the run makes advisory: decided and
            reported, never failing the test (§12.6). Empty, the default,
            every assertion is enforced.
    """

    samples: int
    inputs: tuple[Any, ...]
    kind: RunKind = RunKind.TEST
    intent: Intent = Intent.VERIFICATION
    advisory: frozenset[Dimension] = frozenset()

    def __post_init__(self) -> None:
        if self.samples <= 0:
            raise ValueError(f"samples must be positive, got {self.samples}")
        if not self.inputs:
            raise ValueError("inputs must be non-empty")


@dataclass(frozen=True, slots=True)
class RefusedPart:
    """One part of a configuration refused before any sample runs.

    Attributes:
        code: The configuration error.
        subject: What the part is: a criterion's name, or a latency
            constraint's percentile label (``latency p95``).
        planned_samples: The test's planned sample size.
        limit: For ``TEST_LARGER_THAN_BASELINE``, the baseline run's sample
            size; for ``COMPLIANCE_INFEASIBLE``, the smallest size at which
            a pass is possible.
        requirement: For ``COMPLIANCE_INFEASIBLE``, the requirement the
            design cannot demonstrate.
    """

    code: ConfigurationError
    subject: str
    planned_samples: int
    limit: int
    requirement: float | None = None


Decision = CriterionDecision
"""A judged criterion's decision: under its rule, or — for a zero-failures
criterion — by observation."""


@dataclass(frozen=True, slots=True)
class JudgeError:
    """One judge request that produced no usable judgement.

    Attributes:
        trial: The trial's position in the run, from zero.
        message: What went wrong, for a reader.
        status: The HTTP status, where the provider answered with one.
    """

    trial: int
    message: str
    status: int | None = None


@dataclass(frozen=True, slots=True)
class JudgeFailedTrial:
    """One trial a judge failed, with the reasoning it gave.

    A failed judged trial is the observation "the judge said fail": the
    service failed, or the judge erred. The reasoning lets a reader see
    which.

    Attributes:
        trial: The trial's position in the run, from zero.
        input_index: Position of the driving input in the plan's input list.
        reasoning: The judge's stated reasoning.
    """

    trial: int
    input_index: int
    reasoning: str


@dataclass(frozen=True, slots=True)
class JudgeActivity:
    """What one judge did within one criterion over a run.

    The five counts cover every trial of the criterion that one of this
    judge's checks applied to: ``passed + failed`` are the trials it
    decided, ``cannot_judge + undelivered`` those it left undecided, and
    ``skipped`` those it was not asked about — so its pass fraction is seen
    to be over the trials it was asked.

    Attributes:
        name: The judge's name, as the contract names it.
        fingerprint: The judge's identity over what determines a
            judgement's content: the value of the run's covariate for this
            judge, and the fingerprint the judge's own contracts record.
        passed: Trials on which it answered pass.
        failed: Trials on which it answered fail.
        cannot_judge: Trials on which it answered that it cannot judge.
        undelivered: Trials on which no usable judgement arrived, after
            any declared retries.
        skipped: Trials on which it was not asked: the trial had already
            definitely failed, or the service delivered nothing to judge.
        retries: Requests beyond the first that its declared retry policy
            used, in all; ``None`` where the judge declares no retry.
        undelivered_by_cause: The undelivered count by delivery cause, for
            the judgements whose cause the delivery vocabulary names.
        errors: The first failed judge requests, in trial order, capped.
        errors_elided: How many more there were beyond the cap.
        failed_trials: The first trials it failed, in trial order, capped.
        failed_elided: How many more there were beyond the cap.
    """

    name: str
    fingerprint: str
    passed: int = 0
    failed: int = 0
    cannot_judge: int = 0
    undelivered: int = 0
    skipped: int = 0
    retries: int | None = None
    undelivered_by_cause: tuple[tuple[str, int], ...] = ()
    errors: tuple[JudgeError, ...] = ()
    errors_elided: int = 0
    failed_trials: tuple[JudgeFailedTrial, ...] = ()
    failed_elided: int = 0
    choice_checks: tuple["ChoiceCheck", ...] = ()

    @property
    def undecided(self) -> int:
        """Trials on which this judge gave no verdict."""
        return self.cannot_judge + self.undelivered


class StopReason(StrEnum):
    """Why a run ended before its plan was complete."""

    JUDGE_DEFECT = "JUDGE_DEFECT"


@dataclass(frozen=True, slots=True)
class RunStop:
    """A run stopped before its plan was complete, and why.

    A stopped run has no verdict: the stop is a fault in the test's own
    machinery, never INCONCLUSIVE and never a failure of the service.

    Attributes:
        reason: The kind of stop.
        instrument: The name of the instrument that could not be used.
        detail: What refused it, for a reader: the instrument, the status
            and the provider's own message.
        samples_executed: The samples the run had taken when it stopped,
            the one it stopped on included.
    """

    reason: StopReason
    instrument: str
    detail: str
    samples_executed: int


@dataclass(frozen=True, slots=True)
class PowerDisclosure:
    """What a regression criterion's design can detect (§5.6, §10.2).

    Attributes:
        minimum_detectable_degradation: The smallest drop from the baseline
            rate detected with 80% power — it inverts the *design* power
            (baseline and test both yet to be drawn); ``None`` when no drop
            is detectable at that power.
        design_alternative_rate: The declared rate at which the test is to
            reach its target power, when the criterion declares one.
        design_power: The power at that rate with the baseline and the test
            both yet to be drawn, the baseline at its observed rate.
        resolved_power: The power at that rate of this test, resolved
            against the observed baseline, whose cutoff is fixed. The two
            powers answer different questions and are named apart.
    """

    minimum_detectable_degradation: float | None
    design_alternative_rate: float | None = None
    design_power: float | None = None
    resolved_power: float | None = None


@dataclass(frozen=True, slots=True)
class CriterionResult:
    """One criterion's outcome over the whole run.

    A judged criterion carries its decision under its rule; a criterion
    without a bar is characterised only -- its ``decision`` is ``None`` and
    its rate is reported without judgement. ``lower_bound`` is the Wilson
    lower bound, a descriptive interval that decides nothing.

    ``standings`` is the criterion's descriptive per-postcondition tally —
    per ``(input, check)``, the passed/failed/skipped counts over the run —
    triage data carrying no interval, threshold, or verdict of its own.

    With trials a judge left undecided — in this run or in the baseline —
    the criterion's rule is applied twice, and ``both_ways`` carries the two
    decisions. ``decision`` is then the one least favourable to the service
    (the undecided trials counted as failures), and the criterion's verdict
    is ``both_ways``'s: INCONCLUSIVE where the two disagree. ``judges`` is
    what each judge the criterion names did, in the order first named.
    """

    criterion: Criterion
    tally: CriterionTally
    lower_bound: float | None
    decision: Decision | None
    standings: tuple[PostconditionStanding, ...] = ()
    power: PowerDisclosure | None = None
    both_ways: BothWaysVerdict | None = None
    judges: tuple[JudgeActivity, ...] = ()

    @property
    def verdict(self) -> Verdict | None:
        """The criterion's verdict; ``None`` when it is characterised only."""
        if self.both_ways is not None:
            return self.both_ways.verdict
        return self.decision.verdict if self.decision is not None else None

    @property
    def inconclusive_cause(self) -> InconclusiveCause | None:
        """Why the criterion is INCONCLUSIVE, when undecided trials made it so."""
        return self.both_ways.cause if self.both_ways is not None else None

    @property
    def name(self) -> str:
        """The criterion's name."""
        return self.criterion.name


@dataclass(frozen=True, slots=True)
class SampleRecord:
    """One sample's full observation — the result projection's raw material.

    Attributes:
        input_index: Position of the driving input in the plan's input
            list (the index, not the value — the developer has the list).
        postconditions: ``(name, status)`` pairs across every criterion's
            postconditions, in evaluation order, with the three-valued
            :class:`~baseltest.contract.Outcome` status.
        execution_time_ms: Wall-clock duration of the service invocation
            only — evaluation and bookkeeping are excluded.
        content: The service's response, verbatim.
        passed: Whether every criterion passed this sample.
        failure_reasons: ``(criterion name, reason)`` pairs for the
            criteria this sample failed with a stated reason — the raw
            material of failure exemplars.
        delivery_cause: Why this sample's delivery failed, when it did.
            ``None`` on a delivered sample, whether it passed or failed —
            the field distinguishes *no response to judge* from *a
            response that was judged*, which is the one thing an empty
            ``content`` and an all-skipped outcome list cannot say on
            their own: a service may legitimately answer with nothing.
        undecided: No criterion failed this sample and at least one was
            left undecided by a judge: the sample did not pass, and it is
            not a failure either.
    """

    input_index: int
    postconditions: tuple[tuple[str, Outcome], ...]
    execution_time_ms: int
    content: str
    passed: bool
    failure_reasons: tuple[tuple[str, str], ...] = ()
    delivery_cause: DeliveryCause | None = None
    undecided: bool = False
    attempts: int = 1
    input_tokens: int | None = None
    output_tokens: int | None = None
    criterion_passes: tuple[tuple[str, bool], ...] = ()


@dataclass(frozen=True, slots=True)
class FailureAttribution:
    """One bounded failure identity and the trials attributed to it.

    Run-level and per *trial*, not per criterion: each failed trial counts
    once, against the first check that did not hold — or, where nothing was
    delivered, against the delivery cause. Summing per-criterion tallies
    instead would count a trial once per criterion it failed, which for an
    undelivered trial (it fails every criterion) multiplies one incident by
    the width of the contract.

    Computed for every run, including those that keep no per-sample
    records: a test run states its attribution without carrying payloads.
    """

    condition: str
    count: int
    kind: FailureKind


@dataclass(frozen=True, slots=True)
class RunResult:
    """Everything a run produced; consumers render or persist, never recompute.

    Attributes:
        contract_id: The contract's identity.
        kind: The run kind executed.
        plan: The plan the run executed under.
        criterion_results: Per-criterion outcomes, in declaration order.
        overall: The test's verdict ``V_test`` with the two dimensions it
            composes and what triggered a FAIL or an INCONCLUSIVE; ``None``
            for a run with nothing judged (an observation renders no
            verdict).
        started_at: Run start, UTC.
        finished_at: Run end, UTC.
        inputs_identity: Fingerprint of the input list (order-insensitive).
        samples: Per-sample records, present only when the run was asked
            to record them (explorations and measures do; tests don't
            carry per-sample payloads).
        latency: The latency dimension's outcome, when the contract
            asserts a latency bar; composed with the functional dimension
            into ``overall``.
        overall_undecided: Samples no criterion failed and at least one
            left undecided: neither successes nor failures.
        stop: Why the run ended before its plan was complete, when it did.
            A stopped run decides nothing: its criteria carry their counts
            so far and no decision, and ``overall`` is ``None``.
    """

    contract_id: str
    kind: RunKind
    plan: RunPlan
    criterion_results: tuple[CriterionResult, ...]
    overall: OverallVerdict | None
    started_at: datetime
    finished_at: datetime
    inputs_identity: str
    overall_successes: int = 0
    samples: tuple[SampleRecord, ...] = ()
    # Reported token usage summed over the run's samples; 0 when no
    # service reply carried usage (cost blocks then state no tokens).
    total_tokens: int = 0
    # Per-trial first-failure attribution over the whole run, in a
    # deterministic order; empty when every trial passed.
    failure_attribution: tuple[FailureAttribution, ...] = ()
    # Trials that needed more than one request under the service's declared
    # retry policy: (attempts, trials) pairs, ascending; empty when every
    # trial was answered, or failed, on its first request.
    later_attempts: tuple[tuple[int, int], ...] = ()
    latency: "LatencyEvaluation | None" = None
    overall_undecided: int = 0
    stop: RunStop | None = None
    service_name: str = ""
    service_model: str = "unnamed"

    @property
    def functional_enforcement(self) -> EnforcementMode:
        """The functional disposition, including when an instrument stops the run."""
        return enforcement_mode(Dimension.FUNCTIONAL, self.plan.advisory)

    @property
    def samples_executed(self) -> int:
        """The samples the run took: the plan's, unless the run stopped early."""
        return self.stop.samples_executed if self.stop is not None else self.plan.samples

    @property
    def overall_failures(self) -> int:
        """Samples at least one criterion definitely failed."""
        return self.samples_executed - self.overall_successes - self.overall_undecided

    @property
    def composite(self) -> Verdict | None:
        """The test's verdict ``V_test``; ``None`` for an observation."""
        return self.overall.verdict if self.overall is not None else None

    @property
    def envelopes(self) -> Envelopes:
        """The Type-I envelopes over every binding decision the run made, by
        direction: those of the enforced dimensions only (§1.4.6, §12.6)."""
        decisions: list[tuple[DecisionRule, float]] = []
        if Dimension.FUNCTIONAL not in self.plan.advisory:
            decisions.extend(
                (r.decision.rule, r.decision.alpha)
                for r in self.criterion_results
                # An observation has no rule and no alpha: it enters neither
                # envelope (§1.4.6).
                if r.decision is not None and not isinstance(r.decision, ObservationalVerdict)
            )
        if self.latency is not None and Dimension.LATENCY not in self.plan.advisory:
            decisions.extend(
                (e.judgement.rule, e.judgement.alpha) for e in self.latency.evaluations
            )
        return type_one_envelopes(decisions)

    @property
    def observed_rate(self) -> float:
        """The run's overall observed pass rate — samples that met every
        criterion, over the planned sample count (always positive)."""
        return self.overall_successes / self.plan.samples

    @property
    def thresholded_results(self) -> tuple[CriterionResult, ...]:
        """Results for the criteria that received verdicts."""
        return tuple(r for r in self.criterion_results if r.verdict is not None)

    @property
    def characterised_results(self) -> tuple[CriterionResult, ...]:
        """Results for the criteria that are characterised, never judged."""
        return tuple(r for r in self.criterion_results if r.verdict is None)
