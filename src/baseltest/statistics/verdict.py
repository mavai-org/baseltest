"""Verdicts: one criterion under its rule, and their composition (§1.4.6, §12.3.2).

A criterion is decided by the rule its threshold's origin and the test's
intent select:

- a **given** (normative) requirement by ``compliance/exact-binomial`` under
  verification — :func:`evaluate_compliance` — and by
  ``compliance/smoke-exact-binomial`` under smoke —
  :func:`evaluate_smoke_compliance`;
- a **baseline-derived** (empirical) bar by ``regression/fisher``, under
  either intent — :func:`evaluate_regression`.

Criteria compose by one structural rule — PASS if every verdict passes, FAIL
if any fails, INCONCLUSIVE otherwise — and the same rule composes the
functional dimension ``V_rate`` with the latency dimension ``V_latency`` into
the test's verdict ``V_test``. Every dimension is enforced unless the run
makes it advisory (§12.6): an advisory dimension is decided the same way and
reported, but ``V_test`` composes the enforced dimensions only. A FAIL or an
INCONCLUSIVE names what decided it. The Type-I envelopes are disclosed by
procedure direction: the sum of alpha over the compliance decisions (false
compliance) and over the regression decisions (false degradation signal).
A smoke-intent requirement enters neither: its alpha bounds a false FAIL,
and its PASS claims no compliance.

A criterion with trials a judge left undecided is decided twice by its own
rule, with those trials counted as failures and as passes —
:func:`decide_both_ways` — and is INCONCLUSIVE where the two disagree.
"""

from collections.abc import Iterable, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from enum import Enum, StrEnum
from typing import ClassVar

from scipy.stats import binom

from ._validation import validate_counts
from .compliance import (
    clopper_pearson_lower,
    minimum_feasible_samples,
    minimum_passing_count,
    smoke_required_pass,
)
from .regression import RegressionDerivation, derive_regression_cutoff
from .rules import DecisionRule


class Verdict(Enum):
    """The outcome of a criterion, a dimension, or a test."""

    PASS = "pass"
    FAIL = "fail"
    INCONCLUSIVE = "inconclusive"


def structural_composite(verdicts: Iterable[Verdict]) -> Verdict:
    """PASS if every verdict passes, FAIL if any fails, INCONCLUSIVE otherwise.

    Raises:
        ValueError: On no verdicts — there is nothing to compose.
    """
    collected = list(verdicts)
    if not collected:
        raise ValueError("a composite needs at least one verdict")
    if all(v is Verdict.PASS for v in collected):
        return Verdict.PASS
    if any(v is Verdict.FAIL for v in collected):
        return Verdict.FAIL
    return Verdict.INCONCLUSIVE


@dataclass(frozen=True, slots=True)
class ComplianceVerdict:
    """A criterion decided by ``compliance/exact-binomial``.

    Attributes:
        verdict: PASS iff ``K >= k_min``. FAIL means compliance was not
            demonstrated — including when no count can pass at this size
            (``pass_possible`` false), where the FAIL was certain before the
            run and carries no evidence about the service.
        successes: ``K``.
        trials: ``n``.
        requirement: ``p_req``.
        alpha: The one-sided level.
        minimum_passing: ``k_min``; ``None`` when no count can pass.
        false_compliance: ``P_{p_req}(K >= k_min)``, 0 when no count can pass.
        clopper_pearson_lower: The one-sided lower bound at ``1 - alpha``,
            reported beside the verdict; it decides nothing.
    """

    rule: ClassVar[DecisionRule] = DecisionRule.COMPLIANCE_EXACT_BINOMIAL

    verdict: Verdict
    successes: int
    trials: int
    requirement: float
    alpha: float
    minimum_passing: int | None
    false_compliance: float
    clopper_pearson_lower: float

    @property
    def pass_possible(self) -> bool:
        """Whether any outcome of this size could have passed."""
        return self.minimum_passing is not None

    @property
    def required_pass(self) -> int | None:
        """The count the verdict was decided by: ``k_min``."""
        return self.minimum_passing

    @property
    def observed_rate(self) -> float:
        """``K / n``, for context: it can sit above the requirement while
        compliance is not demonstrated."""
        return self.successes / self.trials


def evaluate_compliance(
    successes: int, trials: int, requirement: float, alpha: float
) -> ComplianceVerdict:
    """Decide a criterion against a given requirement.

    Raises:
        ValueError: On counts out of range, or a requirement or level
            outside ``(0, 1)``.
    """
    validate_counts(successes, trials)
    k_min = minimum_passing_count(requirement, trials, alpha)
    passed = k_min is not None and successes >= k_min
    return ComplianceVerdict(
        verdict=Verdict.PASS if passed else Verdict.FAIL,
        successes=successes,
        trials=trials,
        requirement=requirement,
        alpha=alpha,
        minimum_passing=k_min,
        false_compliance=0.0 if k_min is None else float(binom.sf(k_min - 1, trials, requirement)),
        clopper_pearson_lower=clopper_pearson_lower(successes, trials, alpha),
    )


@dataclass(frozen=True, slots=True)
class SmokeComplianceVerdict:
    """A criterion decided by ``compliance/smoke-exact-binomial`` (§5.7.3).

    The requirement under smoke intent, with the burden of proof reversed:
    the run is asked only whether there is evidence that the service falls
    short of it.

    Attributes:
        verdict: PASS iff ``K >= required_pass``: no evidence of
            non-compliance at this size, never evidence of compliance.
            FAIL is evidence, at level alpha, that the rate falls short.
        successes: ``K``.
        trials: ``n``.
        requirement: ``p_req``.
        alpha: The one-sided level.
        required_pass: One more than the largest failing count; 0 when no
            count of this size can FAIL.
        minimum_passing: ``k_min`` of ``compliance/exact-binomial`` at this
            size, the count that would demonstrate compliance; ``None``
            when none can. It decides nothing here.
        feasibility_minimum: ``N_min``, the smallest size at which
            compliance could be demonstrated at all.
        p_value: The lower tail ``P_{p_req}(K <= k)`` at the observed count.
        false_non_compliance: ``P_{p_req}(K < required_pass)``, the chance
            of a FAIL for a service exactly at its requirement.
        clopper_pearson_lower: The one-sided lower bound at ``1 - alpha``,
            reported beside the verdict; it decides nothing.
    """

    rule: ClassVar[DecisionRule] = DecisionRule.COMPLIANCE_SMOKE_EXACT_BINOMIAL

    verdict: Verdict
    successes: int
    trials: int
    requirement: float
    alpha: float
    required_pass: int
    minimum_passing: int | None
    feasibility_minimum: int
    p_value: float
    false_non_compliance: float
    clopper_pearson_lower: float

    @property
    def pass_possible(self) -> bool:
        """Whether this size could demonstrate compliance under verification."""
        return self.minimum_passing is not None

    @property
    def fail_possible(self) -> bool:
        """Whether any outcome of this size could have FAILed."""
        return self.required_pass > 0

    @property
    def observed_rate(self) -> float:
        """``K / n``, for context."""
        return self.successes / self.trials


def evaluate_smoke_compliance(
    successes: int, trials: int, requirement: float, alpha: float
) -> SmokeComplianceVerdict:
    """Decide a criterion against a given requirement under smoke intent.

    Raises:
        ValueError: On counts out of range, or a requirement or level
            outside ``(0, 1)``.
    """
    validate_counts(successes, trials)
    required = smoke_required_pass(requirement, trials, alpha)
    return SmokeComplianceVerdict(
        verdict=Verdict.PASS if successes >= required else Verdict.FAIL,
        successes=successes,
        trials=trials,
        requirement=requirement,
        alpha=alpha,
        required_pass=required,
        minimum_passing=minimum_passing_count(requirement, trials, alpha),
        feasibility_minimum=minimum_feasible_samples(requirement, alpha),
        p_value=float(binom.cdf(successes, trials, requirement)),
        false_non_compliance=float(binom.cdf(required - 1, trials, requirement)),
        clopper_pearson_lower=clopper_pearson_lower(successes, trials, alpha),
    )


@dataclass(frozen=True, slots=True)
class RegressionVerdict:
    """A criterion decided by ``regression/fisher``.

    Attributes:
        verdict: PASS iff ``K_t >= cutoff``.
        successes: ``K_t``.
        trials: ``n_t``.
        baseline_successes: ``K_b``.
        baseline_trials: ``n_b``.
        derivation: The cutoff and what the report discloses about it.
    """

    rule: ClassVar[DecisionRule] = DecisionRule.REGRESSION_FISHER

    verdict: Verdict
    successes: int
    trials: int
    baseline_successes: int
    baseline_trials: int
    derivation: RegressionDerivation

    @property
    def cutoff(self) -> int:
        """The binding decision artefact."""
        return self.derivation.cutoff

    @property
    def alpha(self) -> float:
        """The one-sided level."""
        return self.derivation.alpha

    @property
    def observed_rate(self) -> float:
        """``K_t / n_t``; it passes exactly when it reaches ``cutoff / n_t``."""
        return self.successes / self.trials


def evaluate_regression(
    successes: int,
    trials: int,
    baseline_successes: int,
    baseline_trials: int,
    alpha: float,
) -> RegressionVerdict:
    """Decide a criterion against its baseline.

    The design rule that a test may not exceed its baseline is judged
    before the run (``rules.check_test_size``), not here.

    Raises:
        ValueError: On counts out of range or a level outside ``(0, 1)``.
    """
    validate_counts(successes, trials)
    derivation = derive_regression_cutoff(baseline_successes, baseline_trials, trials, alpha)
    return RegressionVerdict(
        verdict=Verdict.PASS if successes >= derivation.cutoff else Verdict.FAIL,
        successes=successes,
        trials=trials,
        baseline_successes=baseline_successes,
        baseline_trials=baseline_trials,
        derivation=derivation,
    )


@dataclass(frozen=True, slots=True)
class ObservationalVerdict:
    """A zero-failures criterion, decided by observation (§1.4.5).

    No rate is estimated and no rule decides it: PASS iff no trial failed,
    FAIL on any failed trial, INCONCLUSIVE only with no trials. A PASS says
    exactly that no failure was observed in ``trials`` trials and entails no
    bound on the true rate; a FAIL is conclusive. It carries no alpha and
    enters neither Type-I envelope.

    Attributes:
        verdict: The observation's outcome.
        successes: Trials the criterion passed.
        trials: Trials observed.
    """

    verdict: Verdict
    successes: int
    trials: int

    @property
    def failures(self) -> int:
        """Trials the criterion failed."""
        return self.trials - self.successes


def evaluate_observational(successes: int, trials: int) -> ObservationalVerdict:
    """Decide a zero-failures criterion: PASS iff every trial passed.

    Raises:
        ValueError: On counts out of range.
    """
    if trials == 0:
        if successes != 0:
            raise ValueError(f"successes must be 0 with no trials, got {successes}")
        return ObservationalVerdict(verdict=Verdict.INCONCLUSIVE, successes=0, trials=0)
    validate_counts(successes, trials)
    passed = successes == trials
    return ObservationalVerdict(
        verdict=Verdict.PASS if passed else Verdict.FAIL, successes=successes, trials=trials
    )


CriterionDecision = (
    ComplianceVerdict | SmokeComplianceVerdict | RegressionVerdict | ObservationalVerdict
)
"""One criterion's decision: under its rule, or — for a zero-failures
criterion — by observation."""


class InconclusiveCause(StrEnum):
    """Why a criterion is INCONCLUSIVE, where the cause is a named one.

    ``DECIDED_BY_JUDGE_FAILURES``: the criterion's rule gave different
    results with the undecided trials counted as failures and as passes.
    """

    DECIDED_BY_JUDGE_FAILURES = "decided-by-judge-failures"


@dataclass(frozen=True, slots=True)
class BothWaysVerdict:
    """A criterion with undecided trials, decided at its two extremes.

    A trial on which a judge gave no verdict is evidence about the judge,
    never about the service: it is neither a pass nor a fail. The
    criterion's own rule, unchanged, is therefore applied twice — least
    favourably to the service, with the undecided trials counted as
    failures, and most favourably, with them counted as passes. Where the
    two agree, that is the verdict; where they disagree, the undecided
    trials decide it and the criterion is INCONCLUSIVE.

    Against a baseline with undecided trials of its own the two extremes
    cover both sides: least favourably the baseline's undecided count as
    passes and the test's as failures, most favourably the reverse. The
    regression rule only becomes more favourable to the service as test
    passes rise or baseline passes fall, so every other assignment lies
    between the two.

    Attributes:
        undecided_as_fails: The decision least favourable to the service.
        undecided_as_passes: The decision most favourable to it.
    """

    undecided_as_fails: CriterionDecision
    undecided_as_passes: CriterionDecision

    @property
    def agree(self) -> bool:
        """Whether the two extremes reach the same verdict."""
        return self.undecided_as_fails.verdict is self.undecided_as_passes.verdict

    @property
    def verdict(self) -> Verdict:
        """The common verdict, or INCONCLUSIVE where the extremes disagree."""
        return self.undecided_as_fails.verdict if self.agree else Verdict.INCONCLUSIVE

    @property
    def cause(self) -> InconclusiveCause | None:
        """Why the verdict is INCONCLUSIVE, when the undecided trials made it so."""
        return None if self.agree else InconclusiveCause.DECIDED_BY_JUDGE_FAILURES


def decide_both_ways(
    undecided_as_fails: CriterionDecision, undecided_as_passes: CriterionDecision
) -> BothWaysVerdict:
    """Compose one criterion's two extreme decisions into its verdict.

    Raises:
        ValueError: When the two decisions are not of one rule: the rule
            runs twice, it is never exchanged for another.
    """
    if type(undecided_as_fails) is not type(undecided_as_passes):
        raise ValueError(
            "the two extremes of one criterion are decided by one rule, got "
            f"{type(undecided_as_fails).__name__} and {type(undecided_as_passes).__name__}"
        )
    return BothWaysVerdict(
        undecided_as_fails=undecided_as_fails, undecided_as_passes=undecided_as_passes
    )


class Direction(StrEnum):
    """The error event a decision's alpha bounds, for the envelopes (§1.4.6)."""

    COMPLIANCE = "COMPLIANCE"
    """A false claim of compliance: compliance criteria and enforced
    explicit latency requirements."""

    REGRESSION = "REGRESSION"
    """A false degradation signal: regression criteria and enforced
    baseline-derived latency constraints."""


def direction_of(rule: DecisionRule) -> Direction | None:
    """The direction whose envelope a rule's decisions enter; ``None`` for
    the smoke-intent rules, whose alpha bounds a false FAIL and whose PASS
    claims no compliance, so they enter neither envelope."""
    if rule in (
        DecisionRule.COMPLIANCE_EXACT_BINOMIAL,
        DecisionRule.LATENCY_COMPLIANCE_EXACT_BINOMIAL,
    ):
        return Direction.COMPLIANCE
    if rule in (
        DecisionRule.REGRESSION_FISHER,
        DecisionRule.LATENCY_PRECEDENCE,
    ):
        return Direction.REGRESSION
    return None


@dataclass(frozen=True, slots=True)
class Envelopes:
    """The union-bound Type-I envelopes, split by direction.

    Each is ``None`` when the test makes no decision of that direction.
    """

    false_compliance: float | None
    false_degradation_signal: float | None


def type_one_envelopes(decisions: Iterable[tuple[DecisionRule, float]]) -> Envelopes:
    """Sum each direction's alphas over the ``(rule, alpha)`` decisions made."""
    sums: dict[Direction, float] = {}
    for rule, alpha in decisions:
        direction = direction_of(rule)
        if direction is not None:
            sums[direction] = sums.get(direction, 0.0) + alpha
    return Envelopes(
        false_compliance=sums.get(Direction.COMPLIANCE),
        false_degradation_signal=sums.get(Direction.REGRESSION),
    )


class TriggerKind(StrEnum):
    """What decided a test's FAIL or INCONCLUSIVE."""

    CRITERION = "criterion"
    LATENCY = "latency"


@dataclass(frozen=True, slots=True)
class Trigger:
    """One functional criterion or enforced latency constraint that decided the test."""

    kind: TriggerKind
    id: str


class Dimension(StrEnum):
    """A dimension of a probabilistic test (§12.3.2)."""

    FUNCTIONAL = "functional"
    """``V_rate``: the composite of the functional criteria."""

    LATENCY = "latency"
    """``V_latency``: the composite of the latency constraints."""


class EnforcementMode(StrEnum):
    """Whether a dimension's verdict binds the test (§12.6)."""

    ENFORCED = "enforced"
    """The default: the dimension's verdict enters ``V_test``."""

    ADVISORY = "advisory"
    """Made so by the run: decided and reported, never entering ``V_test``
    or either Type-I envelope."""


def enforcement_mode(dimension: Dimension, advisory: AbstractSet[Dimension]) -> EnforcementMode:
    """The mode the run's advisory setting gives a dimension."""
    return EnforcementMode.ADVISORY if dimension in advisory else EnforcementMode.ENFORCED


@dataclass(frozen=True, slots=True)
class OverallVerdict:
    """The test's verdict ``V_test`` and the two dimensions it composes.

    Attributes:
        rate_verdict: ``V_rate``, the composite of the functional criteria;
            ``None`` for a test with none.
        latency_verdict: ``V_latency``, the composite of the latency
            constraints, each decided by its rule; ``None`` for a test that
            asserts none.
        functional_mode: The functional dimension's mode; ``None`` when the
            test carries no functional criterion.
        latency_mode: The latency dimension's mode; ``None`` when the test
            asserts no latency constraint.
        verdict: ``V_test``, the composite of the enforced dimensions;
            PASS when no dimension is enforced.
        triggering: For a FAIL or an INCONCLUSIVE, the criteria and
            constraints of the enforced dimensions whose verdict is the
            test's, criteria first.
    """

    rate_verdict: Verdict | None
    latency_verdict: Verdict | None
    functional_mode: EnforcementMode | None
    latency_mode: EnforcementMode | None
    verdict: Verdict
    triggering: tuple[Trigger, ...]

    @property
    def enforced_dimensions(self) -> tuple[Dimension, ...]:
        """The dimensions present and enforced: those that bound ``V_test``."""
        return tuple(
            dimension
            for dimension, mode in (
                (Dimension.FUNCTIONAL, self.functional_mode),
                (Dimension.LATENCY, self.latency_mode),
            )
            if mode is EnforcementMode.ENFORCED
        )


def compose_overall_verdict(
    criteria: Sequence[tuple[str, Verdict]],
    latency: Sequence[tuple[str, Verdict]] = (),
    advisory: AbstractSet[Dimension] = frozenset(),
) -> OverallVerdict:
    """Compose ``V_test`` from ``(id, verdict)`` pairs of the functional criteria
    and of the latency constraints, over the dimensions ``advisory`` leaves
    enforced.

    Each dimension present is composed whatever its mode and reported;
    only an enforced one enters ``V_test``, which is PASS — the composite
    over no verdict — when none is enforced.

    Raises:
        ValueError: When there is neither a criterion nor a latency
            constraint to compose.
    """
    if not criteria and not latency:
        raise ValueError("a test verdict needs a criterion or a latency constraint")
    dimensions = (
        (Dimension.FUNCTIONAL, TriggerKind.CRITERION, criteria),
        (Dimension.LATENCY, TriggerKind.LATENCY, latency),
    )
    composites = {
        dimension: structural_composite(v for _, v in pairs) if pairs else None
        for dimension, _, pairs in dimensions
    }
    modes = {
        dimension: enforcement_mode(dimension, advisory) if pairs else None
        for dimension, _, pairs in dimensions
    }
    binding = [
        (kind, pairs)
        for dimension, kind, pairs in dimensions
        if modes[dimension] is EnforcementMode.ENFORCED
    ]
    overall = (
        structural_composite(v for _, pairs in binding for _, v in pairs)
        if binding
        else Verdict.PASS
    )
    triggering: tuple[Trigger, ...] = ()
    if overall is not Verdict.PASS:
        triggering = tuple(
            Trigger(kind, name) for kind, pairs in binding for name, v in pairs if v is overall
        )
    return OverallVerdict(
        rate_verdict=composites[Dimension.FUNCTIONAL],
        latency_verdict=composites[Dimension.LATENCY],
        functional_mode=modes[Dimension.FUNCTIONAL],
        latency_mode=modes[Dimension.LATENCY],
        verdict=overall,
        triggering=triggering,
    )
