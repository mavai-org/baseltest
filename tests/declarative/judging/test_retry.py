"""Declared retry on a language-model service, and the rate-limited cause.

A reader never retries on its own initiative. The one retry it performs is
the one a service declares: delivery failures only, as the classification
table states, the identical request each time. An HTTP 429 is a failed
delivery with a cause of its own, whether or not a policy is declared.
"""

import socket
import urllib.error
from pathlib import Path

import pytest

from baseltest.contract import DeliveryCause, Reply, ServiceDeliveryError
from baseltest.declarative import run
from baseltest.declarative._errors import ContractConfigurationError
from baseltest.declarative._providers import (
    ProviderResponseError,
    RetryPolicy,
    build_invoker,
    resolve_provider,
)
from baseltest.declarative._providers._retry import retry_after_ms
from baseltest.declarative._registry import Registry
from baseltest.declarative._services import (
    LanguageModelParameters,
    parse_services,
    resolved_provenance,
)

from .conftest import Endpoint, status


def services(retry: str = "", explorations: str = "") -> str:
    return (
        "format: mavai-services/1\nservices:\n  agent:\n    type: language-model\n"
        "    configuration:\n      system-prompt: terse\n      model: mock/agent\n"
        f"{retry}{explorations}"
    )


def invoker(policy: RetryPolicy | None = None):  # type: ignore[no-untyped-def]
    parameters = LanguageModelParameters(
        system_prompt="terse", model="mock/agent", retry=policy, service="agent"
    )
    return build_invoker(resolve_provider(None), parameters)


class TestDeclaration:
    def test_no_key_means_no_retry(self) -> None:
        definition = parse_services(services(), Registry())["agent"]
        assert definition.configuration.retry is None
        assert "retry" not in resolved_provenance(definition.configuration)

    def test_attempts_and_delay(self) -> None:
        declared = "      retry:\n        attempts: 3\n        delay-ms: 250\n"
        definition = parse_services(services(declared), Registry())["agent"]
        assert definition.configuration.retry == RetryPolicy(attempts=3, delay_ms=250)

    def test_delay_is_optional(self) -> None:
        declared = "      retry: {attempts: 2}\n"
        definition = parse_services(services(declared), Registry())["agent"]
        assert definition.configuration.retry == RetryPolicy(attempts=2, delay_ms=0)

    @pytest.mark.parametrize(
        ("declared", "fragment"),
        [
            ("      retry: {delay-ms: 100}\n", "requires `attempts:`"),
            ("      retry: {attempts: 0}\n", "requires `attempts:`"),
            ("      retry: {attempts: true}\n", "requires `attempts:`"),
            ("      retry: {attempts: 2, delay-ms: -1}\n", "`delay-ms:` must be"),
            ("      retry: {attempts: 2, backoff: 2}\n", "unknown key `backoff:`"),
            ("      retry: 3\n", "`retry:` is a mapping"),
        ],
    )
    def test_refusals(self, declared: str, fragment: str) -> None:
        with pytest.raises(ContractConfigurationError) as refusal:
            parse_services(services(declared), Registry())
        assert fragment in str(refusal.value)

    def test_retry_outside_configuration_is_refused(self) -> None:
        text = services() + "    retry: {attempts: 3}\n"
        with pytest.raises(ContractConfigurationError, match="belongs inside the `configuration:`"):
            parse_services(text, Registry())

    def test_retry_is_part_of_the_identity_of_a_service_under_test(self) -> None:
        raw = parse_services(services(), Registry())["agent"]
        retried = parse_services(services("      retry: {attempts: 3}\n"), Registry())["agent"]
        slower = parse_services(
            services("      retry: {attempts: 3, delay-ms: 500}\n"), Registry()
        )["agent"]
        entries = [resolved_provenance(d.configuration) for d in (raw, retried, slower)]
        assert entries[1]["retry"] == "attempts=3;delay-ms=0"
        assert entries[2]["retry"] == "attempts=3;delay-ms=500"
        assert entries[0] != entries[1] != entries[2]

    def test_an_exploration_may_vary_the_policy(self) -> None:
        text = services(
            "      retry: {attempts: 3, delay-ms: 250}\n",
            "    explorations:\n      - retry: {attempts: 1}\n",
        )
        definition = parse_services(text, Registry())["agent"]
        assert definition.swept_keys == ("retry",)
        assert definition.explorations[0].retry == RetryPolicy(attempts=1)


class TestWithoutAPolicy:
    def test_one_invocation_is_one_request(self, endpoint: Endpoint) -> None:
        endpoint.script = [status(503, "overloaded")]
        with pytest.raises(ServiceDeliveryError) as failure:
            invoker()("hello")
        assert failure.value.cause is DeliveryCause.SERVER_ERROR
        assert failure.value.attempts == 1
        assert len(endpoint.requests) == 1

    def test_a_429_is_a_failed_delivery_with_its_own_cause(self, endpoint: Endpoint) -> None:
        endpoint.script = [status(429, "slow down")]
        with pytest.raises(ServiceDeliveryError, match="rate limited") as failure:
            invoker()("hello")
        assert failure.value.cause is DeliveryCause.RATE_LIMITED
        assert len(endpoint.requests) == 1

    def test_every_other_client_status_stays_a_rejection_naming_the_service(
        self, endpoint: Endpoint
    ) -> None:
        endpoint.script = [status(400, "temperature not supported")]
        with pytest.raises(ProviderResponseError) as rejection:
            invoker()("hello")
        assert rejection.value.status == 400
        assert rejection.value.service == "agent"
        message = str(rejection.value)
        assert "service 'agent'" in message
        assert "HTTP 400" in message
        assert "temperature not supported" in message


class TestWithAPolicy:
    POLICY = RetryPolicy(attempts=3, delay_ms=200)

    @pytest.mark.parametrize(
        "failure",
        [
            status(429, "slow down"),
            status(500, "boom"),
            status(503, "overloaded"),
            status(504, "upstream timed out"),
            TimeoutError("timed out"),
            urllib.error.URLError(TimeoutError("timed out")),
            urllib.error.URLError(ConnectionRefusedError("refused")),
            ConnectionResetError("reset by peer"),
        ],
        ids=["429", "500", "503", "504", "deadline", "connect-deadline", "refused", "io-error"],
    )
    def test_a_delivery_failure_is_tried_again(
        self, endpoint: Endpoint, failure: BaseException
    ) -> None:
        endpoint.script = [failure, "the answer"]
        reply = invoker(self.POLICY)("hello")
        assert isinstance(reply, Reply)
        assert (reply.text, reply.attempts) == ("the answer", 2)
        assert len(endpoint.requests) == 2
        # A retry resends the identical request.
        assert endpoint.requests[0] == endpoint.requests[1]
        assert endpoint.sleeps == [0.2]

    def test_a_first_attempt_that_delivers_is_one_attempt(self, endpoint: Endpoint) -> None:
        assert invoker(self.POLICY)("hello") == "ok"
        assert len(endpoint.requests) == 1
        assert endpoint.sleeps == []

    def test_usage_survives_a_retried_call(self, endpoint: Endpoint) -> None:
        endpoint.script = [
            status(503),
            {
                "choices": [{"message": {"content": "the answer"}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 9},
            },
        ]
        reply = invoker(self.POLICY)("hello")
        assert isinstance(reply, Reply)
        assert (reply.input_tokens, reply.output_tokens, reply.attempts) == (20, 9, 2)

    def test_when_the_attempts_run_out_the_sample_fails_with_the_last_cause(
        self, endpoint: Endpoint
    ) -> None:
        endpoint.script = [status(503), status(503), status(429)]
        with pytest.raises(ServiceDeliveryError) as failure:
            invoker(self.POLICY)("hello")
        assert failure.value.cause is DeliveryCause.RATE_LIMITED
        assert failure.value.attempts == 3
        assert len(endpoint.requests) == 3

    @pytest.mark.parametrize("code", [400, 401, 403, 404, 422])
    def test_a_rejection_is_never_retried(self, endpoint: Endpoint, code: int) -> None:
        endpoint.script = [status(code, "no")]
        with pytest.raises(ProviderResponseError):
            invoker(self.POLICY)("hello")
        assert len(endpoint.requests) == 1

    def test_an_unknown_host_is_not_retried(self, endpoint: Endpoint) -> None:
        endpoint.script = [urllib.error.URLError(socket.gaierror(8, "nodename nor servname"))]
        with pytest.raises(ServiceDeliveryError) as failure:
            invoker(self.POLICY)("hello")
        assert failure.value.cause is DeliveryCause.UNREACHABLE
        assert failure.value.attempts == 1

    def test_a_response_that_arrived_is_never_asked_for_again(self, endpoint: Endpoint) -> None:
        endpoint.script = [{"unexpected": "shape"}]
        with pytest.raises(ServiceDeliveryError) as failure:
            invoker(self.POLICY)("hello")
        assert failure.value.cause is DeliveryCause.UNUSABLE_RESPONSE
        assert len(endpoint.requests) == 1

    def test_retry_after_is_honoured_when_longer_than_the_delay(self, endpoint: Endpoint) -> None:
        endpoint.script = [status(429, retry_after="7"), status(503, retry_after="0"), "done"]
        invoker(self.POLICY)("hello")
        assert endpoint.sleeps == [7.0, 0.2]

    def test_no_delay_means_the_next_attempt_follows_at_once(self, endpoint: Endpoint) -> None:
        endpoint.script = [status(503), "done"]
        invoker(RetryPolicy(attempts=2))("hello")
        assert endpoint.sleeps == []


class TestRetryAfterHeader:
    def test_seconds(self) -> None:
        assert retry_after_ms("3") == 3000

    def test_absent_or_unreadable_states_no_wait(self) -> None:
        assert retry_after_ms(None) is None
        assert retry_after_ms("soon") is None

    def test_a_date_in_the_past_states_no_wait(self) -> None:
        assert retry_after_ms("Wed, 21 Oct 2015 07:28:00 GMT") is None


class TestARunStatesItsLaterAttempts:
    CONTRACT = (
        "format: mavai-contract/1\ncontract: retried\nservice: agent\n"
        "criteria:\n  - threshold: 0.5\n    contains: ok\ninputs: ['hello']\n"
    )

    def write(self, tmp_path: Path, retry: str) -> Path:
        (tmp_path / "mavai-services.yaml").write_text(services(retry), encoding="utf-8")
        path = tmp_path / "contract.yaml"
        path.write_text(self.CONTRACT, encoding="utf-8")
        return path

    def test_trials_by_attempts_needed(self, tmp_path: Path, endpoint: Endpoint) -> None:
        # Sample 1: second attempt. Sample 2: first. Sample 3: third. Sample 4:
        # three failures, a failed sample that used every attempt.
        endpoint.script = [
            status(503),
            "ok",
            "ok",
            status(429),
            status(503),
            "ok",
            status(503),
            status(503),
            status(503),
        ]
        result = run(
            self.write(tmp_path, "      retry: {attempts: 3}\n"),
            mode="measure",
            samples=4,
            emit=False,
            baseline_dir=tmp_path / "baselines",
        )
        assert result.later_attempts == ((2, 1), (3, 2))
        assert result.overall_successes == 3

    def test_a_run_without_retried_trials_states_none(
        self, tmp_path: Path, endpoint: Endpoint
    ) -> None:
        result = run(
            self.write(tmp_path, ""),
            mode="measure",
            samples=3,
            emit=False,
            baseline_dir=tmp_path / "baselines",
        )
        assert result.later_attempts == ()

    def test_an_unretried_429_is_a_failed_sample_not_an_abort(
        self, tmp_path: Path, endpoint: Endpoint
    ) -> None:
        endpoint.script = [status(429, "slow down")]
        result = run(
            self.write(tmp_path, ""),
            mode="measure",
            samples=3,
            emit=False,
            baseline_dir=tmp_path / "baselines",
        )
        assert result.overall_successes == 2
        (attribution,) = result.failure_attribution
        assert (attribution.condition, attribution.count) == ("rate-limited", 1)
