"""Exercise the family's identity vectors with the declarations a user can load."""

import json
import os
import shutil
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from baseltest import Bindings
from baseltest.declarative import run
from baseltest.declarative._errors import ContractConfigurationError
from baseltest.declarative._instantiate._assessment import assessment_fingerprint
from baseltest.declarative._parser import load_contract
from baseltest.declarative._runner._load import load_for_run
from baseltest.declarative._sizing._criteria import resolve_contract_baseline

FORMATS = Path(__file__).parent / "formats/corpus"
VECTORS = json.loads((FORMATS / "bindings/identity.json").read_text())["vectors"]
YAML_READER = YAML(typ="safe")


@pytest.mark.parametrize("vector", VECTORS, ids=[case["name"] for case in VECTORS])
def test_assessment_vector(tmp_path: Path, vector: dict) -> None:
    is_set = vector["kind"] == "set"
    source = "contract-bound-passages.yaml" if is_set else "contract-bound-visitor.yaml"
    declaration = YAML_READER.load((FORMATS / "valid" / source).read_text())
    inputs = []
    for question, operand in vector["resolvedEntries"]:
        if is_set:
            values = {"passage-ids": operand, **vector.get("unused", {})}
        else:
            target = vector["rubricFile"]
            (tmp_path / target).write_text(operand)
            values = {"reference-answer": {"file": f"./{target}"}}
        inputs.append({"input": question, "values": values})
    path = tmp_path / "contract.yaml"
    path.write_text(json.dumps({**declaration, "inputs": inputs}))
    assert assessment_fingerprint(load_contract(path)) == vector["digest"]


def test_size_and_test_select_the_same_whole_assessment(tmp_path: Path) -> None:
    contract = tmp_path / "contract.yaml"
    original = (FORMATS / "valid/contract-bound-passages.yaml").read_text()
    records = tmp_path / "records"
    bindings = Bindings()

    @bindings.binding("catalogue")
    def catalogue(question: str) -> str:
        return '["hours"]'

    contract.write_text(original)
    run(contract, mode="measure", samples=20, bindings=bindings, baseline_dir=records, emit=False)
    moved = records / "subdirectory" / "foreign-name.yml"
    moved.parent.mkdir()
    next(records.glob("*.yaml")).rename(moved)
    # A normative bar changes the procedure, not the assessment being measured.
    empirical = original.replace("    threshold: 0.8\n", "")
    contract.write_text(empirical)
    loaded = load_for_run(contract, bindings)
    resolution = resolve_contract_baseline(
        loaded.declaration, loaded.services, records, loaded.registry
    )
    assert resolution.baseline is not None and resolution.baseline.path == moved
    result = run(contract, samples=2, bindings=bindings, baseline_dir=records, emit=False)
    assert result.criterion_results[0].decision is not None
    contract.write_text(empirical.replace("[tickets, hours]", "[different]"))
    loaded = load_for_run(contract, bindings)
    resolution = resolve_contract_baseline(
        loaded.declaration, loaded.services, records, loaded.registry
    )
    assert resolution.mismatched_keys == ("mavai:assessment/1",)
    with pytest.raises(ContractConfigurationError, match="mavai:assessment/1"):
        run(contract, samples=2, bindings=bindings, baseline_dir=records, emit=False)


def test_legacy_only_and_metadata_collision(tmp_path: Path) -> None:
    contract = tmp_path / "contract.yaml"
    shutil.copy(FORMATS / "valid/contract-legacy-passages.yaml", contract)
    assert assessment_fingerprint(load_contract(contract)) is None
    bindings = Bindings()
    with pytest.raises(ContractConfigurationError, match="reserved"):

        @bindings.binding("catalogue", covariates={"mavai:assessment/1": "forged"})
        def catalogue(question: str) -> str:
            return '["hours"]'


def test_emitted_bound_evidence_agrees_with_four_family_records(tmp_path: Path) -> None:
    from xml.etree import ElementTree

    from baseltest.declarative import explore, optimize

    oracle = FORMATS.parents[1] / "interchange/bindings"
    contract = tmp_path / "contract.yaml"
    shutil.copy(FORMATS / "valid/contract-bound-passages.yaml", contract)
    bindings = Bindings()
    ordinal = 0
    testing = False

    @bindings.binding("catalogue")
    def catalogue(question: str) -> str:
        nonlocal ordinal
        ordinal += 1
        # The normative oracle has two failures among 200 observations.
        if testing and ordinal > 4 and "entry free" in question:
            return '["tickets", "hours"]'
        return '["hours"]'

    run(
        contract,
        mode="measure",
        samples=2,
        bindings=bindings,
        baseline_dir=tmp_path / "b",
        emit=False,
    )
    testing = True
    ordinal = 0
    run(contract, samples=200, bindings=bindings, verdict_dir=tmp_path / "v", emit=False)
    testing = False

    @bindings.binding_factory("local-catalogue")
    def factory(temperature: float):
        return catalogue

    (tmp_path / "mavai-services.yaml").write_text("""
format: mavai-services/1
services:
  catalogue:
    type: local-catalogue
    configuration: {temperature: 0.5}
    explorations: [{temperature: 0.75}]
    optimizations:
      - id: tune
        stepper: linear-sweep
        stepper-config: {key: temperature, step: 0.25, stop: 0.75}
        max-iterations: 1
""")
    explore(
        contract,
        samples_per_config=2,
        bindings=bindings,
        explorations_dir=tmp_path / "e",
        emit=False,
    )
    optimize(
        contract,
        samples_per_iteration=2,
        bindings=bindings,
        optimizations_dir=tmp_path / "o",
        emit=False,
    )

    def read(path):
        return YAML_READER.load(path.read_text())

    def check_criterion(actual, expected):
        assert actual["standings"] == expected["standings"]
        for key in ("trials", "successes", "procedure", "pass", "fail", "observedPassRate"):
            if key in expected:
                assert actual[key] == expected[key]
        dist = actual["failureDistribution"]
        assert [{k: r[k] for k in ("condition", "count", "inputIndex")} for r in dist] == expected[
            "failureDistribution"
        ]

    baseline = read(next((tmp_path / "b").glob("*.yaml")))
    expected_baseline = read(oracle / "baseline-bound-passages.yaml")
    assert baseline["covariateProfile"] == expected_baseline["covariateProfile"]
    check_criterion(
        baseline["criteria"]["expected-passages"],
        expected_baseline["criteria"]["expected-passages"],
    )
    for mode, d in [("explore", "e"), ("optimize", "o")]:
        expected = read(oracle / f"{mode}-bound-passages.yaml")
        for path in (tmp_path / d).rglob("*.yaml"):
            actual = read(path)
            if mode == "optimize":
                actual = actual["iterations"][0]
                oracle_iteration = expected["iterations"][0]
            else:
                oracle_iteration = expected
            assert "resultProjection" not in actual
            actual_stats = actual["statistics"]
            oracle_stats = oracle_iteration["statistics"]
            check_criterion(
                actual_stats["criteria"]["expected-passages"],
                oracle_stats["criteria"]["expected-passages"],
            )
            assert [r["inputIndex"] for r in actual_stats["failureDistribution"]] == [1]
    actual_xml = ElementTree.parse(next((tmp_path / "v").rglob("*.xml")))
    expected_xml = ElementTree.parse(oracle / "verdict-1.11-bound-passages.xml")
    for tag in (
        "per-criterion/{*}criterion",
        "postcondition-standings/{*}criterion/{*}row",
        "observed",
        "verdict",
    ):
        expected_nodes = expected_xml.findall(f".//{{*}}{tag}")
        actual_nodes = actual_xml.findall(f".//{{*}}{tag}")
        assert expected_nodes
        for got, want in zip(actual_nodes, expected_nodes, strict=True):
            assert {k: got.get(k) for k in want.attrib} == want.attrib


def test_truncation_elision_and_selection_preserve_scoring(tmp_path: Path) -> None:
    contract = tmp_path / "case.yaml"
    target = "🎟" * 280
    contract.write_text(
        json.dumps(
            {
                "format": "mavai-contract/1",
                "contract": "tickets",
                "service": "catalogue",
                "transforms": {"doc": "json"},
                "criteria": [
                    {
                        "name": "codes",
                        "postconditions": [
                            {"parses": "doc"},
                            {"in": "doc", "path": "$.ticket", "equals": {"from-input": "ticket"}},
                        ],
                    },
                    {"name": "mentioned", "contains": "ticket"},
                ],
                "inputs": [{"input": "admit", "values": {"ticket": target}}],
            },
            ensure_ascii=False,
        )
    )
    long_reply = "A" + "🦋" * 275
    replies = iter([target, target, long_reply, "B", "C", "D", "E", long_reply])
    bindings = Bindings()

    @bindings.binding("catalogue")
    def catalogue(question: str) -> str:
        return json.dumps({"ticket": next(replies), "private": "OMIT THIS RESPONSE SIBLING"})

    run(
        contract,
        mode="measure",
        samples=8,
        bindings=bindings,
        baseline_dir=tmp_path / "out",
        emit=False,
    )
    text = next((tmp_path / "out").glob("*.yaml")).read_text()
    assert "OMIT THIS RESPONSE SIBLING" not in text
    stats = YAML_READER.load(text)["criteria"]["codes"]
    assert (stats["successes"], stats["trials"]) == (2, 8)
    row = stats["standings"]["rows"][1]
    assert row["expected"] == '"' + "🎟" * 254 + "…"
    assert [v["excerpt"] for v in row["observed"]] == ['"A' + "🦋" * 253 + "…", '"B"', '"C"', '"D"']
    assert [v["count"] for v in row["observed"]] == [2, 1, 1, 1]
    assert all(not v["held"] for v in row["observed"])
    assert row["elided"] == 3


def test_distinct_assessments_and_historical_records_remain_discoverable(tmp_path: Path) -> None:
    from baseltest.baseline import read_baseline, resolve_baseline

    contract = tmp_path / "contract.yaml"
    source = (FORMATS / "valid/contract-bound-passages.yaml").read_text()
    records = tmp_path / "records"
    bindings = Bindings()

    @bindings.binding("catalogue")
    def catalogue(question: str) -> str:
        return '["hours"]'

    historical = source.replace("equals-set: {from-input: passage-ids}", "equals-set: [hours]")
    for declaration in (historical, source, source.replace("tickets, hours", "changed, hours")):
        contract.write_text(declaration)
        run(
            contract, mode="measure", samples=2, bindings=bindings, baseline_dir=records, emit=False
        )
    paths = list(records.glob("*.yaml"))
    assert len(paths) == 3
    for path in paths:
        rec = read_baseline(path)
        assert (
            resolve_baseline(
                records,
                rec.contract_id,
                rec.service_name,
                rec.inputs_identity,
                rec.covariate_profile,
                judge_bindings=rec.judge_bindings,
            ).baseline
            == rec
        )
    old = next(read_baseline(p) for p in paths if not read_baseline(p).covariate_profile)
    found = resolve_baseline(records, "other contract", old.service_name, old.inputs_identity, {})
    assert not found.matched
    # Prove the missing-covariate case in isolation.
    only_old = tmp_path / "old"
    only_old.mkdir()
    shutil.copy(old.path, only_old / "renamed.yml")
    contract.write_text(source)
    loaded = load_for_run(contract, bindings)
    assert resolve_contract_baseline(
        loaded.declaration, loaded.services, only_old, loaded.registry
    ).mismatched_keys == ("mavai:assessment/1",)


@pytest.mark.parametrize(
    "baseline",
    [
        Path(p)
        for p in os.environ.get(
            "MAVAI_BOUND_BASELINES",
            str(FORMATS.parents[1] / "interchange/bindings/baseline-bound-passages.yaml"),
        ).split(os.pathsep)
    ],
)
def test_external_bound_baseline(baseline: Path, tmp_path: Path) -> None:
    records = tmp_path / "history"
    nested = records / "from-another-producer"
    nested.mkdir(parents=True)
    shutil.copy(baseline, nested / "foreign-name.yml")
    contract = tmp_path / "contract.yaml"
    source = (FORMATS / "valid/contract-bound-passages.yaml").read_text()
    bindings = Bindings()

    @bindings.binding("catalogue")
    def catalogue(question: str) -> str:
        pytest.fail("Resolving a record must not invoke the service")

    for same in (True, False):
        contract.write_text(source if same else source.replace("tickets, hours", "free, hours"))
        loaded = load_for_run(contract, bindings)
        resolution = resolve_contract_baseline(
            loaded.declaration, loaded.services, records, loaded.registry
        )
        if YAML_READER.load(baseline)["schemaVersion"] == "mavai-baseline-1":
            # Historical evidence is readable but has no complete assignment proof.
            from baseltest.baseline import read_baseline

            assert read_baseline(baseline).criteria["expected-passages"].trials == 2
            assert not resolution.matched and "remeasure" in resolution.reason
        elif same:
            assert resolution.baseline is not None, resolution.reason
            assert resolution.baseline.criteria["expected-passages"].successes == 1
            assert resolution.baseline.criteria["expected-passages"].trials == 2
        else:
            assert resolution.mismatched_keys == ("mavai:assessment/1",)
