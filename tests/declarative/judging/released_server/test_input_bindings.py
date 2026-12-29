"""Execute the shared binding cases and compare actual requests with the oracle labels."""

import json
import shutil
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from baseltest import Bindings
from baseltest.declarative import run

from .conftest import RequestRecords

FORMATS = Path(__file__).resolve().parents[3] / "conformance/formats"
VALID = FORMATS / "corpus/valid"
YAML_READER = YAML(typ="safe")
TRIALS = YAML_READER.load((FORMATS / "corpus/bindings/trials.yaml").read_text())


def _prepare(tmp_path: Path, file: str) -> Path:
    contract = tmp_path / file
    shutil.copyfile(VALID / file, contract)
    shutil.copyfile(VALID / "services-museum.yaml", tmp_path / "mavai-services.yaml")
    shutil.copytree(VALID / "assets", tmp_path / "assets", dirs_exist_ok=True)
    return contract


@pytest.mark.parametrize("server_url", [FORMATS / "mock/museum.yaml"], indirect=True)
@pytest.mark.parametrize("case_name", ["visitor", "repeat"])
def test_bound_rubric_routes_by_occurrence(
    case_name: str, tmp_path: Path, requests_for: RequestRecords, capsys: pytest.CaptureFixture[str]
) -> None:
    case = TRIALS[case_name]
    contract = _prepare(tmp_path, case["contract"])
    inputs = YAML_READER.load(contract.read_text())["inputs"]
    labels = sorted(case["observations"], key=lambda x: x["inputIndex"])
    result = run(contract, mode="measure", samples=4, emit=False, baseline_dir=tmp_path / "out")
    assert capsys.readouterr().err.count(".expected is deprecated") == case["warningsPerLoad"]
    responses = [r["body"]["messages"][-1]["content"] for r in requests_for("mock/visitor-desk")]
    assert responses == [row["input"] for row in inputs] * 2

    judges = requests_for("mock/museum-judge")
    assert len(judges) == 8
    for index, (answered, equivalent) in enumerate(zip(judges[::2], judges[1::2], strict=True)):
        row = index % len(inputs)
        expected = {"input": inputs[row]["input"], "response": labels[row]["response"]}
        for record, packet in (
            (answered, expected),
            (equivalent, {**expected, "rubric": labels[row]["equivalentRubric"]}),
        ):
            message = record["body"]["messages"][-1]["content"]
            assert json.loads(message.rsplit("\n\n", 1)[-1]) == packet
    for criterion in result.criterion_results:
        assert all(not row.observed for row in criterion.standings)
        assert [(r.input_index, r.passed, r.failed) for r in criterion.standings] == [
            (
                i,
                2 if label[criterion.criterion.name] == "pass" else 0,
                2 if label[criterion.criterion.name] == "fail" else 0,
            )
            for i, label in enumerate(labels)
        ]


@pytest.mark.parametrize("server_url", [FORMATS / "mock/museum.yaml"], indirect=True)
@pytest.mark.parametrize("index", [0, 1])
def test_retrieval_agrees_with_legacy(
    index: int, tmp_path: Path, requests_for: RequestRecords, capsys: pytest.CaptureFixture[str]
) -> None:
    case = TRIALS["retrieval"]
    contract = _prepare(tmp_path, case["contracts"][index])
    result = run(contract, mode="measure", samples=2, emit=False, baseline_dir=tmp_path / "out")
    assert (
        capsys.readouterr().err.count(".expected is deprecated") == case["warningsPerLoad"][index]
    )
    assert result.overall_successes == case["criterionCounts"]["pass"]
    assert len(requests_for("mock/catalogue")) == 2
    assert len(requests_for("mock/museum-judge")) == case["judgeCalls"]


def test_mixed_sparse_checks_keep_optional_slack(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    case = TRIALS["mixed"]
    bindings = Bindings()

    @bindings.binding("catalogue")
    def catalogue(question: str) -> str:
        assert question == "question"
        return str(case["serviceResponse"])

    contract = tmp_path / case["contract"]
    shutil.copyfile(VALID / case["contract"], contract)
    result = run(
        contract,
        mode="measure",
        samples=2,
        bindings=bindings,
        emit=False,
        baseline_dir=tmp_path / "out",
    )
    diagnostic = capsys.readouterr().err
    assert diagnostic.count(".expected is deprecated") == case["warningsPerLoad"]
    assert f"{contract}: inputs[0]" in diagnostic
    assert result.overall_successes == 1
    standings = result.criterion_results[0].standings
    assert sorted((s.input_index, s.passed, s.failed, s.optional) for s in standings) == [
        (0, 0, 1, True),
        (0, 1, 0, False),
        (1, 0, 1, False),
    ]
