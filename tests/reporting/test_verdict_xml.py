"""The canonical verdict record: family schema shape, mavai namespace."""

import shutil
import subprocess
import time
from itertools import count
from pathlib import Path
from xml.etree import ElementTree

import pytest

import baseltest
from baseltest.contract import (
    BaselineCount,
    Criterion,
    LatencyBar,
    LatencyBaseline,
    LatencyBound,
    ServiceContract,
    contains,
)
from baseltest.engine import (
    METHODOLOGY_VERSION,
    ComplianceVerdict,
    ConfigurationRefusedError,
    Dimension,
    Intent,
    RegressionVerdict,
    RunKind,
    RunPlan,
    RunResult,
    SmokeComplianceVerdict,
    execute,
)
from baseltest.reporting import (
    BaselineDisclosure,
    ClaimDisclosure,
    RunDesign,
    parse_verdict_record,
    render_refused_record,
    render_verdict_record,
    write_verdict_record,
)
from baseltest.statistics import ThresholdSource

NS = "{http://mavai.org/verdict/1.0}"
XSD = Path(__file__).resolve().parents[1] / "conformance/interchange/verdict-1.12.xsd"

RISK_DRIVEN_DESIGN = RunDesign(
    approach="confidence-first (risk-driven)",
    claims=(
        ClaimDisclosure(
            criterion="keeps-up",
            baseline_rate=0.9,
            design_alternative_rate=0.84,
            confidence=0.95,
            target_power=0.8,
            required_n=214,
        ),
    ),
    governing="keeps-up",
    baseline=BaselineDisclosure(
        source_file="sized-one-abc.yaml",
        generated_at="2026-07-12T10:00:00+00:00",
        samples=1000,
        baseline_rate=0.9,
        derived_threshold=0.85,
    ),
)


def run_result() -> RunResult:
    contract = ServiceContract(
        contract_id="refund-confirmation",
        invoke=lambda v: f"refund {v}",
        criteria=(
            Criterion(name="relevant", postconditions=(contains("refund"),), threshold=0.5),
            Criterion(name="prompt-echo", postconditions=(contains("a"),), threshold=0.5),
        ),
    )
    return execute(
        contract,
        RunPlan(samples=100, inputs=("a", "b"), kind=RunKind.TEST, intent=Intent.VERIFICATION),
    )


def exact_service(successes: int) -> object:
    counter = count(1)
    return lambda _value: "ok" if next(counter) <= successes else "bad"


def regression_result(design_alternative_rate: float | None = None) -> RunResult:
    criterion = Criterion(
        name="extraction",
        postconditions=(contains("ok"),),
        baseline=BaselineCount(951, 1000),
        design_alternative_rate=design_alternative_rate,
    )
    contract = ServiceContract(
        contract_id="offer-extraction",
        invoke=exact_service(93),  # type: ignore[arg-type]
        criteria=(criterion,),
    )
    return execute(contract, RunPlan(samples=100, inputs=("a",), kind=RunKind.TEST))


def assert_valid(tmp_path: Path, text: str) -> None:
    """Validate a record against this package's vendored family XSD — never
    another framework's embedded copy reached across repositories."""
    assert XSD.is_file(), f"vendored family XSD missing: {XSD}"
    xmllint = shutil.which("xmllint")
    if xmllint is None:
        pytest.skip("xmllint not available on this machine")
    record = tmp_path / "record.xml"
    record.write_text(text, encoding="utf-8")
    completed = subprocess.run(
        [xmllint, "--noout", "--schema", str(XSD), str(record)],
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr


class TestVerdictRecord:
    def test_record_shape(self) -> None:
        text = render_verdict_record(run_result())
        root = ElementTree.fromstring(text)
        assert root.tag == f"{NS}verdict-record"
        assert root.get("version") == "1.12"
        assert root.get("methodology-version") == METHODOLOGY_VERSION
        assert root.get("generator") == f"baseltest {baseltest.__version__}"

        identity = root.find(f"{NS}identity")
        assert identity is not None and identity.get("use-case-id") == "refund-confirmation"

        # Every input the run drove is named, not only one a failure came
        # from: a record naming the inputs that misbehaved and leaving the
        # rest anonymous names some rows and not others.
        inputs = root.find(f"{NS}inputs")
        assert inputs is not None
        assert [
            (entry.get("index"), entry.get("excerpt")) for entry in inputs.findall(f"{NS}input")
        ] == [("0", "a"), ("1", "b")]

        execution = root.find(f"{NS}execution")
        assert execution is not None
        assert execution.get("planned-samples") == "100"
        assert execution.get("intent") == "VERIFICATION"
        # per-trial conjunction: 'b' inputs fail prompt-echo -> half succeed overall
        assert execution.get("successes") == "50"
        assert execution.get("failures") == "50"

        per_criterion = root.find(f"{NS}per-criterion")
        assert per_criterion is not None
        rows = per_criterion.findall(f"{NS}criterion")
        assert [r.get("id") for r in rows] == ["relevant", "prompt-echo"]
        assert rows[0].get("verdict") == "PASS"
        assert {r.get("decision-rule") for r in rows} == {"compliance/exact-binomial"}
        assert {r.get("decision-rule-version") for r in rows} == {"1"}
        composite = per_criterion.find(f"{NS}composite")
        assert composite is not None

        verdict = root.find(f"{NS}verdict")
        assert verdict is not None and verdict.get("value") in ("PASS", "FAIL")
        # One rule decided the whole test, so the verdict states it.
        assert verdict.get("decision-rule") == "compliance/exact-binomial"
        assert verdict.get("configuration-error") is None

        covariates = root.find(f"{NS}covariates")
        assert covariates is not None and covariates.get("aligned") == "true"
        termination = root.find(f"{NS}termination")
        assert termination is not None and termination.get("reason") == "COMPLETED"

    def test_single_compliance_criterion_emits_statistics(self) -> None:
        contract = ServiceContract(
            contract_id="solo",
            invoke=lambda v: "ok",
            criteria=(Criterion(name="c", postconditions=(contains("ok"),), threshold=0.5),),
        )
        result = execute(contract, RunPlan(samples=100, inputs=("a",), kind=RunKind.TEST))
        root = ElementTree.fromstring(render_verdict_record(result))
        statistics = root.find(f"{NS}statistics")
        assert statistics is not None
        assert statistics.get("threshold") == "0.5"
        assert statistics.get("threshold-origin") == "UNSPECIFIED"
        assert float(statistics.get("wilson-lower") or 0) > 0.9
        assert statistics.get("design-power") is None

    def test_a_regression_criterion_states_its_cutoff_and_both_powers(self, tmp_path: Path) -> None:
        text = render_verdict_record(regression_result(0.90))
        root = ElementTree.fromstring(text)
        statistics = root.find(f"{NS}statistics")
        assert statistics is not None
        assert statistics.get("threshold") == "0.91"  # the cutoff 91 of 100
        assert float(statistics.get("size-at-assumed-common-rate") or 0) == pytest.approx(
            0.0339673926, abs=1e-9
        )
        assert statistics.get("design-alternative-rate") == "0.9"
        assert float(statistics.get("design-power") or 0) == pytest.approx(0.55, abs=0.01)
        assert float(statistics.get("resolved-test-power") or 0) == pytest.approx(0.549, abs=0.001)
        row = root.find(f"{NS}per-criterion/{NS}criterion")
        assert row is not None and row.get("decision-rule") == "regression/fisher"
        assert_valid(tmp_path, text)

    def test_without_a_design_alternative_no_power_is_stated(self) -> None:
        root = ElementTree.fromstring(render_verdict_record(regression_result()))
        statistics = root.find(f"{NS}statistics")
        assert statistics is not None
        assert statistics.get("design-power") is None
        assert statistics.get("resolved-test-power") is None

    def test_written_file_is_identity_named(self, tmp_path: Path) -> None:
        result = run_result()
        path = write_verdict_record(result, tmp_path)
        assert path.name == f"refund-confirmation-{result.inputs_identity[:12]}.xml"
        assert path.read_text(encoding="utf-8").startswith('<?xml version="1.0"')

    def test_failure_reasons_become_clauses(self) -> None:
        root = ElementTree.fromstring(render_verdict_record(run_result()))
        failures = root.find(f"{NS}postcondition-failures")
        assert failures is not None
        clauses = failures.findall(f"{NS}clause")
        assert clauses and all(int(c.get("count") or 0) > 0 for c in clauses)

    def test_validates_against_the_family_xsd(self, tmp_path: Path) -> None:
        assert_valid(tmp_path, render_verdict_record(run_result()))


class TestTwoCriteria:
    def test_a_requirement_and_a_baseline_state_their_rules_on_the_rows_only(
        self, tmp_path: Path
    ) -> None:
        compliance = Criterion(name="req", postconditions=(contains("ok"),), threshold=0.8)
        regression = Criterion(
            name="reg", postconditions=(contains("ok"),), baseline=BaselineCount(951, 1000)
        )
        contract = ServiceContract(
            contract_id="two",
            invoke=exact_service(93),  # type: ignore[arg-type]
            criteria=(compliance, regression),
        )
        result = execute(contract, RunPlan(samples=100, inputs=("a",)))
        text = render_verdict_record(result)
        root = ElementTree.fromstring(text)
        rows = root.findall(f"{NS}per-criterion/{NS}criterion")
        assert [r.get("decision-rule") for r in rows] == [
            "compliance/exact-binomial",
            "regression/fisher",
        ]
        verdict = root.find(f"{NS}verdict")
        assert verdict is not None and verdict.get("decision-rule") is None
        assert_valid(tmp_path, text)


def two_criteria_result(successes: int) -> RunResult:
    """A requirement and a baseline over the same postcondition, 100 samples."""
    compliance = Criterion(name="req", postconditions=(contains("ok"),), threshold=0.8)
    regression = Criterion(
        name="reg", postconditions=(contains("ok"),), baseline=BaselineCount(951, 1000)
    )
    contract = ServiceContract(
        contract_id="two",
        invoke=exact_service(successes),  # type: ignore[arg-type]
        criteria=(compliance, regression),
    )
    return execute(contract, RunPlan(samples=100, inputs=("a",)))


class TestRequiredPass:
    """A criterion row states the count its rule decided by, as the engine decided it."""

    def test_each_row_carries_the_count_its_rule_decided_by(self, tmp_path: Path) -> None:
        result = two_criteria_result(93)
        text = render_verdict_record(result)
        rows = ElementTree.fromstring(text).findall(f"{NS}per-criterion/{NS}criterion")
        compliance, regression = (r.decision for r in result.criterion_results)
        assert isinstance(compliance, ComplianceVerdict)
        assert isinstance(regression, RegressionVerdict)
        assert [r.get("required-pass") for r in rows] == [
            str(compliance.minimum_passing),
            str(regression.cutoff),
        ]
        # The regression row is the interchange example's: the cutoff 91 of 100.
        assert rows[1].get("required-pass") == "91"
        assert_valid(tmp_path, text)

    @pytest.mark.parametrize("successes", [80, 85, 86, 87, 90, 91, 92, 100])
    def test_a_row_passes_exactly_when_it_reaches_its_required_count(self, successes: int) -> None:
        text = render_verdict_record(two_criteria_result(successes))
        rows = ElementTree.fromstring(text).findall(f"{NS}per-criterion/{NS}criterion")
        assert len(rows) == 2
        for row in rows:
            required = row.get("required-pass")
            assert required is not None
            reached = int(row.get("pass") or "") >= int(required)
            assert (row.get("verdict") == "PASS") is reached

    def test_a_smoke_row_states_the_count_its_own_rule_decided_by(self, tmp_path: Path) -> None:
        # A smoke test too small to demonstrate its requirement still runs,
        # and is decided by compliance/smoke-exact-binomial: 10 of 10 at 0.99
        # shows no evidence of falling short, and nine would have sufficed.
        contract = ServiceContract(
            contract_id="too-small",
            invoke=lambda v: "ok",
            criteria=(Criterion(name="req", postconditions=(contains("ok"),), threshold=0.99),),
        )
        result = execute(contract, RunPlan(samples=10, inputs=("a",), intent=Intent.SMOKE))
        decision = result.criterion_results[0].decision
        assert isinstance(decision, SmokeComplianceVerdict) and decision.minimum_passing is None
        text = render_verdict_record(result)
        root = ElementTree.fromstring(text)
        row = root.find(f"{NS}per-criterion/{NS}criterion")
        assert row is not None and row.get("verdict") == "PASS"
        assert row.get("decision-rule") == "compliance/smoke-exact-binomial"
        assert row.get("required-pass") == "9"
        statistics = root.find(f"{NS}statistics")
        assert statistics is not None and statistics.get("p-value") == "1.0"
        assert_valid(tmp_path, text)

    def test_a_smoke_row_states_zero_when_no_count_can_fail(self, tmp_path: Path) -> None:
        # One sample against 0.5: even a miss is not evidence of falling short.
        contract = ServiceContract(
            contract_id="one-sample",
            invoke=lambda v: "bad",
            criteria=(Criterion(name="req", postconditions=(contains("ok"),), threshold=0.5),),
        )
        result = execute(contract, RunPlan(samples=1, inputs=("a",), intent=Intent.SMOKE))
        text = render_verdict_record(result)
        row = ElementTree.fromstring(text).find(f"{NS}per-criterion/{NS}criterion")
        assert row is not None and row.get("verdict") == "PASS"
        assert row.get("required-pass") == "0"
        assert_valid(tmp_path, text)


class TestRefusedRecord:
    def test_a_refused_configuration_states_every_code_and_no_verdict(self, tmp_path: Path) -> None:
        compliance = Criterion(name="req", postconditions=(contains("ok"),), threshold=0.999)
        regression = Criterion(
            name="reg", postconditions=(contains("ok"),), baseline=BaselineCount(95, 100)
        )
        contract = ServiceContract(
            contract_id="refused", invoke=lambda v: "ok", criteria=(compliance, regression)
        )
        plan = RunPlan(samples=200, inputs=("a",))
        with pytest.raises(ConfigurationRefusedError) as refused:
            execute(contract, plan)
        text = render_refused_record(contract, plan, refused.value, "2026-09-28T10:00:00+00:00")
        root = ElementTree.fromstring(text)
        verdict = root.find(f"{NS}verdict")
        assert verdict is not None
        assert verdict.get("value") is None
        assert verdict.get("configuration-error") == (
            "TEST_LARGER_THAN_BASELINE COMPLIANCE_INFEASIBLE"
        )
        termination = root.find(f"{NS}termination")
        assert termination is not None and termination.get("reason") == "CONFIGURATION_REFUSED"
        execution = root.find(f"{NS}execution")
        assert execution is not None and execution.get("samples-executed") == "0"
        assert_valid(tmp_path, text)


class TestRunDesignRecording:
    def test_design_rides_the_schema_and_round_trips_through_the_reader(self) -> None:
        text = render_verdict_record(run_result(), RISK_DRIVEN_DESIGN)
        root = ElementTree.fromstring(text)
        baseline = root.find(f"{NS}baseline")
        assert baseline is not None
        assert baseline.get("samples") == "1000"
        assert baseline.get("source-file") == "sized-one-abc.yaml"
        environment = root.find(f"{NS}environment")
        assert environment is not None
        entries = {e.get("key"): e.get("value") for e in environment.findall(f"{NS}entry")}
        assert "sizing-approach" in entries
        assert "designAlternativeRate" in (entries.get("sizing-claim:keeps-up") or "")

        parsed = parse_verdict_record(text)
        assert parsed.design == RISK_DRIVEN_DESIGN

    def test_no_design_emits_no_baseline_and_no_sizing_entries(self) -> None:
        root = ElementTree.fromstring(render_verdict_record(run_result()))
        assert root.find(f"{NS}baseline") is None
        # Since 1.3 the standings travel in their own element, so without a
        # recorded design there is no environment element at all.
        assert root.find(f"{NS}environment") is None
        assert parse_verdict_record(render_verdict_record(run_result())).design is None

    def test_designed_record_still_validates_against_the_family_xsd(self, tmp_path: Path) -> None:
        assert_valid(tmp_path, render_verdict_record(run_result(), RISK_DRIVEN_DESIGN))


class TestLatencyElement:
    def _result_with_latency(self, bar: LatencyBar, samples: int = 10) -> RunResult:
        contract = ServiceContract(
            contract_id="paced",
            invoke=lambda v: "ok",
            criteria=(Criterion(name="c", postconditions=(contains("ok"),), threshold=0.5),),
            latency=bar,
        )
        return execute(contract, RunPlan(samples=samples, inputs=("a",), kind=RunKind.TEST))

    def test_explicit_bounds_emit_the_family_latency_element(self, tmp_path: Path) -> None:
        bar = LatencyBar(bounds=(LatencyBound("p50", 60_000),))
        text = render_verdict_record(self._result_with_latency(bar))
        root = ElementTree.fromstring(text)
        latency = root.find(f"{NS}latency")
        assert latency is not None
        assert latency.get("successful-samples") == "10"
        assert latency.get("verdict") == "PASS"
        assert latency.get("mode") == "enforced"
        # 1.8 withdraws the violation counts: the evaluations state outcomes.
        assert latency.get("strict-violations") is None
        assert latency.get("advisory-violations") is None
        observed = latency.find(f"{NS}observed")
        assert observed is not None
        labels = [p.get("label") for p in observed.findall(f"{NS}percentile")]
        assert labels == ["p50", "p90"]  # gated at 10 contributing samples
        row = latency.find(f"{NS}evaluations/{NS}evaluation")
        assert row is not None
        assert row.get("percentile") == "p50"
        assert row.get("provenance") == "explicit"
        assert row.get("mode") is None  # the mode is the dimension's
        assert row.get("status") == "PASS"
        assert row.get("decision-rule") == "latency/compliance-exact-binomial"
        assert (row.get("within-threshold"), row.get("required-within")) == ("10", "9")
        assert row.get("baseline-rank") is None
        # Two rules decided the test: the verdict states none.
        verdict = root.find(f"{NS}verdict")
        assert verdict is not None and verdict.get("decision-rule") is None
        assert_valid(tmp_path, text)

    def test_baseline_derived_bounds_carry_the_precedence_rank(self, tmp_path: Path) -> None:
        bar = LatencyBar(
            bounds=(LatencyBound("p50"),),
            origin=ThresholdSource.BASELINE_DERIVED,
            baseline=LatencyBaseline(tuple([60_000] * 56), samples=56),
        )
        text = render_verdict_record(self._result_with_latency(bar))
        root = ElementTree.fromstring(text)
        row = root.find(f"{NS}latency/{NS}evaluations/{NS}evaluation")
        assert row is not None
        assert row.get("provenance") == "baseline-derived"
        assert row.get("baseline-confidence") == "0.95"
        assert row.get("baseline-rank") is not None
        assert row.get("baseline-n") == "56"
        assert row.get("threshold-ms") == "60000"
        assert row.get("decision-rule") == "latency/precedence"
        assert_valid(tmp_path, text)

    def test_a_saturated_constraint_is_recorded_without_a_threshold(self, tmp_path: Path) -> None:
        # A p90 test of 10 against 32 baseline latencies: no rank achieves
        # alpha, so there is no threshold to state and none is manufactured.
        bar = LatencyBar(
            bounds=(LatencyBound("p90"),),
            origin=ThresholdSource.BASELINE_DERIVED,
            baseline=LatencyBaseline(tuple(range(1, 33)), samples=32),
        )
        text = render_verdict_record(self._result_with_latency(bar))
        root = ElementTree.fromstring(text)
        latency = root.find(f"{NS}latency")
        assert latency is not None and latency.get("verdict") == "INCONCLUSIVE"
        (row,) = latency.findall(f"{NS}evaluations/{NS}evaluation")
        assert row.get("status") == "SATURATED"
        assert row.get("provenance") == "baseline-derived"
        assert row.get("threshold-ms") is None
        assert row.get("baseline-rank") is None
        assert row.get("baseline-n") == "32"
        assert row.get("decision-rule") == "latency/precedence"
        verdict = root.find(f"{NS}verdict")
        assert verdict is not None and verdict.get("value") == "INCONCLUSIVE"
        assert_valid(tmp_path, text)

    def test_no_latency_element_without_a_bar(self) -> None:
        root = ElementTree.fromstring(render_verdict_record(run_result()))
        assert root.find(f"{NS}latency") is None


class TestEnforcementModes:
    """Each dimension's mode on the record; the verdict over the enforced ones."""

    def _slow_result(self, advisory: frozenset[Dimension], fail_every: int = 0) -> RunResult:
        # Every latency exceeds p50 <= 1 ms, so the latency dimension FAILs
        # by its rule; with `fail_every` the 0.6 requirement FAILs too.
        counter = count(1)

        def invoke(_value: str) -> str:
            time.sleep(0.002)
            n = next(counter)
            return "bad" if fail_every and n % fail_every == 0 else "ok"

        contract = ServiceContract(
            contract_id="slow",
            invoke=invoke,
            criteria=(Criterion(name="c", postconditions=(contains("ok"),), threshold=0.6),),
            latency=LatencyBar(bounds=(LatencyBound("p50", 1),)),
        )
        return execute(contract, RunPlan(samples=10, inputs=("a",), advisory=advisory))

    @staticmethod
    def _modes(root: ElementTree.Element) -> tuple[str | None, str | None]:
        composite = root.find(f"{NS}per-criterion/{NS}composite")
        latency = root.find(f"{NS}latency")
        assert composite is not None and latency is not None
        return composite.get("mode"), latency.get("mode")

    def test_enforced_by_default(self, tmp_path: Path) -> None:
        text = render_verdict_record(self._slow_result(frozenset()))
        root = ElementTree.fromstring(text)
        assert self._modes(root) == ("enforced", "enforced")
        verdict = root.find(f"{NS}verdict")
        assert verdict is not None and verdict.get("value") == "FAIL"
        assert_valid(tmp_path, text)

    def test_advisory_latency_is_decided_by_its_rule_and_does_not_bind(
        self, tmp_path: Path
    ) -> None:
        text = render_verdict_record(self._slow_result(frozenset({Dimension.LATENCY})))
        root = ElementTree.fromstring(text)
        assert self._modes(root) == ("enforced", "advisory")
        latency = root.find(f"{NS}latency")
        assert latency is not None and latency.get("verdict") == "FAIL"
        row = latency.find(f"{NS}evaluations/{NS}evaluation")
        assert row is not None
        assert row.get("status") == "FAIL"
        assert row.get("decision-rule") == "latency/compliance-exact-binomial"
        verdict = root.find(f"{NS}verdict")
        assert verdict is not None and verdict.get("value") == "PASS"
        # One rule decided the one enforced dimension: the verdict states it.
        assert verdict.get("decision-rule") == "compliance/exact-binomial"
        assert_valid(tmp_path, text)

    def test_advisory_functional_leaves_latency_to_decide(self, tmp_path: Path) -> None:
        result = self._slow_result(frozenset({Dimension.FUNCTIONAL}), fail_every=2)
        text = render_verdict_record(result)
        root = ElementTree.fromstring(text)
        assert self._modes(root) == ("advisory", "enforced")
        composite = root.find(f"{NS}per-criterion/{NS}composite")
        assert composite is not None and composite.get("value") == "FAIL"
        verdict = root.find(f"{NS}verdict")
        assert verdict is not None and verdict.get("value") == "FAIL"
        assert verdict.get("decision-rule") == "latency/compliance-exact-binomial"
        assert_valid(tmp_path, text)

    def test_both_advisory_pass_with_no_rule(self, tmp_path: Path) -> None:
        both = frozenset({Dimension.FUNCTIONAL, Dimension.LATENCY})
        text = render_verdict_record(self._slow_result(both, fail_every=2))
        root = ElementTree.fromstring(text)
        assert self._modes(root) == ("advisory", "advisory")
        verdict = root.find(f"{NS}verdict")
        assert verdict is not None and verdict.get("value") == "PASS"
        assert verdict.get("decision-rule") is None
        assert_valid(tmp_path, text)


class TestSmokeRecord:
    """A requirement under smoke intent, as the interchange examples show it."""

    def _result(self, misses: int) -> RunResult:
        counter = count(1)
        contract = ServiceContract(
            contract_id="harmful-advice-is-rejected",
            invoke=lambda _v: "bad" if next(counter) <= misses else "ok",
            criteria=(Criterion(name="rejects", postconditions=(contains("ok"),), threshold=0.99),),
        )
        return execute(contract, RunPlan(samples=100, inputs=("a",), intent=Intent.SMOKE))

    @pytest.mark.parametrize(("misses", "verdict"), [(0, "PASS"), (3, "PASS"), (4, "FAIL")])
    def test_the_record_names_the_smoke_rule_and_its_count(
        self, tmp_path: Path, misses: int, verdict: str
    ) -> None:
        text = render_verdict_record(self._result(misses))
        root = ElementTree.fromstring(text)
        assert root.get("version") == "1.12"
        assert root.get("methodology-version") == METHODOLOGY_VERSION
        execution = root.find(f"{NS}execution")
        assert execution is not None and execution.get("intent") == "SMOKE"
        row = root.find(f"{NS}per-criterion/{NS}criterion")
        assert row is not None
        assert row.get("verdict") == verdict
        assert row.get("decision-rule") == "compliance/smoke-exact-binomial"
        assert row.get("decision-rule-version") == "1"
        assert row.get("required-pass") == "97"
        record_verdict = root.find(f"{NS}verdict")
        assert record_verdict is not None and record_verdict.get("value") == verdict
        assert record_verdict.get("decision-rule") == "compliance/smoke-exact-binomial"
        assert_valid(tmp_path, text)

    def test_the_p_value_is_the_lower_tail(self) -> None:
        root = ElementTree.fromstring(render_verdict_record(self._result(4)))
        statistics = root.find(f"{NS}statistics")
        assert statistics is not None
        assert float(statistics.get("p-value") or "") == pytest.approx(0.0183740364446497)

    def test_a_smoke_latency_requirement_states_its_rule_and_count(self, tmp_path: Path) -> None:
        contract = ServiceContract(
            contract_id="fast-enough",
            invoke=lambda v: "ok",
            criteria=(Criterion(name="c", postconditions=(contains("ok"),), threshold=0.5),),
            latency=LatencyBar(bounds=(LatencyBound("p99", 60_000),)),
        )
        result = execute(contract, RunPlan(samples=100, inputs=("a",), intent=Intent.SMOKE))
        text = render_verdict_record(result)
        evaluation = ElementTree.fromstring(text).find(
            f"{NS}latency/{NS}evaluations/{NS}evaluation"
        )
        assert evaluation is not None
        assert evaluation.get("decision-rule") == "latency/smoke-compliance-exact-binomial"
        assert evaluation.get("required-within") == "97"
        assert evaluation.get("status") == "PASS"
        assert_valid(tmp_path, text)


class TestCriterionMode:
    def mixed(self) -> RunResult:
        contract = ServiceContract(
            contract_id="refund-confirmation",
            invoke=lambda v: f"refund {v}",
            criteria=(
                Criterion(
                    name="never-leaks", postconditions=(contains("refund"),), zero_failures=True
                ),
                Criterion(name="relevant", postconditions=(contains("refund"),), threshold=0.5),
            ),
        )
        return execute(contract, RunPlan(samples=20, inputs=("a",), kind=RunKind.TEST))

    def test_a_zero_failures_row_states_its_mode_and_an_inferential_row_none(
        self, tmp_path: Path
    ) -> None:
        text = render_verdict_record(self.mixed())
        assert_valid(tmp_path, text)
        rows = ElementTree.fromstring(text).findall(f"{NS}per-criterion/{NS}criterion")
        assert [row.get("mode") for row in rows] == ["observational", None]
        assert "threshold" not in rows[0].attrib and "decision-rule" not in rows[0].attrib

    def test_statistics_describes_the_inferential_criterion_of_a_mixed_test(self) -> None:
        root = ElementTree.fromstring(render_verdict_record(self.mixed()))
        statistics = root.find(f"{NS}statistics")
        assert statistics is not None
        assert statistics.get("threshold") == "0.5"
