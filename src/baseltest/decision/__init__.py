"""Explicit comparison of two saved System One measurements."""

import json
from importlib.resources import files
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from baseltest.baseline.reader import load_baseline_document

from ._comparison import compare, fingerprint


def validate(record: dict[str, Any], version: str) -> None:
    schema = files(__package__).joinpath("schemas", version + ".schema.json").read_text()
    Draft202012Validator(json.loads(schema)).validate(record)


def compare_measurements(
    manifest_path: Path,
    incumbent_baseline: Path,
    candidate_baseline: Path,
    *,
    incumbent_evidence: Path | None = None,
    candidate_evidence: Path | None = None,
) -> dict[str, Any]:
    """Verify saved identities and compare occurrences without invoking either service."""
    raw = manifest_path.read_bytes()
    manifest = json.loads(raw)
    validate(manifest, "mavai-decision-comparison-manifest-1")
    sources: dict[str, Any] = {"manifest": fingerprint(raw)}
    baselines = {}
    evidence: dict[str, Any] = {}
    for side, baseline_path, evidence_path in (
        ("incumbent", incumbent_baseline, incumbent_evidence),
        ("candidate", candidate_baseline, candidate_evidence),
    ):
        baseline = load_baseline_document(baseline_path)
        validate(baseline, "mavai-baseline-1")
        baselines[side] = baseline
        sources[side + "Baseline"] = baseline["contentFingerprint"]
        evidence[side] = None
        sources[side + "Evidence"] = None
        if evidence_path is not None:
            raw = evidence_path.read_bytes()
            evidence[side] = json.loads(raw)
            validate(evidence[side], "mavai-decision-occurrences-1")
            sources[side + "Evidence"] = fingerprint(raw)
    report = compare(manifest, baselines, evidence, sources)
    validate(report, "mavai-decision-comparison-1")
    return report
