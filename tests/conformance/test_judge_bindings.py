"""Replay released check assignment semantics and byte-preserved family records."""

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from baseltest.baseline import read_baseline, resolve_baseline
from baseltest.baseline.writer import baseline_filename_for
from baseltest.declarative._instantiate._assessment import judge_bindings
from baseltest.declarative._parser import Form, FormDeclaration, parse_contract

DATA = Path(__file__).with_name("judge-bindings")
RECORDS = DATA / "records"
EXPORTS = DATA / "exports"


def lookup(path, active):
    return resolve_baseline(
        path,
        active.contract_id,
        active.service_name,
        active.inputs_identity,
        active.covariate_profile,
        active.decision_judge_identity,
        judge_bindings=active.judge_bindings,
    )


@pytest.mark.parametrize("case", json.loads((DATA / "selection.json").read_bytes()))
def test_selection(case, tmp_path):
    active = read_baseline(RECORDS / (case["current"] + ".yaml"))
    paths = {}
    for i, name in enumerate(case["candidates"]):
        filename = (
            baseline_filename_for(active.contract_id, active.service_name, active.inputs_identity)
            if case.get("hint") == name
            else f"{i}-{name}.yaml"
        )
        paths[name] = tmp_path / filename
        paths[name].write_bytes((RECORDS / (name + ".yaml")).read_bytes())
    selection = lookup(next(iter(paths.values())) if case.get("explicit") else tmp_path, active)
    if "select" in case:
        assert selection.baseline.path == paths[case["select"]]
        assert selection.baseline.sample_count == case["expectedSamples"]
    else:
        assert not selection.matched and selection.reason
    if "errors" in case:
        for diagnostic, error in zip(selection.diagnostics, case["errors"], strict=True):
            assert error in diagnostic


def test_original_exports():
    rows = (DATA / "SHA256SUMS").read_text().splitlines()
    assert len(rows) == 10
    for row in rows:
        digest, filename = row.split()
        path = DATA / filename
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
        stored = read_baseline(path)
        selection = lookup(path, stored)
        if stored.contract_id == "qualify-reference-checker":
            assert not selection.matched and "descriptive-only" in selection.reason
        else:
            assert selection.baseline == stored
            if stored.contract_id == "museum-hours":
                assert stored.sample_count == 10
                assert stored.decision_judge_identity["reference-checker"]["state"] == "verified"
    legacy = read_baseline(DATA / "baseline-museum-choice.yaml")
    assert legacy.sample_count == 10
    assert lookup(legacy.path, legacy).matched
    assert "remeasure" in lookup(legacy.path, read_baseline(RECORDS / "choice.yaml")).reason


@pytest.mark.parametrize("bad", ["confidence", "unknown", "tampered", "brokenHint", "listVersion"])
def test_invalid_explicit_and_discovery(tmp_path, bad):
    source = next(EXPORTS.glob("advice.reference*"))
    active = read_baseline(source)
    invalid = tmp_path / baseline_filename_for(
        active.contract_id, active.service_name, active.inputs_identity
    )
    if bad == "confidence":
        body = (
            source.read_bytes()
            .split(b"contentFingerprint:")[0]
            .replace(b"confidenceLevel: 0.95", b"confidenceLevel: 2.0")
        )
        invalid.write_bytes(
            body
            + b'contentFingerprint: "sha256:'
            + hashlib.sha256(body).hexdigest().encode()
            + b'"\n'
        )
    else:
        invalid.write_bytes((RECORDS / (bad + ".yaml")).read_bytes())
    with pytest.raises(ValueError):
        read_baseline(invalid)
    rejected = lookup(tmp_path, active)
    assert not rejected.matched and invalid.name in rejected.reason
    if bad == "confidence":
        assert "invalid-record" in rejected.reason and "confidenceLevel" in rejected.reason
    valid = tmp_path / "1-valid.yaml"
    valid.write_bytes(source.read_bytes())
    assert not lookup(invalid, active).matched
    assert lookup(tmp_path, active).baseline.path == valid


def _form(text):
    if text == "deterministic":
        return FormDeclaration(Form.CONTAINS, "hello")
    mode, name = text.split(":")
    return FormDeclaration(Form.JUDGE, name, optional=mode == "optional")


@pytest.mark.parametrize(
    "case", json.loads((DATA / "declaration-cases.json").read_bytes()), ids=lambda c: c["name"]
)
def test_pre_dispatch_declarations(case):
    declaration = parse_contract("""format: mavai-contract/1
contract: advice
service: echo
inputs: [hello]
criteria:
  - name: advice
    contains: hello
""")
    rows = case["occurrences"]
    forms = []
    if rows:
        for column in zip(*(row["criterion"] for row in rows), strict=True):
            variants = tuple(map(_form, column))
            forms.append(replace(variants[0], variants=variants))
    declaration = replace(
        declaration,
        inputs=tuple(range(len(rows))),
        expected_pairs=tuple(
            (i, i, tuple(map(_form, row.get("sparse", [])))) for i, row in enumerate(rows)
        ),
        criteria=(replace(declaration.criteria[0], forms=tuple(forms)),),
    )
    profile = {
        "judge:" + text.split(":")[1]: "fingerprint"
        for row in rows
        for text in row["criterion"] + row.get("sparse", [])
        if ":" in text
    }
    if case.get("assessmentProven"):
        profile["mavai:assessment/1"] = "a" * 64
    binding = judge_bindings(declaration, profile)
    if isinstance(case["expect"], str):
        assert binding["ineligibleReason"] == case["expect"]
    else:
        assert [[s["slot"], s["judge"], s["optional"]] for s in binding["sites"]] == case["expect"]


@pytest.mark.parametrize(
    "old,new,error",
    [
        (b"confidenceLevel: 0.95", b"confidenceLevel: .nan", "invalid-record"),
        (b"confidenceLevel: 0.95", b"confidenceLevel: .inf", "invalid-record"),
        (b"confidenceLevel: 0.95", b"confidenceLevel: 0.95\nextra: {2: a}", "invalid-mapping"),
        (b"check-judge/1", b"check-judge/2", "unsupported-component"),
        (b"slot: 1", b"slot: 0", "invalid-site"),
        (b"slot: 0", b"slot: 3", "invalid-site"),
        (b"criterion: advice", b"criterion: missing", "invalid-site"),
        (b"fingerprint: aaaaaaaaaaa1", b"fingerprint: wrong", "instrument-conflict"),
        (
            b"judge:safety: aaaaaaaaaaa1",
            b"judge:safety: aaaaaaaaaaa1\n  judge:unused: extra",
            "instrument-conflict",
        ),
        (b'"checkIndex": 0', b'"checkIndex": 1', "evidence-conflict"),
        (b"serviceName: echo", b"serviceName: echo\nserviceName: echo", "invalid-yaml"),
    ],
)
def test_invalid_rehashed_records(tmp_path, old, new, error):
    source = RECORDS / ("choice.yaml" if error == "evidence-conflict" else "java.yaml")
    body = source.read_bytes().split(b"contentFingerprint:")[0]
    assert old in body
    body = body.replace(old, new)
    invalid = tmp_path / "invalid.yaml"
    invalid.write_bytes(
        body + b"contentFingerprint: sha256:" + hashlib.sha256(body).hexdigest().encode() + b"\n"
    )
    with pytest.raises(ValueError, match=error):
        read_baseline(invalid)
    active = read_baseline(source)
    rejected = lookup(tmp_path, active)
    assert not rejected.matched and error in rejected.reason
    compatible = tmp_path / "valid.yaml"
    compatible.write_bytes(source.read_bytes())
    assert lookup(tmp_path, active).baseline.path == compatible


def test_fractional_milliseconds_are_preserved(tmp_path):
    source = EXPORTS / "file.yaml"
    assert read_baseline(source).latency.sorted_passing_latencies_ms == (0,) * 100
    body = source.read_bytes().split(b"contentFingerprint:")[0]
    body = body.replace(b'"p50Ms":0', b'"p50Ms":0.75').replace(
        b"[" + b"0," * 99 + b"0]", b"[" + b"0.75," * 99 + b"0.75]"
    )
    path = tmp_path / "fractional.yaml"
    path.write_bytes(
        body + b"contentFingerprint: sha256:" + hashlib.sha256(body).hexdigest().encode() + b"\n"
    )
    latency = read_baseline(path).latency
    assert dict(latency.percentiles)["p50Ms"] == 0.75
    assert latency.sorted_passing_latencies_ms == (0.75,) * 100
