"""Decision judges against the shared museum oracle, mavai-R 9852ff3."""

import hashlib
import io
import json
import os
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

import jsonschema
import pytest
from ruamel.yaml import YAML

from baseltest.contract import DeliveryCause, Reply, ServiceDeliveryError
from baseltest.declarative import Bindings, explore, optimize, run
from baseltest.declarative import check_contract as check
from baseltest.declarative._errors import ContractConfigurationError
from baseltest.declarative._judging import JudgeDefectError
from baseltest.declarative._services import _decision_model
from baseltest.declarative._services._decision_judge import DecisionJudge, fingerprint, state

DATA = Path(__file__).with_name("decision-judge")


def oracle(name):
    return json.loads((DATA / (name + ".json")).read_bytes(), parse_float=Decimal)


def document(name):
    return json.loads((DATA / (name + ".json")).read_bytes())


def profile(monkeypatch, url):
    monkeypatch.setenv(
        "BASELTEST_SYSTEM_ONE_PROFILES",
        json.dumps(
            {
                "fixture": {
                    "deployment": "local-museum",
                    "url": url,
                    "model-revisions": {
                        k: oracle("identity")["effective"]["revision"]
                        for k in ("museum-v1", "mock/museum-v1")
                    },
                }
            }
        ),
    )


@pytest.mark.parametrize("row", oracle("requests"))
def test_exchange_bytes(row, monkeypatch):
    exchange = row["exchange"]
    encoded = state(exchange["input"], exchange["response"], exchange.get("rubric"))
    assert encoded == row["state"]
    assert hashlib.sha256(encoded.encode()).hexdigest() == row["stateSha256"]
    profile(monkeypatch, "http://127.0.0.1:1")
    config = document("services")["services"]["reference-checker"]["configuration"]

    def answer(request, *_):
        assert hashlib.sha256(request.data).hexdigest() == row["requestSha256"]
        return document("answers")[0]["wire"].encode()

    monkeypatch.setattr(_decision_model, "read_http", answer)
    DecisionJudge("desk-check", config).judge(
        exchange["input"], exchange["response"], exchange.get("rubric")
    )


@pytest.mark.parametrize("row", oracle("answers"), ids=lambda row: row["id"])
def test_choice(row, monkeypatch):
    profile(monkeypatch, "http://127.0.0.1:1")
    config = document("services")["services"]["reference-checker"]["configuration"]
    judge = DecisionJudge("reference-checker", config)
    if "canonical" in row:
        result = judge.decode(Reply(text=json.dumps({"answers": {"agreement": row["canonical"]}})))
    else:
        monkeypatch.setattr(_decision_model, "read_http", lambda *_: row["wire"].encode())
        result = judge.judge("Q", "A")
    e = row.get("evidence") or json.loads(row["evidenceJson"], parse_float=Decimal)
    assert (result.choice_cause or result.delivery_cause) == e["cause"]
    assert result.label == e.get("label")
    assert result.probability == e.get("probability")
    assert (result.verdict if not result.undecided_cause else "undecided") == e["outcome"]


def test_museum_on_released_server(tmp_path, monkeypatch):
    binary = os.getenv("MAVAI_DECISION_MOCK_BIN") or shutil.which("mavai-mock-lm")
    if not binary:
        pytest.skip("set MAVAI_DECISION_MOCK_BIN to exercise the released 0.2.0 server")
    assert (
        subprocess.check_output([binary, "--version"], text=True).strip() == "mavai-mock-lm 0.2.0"
    )
    museum = document("contract")
    qualifications = document("qualification")
    configs = document("services")
    desk = configs["services"]["museum-desk"]
    desk.update(
        configuration={"precision": 0.0},
        explorations=[{"precision": 1.0}],
        optimizations=[
            {
                "id": "sweep",
                "stepper": "linear-sweep",
                "stepper-config": {"key": "precision", "step": 1.0, "stop": 1.0},
                "max-iterations": 2,
            }
        ],
    )
    yaml = YAML(typ="safe")
    yaml.dump(configs, tmp_path / "mavai-services.yaml")
    bindings = Bindings()
    replies = {row["input"]: row["response"] for row in qualifications["inputs"]}

    @bindings.binding_factory("fixture-desk")
    def desk_factory(precision: float = 0.0):
        return replies.__getitem__

    rules = []
    for label, pattern in [
        ("pass", "script-pass"),
        ("fail", "script-fail"),
        ("tie", "script-tie"),
        ("pass", "Wann"),
        ("fail", "Monday"),
    ]:
        probs = {k: 0.1 for k in ["pass", "fail", "cannot-judge"]}
        if label == "tie":
            probs.update({"pass": 0.45, "fail": 0.45})
            label = "fail"
        else:
            probs[label] = 0.8
        rules.append(
            {
                "when": {"user-matches": pattern},
                "answer": {
                    "json": {
                        "agreement": {
                            "type": "choice",
                            "choice": label,
                            "confidence": probs[label],
                            "probabilities": probs,
                        }
                    }
                },
            }
        )
    scenario = tmp_path / "mock.yaml"
    yaml.dump(
        {"format": "mavai-mock-lm/1", "models": {"mock/museum-v1": {"rules": rules}}}, scenario
    )
    path = tmp_path / "contract.yaml"
    with subprocess.Popen(
        [binary, "--config", str(scenario)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as mock:
        try:
            address = mock.stdout.readline().strip()
            assert address.startswith("http://127.0.0.1:")
            profile(monkeypatch, address + "/v1/systemone")
            assert (
                fingerprint(configs["services"]["reference-checker"]["configuration"])
                == oracle("identity")["vectors"][0]["fingerprint"]
            )

            configs["services"]["reference-checker"]["configuration"]["model"] = "mock/museum-v1"
            yaml.dump(configs, tmp_path / "mavai-services.yaml")

            def requests():
                with urlopen(address + "/__mock/requests", timeout=2) as response:
                    return [r["body"] for r in json.load(response)]

            yaml.dump(museum, path)
            check(path, bindings=bindings)
            assert requests() == []
            args = dict(emit=False, bindings=bindings)
            result = run(path, mode="measure", samples=10, baseline_dir=tmp_path / "base", **args)
            group = result.criterion_results[0].judges[0].choice_checks[0].group()
            assert group["counts"] == {"pass": 5, "fail": 5}
            assert len(group["examples"]) == 3
            assert requests() == [
                dict(oracle("requests")[i]["request"], model="mock/museum-v1") for i in [0, 3] * 5
            ]
            baseline = yaml.load(next((tmp_path / "base").rglob("*.yaml")))
            assert baseline["criteria"]["agrees"]["judgeEvidence"] == json.loads(
                json.dumps([group], default=float)
            )
            assert baseline["decisionJudgeIdentity"]["reference-checker"]["state"] == "verified"
            assert (
                baseline["covariateProfile"]["mavai:assessment/1"]
                == oracle("assessment")["original"]["assessment"]
            )
            for kind, entries in [
                (
                    "explore",
                    explore(path, samples_per_config=2, explorations_dir=tmp_path / "ex", **args),
                ),
                (
                    "optimize",
                    optimize(
                        path, samples_per_iteration=2, optimizations_dir=tmp_path / "op", **args
                    ),
                ),
            ]:
                assert entries, kind
            run(path, mode="test", samples=40, verdict_dir=tmp_path / "verdict", **args)
            xml = next((tmp_path / "verdict").rglob("*.xml")).read_text()
            assert "choice-check" in xml and 'version="1.15"' in xml
            interchange = DATA.parent / "interchange"
            for directory, kind in [("base", "baseline"), ("ex", "explore"), ("op", "optimize")]:
                schema_path = (
                    DATA.parents[2] / "src/baseltest/baseline/mavai-baseline-2.schema.json"
                    if kind == "baseline"
                    else interchange / f"mavai-{kind}-1.schema.json"
                )
                schema = json.loads(schema_path.read_bytes())
                records = list((tmp_path / directory).rglob("*.yaml"))
                assert records
                for file in records:
                    jsonschema.validate(yaml.load(file), schema)
                    assert "judgeEvidence" in file.read_text()
            if shutil.which("xmllint"):
                subprocess.run(
                    [
                        "xmllint",
                        "--noout",
                        "--schema",
                        interchange / "verdict-1.15.xsd",
                        next((tmp_path / "verdict").rglob("*.xml")),
                    ],
                    check=True,
                )
            yaml.dump(qualifications, path)
            result = run(path, mode="measure", samples=2, baseline_dir=tmp_path / "qual", **args)
            assert result.overall_successes == 2
            assert requests()[-2:] == [
                dict(oracle("requests")[i]["request"], model="mock/museum-v1") for i in (0, 3)
            ]
            tickets = document("population")["tickets"]
            scripted = Bindings()

            @scripted.binding_factory("fixture-desk")
            def desk_packets(precision: float = 0.0):
                turns = iter(tickets)
                return lambda _: "script-" + next(turns)

            yaml.dump(museum, path)
            same_args = dict(bindings=scripted, emit=False)
            run(path, mode="measure", samples=10, baseline_dir=tmp_path / "population", **same_args)
            explore(path, samples_per_config=10, explorations_dir=tmp_path / "points", **same_args)
            optimize(
                path,
                samples_per_iteration=10,
                optimizations_dir=tmp_path / "iterations",
                **same_args,
            )
            for folder, kind in [
                ("population", "baseline"),
                ("points", "explore"),
                ("iterations", "optimize"),
            ]:
                records = list((tmp_path / folder).rglob("*.yaml"))
                assert records
                schema_path = (
                    DATA.parents[2] / "src/baseltest/baseline/mavai-baseline-2.schema.json"
                    if kind == "baseline"
                    else interchange / f"mavai-{kind}-1.schema.json"
                )
                schema = json.loads(schema_path.read_bytes())
                for file in records:
                    doc = yaml.load(file)
                    jsonschema.validate(doc, schema)

                    def groups(node):
                        if isinstance(node, dict):
                            yield from node.get("judgeEvidence", [])
                            for v in node.values():
                                yield from groups(v)
                        elif isinstance(node, list):
                            for v in node:
                                yield from groups(v)

                    actual = list(groups(doc))
                    assert actual
                    for g in actual:
                        assert g["counts"] == {"pass": 8, "fail": 1, "tie": 1}
                        assert len(g["examples"]) == 3
            museum["criteria"][0]["threshold"] = 0.5
            yaml.dump(museum, path)
            bounded = run(
                path, mode="test", samples=10, verdict_dir=tmp_path / "bounded-verdict", **same_args
            )
            assert (
                bounded.criterion_results[0].inconclusive_cause.value == "decided-by-judge-failures"
            )
        finally:
            mock.terminate()


@pytest.mark.parametrize("row", document("admission"), ids=lambda row: row["id"])
def test_admission_before_dispatch(row, monkeypatch, tmp_path):
    profile(monkeypatch, "http://127.0.0.1:1")
    monkeypatch.setattr(_decision_model, "read_http", lambda *_: pytest.fail("unexpected dispatch"))
    services = document("services")
    contract = document("qualification" if row["role"] == "qualification" else "contract")
    config = services["services"]["reference-checker"]["configuration"]
    question = config["questions"]["agreement"]
    change = row["change"]
    if change == "question-name":
        config["questions"] = {"another": question}
    elif change == "route-labels":
        question["labels"] = {"shop": "Shopping", "account": "Account"}
        if row["role"] == "subject":
            contract.update(
                service="reference-checker", criteria=[{"name": "text", "contains": "answers"}]
            )
    elif change == "missing-label":
        del question["labels"]["fail"]
    elif change == "extra-label":
        question["labels"]["other"] = "Other"
    elif change == "wrong-type":
        contract["criteria"][0]["judge"] = "museum-desk"
    elif change == "unresolved":
        contract["criteria"][0]["judge"] = "missing"
    elif change == "unbound":
        del contract["inputs"][0]["values"]["reference"]
    path = tmp_path / "contract.yaml"
    path.write_text(json.dumps(contract))
    (tmp_path / "mavai-services.yaml").write_text(json.dumps(services))
    bindings = Bindings()

    @bindings.binding_factory("fixture-desk")
    def factory():
        return lambda _: pytest.fail("unexpected service invocation")

    if row["valid"]:
        check(path, bindings)
    else:
        with pytest.raises(ContractConfigurationError):
            check(path, bindings)


@pytest.mark.parametrize("row", document("delivery"), ids=lambda row: row["id"])
def test_delivery(row, monkeypatch, tmp_path):
    config = document("services")
    config["services"]["reference-checker"]["configuration"]["retry"] = {
        "attempts": row["attempts"],
        "delay-ms": 0,
    }
    profile(monkeypatch, "http://127.0.0.1:1")
    calls = []
    events = iter([200] * row["prior"] + row["events"])

    def exchange(request, timeout):
        event = next(events)
        calls.append(event)
        if event == "client-deadline":
            raise TimeoutError
        if event == "invalid":
            return io.BytesIO(b"{")
        if event != 200:
            raise HTTPError(request.full_url, event, "fixture", {}, io.BytesIO(b"fixture"))
        return io.BytesIO(document("answers")[0]["wire"].encode())

    monkeypatch.setattr("urllib.request.urlopen", exchange)
    bindings = Bindings()

    @bindings.binding_factory("fixture-desk")
    def factory():
        def invoke(_):
            if row["expected"] == "skipped":
                raise ServiceDeliveryError("fixture", DeliveryCause.UNREACHABLE)
            return "reply"

        return invoke

    path = tmp_path / "contract.yaml"
    path.write_text(json.dumps(document("contract")))
    (tmp_path / "mavai-services.yaml").write_text(json.dumps(config))

    def measure():
        return run(
            path,
            mode="measure",
            samples=row["prior"] + 1,
            baseline_dir=tmp_path / "base",
            emit=False,
            bindings=bindings,
        )

    if row["expected"].startswith("stop:"):
        with pytest.raises(JudgeDefectError):
            measure()
    else:
        result = measure()
        group = result.criterion_results[0].judges[0].choice_checks[0]
        assert group.counts[row["expected"].split(":")[-1]] >= 1
    assert len(calls) == row["prior"] + row["calls"]


def public_fixture(tmp_path, monkeypatch, contract, service, wire):
    """Run a public contract with a deterministic desk and a recorded System One transport."""
    profile(monkeypatch, "http://127.0.0.1:1")
    bindings = Bindings()

    @bindings.binding_factory("fixture-desk")
    def factory():
        return lambda _: "museum response"

    requests = []

    def read(request, *_):
        body = json.loads(request.data)
        requests.append(body)
        return wire(body, len(requests)).encode()

    monkeypatch.setattr(_decision_model, "read_http", read)
    path = tmp_path / "contract.yaml"
    services = tmp_path / "mavai-services.yaml"

    def execute(mode="measure", samples=1):
        path.write_text(json.dumps(contract))
        services.write_text(json.dumps(service))
        return run(
            path,
            mode=mode,
            samples=samples,
            baseline_dir=tmp_path / "base",
            emit=False,
            bindings=bindings,
        )

    return execute, requests


@pytest.mark.parametrize("case", document("check-order"), ids=lambda row: row["id"])
def test_check_order(case, tmp_path, monkeypatch):
    services = document("services")
    services["services"]["second-checker"] = services["services"]["reference-checker"]
    contract = document("contract")
    contract["criteria"] = []
    contract["inputs"] = contract["inputs"][:1]
    answers = {"pass": "narrow", "fail": "contradiction", "undecided": "insufficient"}
    wires = {r["id"]: r.get("wire") for r in document("answers")}
    expected = []
    for i, criterion in enumerate(case["criteria"]):
        forms = []
        declared = {"name": f"criterion-{i}", "postconditions": forms}
        contract["criteria"].append(declared)
        if case["slack"]:
            declared["optional-slack"] = case["slack"]
        for j, (item, status) in enumerate(
            zip(criterion["checks"], criterion["outcomes"], strict=True)
        ):
            if item["judge"] is None:
                form = {"contains": "not in the reply"}
            else:
                rubric = f"{item['source']}:{i}:{j}"
                form = {"judge": item["judge"], "rubric": rubric}
                if item["source"] == "criterion":
                    key = f"reference-{i}-{j}"
                    contract["inputs"][0]["values"][key] = rubric
                    form["rubric"] = {"from-input": key}
                if status != "skipped":
                    expected.append((rubric, wires[answers[item["outcome"]]]))
            if item["optional"]:
                form["optional"] = True
            if item["source"] == "legacy-input":
                contract["inputs"][0]["expected"] = form
            else:
                forms.append(form)
    execute, calls = public_fixture(
        tmp_path, monkeypatch, contract, services, lambda _, n: expected[n - 1][1]
    )
    result = execute()
    assert [json.loads(call["state"])["rubric"] for call in calls] == [
        rubric for rubric, _ in expected
    ]
    for c, r in zip(case["criteria"], result.criterion_results, strict=True):
        observed = "undecided" if r.tally.undecided else "pass" if r.tally.successes else "fail"
        assert observed == c["result"]
        assert sum(
            sum(check.counts.values()) for j in r.judges for check in j.choice_checks
        ) == sum(x["judge"] is not None for x in c["checks"])


def test_population_and_empirical_reuse(tmp_path, monkeypatch):
    services = document("services")
    contract = document("contract")
    cases = document("population")
    wires = {r["id"]: r.get("wire") for r in document("answers")}
    tickets = [
        {"pass": "narrow", "fail": "contradiction", "tie": "tie"}[x] for x in cases["tickets"]
    ]
    execute, calls = public_fixture(
        tmp_path,
        monkeypatch,
        contract,
        services,
        lambda _, n: wires[tickets[(n - 1) % len(tickets)]],
    )
    measured = execute(samples=10)
    criterion = measured.criterion_results[0]
    assert {
        "passed": criterion.tally.successes,
        "undecided": criterion.tally.undecided,
        "failed": criterion.tally.trials - criterion.tally.successes - criterion.tally.undecided,
    } == cases["counts"]
    row = criterion.judges[0].choice_checks[0]
    assert [x["trial"] for x in row.examples] == [1, 2, 3]
    assert row.input_tokens == 220 and row.output_tokens == 10 and measured.total_tokens == 0
    contract["criteria"][0]["threshold"] = 0.5
    result = execute("test", 10)
    assert result.criterion_results[0].inconclusive_cause.value == "decided-by-judge-failures"
    del contract["criteria"][0]["threshold"]
    execute("test", 10)
    count = len(calls)
    contract["inputs"][0]["values"]["reference"] = "17:00"
    with pytest.raises(ContractConfigurationError, match="nothing to test"):
        execute("test", 10)
    assert len(calls) == count
    baseline_dir = tmp_path / "base"
    previous = set(baseline_dir.glob("*.yaml"))
    execute(samples=1)
    (new_baseline,) = set(baseline_dir.glob("*.yaml")) - previous
    edited = YAML(typ="safe").load(new_baseline)
    assert (
        edited["inputsIdentity"] == oracle("assessment")["editedFirstReference"]["inputsIdentity"]
    )
    assert (
        edited["covariateProfile"]["mavai:assessment/1"]
        == oracle("assessment")["editedFirstReference"]["assessment"]
    )


@pytest.mark.parametrize("row", document("bindings"), ids=lambda row: row["id"])
def test_verified_identity(row, monkeypatch, tmp_path):
    services = document("services")
    contract = document("contract")
    del contract["criteria"][0]["threshold"]
    original = json.loads(document("answers")[0]["wire"])

    def packet(_, n):
        if n > 10:
            original["model"] = row["returned"]
            if row["returnedRevision"] is not None:
                original["revision"] = row["returnedRevision"]
        return json.dumps(original)

    execute, calls = public_fixture(tmp_path, monkeypatch, contract, services, packet)

    def binding(revision):
        profiles = json.loads(os.environ["BASELTEST_SYSTEM_ONE_PROFILES"])
        profiles["fixture"]["model-revisions"] = {"museum-v1": revision} if revision else {}
        monkeypatch.setenv("BASELTEST_SYSTEM_ONE_PROFILES", json.dumps(profiles))

    binding(row["baselineRevision"])
    execute(samples=10)
    binding(row["verifiedRevision"])
    if row["result"] == "identity-defect":
        with pytest.raises(JudgeDefectError):
            execute("test", 10)
        assert len(calls) == 11
    elif row["dispatch"]:
        execute("test", 10)
        assert len(calls) == 20
    else:
        with pytest.raises(ContractConfigurationError):
            execute("test", 10)
        assert len(calls) == 10


@pytest.mark.parametrize("case", document("identity")["vectors"], ids=lambda row: row["change"])
def test_identity_bytes(case, monkeypatch):
    from baseltest.declarative._services import _decision_judge

    profile(monkeypatch, "http://127.0.0.1:1")
    profiles = json.loads(os.environ["BASELTEST_SYSTEM_ONE_PROFILES"])
    config = document("services")["services"]["reference-checker"]["configuration"]
    change, value = case["change"], case["value"]
    question = config["questions"]["agreement"]
    if change == "revision":
        profiles["fixture"]["model-revisions"] = {"museum-v1": value} if value else {}
    elif change == "deployment":
        if value:
            profiles["fixture"]["deployment"] = value
        else:
            del profiles["fixture"]["deployment"]
    elif change == "instructions":
        question["instructions"] = value
    elif change == "meaning":
        question["labels"]["fail"] = value
    elif change == "request-layout":
        monkeypatch.setattr(_decision_judge, "REQUEST_LAYOUT", value)
    elif change in ("deadline-ms", "retry", "pacing"):
        config[change] = value
    monkeypatch.setenv("BASELTEST_SYSTEM_ONE_PROFILES", json.dumps(profiles))
    if case["canonical"] is not None:
        assert _decision_model._compact(_decision_judge.identity(config)) == case["canonical"]
    assert fingerprint(config) == (case["fingerprint"] or "unresolved")


def test_choice_and_language_judges_preserve_separate_evidence(tmp_path, monkeypatch):
    services = document("services")
    services["services"]["language"] = {
        "type": "language-model-judge",
        "configuration": {"model": "mock/judge", "system-prompt": "Assess the response."},
    }
    contract = document("contract")
    contract["criteria"].append({"name": "clarity", "threshold": 0.5, "judge": "language"})
    execute, calls = public_fixture(
        tmp_path, monkeypatch, contract, services, lambda *_: document("answers")[1]["wire"]
    )
    monkeypatch.setattr(
        "baseltest.declarative._services._language_model_judge.build_invoker",
        lambda *_: lambda _: json.dumps({"reasoning": "Unclear wording.", "verdict": "fail"}),
    )
    result = execute(samples=2)
    choice, language = result.criterion_results
    assert len(calls) == 2
    assert choice.judges[0].failed_trials == ()
    assert choice.judges[0].choice_checks[0].counts == {"fail": 2}
    assert language.judges[0].choice_checks == ()
    assert language.judges[0].failed_trials[0].reasoning == "Unclear wording."
