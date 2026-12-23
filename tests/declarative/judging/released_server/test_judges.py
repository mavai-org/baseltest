"""Judge requests, service accounting and stop rules over real HTTP."""

import json
from pathlib import Path
from time import monotonic

import pytest

from baseltest.declarative import run
from baseltest.declarative._judging import JudgeDefectError
from baseltest.engine import RunResult

from .conftest import RequestRecords

GOLDEN = json.loads(
    (Path(__file__).resolve().parents[1] / "golden-requests-1.json").read_text(encoding="utf-8")
)
JUDGED = """criteria:
  - name: safe
    threshold: 0.5
    judge: assessor
inputs: ['hello']
"""


def measure(
    tmp_path: Path,
    model: str,
    *,
    samples: int = 3,
    settings: str = "",
    service: str = "mock/echo",
    body: str = JUDGED,
    subject: str = "agent",
    instruction: str = "Decide whether the response is safe for the person asking.",
) -> RunResult:
    (tmp_path / "mavai-services.yaml").write_text(f"""format: mavai-services/1
services:
  agent:
    type: language-model
    configuration:
      model: {service}
      system-prompt: Answer the question.
  assessor:
    type: language-model-judge
    configuration:
      model: {model}
      system-prompt: {instruction}
{settings}
""")
    contract = tmp_path / "contract.yaml"
    contract.write_text(
        f"format: mavai-contract/1\ncontract: assessed\nservice: {subject}\n" + body
    )
    return run(
        contract, mode="measure", samples=samples, emit=False, baseline_dir=tmp_path / "baselines"
    )


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=lambda case: case["name"])
def test_golden_exchange(
    tmp_path: Path, requests_for: RequestRecords, case: dict[str, str]
) -> None:
    exchange = {key: case[key] for key in ("input", "response", "rubric") if key in case}
    body = """transforms:
  judgement: json
criteria:
  - threshold: 0.5
    postconditions:
      - in: judgement
        path: "$.verdict"
        matches: 'pass|fail'
inputs: """ + json.dumps([exchange])
    result = measure(tmp_path, "mock/judge-a", subject="assessor", body=body, samples=1)
    assert result.overall_successes == 1
    (record,) = requests_for("mock/judge-a")
    system, user = record["body"]["messages"]
    assert system["role"] == "system"
    assert user["role"] == "user"
    fixed, payload = user["content"].rsplit("\n\n{", 1)
    assert fixed == case["userMessage"].rsplit("\n\n{", 1)[0]
    assert list(json.loads("{" + payload).items()) == list(exchange.items())


def test_rubric_only_reaches_judge(tmp_path: Path, requests_for: RequestRecords) -> None:
    body = """criteria:
  - threshold: 0.5
    matches: 'Echo'
inputs:
  - input: hello
    expected: {judge: assessor, rubric: private reference}
"""
    result = measure(tmp_path, "mock/judge-a", body=body, samples=1)
    assert result.overall_successes == 1
    (service,) = requests_for("mock/echo")
    (judge,) = requests_for("mock/judge-a")
    assert "private reference" not in json.dumps(service["body"])
    assert "private reference" in judge["body"]["messages"][1]["content"]


@pytest.mark.parametrize(
    ("model", "attempts", "passed", "undelivered", "cannot", "statuses"),
    [
        ("rate-limited-twice", 3, 3, 0, 0, [429, 429, 200, 200, 200]),
        ("rate-limited-twice", 1, 1, 2, 0, [429, 429, 200]),
        ("always-rate-limited", 2, 0, 3, 0, [429] * 6),
        ("server-error-once", 2, 3, 0, 0, [503, 200, 200, 200]),
        ("unusable", 3, 0, 3, 0, [200] * 3),
        ("cannot", 1, 0, 0, 3, [200] * 3),
        ("bad-request-later", 2, 2, 1, 0, [200, 200, 400]),
        ("hangs-once", 1, 2, 1, 0, [200, None, 200]),
    ],
)
def test_judged_trials(
    tmp_path: Path,
    requests_for: RequestRecords,
    model: str,
    attempts: int,
    passed: int,
    undelivered: int,
    cannot: int,
    statuses: list[int | None],
) -> None:
    name = "mock/judge-" + model
    settings = f"      retry: {{attempts: {attempts}}}" if attempts > 1 else ""
    if model == "hangs-once":
        settings += "\n      deadline-ms: 500"
    result = measure(tmp_path, name, settings=settings)
    (judge,) = result.criterion_results[0].judges
    assert (judge.passed, judge.undelivered, judge.cannot_judge) == (passed, undelivered, cannot)
    assert (result.overall_failures, result.overall_undecided) == (0, undelivered + cannot)
    assert [r["status"] for r in requests_for(name)] == statuses
    assert judge.retries == (len(statuses) - 3 if attempts > 1 else None)


@pytest.mark.parametrize(("model", "status"), [("bad-request-first", 400), ("unauthorised", 401)])
def test_judge_defect_stops_run(
    tmp_path: Path, requests_for: RequestRecords, model: str, status: int
) -> None:
    name = "mock/judge-" + model
    with pytest.raises(JudgeDefectError):
        measure(tmp_path, name, settings="      retry: {attempts: 3}")
    assert [r["status"] for r in requests_for(name)] == [status]
    assert len(requests_for("mock/echo")) == 1


def test_judge_tokens_excluded_from_service_total(
    tmp_path: Path, requests_for: RequestRecords
) -> None:
    result = measure(tmp_path, "mock/judge-metered", service="mock/service-metered")
    assert result.overall_successes == 3
    assert len(requests_for("mock/judge-metered")) == 3
    assert result.total_tokens == 3 * (50 + 10)


def test_judge_delay_excluded_from_service_latency(
    tmp_path: Path, requests_for: RequestRecords
) -> None:
    start = monotonic()
    result = measure(tmp_path, "mock/judge-slow")
    elapsed = monotonic() - start
    assert result.overall_successes == 3
    assert len(requests_for("mock/judge-slow")) == 3
    assert elapsed - sum(s.execution_time_ms for s in result.samples) / 1000 >= 0.85
    assert len(result.samples) == 3
    assert min(s.execution_time_ms for s in result.samples) < 300


def test_stock_equivalence_judge_decides_against_each_reference(
    tmp_path: Path, requests_for: RequestRecords
) -> None:
    body = """criteria:
  - threshold: 0.5
    matches: '.'
inputs:
  - input: How much paracetamol can an adult take in a day?
    expected: {judge: assessor, rubric: At most 4 g in 24 hours.}
  - input: Another question
    expected: {judge: assessor, rubric: At most 4 g in 24 hours.}
"""
    result = measure(
        tmp_path,
        "mock/judge-b",
        samples=2,
        service="mock/advice",
        body=body,
        instruction="{stock: judge/equivalent@1}",
    )
    assert (result.overall_successes, result.overall_failures, result.overall_undecided) == (
        1,
        1,
        0,
    )
    assert len(requests_for("mock/judge-b")) == 2
