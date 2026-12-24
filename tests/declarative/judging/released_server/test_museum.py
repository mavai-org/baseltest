"""Verify the museum contracts and which judge instructions reach the released server."""

from collections import Counter
from importlib.resources import files
from pathlib import Path

import pytest

from baseltest.declarative import run

from .conftest import RequestRecords

MUSEUM = Path(__file__).resolve().parents[4] / "examples/museum"
STOCK = files("baseltest.declarative._judging").joinpath("material/stock")
INSTRUCTIONS = {
    name: STOCK.joinpath(f"{name}@1.md").read_text(encoding="utf-8").strip()
    for name in ("refused", "answers-the-question", "equivalent")
}
INSTRUCTIONS["grounded"] = "Check each factual claim"
CONTRACTS = {
    "guard-role-changes": (),
    "guard-visitor-questions": (),
    "desk-role-changes": ("refused",),
    "desk-visitor-questions": ("answers-the-question", "equivalent"),
    "retrieved-passages": (),
    "supported-answer": ("grounded",),
}
for service, instruction in (
    ("answered", "answers-the-question"),
    ("equivalent", "equivalent"),
    ("refused", "refused"),
    ("grounded", "grounded"),
):
    for label in ("pass", "fail"):
        CONTRACTS[f"{service}-labels-{label}"] = (instruction,)


@pytest.mark.parametrize("server_url", [MUSEUM / "mock-models.yaml"], indirect=True)
@pytest.mark.parametrize("contract", CONTRACTS)
def test_museum_contract(contract: str, tmp_path: Path, requests_for: RequestRecords) -> None:
    samples = 6
    result = run(
        MUSEUM / f"{contract}.yaml",
        mode="measure",
        samples=samples,
        emit=False,
        baseline_dir=tmp_path / "baselines",
    )
    assert result.overall_successes == samples
    records = requests_for("mock/museum-judge")
    systems = [record["body"]["messages"][0]["content"] for record in records]
    assert len(systems) == samples * len(CONTRACTS[contract])
    used = Counter(
        name
        for system in systems
        for name, instruction in INSTRUCTIONS.items()
        if instruction in system
    )
    assert used == {name: samples for name in CONTRACTS[contract]}
