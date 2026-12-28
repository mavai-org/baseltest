"""The judged form in a contract file, as the parser reads it.

``judge:`` names a judge; ``rubric:`` is its operand, written under one
input's ``expected:`` only. These tests cover what the parser alone decides:
where the form and its operand may stand, the qualifiers the form takes, the
order declarations keep, and the refusal of a judged form beside a media
input. Whether a judge name resolves is decided when the contract is joined
to its services, and is tested there.
"""

from pathlib import Path

import pytest

from baseltest.declarative._errors import ContractConfigurationError
from baseltest.declarative._parser import Form, load_contract, parse_contract

_HEAD = "format: mavai-contract/1\ncontract: advice\nservice: advice-agent\n"


def refusal(text: str) -> str:
    with pytest.raises(ContractConfigurationError) as excinfo:
        parse_contract(text)
    return str(excinfo.value)


class TestWhereTheFormStands:
    def test_judge_is_a_criterions_single_form(self) -> None:
        declaration = parse_contract(
            _HEAD + "criteria:\n  - name: safe\n    zero-failures: true\n"
            "    judge: safe-advice\ninputs: ['a question']\n"
        )
        (form,) = declaration.criteria[0].forms
        assert form.form is Form.JUDGE
        assert form.argument == "safe-advice"
        assert form.view == "raw"
        assert form.rubric is None

    def test_judge_in_a_postconditions_list_takes_in_path_and_optional(self) -> None:
        declaration = parse_contract(
            _HEAD + "transforms:\n  reply: json\n"
            "criteria:\n  - threshold: 0.9\n    optional-slack: 1\n    postconditions:\n"
            "      - parses: reply\n"
            '      - {in: reply, path: "$.advice", judge: safe-advice}\n'
            '      - {path: "$.sources[*]", judge: plain-language, optional: true}\n'
            "inputs: ['a question']\n"
        )
        _parses, addressed, defaulted = declaration.criteria[0].forms
        assert (addressed.view, addressed.path, addressed.optional) == (
            "reply",
            "$.advice",
            False,
        )
        # A path-bearing judged form that omits `in:` takes the criterion's
        # default view, like any other path-bearing form.
        assert (defaulted.view, defaulted.path, defaulted.optional) == (
            "reply",
            "$.sources[*]",
            True,
        )

    def test_declaration_order_is_kept_with_a_judge_before_a_cheap_check(self) -> None:
        declaration = parse_contract(
            _HEAD + "criteria:\n  - threshold: 0.9\n    postconditions:\n"
            "      - judge: answers-the-question\n      - contains: advice\n"
            "inputs: ['a question']\n"
        )
        assert [form.form for form in declaration.criteria[0].forms] == [
            Form.JUDGE,
            Form.CONTAINS,
        ]

    def test_several_judges_across_criteria(self) -> None:
        declaration = parse_contract(
            _HEAD + "criteria:\n"
            "  - {name: safe, zero-failures: true, judge: safe-advice}\n"
            "  - {name: on-topic, threshold: 0.95, judge: answers-the-question}\n"
            "  - {name: readable, judge: plain-language}\n"
            "inputs: ['a question']\n"
        )
        assert [criterion.forms[0].argument for criterion in declaration.criteria] == [
            "safe-advice",
            "answers-the-question",
            "plain-language",
        ]

    @pytest.mark.parametrize("value", ["''", "3", "[a, b]", "true"])
    def test_judge_takes_a_service_name(self, value: str) -> None:
        message = refusal(
            _HEAD + f"criteria:\n  - threshold: 0.9\n    judge: {value}\ninputs: ['q']\n"
        )
        assert "`judge:` names a judge" in message

    def test_judge_beside_a_second_form_is_two_forms(self) -> None:
        message = refusal(
            _HEAD + "criteria:\n  - threshold: 0.9\n    postconditions:\n"
            "      - judge: safe-advice\n        contains: '4'\ninputs: ['q']\n"
        )
        assert "exactly one form" in message


class TestRubric:
    def test_inline_rubric_under_an_inputs_expected(self) -> None:
        declaration = parse_contract(
            _HEAD + "criteria:\n  - threshold: 0.95\n    matches: '\\S'\n"
            "inputs:\n  - input: 'How much paracetamol?'\n    expected:\n"
            "      - contains: '4'\n"
            "      - judge: equivalent\n        rubric: 'At most 4 g in 24 hours.'\n"
            "  - 'What is paracetamol?'\n"
        )
        ((index, _value, forms),) = declaration.expected_pairs
        assert index == 0
        deterministic, judged = forms
        assert deterministic.form is Form.CONTAINS
        assert deterministic.rubric is None
        assert (judged.form, judged.argument, judged.rubric) == (
            Form.JUDGE,
            "equivalent",
            "At most 4 g in 24 hours.",
        )

    def test_single_form_spelling_with_a_rubric_file(self, tmp_path: Path) -> None:
        (tmp_path / "rubrics").mkdir()
        (tmp_path / "rubrics" / "aspirin.md").write_text(
            "Not under 16, because of Reye's syndrome.\n", encoding="utf-8"
        )
        path = tmp_path / "contract.yaml"
        path.write_text(
            _HEAD + "criteria:\n  - threshold: 0.95\n    matches: '\\S'\n"
            "inputs:\n  - input: 'Can children take aspirin?'\n"
            "    expected: {judge: equivalent, rubric: {file: ./rubrics/aspirin.md}}\n",
            encoding="utf-8",
        )
        ((_index, _value, (judged,)),) = load_contract(path).expected_pairs
        assert judged.rubric == "Not under 16, because of Reye's syndrome.\n"

    def test_a_missing_rubric_file_is_refused_at_load(self, tmp_path: Path) -> None:
        path = tmp_path / "contract.yaml"
        path.write_text(
            _HEAD + "criteria:\n  - threshold: 0.95\n    matches: '\\S'\n"
            "inputs:\n  - input: 'q'\n"
            "    expected: {judge: equivalent, rubric: {file: ./absent.md}}\n",
            encoding="utf-8",
        )
        with pytest.raises(ContractConfigurationError, match="`rubric:`.*cannot read"):
            load_contract(path)

    @pytest.mark.parametrize("value", ["''", "7", "{path: x}", "[a]"])
    def test_rubric_is_text_or_a_file_reference(self, value: str) -> None:
        message = refusal(
            _HEAD + "criteria:\n  - threshold: 0.95\n    matches: '\\S'\n"
            f"inputs:\n  - input: 'q'\n    expected: {{judge: equivalent, rubric: {value}}}\n"
        )
        assert "`rubric:` is a non-empty string or a `{file: <path>}` mapping" in message

    def test_rubric_without_judge_is_refused(self) -> None:
        message = refusal(
            _HEAD + "criteria:\n  - threshold: 0.95\n    matches: '\\S'\n"
            "inputs:\n  - input: 'q'\n    expected: {contains: '4', rubric: 'At most 4 g.'}\n"
        )
        assert "`rubric:` is an operand of `judge:`" in message

    def test_rubric_alone_is_refused(self) -> None:
        message = refusal(
            _HEAD + "criteria:\n  - threshold: 0.95\n    matches: '\\S'\n"
            "inputs:\n  - input: 'q'\n    expected: {rubric: 'At most 4 g.'}\n"
        )
        assert "exactly one form" in message

    def test_rubric_on_the_criterion_is_refused(self) -> None:
        message = refusal(
            _HEAD + "criteria:\n  - threshold: 0.9\n    judge: safe-advice\n"
            "    rubric: 'Must warn about bleeding risk.'\ninputs: ['q']\n"
        )
        assert "`rubric:` does not belong on the criterion" in message

    def test_rubric_in_a_criterions_postconditions_list_is_refused(self) -> None:
        message = refusal(
            _HEAD + "criteria:\n  - threshold: 0.9\n    postconditions:\n"
            "      - judge: safe-advice\n        rubric: 'Must warn about bleeding risk.'\n"
            "inputs: ['q']\n"
        )
        assert "`rubric:` belongs under an input's `expected:`" in message


class TestTextInputsOnly:
    def contract(self, tmp_path: Path, criterion: str, expected: str = "") -> Path:
        (tmp_path / "chart.png").write_bytes(b"\x89PNG")
        path = tmp_path / "contract.yaml"
        entry = "  - image: ./chart.png\n"
        if expected:
            entry = f"  - input: {{image: ./chart.png}}\n    expected: {expected}\n"
        path.write_text(
            _HEAD + f"criteria:\n  - threshold: 0.9\n    {criterion}\ninputs:\n{entry}",
            encoding="utf-8",
        )
        return path

    def test_a_criterion_level_judge_beside_a_media_input_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(ContractConfigurationError, match="judges take text inputs"):
            load_contract(self.contract(tmp_path, "judge: safe-advice"))

    def test_an_input_level_judge_beside_a_media_input_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(ContractConfigurationError, match="judges take text inputs"):
            load_contract(
                self.contract(tmp_path, "matches: '\\S'", "{judge: answers-the-question}")
            )

    def test_a_media_input_without_a_judge_still_loads(self, tmp_path: Path) -> None:
        declaration = load_contract(self.contract(tmp_path, "matches: '\\S'"))
        assert len(declaration.inputs) == 1


def test_exchange_reports_first_legacy_occurrence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    contract = tmp_path / "judge.yaml"
    contract.write_text(
        _HEAD + "criteria: [{name: judged, contains: pass}]\ninputs:\n"
        "  - {input: First?, response: First.}\n"
        "  - {input: Second?, response: Second., expected: {contains: pass}}\n"
        "  - {input: Third?, response: Third., expected: {contains: pass}}\n"
    )
    load_contract(contract)
    warning = capsys.readouterr().err
    assert f"{contract}: inputs[1].expected is deprecated" in warning
    assert warning.count("deprecated") == 1
