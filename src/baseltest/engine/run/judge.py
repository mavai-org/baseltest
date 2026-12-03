"""Judgement: a criterion's tally becomes a decision under its rule."""

from baseltest.contract import Criterion, CriterionTally
from baseltest.statistics import (
    MDD_POWER,
    BothWaysVerdict,
    Intent,
    decide_both_ways,
    design_power,
    evaluate_compliance,
    evaluate_observational,
    evaluate_regression,
    evaluate_smoke_compliance,
    minimum_detectable_degradation,
    resolved_power,
    wilson_lower_bound,
)

from .model import Decision, PowerDisclosure


def _judge(
    criterion: Criterion, tally: CriterionTally, intent: Intent
) -> tuple[float | None, Decision | None, PowerDisclosure | None, BothWaysVerdict | None]:
    """A judged criterion's descriptive bound, decision, power disclosure and,
    with undecided trials, its two extreme decisions.

    A declared requirement is decided by the rule the run's intent selects:
    ``compliance/exact-binomial`` under verification, and
    ``compliance/smoke-exact-binomial`` under smoke, which FAILs only on
    evidence that the service falls short (§5.7.3). A baseline is decided by
    ``regression/fisher`` under either, its cutoff derived at this run's own
    size. The Wilson lower bound is descriptive context in both — it decides
    nothing. A criterion with no bar is characterised only: every element is
    ``None``. A zero-failures criterion is decided by observation — no
    bound, no rule, no power — and is INCONCLUSIVE only with no trials.

    Trials a judge left undecided are neither passes nor failures. The same
    rule is then applied twice — the undecided trials counted as failures,
    and counted as passes — and against a baseline that holds undecided
    trials of its own, at the two extremes over both sides. The decision
    returned is the one least favourable to the service; the fourth element
    carries both, and with them the criterion's verdict. It is ``None``
    when no trial on either side is undecided: the two would coincide.
    """
    passed, trials, undecided = tally.successes, tally.trials, tally.undecided
    if criterion.zero_failures:
        observed = evaluate_observational(passed, trials)
        if not undecided:
            return None, observed, None, None
        both = decide_both_ways(observed, evaluate_observational(passed + undecided, trials))
        return None, observed, None, both
    if not criterion.is_judged or trials == 0:
        return None, None, None, None
    bound = wilson_lower_bound(passed, trials, criterion.confidence)
    if criterion.threshold is not None:
        decide = evaluate_smoke_compliance if intent is Intent.SMOKE else evaluate_compliance
        compliance = decide(passed, trials, criterion.threshold, criterion.alpha)
        if not undecided:
            return bound, compliance, None, None
        most_favourable = decide(passed + undecided, trials, criterion.threshold, criterion.alpha)
        return bound, compliance, None, decide_both_ways(compliance, most_favourable)
    baseline = criterion.baseline
    assert baseline is not None  # is_judged, and no threshold
    power = _power_disclosure(criterion, trials)
    if not undecided and not baseline.undecided:
        regression = evaluate_regression(
            passed, trials, baseline.successes, baseline.trials, criterion.alpha
        )
        return bound, regression, power, None
    # Least favourable to the service: the baseline's undecided trials
    # counted as passes, this run's as failures. Most favourable: the reverse.
    least_favourable = evaluate_regression(
        passed,
        trials,
        baseline.successes + baseline.undecided,
        baseline.trials,
        criterion.alpha,
    )
    favourable = evaluate_regression(
        passed + undecided, trials, baseline.successes, baseline.trials, criterion.alpha
    )
    return bound, least_favourable, power, decide_both_ways(least_favourable, favourable)


def _power_disclosure(criterion: Criterion, test_samples: int) -> PowerDisclosure:
    """What the regression design can detect: the minimum detectable
    degradation always, and the two powers at a declared design alternative."""
    baseline = criterion.baseline
    assert baseline is not None
    rate = criterion.design_alternative_rate
    mdd = minimum_detectable_degradation(
        baseline.trials, test_samples, criterion.alpha, baseline.rate, MDD_POWER
    )
    if rate is None:
        return PowerDisclosure(minimum_detectable_degradation=mdd)
    return PowerDisclosure(
        minimum_detectable_degradation=mdd,
        design_alternative_rate=rate,
        design_power=design_power(
            baseline.trials, test_samples, criterion.alpha, baseline.rate, rate
        ),
        resolved_power=resolved_power(
            baseline.successes, baseline.trials, test_samples, criterion.alpha, rate
        ),
    )
