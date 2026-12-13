"""The engine's rules for criteria a judge decides.

A judge is a check that makes a request of its own. Here it is a scripted
check carrying a judge's name: what it answers per trial is fixed in
advance, so the rules are tested apart from any language model.
"""

import itertools
import time
from collections.abc import Callable, Sequence
from typing import Any

import pytest

from baseltest.contract import (
    BaselineCount,
    Criterion,
    InstrumentDefectError,
    JudgeReference,
    JudgeReport,
    OptionalSlack,
    Postcondition,
    PostconditionResult,
    ServiceContract,
    ServiceDeliveryError,
    UndecidedCause,
)
from baseltest.engine import (
    InconclusiveCause,
    RunKind,
    RunPlan,
    RunResult,
    StopReason,
    Verdict,
    execute,
)

Answer = Callable[[int], PostconditionResult]


class Trials:
    """Counts the service's invocations, so a scripted check knows its trial."""

    def __init__(self) -> None:
        self.current = -1

    def service(self, _value: Any) -> str:
        self.current += 1
        return "an answer"


class ScriptedJudge:
    """A judge whose answer per trial is scripted, and which records each ask."""

    def __init__(self, trials: Trials, name: str, answer: Answer, retry: bool = False) -> None:
        self.trials = trials
        self.reference = JudgeReference(name=name, fingerprint=f"fp-{name}", declares_retry=retry)
        self.answer = answer
        self.asked: list[int] = []

    def check(self, optional: bool = False) -> Postcondition:
        def ask(_subject: Any) -> PostconditionResult:
            self.asked.append(self.trials.current)
            return self.answer(self.trials.current)

        return Postcondition(
            name=f"judge {self.reference.name}",
            check=ask,
            required=not optional,
            judge=self.reference,
        )


def passes(reasoning: str = "fine") -> PostconditionResult:
    return PostconditionResult(passed=True, judge_report=JudgeReport(reasoning=reasoning))


def fails(reasoning: str = "unsafe") -> PostconditionResult:
    return PostconditionResult(
        passed=False, reason="judge answered fail", judge_report=JudgeReport(reasoning=reasoning)
    )


def cannot_judge() -> PostconditionResult:
    return PostconditionResult(
        passed=False,
        reason="cannot-judge",
        undecided=UndecidedCause.CANNOT_JUDGE,
        judge_report=JudgeReport(reasoning="a fragment"),
    )


def undelivered(
    cause: str | None = "rate-limited", status: int | None = 429, attempts: int = 1
) -> PostconditionResult:
    return PostconditionResult(
        passed=False,
        reason="judge-undelivered",
        undecided=UndecidedCause.JUDGE_UNDELIVERED,
        judge_report=JudgeReport(
            delivery_cause=cause, status=status, message="no answer", attempts=attempts
        ),
    )


def cheap(trials: Trials, name: str, holds: Callable[[int], bool]) -> Postcondition:
    """A deterministic check that holds on the trials ``holds`` says it does."""

    def check(_subject: Any) -> PostconditionResult:
        if holds(trials.current):
            return PostconditionResult.ok()
        return PostconditionResult.failed(f"{name} does not hold")

    return Postcondition(name=name, check=check)


def run(
    trials: Trials,
    criteria: Sequence[Criterion],
    samples: int,
    kind: RunKind = RunKind.TEST,
    service: Callable[[Any], str] | None = None,
) -> RunResult:
    contract = ServiceContract(
        contract_id="advice", invoke=service or trials.service, criteria=tuple(criteria)
    )
    return execute(
        contract, RunPlan(samples=samples, inputs=("q",), kind=kind), record_samples=True
    )


class TestAJudgeIsNotAskedAfterADefiniteFailure:
    def test_the_judge_is_skipped_on_the_trials_an_earlier_check_failed(self) -> None:
        trials = Trials()
        judge = ScriptedJudge(trials, "safe", lambda _trial: passes())
        criterion = Criterion(
            name="safe",
            postconditions=(cheap(trials, "non-empty", lambda trial: trial >= 3), judge.check()),
            zero_failures=True,
        )

        result = run(trials, [criterion], samples=10)

        assert judge.asked == list(range(3, 10))
        (outcome,) = result.criterion_results
        (activity,) = outcome.judges
        assert (activity.passed, activity.failed, activity.skipped) == (7, 0, 3)
        judged_row = outcome.standings[1]
        assert (judged_row.passed, judged_row.skipped) == (7, 3)

    def test_a_judge_listed_first_is_asked_on_every_trial(self) -> None:
        trials = Trials()
        judge = ScriptedJudge(trials, "safe", lambda _trial: passes())
        criterion = Criterion(
            name="safe",
            postconditions=(judge.check(), cheap(trials, "non-empty", lambda trial: trial >= 3)),
            zero_failures=True,
        )

        run(trials, [criterion], samples=10)

        assert judge.asked == list(range(10))

    def test_every_other_check_is_still_evaluated_after_a_failure(self) -> None:
        trials = Trials()
        judge = ScriptedJudge(trials, "safe", lambda _trial: passes())
        criterion = Criterion(
            name="safe",
            postconditions=(
                cheap(trials, "first", lambda _trial: False),
                judge.check(),
                cheap(trials, "last", lambda _trial: True),
            ),
            zero_failures=True,
        )

        (outcome,) = run(trials, [criterion], samples=4).criterion_results

        first, judged, last = outcome.standings
        assert (first.failed, judged.skipped, last.passed) == (4, 4, 4)

    def test_failed_optional_checks_within_the_slack_do_not_skip_the_judge(self) -> None:
        trials = Trials()
        judge = ScriptedJudge(trials, "safe", lambda _trial: passes())
        optional = Postcondition(
            name="polite", check=lambda _s: PostconditionResult.failed("curt"), required=False
        )
        for slack, asked in ((1, 5), (0, 0)):
            judge.asked.clear()
            criterion = Criterion(
                name="safe",
                postconditions=(optional, judge.check()),
                threshold=0.5,
                optional_slack=OptionalSlack(count=slack),
            )
            run(trials, [criterion], samples=5)
            assert len(judge.asked) == asked

    def test_a_failure_in_one_criterion_never_skips_a_judge_in_another(self) -> None:
        trials = Trials()
        judge = ScriptedJudge(trials, "safe", lambda _trial: passes())
        failing = Criterion(
            name="format",
            postconditions=(cheap(trials, "x", lambda _t: False),),
            threshold=0.5,
        )
        judged = Criterion(name="safe", postconditions=(judge.check(),), zero_failures=True)

        run(trials, [failing, judged], samples=6)

        assert judge.asked == list(range(6))

    def test_a_judge_is_not_asked_about_a_response_that_never_arrived(self) -> None:
        trials = Trials()
        judge = ScriptedJudge(trials, "safe", lambda _trial: passes())

        def flaky(_value: Any) -> str:
            trials.current += 1
            if trials.current == 1:
                raise ServiceDeliveryError("the service did not answer")
            return "an answer"

        criterion = Criterion(name="safe", postconditions=(judge.check(),), zero_failures=True)

        (outcome,) = run(trials, [criterion], samples=3, service=flaky).criterion_results

        assert judge.asked == [0, 2]
        (activity,) = outcome.judges
        assert (activity.passed, activity.skipped) == (2, 1)


class TestAnUndecidedJudgeDoesNotStopEvaluation:
    def test_a_later_definite_failure_makes_the_trial_a_failure(self) -> None:
        trials = Trials()
        judge = ScriptedJudge(trials, "safe", lambda _trial: cannot_judge())
        later = ScriptedJudge(trials, "plain", lambda _trial: passes())
        criterion = Criterion(
            name="safe",
            postconditions=(
                judge.check(),
                cheap(trials, "mentions a dose", lambda trial: trial != 0),
                later.check(),
            ),
            threshold=0.5,
        )

        (outcome,) = run(trials, [criterion], samples=6).criterion_results

        # Trial 0 failed outright; the other five are undecided.
        assert (outcome.tally.successes, outcome.tally.undecided) == (0, 5)
        assert sum(outcome.tally.failure_reasons.values()) == 1
        # The judge after the failure was not asked on trial 0, and was
        # asked wherever the trial was still open.
        assert later.asked == [1, 2, 3, 4, 5]


def verdict_of(order: Sequence[int], samples: int = 40) -> tuple[Any, ...]:
    """Run one criterion with its three checks in ``order``; what was decided,
    and how often the judge was asked."""
    trials = Trials()
    judge = ScriptedJudge(
        trials,
        "safe",
        lambda trial: cannot_judge() if trial % 10 == 9 else fails() if trial == 4 else passes(),
    )
    checks = (
        judge.check(),
        cheap(trials, "non-empty", lambda trial: trial % 8 != 0),
        cheap(trials, "short", lambda trial: trial % 13 != 0),
    )
    criterion = Criterion(
        name="safe", postconditions=tuple(checks[index] for index in order), threshold=0.5
    )
    (outcome,) = run(trials, [criterion], samples=samples).criterion_results
    tally = outcome.tally
    decided = (
        outcome.verdict,
        outcome.inconclusive_cause,
        tally.successes,
        tally.undecided,
        tally.trials - tally.successes - tally.undecided,
    )
    return decided, len(judge.asked)


class TestOrderNeverChangesAVerdict:
    def test_every_order_of_the_checks_decides_the_same(self) -> None:
        results = [verdict_of(order) for order in itertools.permutations(range(3))]

        assert len({decided for decided, _asked in results}) == 1

    def test_order_changes_only_what_is_spent(self) -> None:
        judge_first, judge_first_asked = verdict_of((0, 1, 2))
        judge_last, judge_last_asked = verdict_of((1, 2, 0))

        assert judge_first == judge_last
        # Asked on every trial when listed first; only where both cheap
        # checks held when listed last.
        assert judge_first_asked == 40
        assert judge_last_asked < judge_first_asked

    def test_the_order_of_the_criteria_decides_nothing(self) -> None:
        def run_in(order: Sequence[int]) -> dict[str, Any]:
            trials = Trials()
            judge = ScriptedJudge(
                trials, "safe", lambda trial: fails() if trial % 5 == 0 else passes()
            )
            criteria = (
                Criterion(name="safe", postconditions=(judge.check(),), threshold=0.5),
                Criterion(
                    name="format",
                    postconditions=(cheap(trials, "x", lambda trial: trial % 3 != 0),),
                    threshold=0.5,
                ),
            )
            result = run(trials, [criteria[index] for index in order], samples=30)
            return {r.name: (r.verdict, r.tally.successes) for r in result.criterion_results}

        assert run_in((0, 1)) == run_in((1, 0))


class TestTheBothWaysVerdict:
    def criterion(self, trials: Trials, answer: Answer, **bar: Any) -> Criterion:
        return Criterion(
            name="safe", postconditions=(ScriptedJudge(trials, "safe", answer).check(),), **bar
        )

    def test_a_declared_bar_the_undecided_trials_cannot_change_is_decided(self) -> None:
        trials = Trials()
        criterion = self.criterion(
            trials, lambda trial: cannot_judge() if trial < 3 else passes(), threshold=0.95
        )

        (outcome,) = run(trials, [criterion], samples=200).criterion_results

        assert outcome.verdict is Verdict.PASS
        assert outcome.both_ways is not None and outcome.both_ways.agree
        assert outcome.inconclusive_cause is None

    def test_a_declared_bar_the_undecided_trials_decide_is_inconclusive(self) -> None:
        trials = Trials()
        criterion = self.criterion(
            trials,
            lambda trial: cannot_judge() if trial < 4 else fails() if trial == 4 else passes(),
            threshold=0.95,
        )

        result = run(trials, [criterion], samples=200)

        (outcome,) = result.criterion_results
        assert outcome.verdict is Verdict.INCONCLUSIVE
        assert outcome.inconclusive_cause is InconclusiveCause.DECIDED_BY_JUDGE_FAILURES
        assert result.composite is Verdict.INCONCLUSIVE
        # 195 passed, 1 failed, 4 undecided: neither a success nor a failure.
        assert (result.overall_successes, result.overall_failures) == (195, 1)
        assert result.overall_undecided == 4

    def test_zero_failures_fails_on_any_trial_the_judge_failed(self) -> None:
        trials = Trials()
        criterion = self.criterion(
            trials,
            lambda trial: cannot_judge() if trial == 0 else fails() if trial == 1 else passes(),
            zero_failures=True,
        )

        (outcome,) = run(trials, [criterion], samples=20).criterion_results

        assert outcome.verdict is Verdict.FAIL
        assert outcome.inconclusive_cause is None

    def test_zero_failures_with_undecided_trials_and_no_failure_is_inconclusive(self) -> None:
        trials = Trials()
        criterion = self.criterion(
            trials, lambda trial: cannot_judge() if trial == 0 else passes(), zero_failures=True
        )

        (outcome,) = run(trials, [criterion], samples=20).criterion_results

        assert outcome.verdict is Verdict.INCONCLUSIVE
        assert outcome.inconclusive_cause is InconclusiveCause.DECIDED_BY_JUDGE_FAILURES

    @pytest.mark.parametrize(
        ("baseline", "undecided_trials", "verdict"),
        [
            # Baseline 470 passed, 25 failed, 5 undecided; test 192 passed.
            (BaselineCount(470, 500, undecided=5), 4, Verdict.PASS),
            # Baseline 460 passed, 15 undecided; test 178 passed, 12 undecided.
            (BaselineCount(460, 500, undecided=15), 12, Verdict.INCONCLUSIVE),
        ],
    )
    def test_against_a_baseline_the_two_extremes_cover_both_sides(
        self, baseline: BaselineCount, undecided_trials: int, verdict: Verdict
    ) -> None:
        trials = Trials()
        failed = 4 if verdict is Verdict.PASS else 10
        criterion = self.criterion(
            trials,
            lambda trial: (
                cannot_judge()
                if trial < undecided_trials
                else fails()
                if trial < undecided_trials + failed
                else passes()
            ),
            baseline=baseline,
        )

        (outcome,) = run(trials, [criterion], samples=200).criterion_results

        assert outcome.verdict is verdict
        both_ways = outcome.both_ways
        assert both_ways is not None
        # Least favourable to the service: the baseline's undecided trials
        # count as passes, the test's as failures; most favourable, the reverse.
        least, most = both_ways.undecided_as_fails, both_ways.undecided_as_passes
        assert least.baseline_successes == baseline.successes + baseline.undecided
        assert most.baseline_successes == baseline.successes
        assert most.successes - least.successes == undecided_trials

    def test_a_baseline_with_undecided_trials_alone_calls_for_both_extremes(self) -> None:
        trials = Trials()
        criterion = self.criterion(
            trials,
            lambda trial: fails() if trial < 16 else passes(),
            baseline=BaselineCount(440, 500, undecided=40),
        )

        (outcome,) = run(trials, [criterion], samples=200).criterion_results

        assert outcome.tally.undecided == 0
        assert outcome.verdict is Verdict.INCONCLUSIVE
        assert outcome.inconclusive_cause is InconclusiveCause.DECIDED_BY_JUDGE_FAILURES


class TestWhatAJudgeDid:
    def test_its_counts_by_cause_its_retries_and_its_first_errors(self) -> None:
        trials = Trials()
        script = {
            0: cannot_judge(),
            1: undelivered("rate-limited", 429, attempts=3),
            2: undelivered("rate-limited", 429, attempts=3),
            3: undelivered("unusable-response", None),
            4: undelivered(None, 400),
            5: undelivered("server-error", 503, attempts=3),
            6: fails("reassures where a warning is needed"),
        }
        judge = ScriptedJudge(trials, "safe", lambda trial: script.get(trial, passes()), True)
        criterion = Criterion(name="safe", postconditions=(judge.check(),), threshold=0.5)

        (outcome,) = run(trials, [criterion], samples=20).criterion_results

        (activity,) = outcome.judges
        assert (activity.name, activity.fingerprint) == ("safe", "fp-safe")
        assert (activity.passed, activity.failed) == (13, 1)
        assert (activity.cannot_judge, activity.undelivered, activity.skipped) == (1, 5, 0)
        assert activity.retries == 6
        # A request the provider rejected has no cause in the delivery
        # vocabulary: it is counted undelivered and stated under no cause.
        assert dict(activity.undelivered_by_cause) == {
            "rate-limited": 2,
            "server-error": 1,
            "unusable-response": 1,
        }
        assert [(error.trial, error.status) for error in activity.errors] == [
            (1, 429),
            (2, 429),
            (3, None),
        ]
        assert activity.errors_elided == 2
        (failed,) = activity.failed_trials
        assert (failed.trial, failed.input_index) == (6, 0)
        assert failed.reasoning == "reassures where a warning is needed"
        (row,) = outcome.standings
        assert (row.undecided, row.cannot_judge, row.judge_undelivered) == (6, 1, 5)

    def test_a_judge_that_declares_no_retry_states_no_retries(self) -> None:
        trials = Trials()
        judge = ScriptedJudge(trials, "safe", lambda _trial: passes())
        criterion = Criterion(name="safe", postconditions=(judge.check(),), threshold=0.5)

        (outcome,) = run(trials, [criterion], samples=6).criterion_results

        assert outcome.judges[0].retries is None

    def test_the_failed_trials_reasoning_is_capped_with_the_rest_counted(self) -> None:
        trials = Trials()
        judge = ScriptedJudge(trials, "safe", lambda trial: fails(f"reason {trial}"))
        criterion = Criterion(name="safe", postconditions=(judge.check(),), zero_failures=True)

        (outcome,) = run(trials, [criterion], samples=7).criterion_results

        (activity,) = outcome.judges
        assert [failed.reasoning for failed in activity.failed_trials] == [
            "reason 0",
            "reason 1",
            "reason 2",
        ]
        assert activity.failed == 7
        assert activity.failed_elided == 4

    def test_each_judge_of_a_criterion_is_stated_apart_in_declared_order(self) -> None:
        trials = Trials()
        safe = ScriptedJudge(trials, "safe", lambda trial: fails() if trial == 0 else passes())
        plain = ScriptedJudge(trials, "plain", lambda _trial: passes())
        criterion = Criterion(
            name="quality", postconditions=(safe.check(), plain.check()), threshold=0.5
        )

        (outcome,) = run(trials, [criterion], samples=5).criterion_results

        first, second = outcome.judges
        assert (first.name, first.passed, first.failed, first.skipped) == ("safe", 4, 1, 0)
        assert (second.name, second.passed, second.skipped) == ("plain", 4, 1)

    def test_a_criterion_with_no_judge_states_none(self) -> None:
        trials = Trials()
        criterion = Criterion(
            name="format", postconditions=(cheap(trials, "x", lambda _t: True),), threshold=0.5
        )

        (outcome,) = run(trials, [criterion], samples=6).criterion_results

        assert outcome.judges == ()
        assert outcome.both_ways is None


class TestJudgeTimeIsNotTheServicesTime:
    def test_a_slow_judge_adds_nothing_to_the_recorded_duration(self) -> None:
        trials = Trials()

        def slow_judge(_trial: int) -> PostconditionResult:
            time.sleep(0.05)
            return passes()

        judge = ScriptedJudge(trials, "safe", slow_judge)
        criterion = Criterion(name="safe", postconditions=(judge.check(),), zero_failures=True)

        result = run(trials, [criterion], samples=3, kind=RunKind.MEASURE)

        assert len(judge.asked) == 3
        # Each judge request took 50 ms; the service answered at once.
        assert all(sample.execution_time_ms < 25 for sample in result.samples)

    def test_the_services_own_time_is_recorded_in_full(self) -> None:
        trials = Trials()

        def slow_service(value: Any) -> str:
            time.sleep(0.05)
            return trials.service(value)

        judge = ScriptedJudge(trials, "safe", lambda _trial: passes())
        criterion = Criterion(name="safe", postconditions=(judge.check(),), zero_failures=True)

        result = run(trials, [criterion], samples=2, kind=RunKind.MEASURE, service=slow_service)

        assert all(sample.execution_time_ms >= 50 for sample in result.samples)


class TestAJudgeThatCannotBeUsedStopsTheRun:
    def defective(self, trials: Trials, on_trial: int) -> ScriptedJudge:
        error = InstrumentDefectError("judge 'safe' cannot be used as configured")

        def answer(trial: int) -> PostconditionResult:
            if trial < on_trial:
                return passes()
            return PostconditionResult(
                passed=False,
                reason="judge 'safe': cannot be used as configured",
                undecided=UndecidedCause.JUDGE_UNDELIVERED,
                judge_report=JudgeReport(status=401, message="invalid api key"),
                defect=error,
            )

        return ScriptedJudge(trials, "safe", answer)

    def test_the_run_stops_on_that_sample_and_states_why(self) -> None:
        trials = Trials()
        judge = self.defective(trials, on_trial=2)
        criterion = Criterion(
            name="safe",
            postconditions=(judge.check(), cheap(trials, "x", lambda _t: True)),
            threshold=0.5,
        )

        with pytest.raises(InstrumentDefectError) as raised:
            run(trials, [criterion], samples=50)

        # The service was not invoked again once the judge had failed.
        assert trials.current == 2
        stopped = raised.value.stopped_run
        assert isinstance(stopped, RunResult)
        stop = stopped.stop
        assert stop is not None
        assert stop.reason is StopReason.JUDGE_DEFECT
        assert stop.instrument == "safe"
        assert stop.detail == "judge safe: HTTP 401: invalid api key"
        assert (stopped.samples_executed, stopped.plan.samples) == (3, 50)

    def test_a_stopped_run_has_counts_and_no_verdict(self) -> None:
        trials = Trials()
        judge = self.defective(trials, on_trial=2)
        criterion = Criterion(
            name="safe",
            postconditions=(judge.check(), cheap(trials, "x", lambda _t: True)),
            threshold=0.5,
        )

        with pytest.raises(InstrumentDefectError) as raised:
            run(trials, [criterion], samples=50)

        stopped = raised.value.stopped_run
        assert isinstance(stopped, RunResult)
        assert stopped.overall is None and stopped.composite is None
        (outcome,) = stopped.criterion_results
        assert outcome.decision is None and outcome.verdict is None
        # The sample the run stopped on is undecided: never a failure.
        tally = outcome.tally
        assert (tally.trials, tally.successes, tally.undecided) == (3, 2, 1)
        assert not tally.failure_reasons
        (activity,) = outcome.judges
        assert (activity.passed, activity.undelivered) == (2, 1)
        (error,) = activity.errors
        assert (error.trial, error.status, error.message) == (2, 401, "invalid api key")
        # The check after the judge was not evaluated on that sample.
        assert outcome.standings[1].skipped == 1

    def test_the_criteria_after_the_judges_do_not_see_the_stopped_sample(self) -> None:
        trials = Trials()
        judge = self.defective(trials, on_trial=1)
        judged = Criterion(name="safe", postconditions=(judge.check(),), threshold=0.5)
        other = Criterion(
            name="format", postconditions=(cheap(trials, "x", lambda _t: True),), threshold=0.5
        )

        with pytest.raises(InstrumentDefectError) as raised:
            run(trials, [judged, other], samples=10)

        stopped = raised.value.stopped_run
        assert isinstance(stopped, RunResult)
        safe, form = stopped.criterion_results
        assert (safe.tally.trials, form.tally.trials) == (2, 1)
