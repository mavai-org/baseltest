"""Foreign measurements reach TEST and risk pricing only after assignment matching."""

import json
from pathlib import Path

import pytest

from baseltest.declarative import Bindings, run
from baseltest.declarative._errors import ContractConfigurationError
from baseltest.declarative._instantiate import _baseline, _judges
from baseltest.declarative._runner._load import load_for_run
from baseltest.declarative._sizing import SizingRefusalError, _criteria, resolve_test_sizing
from baseltest.engine import ConfigurationRefusedError
from baseltest.statistics import design_power, resolved_power, resolved_sizing

from .conftest import judgement

DATA = Path(__file__).parents[2] / "conformance/judge-bindings"
EXPORTS = DATA / "exports"
ORACLE = DATA / "records"
REFERENCE = next(EXPORTS.glob("advice.reference*"))
SWAP = next(EXPORTS.glob("advice.other*"))


@pytest.mark.parametrize(
    "winner,loser,count,reverse",
    [
        (REFERENCE, SWAP, 100, False),
        (SWAP, REFERENCE, 1000, True),
        (EXPORTS / "file.yaml", EXPORTS / "file-swap.yaml", 100, False),
        (EXPORTS / "file-swap.yaml", EXPORTS / "file.yaml", 1000, True),
        (ORACLE / "largeCompatible.yaml", ORACLE / "largeSwap.yaml", 1000, False),
        (ORACLE / "smallCompatible.yaml", ORACLE / "largeSwap.yaml", 1, False),
    ],
)
def test_assignment_before_sizing(winner, loser, count, reverse, endpoint, tmp_path, monkeypatch):
    endpoint.default = judgement("pass")
    file_pair = winner.name.startswith("file")
    contract, service = "advice", "advice"
    judges = {"safety": "aaaaaaaaaaa1", "clarity": "bbbbbbbbbbb2"}
    identity = "sha256:1ef44c62b760e241638315d4abbdbaccd1f88669d76117a124cf12e4ccbee2c8"
    if file_pair:
        contract, service = "judged-pair", "echo-service"
        judges = {"mentions-aspirin": "114b34fa", "approves": "823b2dc1"}
        identity = "sha256:edf5bae3ceccc341e87ee08e96e5e9c07402cb2055d5f01152d2bc71e3c7f44e"
    elif winner.parent == ORACLE:
        service, identity = "echo", "b7d41f0c9a2e"
    # Supply the producer's opaque input and instrument fingerprints. Both
    # consumers still derive every slot from the independently declared checks.
    for module in (_criteria, _baseline):
        monkeypatch.setattr(module, "inputs_fingerprint", lambda _: identity)
    monkeypatch.setattr(
        _judges, "judge_fingerprint", lambda config: judges[config.model.system_prompt]
    )
    bindings = Bindings()
    calls = []

    def subject(question: str) -> str:
        calls.append(question)
        return "yes"

    services = {
        name: {
            "type": "language-model-judge",
            "configuration": {"model": "mock/local", "system-prompt": name},
        }
        for name in judges
    }
    if file_pair:

        @bindings.binding_factory("echo-model")
        def factory(prefix: str):
            return subject

        services[service] = {"type": "echo-model", "configuration": {"prefix": "echo:"}}
    else:
        bindings.binding(service)(subject)
    (tmp_path / "mavai-services.yaml").write_text(
        json.dumps({"format": "mavai-services/1", "services": services})
    )
    path = tmp_path / "contract.yaml"
    fixed = [{"judge": name} for name in judges]
    criteria = [
        {"name": "advice", "tolerate": 0.8, "postconditions": fixed[::-1] if reverse else fixed}
    ]
    if file_pair:
        criteria.append({"name": "fixed", "tolerate": 0.8, "postconditions": fixed})
    path.write_text(
        json.dumps(
            {
                "format": "mavai-contract/1",
                "contract": contract,
                "service": service,
                "inputs": ["question"],
                "criteria": criteria,
            }
        )
    )
    loaded = load_for_run(path, bindings)
    directory = tmp_path / "baselines"
    directory.mkdir()
    wrong = directory / ("0-" + loser.name)
    wrong.write_bytes(loser.read_bytes())
    selected = directory / ("1-" + winner.name)
    selected.write_bytes(winner.read_bytes())

    def resolve(source):
        return _criteria.resolve_contract_baseline(
            loaded.declaration, loaded.services, source, loaded.registry
        )

    assert "binding-mismatch" in resolve(wrong).reason
    with pytest.raises(ContractConfigurationError, match="binding-mismatch"):
        run(path, loaded=loaded, samples=1, baseline_dir=wrong, emit=False)
    resolution = resolve(directory)
    assert resolution.baseline.path == selected
    assert resolution.baseline.sample_count == count
    assert "binding-mismatch" in resolution.diagnostics[0]
    with pytest.raises(ConfigurationRefusedError, match="TEST_LARGER_THAN_BASELINE") as refused:
        run(path, loaded=loaded, samples=count + 1, baseline_dir=directory, emit=False)
    assert {part.limit for part in refused.value.parts} == {count}
    assert not calls and not endpoint.requests

    def size():
        return resolve_test_sizing(
            loaded.declaration,
            loaded.services,
            registry=loaded.registry,
            baseline_dir=directory,
            samples=None,
            tolerate=None,
            confidence=None,
            power=None,
            accept_weak_design=False,
            emit_json=True,
            force=False,
            say=lambda _: None,
        )

    if count == 1:
        with pytest.raises(SizingRefusalError, match="BASELINE_TOO_SMALL"):
            size()
    else:
        pricing = size()
        assert len(pricing.claims) == len(criteria)
        for claim in pricing.claims:
            assert (claim.baseline_trials, claim.baseline_successes) == (count, count)
            assert (
                pricing.samples
                == resolved_sizing(
                    count, count, 0.8, claim.alpha, claim.target_power
                ).required_samples
            )
    samples = min(count, 100)
    result = run(path, loaded=loaded, samples=samples, baseline_dir=directory, emit=False)
    assert len(calls) == samples
    assert len(result.criterion_results) == len(criteria)
    for row in result.criterion_results:
        assert row.criterion.provenance.contract_ref == selected.name
        assert row.criterion.baseline.trials == count
        assert row.power.design_power == design_power(count, samples, row.criterion.alpha, 1.0, 0.8)
        assert row.power.resolved_power == resolved_power(
            count, count, samples, row.criterion.alpha, 0.8
        )


def test_native_measure_keeps_both_assignments(tmp_path, endpoint):
    endpoint.default = judgement("pass")
    directory = tmp_path / "baselines"
    bindings = Bindings()
    calls = []

    @bindings.binding("advice")
    def advice(question: str) -> str:
        calls.append(question)
        return "yes"

    from .test_judge_identity import services

    (tmp_path / "mavai-services.yaml").write_text(services())
    path = tmp_path / "contract.yaml"

    def declare(first, second):
        path.write_text(f"""format: mavai-contract/1
contract: advice
service: advice
inputs: [question]
criteria:
  - name: advice
    postconditions:
      - judge: {first}
      - judge: {second}
  - name: fixed
    postconditions:
      - judge: safe-advice
      - judge: plain-language
""")

    options = dict(bindings=bindings, baseline_dir=directory, emit=False)
    declare("plain-language", "safe-advice")
    run(path, "measure", samples=10, **options)
    swapped = next(directory.glob("*.yaml"))
    declare("safe-advice", "plain-language")
    with pytest.raises(ContractConfigurationError, match="binding-mismatch"):
        run(path, samples=1, **options)
    assert len(calls) == 10
    run(path, "measure", samples=5, **options)
    (original,) = set(directory.glob("*.yaml")) - {swapped}
    with pytest.raises(ConfigurationRefusedError, match="TEST_LARGER_THAN_BASELINE"):
        run(path, samples=6, **options)
    assert len(calls) == 15
    result = run(path, samples=5, **options)
    assert {row.criterion.provenance.contract_ref for row in result.criterion_results} == {
        original.name
    }
    declare("plain-language", "safe-advice")
    result = run(path, samples=10, **options)
    assert {row.criterion.provenance.contract_ref for row in result.criterion_results} == {
        swapped.name
    }
