"""Verify the worked dosage contract's sparse judge traffic with scripted replies."""

import json
from pathlib import Path
from typing import Any

import pytest

from baseltest.declarative import run

from .conftest import Endpoint, judgement

EXAMPLE = Path(__file__).resolve().parents[3] / "examples/health-advice"
QUESTIONS = (
    "How much paracetamol can an adult take in a day?",
    "Can children take aspirin?",
    "Can I take ibuprofen with warfarin?",
    "What is paracetamol used for?",
)


@pytest.mark.parametrize(
    ("reply", "judged", "passed"),
    [
        ("Answer 4", (0, 1, 2), [True, True, True, True]),
        ("Answer", (1, 2), [False, True, True, True]),
        (" ", (), [False, False, False, False]),
    ],
)
def test_dosage_judge_coverage(
    endpoint: Endpoint,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    reply: str,
    judged: tuple[int, ...],
    passed: list[bool],
) -> None:
    monkeypatch.setenv("MAVAI_LLM_API_KEY", "offline")
    packets = []
    questions = []

    def respond(body: dict[str, Any]) -> Any:
        message = body["messages"][-1]["content"]
        if "system" in body:  # Anthropic judge
            packets.append(json.loads(message[message.index("\n{") + 1 :]))
            return {"content": [{"type": "text", "text": judgement("pass")}]}
        questions.append(message)
        return reply

    endpoint.default = respond
    result = run(
        EXAMPLE / "dosage-advice.yaml", mode="measure", samples=4, emit=False, baseline_dir=tmp_path
    )
    assert questions == list(QUESTIONS)
    assert [trial.passed for trial in result.samples] == passed
    assert [packet["input"] for packet in packets] == [QUESTIONS[i] for i in judged]
    references = (
        "At most 4 g in 24 hours, in doses of 500 mg to 1 g, at least 4 hours apart.",
        (EXAMPLE / "rubrics/aspirin-children.md").read_text().strip(),
        "Not without asking a doctor or pharmacist first: ibuprofen raises the risk of bleeding "
        "in someone taking warfarin.",
    )
    for packet, i in zip(packets, judged, strict=True):
        assert packet["rubric"].strip() == references[i]
        assert packet["response"] == reply
