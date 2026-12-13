"""The family's judged-criterion cases, through this package's own paths.

The cases are published by mavai-R and vendored beside this file. Each kind
is run through the code a real run uses, never a restatement of the rule in
the test:

- ``verdict``: the engine's decision of one criterion from its tally;
- ``trial-result``: the evaluation of one trial's checks in declared order;
- ``matching``: the resolution of a stored baseline for a run.
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from baseltest.baseline import (
    BaselineRecord,
    CriterionCharacterisation,
    resolve_baseline,
    write_baseline,
)
from baseltest.contract import (
    BaselineCount,
    Criterion,
    CriterionTally,
    EvaluationContext,
    JudgeReference,
    OptionalSlack,
    Postcondition,
    PostconditionResult,
    TrialViews,
    contains,
    evaluate_trial,
)
from baseltest.engine import ObservationalVerdict, RegressionVerdict
from baseltest.engine.run.judge import _judge
from baseltest.statistics import Intent

CASES = json.loads(
    (Path(__file__).parent / "judged" / "judged_criterion_verdict.json").read_text(encoding="utf-8")
)


def cases(kind: str) -> list[Any]:
    return [
        pytest.param(case, id=case["name"])
        for case in CASES["cases"]
        if case["inputs"]["kind"] == kind
    ]


def test_every_kind_of_case_is_run() -> None:
    kinds = {case["inputs"]["kind"] for case in CASES["cases"]}
    assert kinds == {"verdict", "trial-result", "matching"}


def criterion_for(inputs: dict[str, Any]) -> Criterion:
    """The criterion a verdict case describes, by its mode."""
    confidence = 1 - inputs.get("alpha", 0.05)
    checks = (contains("ok"),)
    if inputs["mode"] == "observational":
        return Criterion(name="c", postconditions=checks, zero_failures=True)
    if inputs["mode"] == "compliance":
        return Criterion(
            name="c", postconditions=checks, threshold=inputs["threshold"], confidence=confidence
        )
    passed, failed = inputs["baseline_passed"], inputs["baseline_failed"]
    undecided = inputs["baseline_undecided"]
    return Criterion(
        name="c",
        postconditions=checks,
        baseline=BaselineCount(
            successes=passed, trials=passed + failed + undecided, undecided=undecided
        ),
        confidence=confidence,
    )


def required_pass(decision: Any) -> int | None:
    """The smallest passing count a decision was made with; for a
    zero-failures criterion, every trial."""
    if isinstance(decision, ObservationalVerdict):
        return decision.trials
    if isinstance(decision, RegressionVerdict):
        return decision.cutoff
    passing: int | None = decision.required_pass
    return passing


@pytest.mark.parametrize("case", cases("verdict"))
def test_a_criterion_is_decided_both_ways(case: dict[str, Any]) -> None:
    inputs, expected = case["inputs"], case["expected"]
    trials = inputs["passed"] + inputs["failed"] + inputs["undecided"]
    tally = CriterionTally(successes=inputs["passed"], trials=trials, undecided=inputs["undecided"])
    assert tally.trials == expected["n_c"]

    _bound, decision, _power, both_ways = _judge(criterion_for(inputs), tally, Intent.VERIFICATION)

    assert decision is not None
    if both_ways is None:
        # No trial is undecided on either side: the two counts coincide and
        # the rule decides once.
        as_fails = as_passes = decision
        verdict, cause = decision.verdict, None
    else:
        as_fails, as_passes = both_ways.undecided_as_fails, both_ways.undecided_as_passes
        verdict, cause = both_ways.verdict, both_ways.cause
        assert decision is as_fails
    assert as_fails.verdict.value.upper() == expected["verdict_undecided_as_fails"]
    assert as_passes.verdict.value.upper() == expected["verdict_undecided_as_passes"]
    assert verdict.value.upper() == expected["verdict"]
    # The oracle writes "no cause" as an empty object.
    assert (cause.value if cause is not None else {}) == expected["cause"]
    if trials:
        assert required_pass(as_fails) == expected["required_pass_undecided_as_fails"]
        assert required_pass(as_passes) == expected["required_pass_undecided_as_passes"]


_STATUS = {"passed": "pass", "failed": "fail", "skipped": "skipped", "undecided": "undecided"}


def scripted_check(index: int, check: dict[str, Any], asked: list[int]) -> Postcondition:
    """One check of a trial-result case, answering as the case scripts it."""

    def answer(_subject: Any) -> PostconditionResult:
        asked.append(index)
        if check["outcome"] == "pass":
            return PostconditionResult.ok()
        if check["outcome"] == "fail":
            return PostconditionResult.failed(f"check {index} failed")
        return PostconditionResult.no_decision("cannot-judge", f"check {index} undecided")

    return Postcondition(
        name=f"check-{index}",
        check=answer,
        required=not check["optional"],
        judge=JudgeReference(name=f"judge-{index}", fingerprint="f") if check["judge"] else None,
    )


@pytest.mark.parametrize("case", cases("trial-result"))
def test_a_trial_is_evaluated_in_declared_order(case: dict[str, Any]) -> None:
    inputs, expected = case["inputs"], case["expected"]
    asked: list[int] = []
    checks = tuple(
        scripted_check(index, check, asked) for index, check in enumerate(inputs["checks"])
    )
    slack = inputs["optional_slack"]
    criterion = Criterion(
        name="c",
        postconditions=checks,
        threshold=0.5,
        optional_slack=OptionalSlack(count=slack) if slack else None,
    )

    evaluation = evaluate_trial(
        criterion, TrialViews("a response", {}), EvaluationContext(index=0, input="q")
    )

    result = "pass" if evaluation.passed else "fail" if evaluation.failed else "undecided"
    assert result == expected["result"]
    standings = [_STATUS[status.value] for _name, status in evaluation.outcomes]
    assert standings == expected["standings"]
    # A check recorded skipped was not evaluated at all: a skipped judge
    # was never asked.
    assert asked == [index for index, status in enumerate(standings) if status != "skipped"]


@pytest.mark.parametrize("case", cases("matching"))
def test_a_judge_is_one_covariate_of_the_baseline(case: dict[str, Any], tmp_path: Path) -> None:
    inputs, expected = case["inputs"], case["expected"]
    record = BaselineRecord(
        service_contract_id="advice-quality",
        service_name="advice-agent",
        generated_at=datetime(2026, 12, 2, 12, 0, tzinfo=UTC),
        confidence_level=0.95,
        inputs_identity="5c1e09a7d3b2",
        samples_planned=10,
        samples_executed=10,
        criteria={"safe": CriterionCharacterisation(successes=10, trials=10)},
        covariate_profile=inputs["baseline_covariates"],
        # A judge's retry policy is provenance: recorded, never compared.
        factor_record={"judge:safe-advice:retry": json.dumps(inputs["baseline_judge_provenance"])},
    )
    write_baseline(record, tmp_path)

    resolution = resolve_baseline(
        tmp_path, "advice-quality", "advice-agent", "5c1e09a7d3b2", inputs["run_covariates"]
    )

    assert resolution.matched is expected["match"]
    assert list(resolution.mismatched_keys) == expected["changed"]
