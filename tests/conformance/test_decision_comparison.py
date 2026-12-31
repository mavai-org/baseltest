"""Frozen comparisons use the identical public API as newly measured cohorts."""

import json
from pathlib import Path

import pytest

from baseltest.decision import compare_measurements

CASES = Path(__file__).parent / "decision"


@pytest.mark.parametrize("cohort", ["routing", "repeated"])
def test_full_frozen_report(cohort):
    case = CASES / cohort
    result = compare_measurements(
        case / "manifest.json",
        case / "incumbent-baseline.yaml",
        case / "candidate-baseline.yaml",
        incumbent_evidence=case / "incumbent-evidence.json",
        candidate_evidence=case / "candidate-evidence.json",
    )
    assert result == json.loads((case / "comparison.json").read_bytes())
