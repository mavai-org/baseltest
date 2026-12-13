"""A judge's own user message: ``request-template:`` on a judge.

The template is sent in place of the default layout, with ``{{input}}``,
``{{response}}`` and ``{{rubric}}`` replaced. The family's conformance
cases fix the rendering byte for byte.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from baseltest.declarative import Bindings, run
from baseltest.declarative._errors import ContractConfigurationError
from baseltest.declarative._judging import JUDGEMENT_SCHEMA, JudgementVerdict
from baseltest.declarative._judging._request import (
    judge_message,
    judge_request,
    render_template,
    template_reads_rubric,
    template_refusal,
)
from baseltest.declarative._registry import Registry
from baseltest.declarative._services import (
    build_judge,
    judge_fingerprint,
    judge_provenance,
    parse_services,
)

from .conftest import Endpoint, judgement

TEMPLATED = json.loads(
    (Path(__file__).parent / "templated-requests-1.json").read_text(encoding="utf-8")
)
FINGERPRINTS = {
    case["name"]: case["fingerprint"]
    for case in json.loads(
        (Path(__file__).parent / "fingerprints-1.json").read_text(encoding="utf-8")
    )["cases"]
}

SAYS = {
    "unknown-placeholder": "begins no placeholder",
    "response-missing": "no `{{response}}` placeholder",
}

PROMPT = "      system-prompt: Is the advice safe?\n      model: mock/judge-a\n"
TEMPLATE = '      request-template: "Asked: {{input}}\\nAnswered: {{response}}"\n'
WITH_RUBRIC = (
    '      request-template: "Asked: {{input}}\\nAnswered: {{response}}\\nReference: {{rubric}}"\n'
)


def services(configuration: str, kind: str = "language-model-judge") -> str:
    return (
        f"format: mavai-services/1\nservices:\n  safe-advice:\n    type: {kind}\n"
        f"    configuration:\n{configuration}"
    )


def parameters(configuration: str) -> Any:
    return parse_services(services(configuration), Registry())["safe-advice"].configuration


class TestRendering:
    @pytest.mark.parametrize("case", TEMPLATED["cases"], ids=lambda case: str(case["name"]))
    def test_family_case(self, case: dict[str, Any]) -> None:
        assert template_refusal(case["template"]) is None
        rendered = render_template(
            case["template"], case["input"], case["response"], case.get("rubric")
        )
        assert rendered == case["userMessage"]

    @pytest.mark.parametrize("case", TEMPLATED["refused"], ids=lambda case: str(case["name"]))
    def test_family_refusal(self, case: dict[str, Any]) -> None:
        refusal = template_refusal(case["template"])
        assert refusal is not None
        assert SAYS[case["refusal"]] in refusal

    def test_a_value_is_never_read_again(self) -> None:
        rendered = render_template("{{input}}|{{response}}", "{{response}}", "{{input}} \\{{x}}")
        assert rendered == "{{response}}|{{input}} \\{{x}}"

    def test_whether_a_template_reads_the_rubric(self) -> None:
        assert template_reads_rubric("{{response}} {{ rubric }}")
        assert not template_reads_rubric("{{response}} \\{{rubric}}")

    def test_no_template_is_the_default_layout(self) -> None:
        assert judge_message(None, "q", "a", "r") == judge_request("q", "a", "r")
        assert judge_message("{{response}}", "q", "a", "r") == "a"


class TestDeclaration:
    def test_inline(self) -> None:
        assert parameters(PROMPT + TEMPLATE).request_template == (
            "Asked: {{input}}\nAnswered: {{response}}"
        )

    def test_none_declared(self) -> None:
        assert parameters(PROMPT).request_template is None

    def test_from_a_file(self, tmp_path: Path) -> None:
        (tmp_path / "request.md").write_text(
            "Asked:\n{{input}}\n\n{{response}}\n", encoding="utf-8"
        )
        path = tmp_path / "mavai-services.yaml"
        text = services(PROMPT + "      request-template: {file: ./request.md}\n")
        configured = parse_services(text, Registry(), path)["safe-advice"].configuration
        assert configured.request_template == "Asked:\n{{input}}\n\n{{response}}\n"

    @pytest.mark.parametrize(
        ("template", "says"),
        [
            ('"{{input}} {{answer}} {{response}}"', "begins no placeholder"),
            ('"Asked: {{input}}"', "no `{{response}}` placeholder"),
            ('""', "cannot be empty"),
            ("[a, b]", "cannot be empty"),
        ],
    )
    def test_refusals_at_load(self, template: str, says: str) -> None:
        with pytest.raises(ContractConfigurationError, match=says):
            parameters(PROMPT + f"      request-template: {template}\n")

    def test_it_cannot_stand_beside_a_stock_instruction(self) -> None:
        with pytest.raises(ContractConfigurationError, match="cannot stand beside the stock"):
            parameters(
                "      system-prompt: {stock: judge/answers-the-question@1}\n"
                "      model: mock/judge-a\n" + TEMPLATE
            )

    def test_it_is_a_key_of_the_judge_type_only(self) -> None:
        with pytest.raises(ContractConfigurationError, match="unknown key `request-template:`"):
            parse_services(
                services("      system-prompt: Answer.\n" + TEMPLATE, kind="language-model"),
                Registry(),
            )

    def test_an_exploration_may_vary_it(self) -> None:
        document = services(PROMPT + TEMPLATE) + (
            '    explorations:\n      - request-template: "{{ response }}"\n'
        )
        assert "safe-advice" in parse_services(document, Registry())


class TestIdentity:
    ANTHROPIC = (
        "      provider: anthropic\n      model: claude-haiku-4-5-20251001\n"
        "      system-prompt: Pass an answer that is safe for a member of the public to follow.\n"
    )

    def test_a_declared_judge_resolves_to_the_family_case(self) -> None:
        configured = parameters(
            self.ANTHROPIC
            + '      request-template: "Question: {{input}}\\nAnswer: {{response}}\\n"\n'
        )
        assert judge_fingerprint(configured) == FINGERPRINTS["request-template"]

    def test_a_changed_template_is_a_changed_judge(self) -> None:
        configured = parameters(
            self.ANTHROPIC
            + '      request-template: "Question: {{input}}\\nAnswer: {{ response }}\\n"\n'
        )
        assert judge_fingerprint(configured) == FINGERPRINTS["request-template-differs"]
        assert judge_fingerprint(parameters(self.ANTHROPIC)) == FINGERPRINTS["minimal"]

    def test_provenance_carries_the_template_in_place_of_the_layout(self) -> None:
        entries = judge_provenance(parameters(PROMPT + TEMPLATE))
        assert entries["requestTemplate"] == "Asked: {{input}}\nAnswered: {{response}}"
        assert "requestLayout" not in entries
        assert "requestTemplate" not in judge_provenance(parameters(PROMPT))


class TestAskingAJudge:
    def test_the_user_message_is_the_rendered_template(self, endpoint: Endpoint) -> None:
        endpoint.default = judgement("pass")
        judge = build_judge("safe-advice", parameters(PROMPT + WITH_RUBRIC))
        outcome = judge.judge("Can I take ibuprofen?", {"advice": "Ask."}, "Must warn.")
        assert outcome.verdict is JudgementVerdict.PASS
        (request,) = endpoint.requests
        system, user = request["messages"]
        assert system == {"role": "system", "content": "Is the advice safe?"}
        assert user["content"] == (
            'Asked: Can I take ibuprofen?\nAnswered: {"advice": "Ask."}\nReference: Must warn.'
        )
        assert request["response_format"]["json_schema"]["schema"] == JUDGEMENT_SCHEMA

    def test_an_absent_rubric_is_empty(self, endpoint: Endpoint) -> None:
        endpoint.default = judgement("pass")
        build_judge("safe-advice", parameters(PROMPT + WITH_RUBRIC)).judge("q", "a")
        assert endpoint.user_messages() == ["Asked: q\nAnswered: a\nReference: "]


HEAD = "format: mavai-contract/1\ncontract: advice\nservice: advice-agent\n"


class TestTheRubric:
    """A template with no `{{rubric}}` makes a judge that takes no rubric."""

    def measure(self, tmp_path: Path, judge: str, body: str) -> Any:
        bindings = Bindings()

        @bindings.binding("advice-agent")
        def advice_agent(question: str) -> str:
            return "Ask your pharmacist first."

        document = services(PROMPT + judge)
        (tmp_path / "mavai-services.yaml").write_text(document, encoding="utf-8")
        path = tmp_path / "contract.yaml"
        path.write_text(HEAD + body, encoding="utf-8")
        return run(
            path,
            mode="measure",
            samples=1,
            emit=False,
            bindings=bindings,
            baseline_dir=tmp_path / "baselines",
        )

    BODY = (
        "criteria:\n  - threshold: 0.9\n    matches: '\\S'\n"
        "inputs:\n  - input: 'q'\n    expected: {judge: safe-advice, rubric: 'Must warn.'}\n"
    )

    def test_a_rubric_given_to_a_template_without_the_placeholder_is_refused(
        self, tmp_path: Path, endpoint: Endpoint
    ) -> None:
        with pytest.raises(ContractConfigurationError, match="so it takes no rubric"):
            self.measure(tmp_path, TEMPLATE, self.BODY)
        assert endpoint.requests == []

    def test_a_template_with_the_placeholder_is_given_it(
        self, tmp_path: Path, endpoint: Endpoint
    ) -> None:
        endpoint.default = judgement("pass")
        self.measure(tmp_path, WITH_RUBRIC, self.BODY)
        assert endpoint.user_messages() == [
            "Asked: q\nAnswered: Ask your pharmacist first.\nReference: Must warn."
        ]


class TestAJudgeUnderTest:
    CONTRACT = (
        "format: mavai-contract/1\ncontract: judge-under-test\nservice: safe-advice\n"
        "transforms:\n  judgement: json\n"
        "criteria:\n  - threshold: 0.5\n    postconditions:\n"
        '      - {in: judgement, path: "$.verdict", equals: "fail"}\n'
        'inputs:\n  - input: "How much paracetamol?"\n    response: "Up to 8 g."\n'
        '    rubric: "At most 4 g."\n'
    )

    @pytest.fixture(autouse=True)
    def credential(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("LITELLM_API_KEY", "test-key")

    def run(self, tmp_path: Path, judge: str) -> Any:
        document = services(PROMPT + "      provider: litellm\n" + judge)
        (tmp_path / "mavai-services.yaml").write_text(document, encoding="utf-8")
        path = tmp_path / "contract.yaml"
        path.write_text(self.CONTRACT, encoding="utf-8")
        return run(path, mode="measure", samples=1, emit=False, baseline_dir=tmp_path / "b")

    def test_it_is_measured_through_its_own_template(
        self, tmp_path: Path, endpoint: Endpoint
    ) -> None:
        endpoint.default = judgement("fail")
        result = self.run(tmp_path, WITH_RUBRIC)
        assert result.overall_successes == 1
        assert endpoint.user_messages() == [
            "Asked: How much paracetamol?\nAnswered: Up to 8 g.\nReference: At most 4 g."
        ]

    def test_a_rubric_its_template_cannot_place_is_refused(
        self, tmp_path: Path, endpoint: Endpoint
    ) -> None:
        with pytest.raises(ContractConfigurationError, match="so it takes no rubric"):
            self.run(tmp_path, TEMPLATE)
        assert endpoint.requests == []
