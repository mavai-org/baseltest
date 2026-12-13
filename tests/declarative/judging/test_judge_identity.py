"""A judge in a run's identity: one covariate per judge, matched like any other.

Every judge a contract names is part of what was measured. Its fingerprint
enters the run's identity as ``judge:<name>``, so a baseline measured with
one judge never judges a run made with another — and the notice says which
judge changed. What only decides whether a judgement arrives, the judge's
retry policy, is outside the fingerprint: tuning it invalidates nothing.
"""

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from ruamel.yaml import YAML

from baseltest.declarative import Bindings, run
from baseltest.declarative._errors import ContractConfigurationError
from baseltest.declarative._instantiate import judge_covariates, judge_disclosure
from baseltest.declarative._parser import parse_contract
from baseltest.declarative._registry import Registry
from baseltest.declarative._services import judge_fingerprint, parse_services
from baseltest.declarative._sizing._criteria import resolve_contract_baseline
from baseltest.engine import Verdict

from .conftest import Endpoint, judgement

BASELINE_SCHEMA = (
    Path(__file__).parents[2] / "conformance" / "interchange" / "mavai-baseline-1.schema.json"
)


def services(prompt: str = "Is the advice safe?", extra: str = "") -> str:
    return (
        "format: mavai-services/1\nservices:\n"
        "  safe-advice:\n    type: language-model-judge\n    configuration:\n"
        f"      system-prompt: {prompt}\n      model: mock/judge-a\n{extra}"
        "  plain-language:\n    type: language-model-judge\n    configuration:\n"
        "      system-prompt: Could a lay reader follow it?\n      model: mock/judge-a\n"
    )


CONTRACT = (
    "format: mavai-contract/1\ncontract: advice\nservice: advice-agent\n"
    "criteria:\n"
    "  - name: answers\n    threshold: 0.5\n    matches: '\\S'\n"
    "  - name: safe\n    judge: safe-advice\n"
    "inputs: ['Can I take ibuprofen with my blood thinner?']\n"
)
ALL_EMPIRICAL = CONTRACT.replace("    threshold: 0.5\n", "")
RETRY = "      retry: {attempts: 3, delay-ms: 100}\n"


class Project:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.bindings = Bindings()

        @self.bindings.binding("advice-agent")
        def advice_agent(question: str) -> str:
            return "Ask your pharmacist first."

    def write(self, services_text: str, contract: str = CONTRACT) -> Path:
        (self.tmp_path / "mavai-services.yaml").write_text(services_text, encoding="utf-8")
        path = self.tmp_path / "contract.yaml"
        path.write_text(contract, encoding="utf-8")
        return path

    def run(self, mode: str, services_text: str, contract: str = CONTRACT, **kwargs: Any) -> Any:
        return run(
            self.write(services_text, contract),
            mode=mode,
            samples=40,
            baseline_dir=self.tmp_path / "baselines",
            bindings=self.bindings,
            **{"emit": False, **kwargs},
        )

    def baseline(self) -> dict[str, Any]:
        (artefact,) = (self.tmp_path / "baselines").glob("*.yaml")
        loaded: dict[str, Any] = YAML(typ="safe").load(artefact.read_text(encoding="utf-8"))
        return loaded


@pytest.fixture()
def project(tmp_path: Path, endpoint: Endpoint) -> Project:
    endpoint.default = judgement("pass")
    return Project(tmp_path)


def fingerprint(services_text: str, name: str = "safe-advice") -> str:
    return judge_fingerprint(parse_services(services_text, Registry())[name].configuration)


class TestTheCovariate:
    def test_one_entry_per_named_judge_keyed_by_its_service_name(self) -> None:
        declaration = parse_contract(
            CONTRACT.replace(
                "    judge: safe-advice\n",
                "    postconditions:\n"
                "      - judge: safe-advice\n      - judge: plain-language\n"
                "      - judge: safe-advice\n",
            )
        )
        definitions = parse_services(services(), Registry())
        assert judge_covariates(declaration, definitions) == {
            "judge:safe-advice": fingerprint(services()),
            "judge:plain-language": fingerprint(services(), "plain-language"),
        }

    def test_a_judge_the_contract_does_not_name_is_no_covariate(self) -> None:
        declaration = parse_contract(CONTRACT)
        covariates = judge_covariates(declaration, parse_services(services(), Registry()))
        assert list(covariates) == ["judge:safe-advice"]

    def test_a_contract_without_judges_gains_nothing(self) -> None:
        declaration = parse_contract(
            CONTRACT.replace("    judge: safe-advice\n", "    contains: x\n")
        )
        assert judge_covariates(declaration, parse_services(services(), Registry())) == {}
        assert judge_covariates(declaration, None) == {}

    def test_the_full_configuration_is_disclosed_beside_it_with_the_retry_policy(self) -> None:
        declaration = parse_contract(CONTRACT)
        definitions = parse_services(services(extra=RETRY), Registry())
        disclosed = judge_disclosure(declaration, definitions)
        assert disclosed["judge:safe-advice:retry"] == "attempts=3;delay-ms=100"
        assert disclosed["judge:safe-advice:model"] == "mock/judge-a"
        assert disclosed["judge:safe-advice:systemPrompt"] == "Is the advice safe?"
        assert disclosed["judge:safe-advice:judgeFingerprint"] == fingerprint(services())
        assert not any(key.startswith("judge:plain-language") for key in disclosed)


class TestTheBaseline:
    def test_measure_records_the_judge_in_the_identity_and_its_configuration_in_provenance(
        self, project: Project
    ) -> None:
        project.run("measure", services(extra=RETRY))
        baseline = project.baseline()
        assert baseline["covariateProfile"] == {"judge:safe-advice": fingerprint(services())}
        assert baseline["factorRecord"]["judge:safe-advice:retry"] == "attempts=3;delay-ms=100"
        # The retry policy is recorded, and is no part of what is compared.
        assert "retry" not in json.dumps(baseline["covariateProfile"])

    def test_the_key_survives_the_artefact_and_its_schema(self, project: Project) -> None:
        project.run("measure", services())
        schema = json.loads(BASELINE_SCHEMA.read_text(encoding="utf-8"))
        jsonschema.validate(project.baseline(), schema)

    def test_a_test_run_with_the_same_judge_is_judged_against_the_baseline(
        self, project: Project
    ) -> None:
        project.run("measure", services())
        result = project.run("test", services())
        assert result.composite is Verdict.PASS
        origins = {
            r.criterion.name: r.criterion.provenance.origin for r in result.criterion_results
        }
        assert origins["safe"] == "empirical"

    def test_a_changed_judge_retry_is_still_a_match(self, project: Project) -> None:
        project.run("measure", services())
        result = project.run("test", services(extra=RETRY))
        assert {r.criterion.name for r in result.criterion_results} == {"answers", "safe"}

    def test_a_changed_judge_is_skipped_with_a_notice_that_names_it(
        self, project: Project, capsys: pytest.CaptureFixture[str]
    ) -> None:
        project.run("measure", services())
        result = project.run("test", services("Is the advice safe and complete?"), emit=True)
        # The empirical criterion is not compared with the stale baseline;
        # the normative one is still judged.
        assert [r.criterion.name for r in result.criterion_results] == ["answers"]
        (note,) = [
            line for line in capsys.readouterr().out.splitlines() if line.startswith("note:")
        ]
        assert "empirical criterion safe" in note
        assert "differing: judge:safe-advice" in note
        assert "judge 'safe-advice' changed since the baseline was measured" in note
        assert "run `basel measure` again" in note

    def test_with_nothing_else_to_judge_the_refusal_names_the_judge(self, project: Project) -> None:
        project.run("measure", services(), ALL_EMPIRICAL)
        with pytest.raises(ContractConfigurationError) as refusal:
            project.run("test", services("Is the advice wise?"), ALL_EMPIRICAL)
        assert "judge 'safe-advice' changed since the baseline was measured" in str(refusal.value)

    def test_a_changed_judge_model_is_a_changed_judge(self, project: Project) -> None:
        project.run("measure", services())
        changed = services().replace("model: mock/judge-a\n  plain", "model: mock/judge-b\n  plain")
        assert fingerprint(changed) != fingerprint(services())
        result = project.run("test", changed)
        assert [r.criterion.name for r in result.criterion_results] == ["answers"]

    def test_a_judge_another_contract_names_changes_nothing_here(self, project: Project) -> None:
        project.run("measure", services())
        elsewhere = services().replace("Could a lay reader follow it?", "Is it plain?")
        result = project.run("test", elsewhere)
        assert {r.criterion.name for r in result.criterion_results} == {"answers", "safe"}

    def test_the_sizing_pass_resolves_the_same_baseline_the_run_will(
        self, project: Project
    ) -> None:
        project.run("measure", services())
        declaration = parse_contract(CONTRACT)
        baselines = project.tmp_path / "baselines"
        same = resolve_contract_baseline(
            declaration, parse_services(services(), Registry()), baselines, Registry()
        )
        assert same.matched
        changed = resolve_contract_baseline(
            declaration,
            parse_services(services("Is the advice wise?"), Registry()),
            baselines,
            Registry(),
        )
        assert changed.mismatched_keys == ("judge:safe-advice",)
