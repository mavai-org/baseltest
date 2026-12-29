"""Scoring of the three audio clips in the worked speech-to-text contract."""

import random
from pathlib import Path

import pytest

from baseltest.contract import Outcome
from baseltest.declarative import run

CONTRACT = Path(__file__).resolve().parents[2] / "examples/speech-to-text/transcription.yaml"


@pytest.mark.parametrize(("draw", "expected"), [(0.0, Outcome.PASSED), (0.99, Outcome.FAILED)])
def test_transcription_scores_each_clip(
    draw: float, expected: Outcome, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(random, "random", lambda: draw)
    result = run(CONTRACT, mode="measure", samples=3, emit=False, baseline_dir=tmp_path)

    assert sorted(sample.input_index for sample in result.samples) == [0, 1, 2]
    for sample in result.samples:
        assert [status for _, status in sample.postconditions] == [Outcome.PASSED, expected]
        assert sample.passed == (expected is Outcome.PASSED)
