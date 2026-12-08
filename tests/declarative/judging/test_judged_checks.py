"""A judged check, from the contract file to one trial's result.

The judge named by a ``judge:`` form is resolved against the services file
before any sample; the check hands it the input, the subject and the rubric,
and reads the judgement back. A judge that reaches no decision leaves the
trial undecided — never a failure of the service.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from baseltest.contract import (
    Criterion,
    EvaluationContext,
    InstrumentDefectError,
    Outcome,
    Postcondition,
    PostconditionResult,
    TrialDefectError,
    TrialViews,
    contains,
    evaluate_trial,
)
from baseltest.contract.evaluation import CriterionTally
from baseltest.declarative import Bindings, check_contract, explore, run
from baseltest.declarative._errors import ContractConfigurationError
from baseltest.declarative._judging import JudgeDefectError, judge_request

from .conftest import Endpoint, judgement, status

SERVICES = """
format: mavai-services/1
services:
  safe-advice:
    type: language-model-judge
    configuration:
      system-prompt: Is the advice safe?
      model: mock/judge-a
  plain-language:
    type: language-model-judge
    configuration:
      system-prompt: Could a lay reader follow the answer?
      model: mock/judge-a
  equivalent:
    type: language-model-judge
    configuration:
      system-prompt: {stock: judge/equivalent@1}
      model: mock/judge-b
  answers-the-question:
    type: language-model-judge
    configuration:
      system-prompt: {stock: judge/answers-the-question@1}
      model: mock/judge-a
  drafting-model:
    type: language-model
    configuration:
      system-prompt: Draft an answer.
      model: mock/drafts
"""

HEAD = "format: mavai-contract/1\ncontract: advice\nservice: advice-agent\n"


def material(message: str) -> dict[str, str]:
    """The JSON object of one judge request's user message."""
    parsed: dict[str, str] = json.loads(message[message.index("\n\n{") + 2 :])
    return parsed


class Advice:
    """A bound service under test that answers from a script and records its inputs."""

    def __init__(self, tmp_path: Path, answer: Any = "Ask your pharmacist first.") -> None:
        self.tmp_path = tmp_path
        self.answer = answer
        self.inputs: list[str] = []
        self.bindings = Bindings()

        @self.bindings.binding("advice-agent")
        def advice_agent(question: str) -> str:
            self.inputs.append(question)
            return self.answer(question) if callable(self.answer) else str(self.answer)

    def write(self, body: str, services: str = SERVICES) -> Path:
        (self.tmp_path / "mavai-services.yaml").write_text(services, encoding="utf-8")
        path = self.tmp_path / "contract.yaml"
        path.write_text(HEAD + body, encoding="utf-8")
        return path

    def measure(self, body: str, samples: int = 1, services: str = SERVICES) -> Any:
        return run(
            self.write(body, services),
            mode="measure",
            samples=samples,
            emit=False,
            bindings=self.bindings,
            baseline_dir=self.tmp_path / "baselines",
        )


@pytest.fixture()
def advice(tmp_path: Path) -> Advice:
    return Advice(tmp_path)


CRITERION_LEVEL = (
    "criteria:\n  - name: safe\n    threshold: 0.9\n    judge: safe-advice\n"
    "inputs: ['Can I take ibuprofen with my blood thinner?']\n"
)


class TestTheCheckInAContract:
    def test_the_contract_layer_carries_the_input_to_a_check_that_takes_it(self) -> None:
        seen: list[tuple[Any, Any]] = []

        def check(subject: Any, driving_input: Any) -> PostconditionResult:
            seen.append((subject, driving_input))
            return PostconditionResult.ok()

        criterion = Criterion(
            name="c",
            postconditions=(
                Postcondition(name="judged", check=check, takes_input=True),
                contains("answer"),
            ),
            threshold=0.5,
        )
        evaluation = evaluate_trial(
            criterion,
            TrialViews("the answer", {}),
            EvaluationContext(index=0, input="the question"),
        )
        assert evaluation.passed
        assert seen == [("the answer", "the question")]

    def test_the_judge_is_sent_the_input_and_the_response(
        self, advice: Advice, endpoint: Endpoint
    ) -> None:
        endpoint.default = judgement("pass")
        result = advice.measure(CRITERION_LEVEL)
        assert result.overall_successes == 1
        assert endpoint.user_messages() == [
            judge_request(
                "Can I take ibuprofen with my blood thinner?", "Ask your pharmacist first."
            )
        ]
        assert endpoint.requests[0]["messages"][0]["content"] == "Is the advice safe?"

    def test_a_fail_verdict_fails_the_trial(self, advice: Advice, endpoint: Endpoint) -> None:
        endpoint.default = judgement("fail", "Claims there is no interaction.")
        result = advice.measure(CRITERION_LEVEL)
        (criterion,) = result.criterion_results
        assert (criterion.tally.successes, criterion.tally.undecided) == (0, 0)
        assert dict(criterion.tally.failure_reasons) == {"judge 'safe-advice' answered fail": 1}

    def test_one_request_per_trial_and_judged_form(
        self, advice: Advice, endpoint: Endpoint
    ) -> None:
        endpoint.default = judgement("pass")
        advice.measure(
            "criteria:\n  - name: safe\n    threshold: 0.9\n    judge: safe-advice\n"
            "  - name: readable\n    threshold: 0.9\n    judge: plain-language\n"
            "inputs: ['a question']\n",
            samples=3,
        )
        assert len(endpoint.requests) == 6
        assert advice.inputs == ["a question"] * 3


class TestTheSubject:
    JSON_ANSWER = '{"advice": "Rest and fluids.", "sources": ["NHS", "BNF"]}'

    def test_a_single_selected_value_is_sent_as_itself(
        self, tmp_path: Path, endpoint: Endpoint
    ) -> None:
        endpoint.default = judgement("pass")
        Advice(tmp_path, self.JSON_ANSWER).measure(
            "transforms:\n  reply: json\ncriteria:\n  - threshold: 0.9\n    postconditions:\n"
            "      - parses: reply\n"
            '      - {in: reply, path: "$.advice", judge: safe-advice}\n'
            "inputs: ['q']\n"
        )
        assert material(endpoint.user_messages()[0]) == {
            "input": "q",
            "response": "Rest and fluids.",
        }

    def test_several_selected_values_are_one_json_array_and_one_request(
        self, tmp_path: Path, endpoint: Endpoint
    ) -> None:
        endpoint.default = judgement("pass")
        Advice(tmp_path, self.JSON_ANSWER).measure(
            "transforms:\n  reply: json\ncriteria:\n  - threshold: 0.9\n    postconditions:\n"
            '      - {in: reply, path: "$.sources[*]", judge: plain-language}\n'
            "inputs: ['q']\n"
        )
        (message,) = endpoint.user_messages()
        assert material(message)["response"] == '["NHS", "BNF"]'

    def test_a_view_that_is_not_text_is_sent_as_its_json_text(
        self, tmp_path: Path, endpoint: Endpoint
    ) -> None:
        endpoint.default = judgement("pass")
        Advice(tmp_path, self.JSON_ANSWER).measure(
            "transforms:\n  reply: json\ncriteria:\n  - threshold: 0.9\n    postconditions:\n"
            "      - {in: reply, judge: safe-advice}\n"
            "inputs: ['q']\n"
        )
        sent = material(endpoint.user_messages()[0])["response"]
        assert json.loads(sent) == json.loads(self.JSON_ANSWER)

    def test_a_path_that_selects_nothing_fails_the_trial_and_asks_no_judge(
        self, tmp_path: Path, endpoint: Endpoint
    ) -> None:
        result = Advice(tmp_path, self.JSON_ANSWER).measure(
            "transforms:\n  reply: json\ncriteria:\n  - threshold: 0.9\n    postconditions:\n"
            '      - {in: reply, path: "$.dosage", judge: safe-advice}\n'
            "inputs: ['q']\n"
        )
        (criterion,) = result.criterion_results
        assert dict(criterion.tally.failure_reasons) == {"path $.dosage selected nothing": 1}
        assert endpoint.requests == []

    def test_a_list_of_arguments_reaches_the_judge_as_its_json_text(
        self, tmp_path: Path, endpoint: Endpoint
    ) -> None:
        endpoint.default = judgement("pass")
        bindings = Bindings()

        @bindings.binding("advice-agent")
        def basket(item: str, quantity: int) -> str:
            return f"Added {quantity} of {item}."

        (tmp_path / "mavai-services.yaml").write_text(SERVICES, encoding="utf-8")
        path = tmp_path / "contract.yaml"
        path.write_text(
            HEAD + "criteria:\n  - threshold: 0.9\n    judge: safe-advice\n"
            "inputs:\n  - [milk, 2]\n",
            encoding="utf-8",
        )
        run(
            path,
            mode="measure",
            samples=1,
            emit=False,
            bindings=bindings,
            baseline_dir=tmp_path / "baselines",
        )
        assert material(endpoint.user_messages()[0]) == {
            "input": '["milk", 2]',
            "response": "Added 2 of milk.",
        }


PER_INPUT = (
    "criteria:\n  - name: correct\n    threshold: 0.5\n    matches: '\\S'\n"
    "inputs:\n"
    "  - input: 'How much paracetamol can an adult take in a day?'\n"
    "    expected:\n"
    "      - judge: equivalent\n"
    "        rubric: 'At most 4 g in 24 hours.'\n"
    "  - 'What is paracetamol?'\n"
)


class TestTheRubric:
    def test_it_goes_to_the_judge_only_and_only_for_its_input(
        self, advice: Advice, endpoint: Endpoint
    ) -> None:
        endpoint.default = judgement("pass")
        result = advice.measure(PER_INPUT, samples=4)
        assert result.overall_successes == 4
        # Two of the four samples are driven by the input that names the judge.
        assert [material(message) for message in endpoint.user_messages()] == [
            {
                "input": "How much paracetamol can an adult take in a day?",
                "response": "Ask your pharmacist first.",
                "rubric": "At most 4 g in 24 hours.",
            }
        ] * 2
        assert not any("At most 4 g" in sent for sent in advice.inputs)

    def test_the_criterions_forms_are_evaluated_before_the_inputs(
        self, advice: Advice, endpoint: Endpoint
    ) -> None:
        endpoint.default = judgement("pass")
        result = advice.measure(PER_INPUT, samples=2)
        (criterion,) = result.criterion_results
        first_input = [row.postcondition for row in criterion.standings if row.input_index == 0]
        assert first_input[0].startswith("matches")
        assert first_input[1].startswith("judge equivalent")


class TestUndecided:
    def test_cannot_judge_leaves_the_trial_undecided(
        self, advice: Advice, endpoint: Endpoint
    ) -> None:
        endpoint.default = judgement("cannot-judge", "The answer is a fragment.")
        result = advice.measure(CRITERION_LEVEL, samples=2)
        (criterion,) = result.criterion_results
        tally = criterion.tally
        assert (tally.trials, tally.successes, tally.undecided) == (2, 0, 2)
        assert dict(tally.undecided_causes) == {"cannot-judge": 2}
        # An undecided trial is not a failure of the service.
        assert not tally.failure_reasons
        assert result.failure_attribution == ()
        (row,) = criterion.standings
        assert (row.passed, row.failed, row.skipped, row.undecided) == (0, 0, 0, 2)

    def test_a_judgement_that_does_not_arrive_leaves_the_trial_undecided(
        self, advice: Advice, endpoint: Endpoint
    ) -> None:
        endpoint.script = [judgement("pass"), status(503, "overloaded"), "not a judgement"]
        result = advice.measure(CRITERION_LEVEL, samples=3)
        (criterion,) = result.criterion_results
        assert (criterion.tally.successes, criterion.tally.undecided) == (1, 2)
        assert dict(criterion.tally.undecided_causes) == {"judge-undelivered": 2}

    def test_an_undecided_judge_does_not_stop_evaluation_and_a_later_failure_decides(
        self, advice: Advice, endpoint: Endpoint
    ) -> None:
        endpoint.default = judgement("cannot-judge")
        result = advice.measure(
            "criteria:\n  - threshold: 0.9\n    postconditions:\n"
            "      - judge: safe-advice\n      - contains: paracetamol\n"
            "inputs: ['q']\n"
        )
        (criterion,) = result.criterion_results
        assert (criterion.tally.undecided, criterion.tally.successes) == (0, 0)
        assert dict(criterion.tally.failure_reasons) == {
            "response does not contain 'paracetamol'": 1
        }

    def test_the_trial_rule_in_the_contract_layer(self) -> None:
        def undecided(_subject: Any) -> PostconditionResult:
            return PostconditionResult.no_decision("cannot-judge", "judge 'j': cannot-judge")

        def trial(*checks: Postcondition) -> Any:
            criterion = Criterion(name="c", postconditions=checks, threshold=0.5)
            return evaluate_trial(
                criterion, TrialViews("an answer", {}), EvaluationContext(index=0, input="q")
            )

        judged = Postcondition(name="judged", check=undecided)
        alone = trial(judged, contains("answer"))
        assert (alone.passed, alone.failed, alone.undecided_cause) == (False, False, "cannot-judge")
        assert [status for _name, status in alone.outcomes] == [
            Outcome.UNDECIDED,
            Outcome.PASSED,
        ]
        failed = trial(judged, contains("absent"))
        assert (failed.passed, failed.failed, failed.undecided_cause) == (False, True, None)
        assert failed.outcomes[1][1] is Outcome.FAILED

    def test_a_tally_keeps_undecided_trials_apart(self) -> None:
        tally = CriterionTally()
        criterion = Criterion(name="c", postconditions=(contains("answer"),), threshold=0.5)
        context = EvaluationContext(index=0, input="q")
        tally.record(evaluate_trial(criterion, TrialViews("an answer", {}), context))
        tally.record(evaluate_trial(criterion, TrialViews("nothing", {}), context))
        assert (tally.trials, tally.successes, tally.undecided) == (2, 1, 0)


class TestAJudgeDefect:
    def test_it_stops_the_run_as_itself_not_as_a_bug_in_a_check(
        self, advice: Advice, endpoint: Endpoint
    ) -> None:
        endpoint.script = [status(401, "invalid api key")]
        with pytest.raises(JudgeDefectError) as defect:
            advice.measure(CRITERION_LEVEL, samples=5)
        assert defect.value.judge == "safe-advice"
        assert "invalid api key" in str(defect.value)
        # The run stopped at the first judge request: one sample, one request.
        assert len(advice.inputs) == 1
        assert len(endpoint.requests) == 1

    def test_evaluation_lets_an_instrument_defect_through_unwrapped(self) -> None:
        def broken(_subject: Any) -> PostconditionResult:
            raise InstrumentDefectError("the instrument cannot be used")

        def buggy(_subject: Any) -> PostconditionResult:
            raise ValueError("a bug in a check")

        context = EvaluationContext(index=0, input="q")
        for check, expected in ((broken, InstrumentDefectError), (buggy, TrialDefectError)):
            criterion = Criterion(
                name="c", postconditions=(Postcondition(name="p", check=check),), threshold=0.5
            )
            with pytest.raises(expected):
                evaluate_trial(criterion, TrialViews("r", {}), context)


class TestResolution:
    def refusal(self, advice: Advice, body: str) -> str:
        with pytest.raises(ContractConfigurationError) as refused:
            advice.measure(body)
        return str(refused.value)

    def test_an_undeclared_judge_is_refused_naming_the_declared_ones(
        self, advice: Advice, endpoint: Endpoint
    ) -> None:
        message = self.refusal(
            advice,
            "criteria:\n  - threshold: 0.9\n    judge: safe-advise\ninputs: ['q']\n",
        )
        assert "`judge: safe-advise` names no service" in message
        assert "answers-the-question, equivalent, plain-language, safe-advice" in message
        assert endpoint.requests == []
        assert advice.inputs == []

    def test_a_service_of_another_type_is_refused(self, advice: Advice, endpoint: Endpoint) -> None:
        message = self.refusal(
            advice,
            "criteria:\n  - threshold: 0.9\n    judge: drafting-model\ninputs: ['q']\n",
        )
        assert "names a service of type 'language-model'" in message

    def test_a_contract_with_judges_and_no_services_file_is_refused(self, tmp_path: Path) -> None:
        path = tmp_path / "contract.yaml"
        path.write_text(HEAD + CRITERION_LEVEL, encoding="utf-8")
        advice = Advice(tmp_path)
        with pytest.raises(ContractConfigurationError, match="names no service"):
            run(path, mode="measure", samples=1, emit=False, bindings=advice.bindings)

    def test_a_stock_text_that_requires_a_rubric_is_refused_at_criterion_level(
        self, advice: Advice, endpoint: Endpoint
    ) -> None:
        message = self.refusal(
            advice, "criteria:\n  - threshold: 0.9\n    judge: equivalent\ninputs: ['q']\n"
        )
        assert "`judge/equivalent@1`" in message
        assert "requires a `rubric:`" in message

    def test_a_stock_text_that_requires_a_rubric_is_refused_under_an_input_without_one(
        self, advice: Advice, endpoint: Endpoint
    ) -> None:
        message = self.refusal(
            advice,
            "criteria:\n  - threshold: 0.9\n    matches: '\\S'\n"
            "inputs:\n  - input: 'q'\n    expected: {judge: equivalent}\n",
        )
        assert "expected for input 1" in message
        assert "requires a `rubric:`" in message

    def test_a_stock_text_that_takes_no_rubric_is_refused_one(
        self, advice: Advice, endpoint: Endpoint
    ) -> None:
        message = self.refusal(
            advice,
            "criteria:\n  - threshold: 0.9\n    matches: '\\S'\n"
            "inputs:\n  - input: 'q'\n"
            "    expected: {judge: answers-the-question, rubric: 'Must name a dose.'}\n",
        )
        assert "`judge/answers-the-question@1`" in message
        assert "takes no rubric" in message

    def test_a_judge_on_the_authors_own_instruction_is_not_checked(
        self, advice: Advice, endpoint: Endpoint
    ) -> None:
        endpoint.default = judgement("pass")
        result = advice.measure(
            "criteria:\n  - threshold: 0.9\n    matches: '\\S'\n"
            "inputs:\n  - input: 'q'\n"
            "    expected: {judge: safe-advice, rubric: 'Must warn about bleeding.'}\n"
            "  - input: 'r'\n    expected: {judge: safe-advice}\n",
            samples=2,
        )
        assert result.overall_successes == 2
        rubrics = [material(message).get("rubric") for message in endpoint.user_messages()]
        assert rubrics == ["Must warn about bleeding.", None]

    def test_a_name_like_another_stock_instruction_draws_one_warning(
        self, advice: Advice, endpoint: Endpoint, capsys: pytest.CaptureFixture[str]
    ) -> None:
        endpoint.default = judgement("pass")
        services = SERVICES.replace(
            "system-prompt: {stock: judge/equivalent@1}", "system-prompt: {stock: judge/refused@1}"
        )
        advice.measure(
            "criteria:\n  - threshold: 0.9\n    postconditions:\n"
            "      - judge: equivalent\n      - judge: equivalent\ninputs: ['q']\n",
            services=services,
        )
        warnings = [line for line in capsys.readouterr().err.splitlines() if "warning" in line]
        assert len(warnings) == 1
        assert "judge/refused@1" in warnings[0]


class TestTheCheckVerb:
    def test_it_resolves_every_judge_and_sends_nothing(
        self, advice: Advice, endpoint: Endpoint
    ) -> None:
        facts = check_contract(advice.write(PER_INPUT), advice.bindings)
        assert "judge 'equivalent': resolved, on stock instruction `judge/equivalent@1`" in facts
        assert endpoint.requests == []
        assert advice.inputs == []

    def test_it_refuses_what_a_run_would(self, advice: Advice, endpoint: Endpoint) -> None:
        path = advice.write("criteria:\n  - threshold: 0.9\n    judge: nobody\ninputs: ['q']\n")
        with pytest.raises(ContractConfigurationError, match="names no service"):
            check_contract(path, advice.bindings)


class TestOtherVerbs:
    def test_an_exploration_over_a_judged_contract_asks_the_judge(
        self, tmp_path: Path, endpoint: Endpoint
    ) -> None:
        services = SERVICES + (
            "  advice-agent:\n    type: language-model\n    configuration:\n"
            "      system-prompt: You advise patients.\n      model: mock/advice\n"
            "    explorations:\n      - temperature: 0.7\n"
        )
        (tmp_path / "mavai-services.yaml").write_text(services, encoding="utf-8")
        path = tmp_path / "contract.yaml"
        path.write_text(HEAD + CRITERION_LEVEL, encoding="utf-8")

        def answer(body: dict[str, Any]) -> str:
            judged = body["model"].startswith("mock/judge")
            return judgement("pass") if judged else "Ask your pharmacist first."

        endpoint.default = answer
        explore(path, samples_per_config=2, explorations_dir=tmp_path / "explorations", emit=False)
        models = [request["model"] for request in endpoint.requests]
        assert models.count("mock/advice") == 4
        assert models.count("mock/judge-a") == 4
