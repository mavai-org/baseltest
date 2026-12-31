"""Explore nine development requests and compare two revisions on a held-out corpus."""

import argparse
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from ruamel.yaml import YAML

from baseltest.decision import compare_measurements, validate
from baseltest.decision.measure import measure_occurrences
from baseltest.declarative import explore, run
from baseltest.declarative._errors import ContractConfigurationError
from baseltest.declarative._providers import ProviderResponseError

HERE = Path(__file__).resolve().parent
LABELS = ["rice-add", "reward", "leeks", "leftovers", "rice-remove", "membership"]
CRITERION = "routes-correctly"


def rehearse(binary, fixture, output):
    yaml = YAML(typ="safe")
    with subprocess.Popen(
        [binary, "--config", fixture], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as mock:
        try:
            address = mock.stdout.readline().strip()
            assert address.startswith("http://127.0.0.1:")
            os.environ["BASELTEST_SYSTEM_ONE_PROFILES"] = json.dumps(
                {
                    "fixture": {
                        "deployment": "local-shopping",
                        "url": address + "/v1/systemone",
                        "pinned-revisions": ["mock/shopping-v1", "mock/shopping-v2"],
                    }
                }
            )

            def requests():
                with urlopen(address + "/__mock/requests", timeout=2) as response:
                    return json.load(response)

            configs = explore(
                HERE / "contract.yaml",
                samples_per_config=9,
                explorations_dir=output / "explore",
                emit=False,
            )
            assert not configs.aborted
            incumbent, candidate = configs
            assert [r.result.overall_successes for r in configs] == [7, 9]
            selected = max(configs, key=lambda row: row.result.overall_successes)
            assert selected is candidate
            services = yaml.load(HERE / "mavai-services.yaml")
            definition = services["services"]["shopping-router"]
            config = definition["configuration"]
            first = config["model"]
            second = selected.factors["model"]
            args = {
                "criterion": CRITERION,
                "occurrence_ids": LABELS,
                "gold_value": "expected-intent",
            }
            b1, e1 = measure_occurrences(
                HERE / "held-out.yaml", output / "incumbent", revision=first, **args
            )
            base = yaml.load(b1)
            evidence = json.loads(e1.read_bytes())
            triple = {k: base["covariateProfile"][k] for k in ("provider", "model", "endpoint")}
            identity = {k: base[k] for k in ("serviceContractId", "serviceName", "inputsIdentity")}
            identity["covariateProfile"] = {
                k: v for k, v in base["covariateProfile"].items() if k not in triple
            }
            manifest = {
                "schemaVersion": "mavai-decision-comparison-manifest-1",
                "incumbentBaseline": base["contentFingerprint"],
                "criterion": CRITERION,
                "incumbent": triple,
                "candidate": {**triple, "model": second},
                "identity": identity,
                "design": evidence["design"],
            }
            validate(manifest, "mavai-decision-comparison-manifest-1")
            plan = output / "manifest.json"
            plan.write_text(json.dumps(manifest, indent=2) + "\n")
            with TemporaryDirectory() as tmp:
                contract = Path(tmp) / "held-out.yaml"
                contract.write_bytes((HERE / "held-out.yaml").read_bytes())
                service_path = Path(tmp) / "mavai-services.yaml"
                del definition["explorations"]
                config["model"] = second
                yaml.dump(services, service_path)
                try:
                    run(contract, mode="test", samples=6, baseline_dir=b1.parent, emit=False)
                except ContractConfigurationError as error:
                    assert "nothing to test" in str(error)
                else:
                    raise AssertionError("ordinary test reused a different model baseline")
                b2, e2 = measure_occurrences(
                    contract,
                    output / "candidate",
                    revision=second,
                    candidate_manifest=plan,
                    incumbent_baseline=b1,
                    **args,
                )
                report = compare_measurements(
                    plan, b1, b2, incumbent_evidence=e1, candidate_evidence=e2
                )
                assert report["counts"] == {
                    "bothCorrect": 4,
                    "incumbentOnly": 1,
                    "candidateOnly": 1,
                    "neitherCorrect": 0,
                }
                (output / "comparison.json").write_text(json.dumps(report, indent=2) + "\n")
                assert compare_measurements(plan, b1, b2)["status"] == "aggregate-only"
                sent = requests()
                assert len(sent) == 30
                question = config["questions"]["intent"]
                for entry in sent:
                    assert entry["body"] == {
                        "state": entry["body"]["state"],
                        "model": entry["model"],
                        "questions": {
                            "intent": {
                                "type": "choice",
                                "instructions": question["instructions"],
                                "criteria": question["labels"],
                            }
                        },
                    }
                config["deadline-ms"] = 50
                yaml.dump(services, service_path)
                try:
                    measure_occurrences(
                        contract,
                        output / "ineligible",
                        revision=second,
                        candidate_manifest=plan,
                        incumbent_baseline=b1,
                        **args,
                    )
                except ValueError as error:
                    assert "frozen comparison" in str(error)
                else:
                    raise AssertionError("different deadline accepted")
                assert len(requests()) == len(sent)
                config["model"] = "mock/shopping-faults-v1"
                yaml.dump(services, service_path)
                faults = run(
                    contract, mode="measure", samples=3, baseline_dir=output / "faults", emit=False
                )
                recovered, malformed, timeout = faults.samples
                assert recovered.attempts == 2 and recovered.delivery_cause is None
                assert (
                    malformed.attempts == 1
                    and malformed.delivery_cause.value == "unusable-response"
                )
                assert timeout.attempts == 2 and timeout.delivery_cause.value == "client-deadline"
                try:
                    run(
                        contract,
                        mode="measure",
                        samples=1,
                        baseline_dir=output / "faults",
                        emit=False,
                    )
                except ProviderResponseError as error:
                    assert error.status == 403
                else:
                    raise AssertionError("provider rejection counted as a sample")
            print(json.dumps(report["counts"], sort_keys=True))
        finally:
            mock.terminate()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("binary", "fixture", "output"):
        parser.add_argument(name, type=Path)
    options = parser.parse_args()
    rehearse(options.binary.resolve(), options.fixture.resolve(), options.output)
