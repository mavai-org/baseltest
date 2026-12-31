"""Named language-model provider adapters: basic integrations, nothing clever.

One module per vendor; adding a provider is one new module plus one entry
in the registry tuple below. Each adapter declares a single
:class:`Provider` value: the protocol shape of one chat request (body,
headers, response extraction), the default endpoint
(environment-overridable), the vendor's conventional credential fallback,
and whether a declared response schema can be honoured.

Deliberately absent from every adapter, as a rule and not an omission:
retries of its own, backoff, client-side response caching, streaming, tool
use. A silently retried failure is a resampled trial and biases the observed
rate — sampling independence outranks API convenience. The one retry an
invocation performs is the one its service declares (``retry:``, see
``_retry``); with none declared, one invocation is one request.
(Provider-side prompt caching is different: it is a declared configuration
factor — ``prompt-caching:`` — fixed per configuration and part of the
drift-checked identity, not a convenience the adapter reaches for on its
own.)
"""

import json
import os
import socket
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from baseltest.contract import BaseltestError, DeliveryCause, Reply, ServiceDeliveryError

from .._errors import ContractConfigurationError
from . import _anthropic, _apertus, _litellm, _mistral, _ollama, _openai
from ._media import CAPABILITY_FOR, media_kinds_present
from ._protocol import (
    CAPABILITY_NAMES,
    ENV_API_KEY,
    ENV_ENDPOINT,
    ENV_MODEL,
    GENERIC,
    Provider,
    declarable_capabilities,
    honours,
)
from ._retry import FailedAttempt, RetryPolicy, call_with_retry, retry_after_ms

if TYPE_CHECKING:
    from .._services import LanguageModelParameters

_VENDOR_MODULES = (_openai, _anthropic, _ollama, _mistral, _apertus, _litellm)
# The one status in the 5xx range that is the peer stating a timeout of its
# own rather than a failure of its own. Everything else above 500 is the
# service answering that it is failing.
_GATEWAY_TIMEOUT = 504
# The one client-side status that is not a rejection of the request: the
# peer refuses it for arriving too soon after others. The request was sound
# and nothing was delivered, so it is a failed delivery with a cause of its
# own.
_TOO_MANY_REQUESTS = 429
PROVIDERS: dict[str, Provider] = {
    module.PROVIDER.name: module.PROVIDER for module in _VENDOR_MODULES
}

__all__ = [
    "CAPABILITY_NAMES",
    "ENV_API_KEY",
    "ENV_ENDPOINT",
    "ENV_MODEL",
    "PROVIDERS",
    "Provider",
    "ProviderResponseError",
    "RetryPolicy",
    "build_invoker",
    "can_send_schema",
    "declarable_capabilities",
    "honours",
    "require_media",
    "resolve_provider",
]


def require_media(provider: Provider, declared: frozenset[str] | None, user_input: Any) -> None:
    """Refuse, before any sample, a media input this LLM service cannot carry.

    A media kind is carried when the adapter's protocol can encode it
    (``provider.media_kinds``) *and* the service declared the matching
    capability — an undeclared capability is never sent silently, the same
    rule the schema/caching/thinking gates follow. The ``file`` kind is
    deliver-to-binding only; it has no model wire form and is always refused.
    """
    for kind in media_kinds_present(user_input):
        token = CAPABILITY_FOR.get(kind)
        if token is None or kind not in provider.media_kinds:
            raise ContractConfigurationError(
                f"provider {provider.name!r} cannot carry {kind.value!r} input to the "
                "model — its request protocol has no content block for it. Choose a "
                "provider that does, or hand the file to a bound service instead."
            )
        if not honours(provider, declared, token):
            raise ContractConfigurationError(
                f"provider {provider.name!r} can carry {kind.value!r} input, but the "
                f"service has not allowed it — add `capabilities: [{token}]` to the "
                "service configuration so the media is sent (an undeclared capability "
                "is never sent silently)."
            )


class ProviderResponseError(BaseltestError):
    """The provider rejected the request — a configuration defect, never a sample.

    A client-side error status (a rejected schema, an unknown model id,
    an expired credential) says the *request* was wrong, not that the
    service is stochastic — counting it as failed samples would render a
    verdict about nothing. The abort must be *investigable*, so this
    error carries the service, the provider, the status, and the response
    body instead of a bare "HTTP Error 400".

    Failed *delivery* is different: an unreachable service or a
    server-side error is a failed sample (the service did not deliver),
    raised as :class:`baseltest.contract.ServiceDeliveryError` and counted
    against the criteria with its cause as the reason.
    """

    def __init__(self, provider: str, status: int, detail: str, service: str = "") -> None:
        self.provider = provider
        self.status = status
        self.detail = detail
        self.service = service
        whose = f"service {service!r}: " if service else ""
        super().__init__(
            f"{whose}provider {provider!r} returned HTTP {status} — a defect, not a "
            f"sample; the run is aborted. The provider said: {detail or '(empty body)'}"
        )


def can_send_schema(provider: Provider) -> bool:
    """Whether the adapter's request body has a way to carry a schema.

    Declaring a schema is the author's to do: it is sent wherever the
    adapter can encode it, with no capability allowance required beside it,
    and an endpoint that rejects it produces a rejected invocation, reported
    as the error it is. Only an adapter with no wire form for a schema — or
    one that deliberately withholds it — refuses the declaration at load.
    """
    return "response-schema" in declarable_capabilities(provider)


def resolve_provider(name: str | None) -> Provider:
    """The adapter for a declared provider name, or the generic one."""
    if name is None:
        return GENERIC
    provider = PROVIDERS.get(name)
    if provider is None:
        raise ContractConfigurationError(
            f"unknown `provider: {name}` — supported: {', '.join(sorted(PROVIDERS))} "
            "(or omit `provider:` for a generic OpenAI-compatible endpoint)"
        )
    return provider


def _api_key(provider: Provider) -> str:
    key = os.environ.get(ENV_API_KEY, "")
    if not key and provider.key_env_fallback:
        key = os.environ.get(provider.key_env_fallback, "")
    if not key and provider.key_required:
        raise ContractConfigurationError(
            f"provider {provider.name!r} needs a credential: set {ENV_API_KEY}"
            + (f" or {provider.key_env_fallback}" if provider.key_env_fallback else "")
        )
    return key


def _resolve_endpoint(provider: Provider) -> str:
    endpoint = os.environ.get(ENV_ENDPOINT) or provider.default_endpoint
    if not endpoint:
        raise ContractConfigurationError(
            f"provider {provider.name!r} has no default endpoint — set the "
            f"{ENV_ENDPOINT} environment variable "
            "(an OpenAI-compatible chat-completions endpoint)"
        )
    return endpoint


def build_invoker(
    provider: Provider, parameters: "LanguageModelParameters"
) -> "Callable[[Any], str | Reply]":
    """The invocation callable: one request per call, and no retry but the declared one."""
    capabilities = parameters.capabilities
    if parameters.response_schema is not None and not can_send_schema(provider):
        raise ContractConfigurationError(
            f"provider {provider.name!r} has no structured-output support in this "
            "reader: a declared `response-schema:` cannot be honoured, and silently "
            "dropping it would change what is being measured. Remove the schema, or "
            "choose a provider that supports it."
        )
    if parameters.prompt_caching and not honours(provider, capabilities, "prompt-caching"):
        raise ContractConfigurationError(
            f"provider {provider.name!r} has no prompt-caching support in this "
            "reader: `prompt-caching: true` cannot be honoured, and silently "
            "dropping it would change what is being measured. Remove the key, "
            "declare the capability if the endpoint honours it, or choose a "
            "provider that supports it."
        )
    if parameters.thinking == "adaptive" and not honours(provider, capabilities, "thinking"):
        raise ContractConfigurationError(
            f"provider {provider.name!r} has no thinking support in this reader: "
            "`thinking: adaptive` cannot be honoured, and silently dropping it "
            "would change what is being measured. Remove the key, declare the "
            "capability if the endpoint honours it, or choose a provider that "
            "supports it."
        )
    refusal = provider.constraint(parameters)
    if refusal is not None:
        raise ContractConfigurationError(f"provider {provider.name!r}: {refusal}")
    endpoint = _resolve_endpoint(provider)
    model = parameters.model or os.environ.get(ENV_MODEL)
    if not model:
        raise ContractConfigurationError(
            f"no model declared and {ENV_MODEL} is not set — declare `model:` in the "
            "service configuration or set the environment default"
        )
    headers = provider.headers(_api_key(provider))

    def attempt(user_input: Any) -> str | Reply:
        """One request and the reading of its answer."""
        request = urllib.request.Request(
            endpoint,
            data=json.dumps(provider.body(parameters, model, user_input)).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        raw = read_http(request, parameters.deadline_ms, provider.name, parameters.service)
        payload = json.loads(raw.decode("utf-8"))
        # A 2xx body that does not match the vendor's shape is still a
        # *delivered* response — the boundary is: provider rejection →
        # abort; delivered-but-odd response → counted failed sample with
        # the cause recorded. A response that arrived is never asked for
        # again, so none of these is retried.
        try:
            content = provider.extract(payload)
        except ServiceDeliveryError as failure:
            raise FailedAttempt(failure, retryable=False) from None
        except (KeyError, IndexError, TypeError) as error:
            raise FailedAttempt(
                ServiceDeliveryError(
                    f"service delivered a response body not matching the "
                    f"{provider.name} shape: {type(error).__name__}: {error}",
                    DeliveryCause.UNUSABLE_RESPONSE,
                ),
                retryable=False,
            ) from None
        # A usage-bearing Reply is the framework's own return shape and
        # passes through unchanged — the engine owns the unwrap seam, and
        # the token counts must reach the sample outcome. The no-text
        # guard still applies to what the reply carries: a null content
        # field beside usage counts is the same delivered-but-empty body.
        text = content.text if isinstance(content, Reply) else content
        if not isinstance(text, str):
            raise FailedAttempt(
                ServiceDeliveryError(
                    f"service delivered a response with no text content "
                    f"(the {provider.name} content field held {type(text).__name__})",
                    DeliveryCause.UNUSABLE_RESPONSE,
                ),
                retryable=False,
            )
        result: str | Reply = content
        return result

    def invoke(user_input: Any) -> str | Reply:
        content, attempts = call_with_retry(lambda: attempt(user_input), parameters.retry)
        if attempts == 1:
            return content
        # The call needed a later attempt: say so beside the answer, so the
        # run can state how many trials did.
        if isinstance(content, Reply):
            return replace(content, attempts=attempts)
        return Reply(text=content, attempts=attempts)

    return invoke


def read_http(
    request: urllib.request.Request, deadline_ms: int, provider_name: str, service: str
) -> bytes:
    """Send one request under the shared delivery and retry policy."""
    endpoint = request.full_url
    # Seconds at the socket, milliseconds in the authoring surface and the
    # artefact: the family states durations in whole milliseconds, and this
    # is the one place that has to speak the transport's unit.
    deadline = deadline_ms / 1000

    def deadline_elapsed() -> FailedAttempt:
        return FailedAttempt(
            ServiceDeliveryError(
                f"service did not answer within the {deadline_ms}ms deadline",
                DeliveryCause.CLIENT_DEADLINE,
            ),
            retryable=True,
        )

    try:
        with urllib.request.urlopen(request, timeout=deadline) as response:  # noqa: S310
            payload: bytes = response.read()
            return payload
    except TimeoutError:
        # The deadline this framework set, elapsed. A socket timeout
        # reaches here rather than through URLError when it strikes on
        # the read — which is the shape observed in the field, a peer
        # that accepts the request and then never answers. Stating the
        # deadline is what separates "we stopped waiting" from "the
        # service is unreachable": both are failed deliveries, and only
        # one of them is a statement about the service.
        raise deadline_elapsed() from None
    except urllib.error.HTTPError as error:
        try:
            detail = error.read().decode("utf-8", "replace")[:2000]
        except OSError:
            detail = ""
        asked_wait = retry_after_ms(error.headers.get("Retry-After") if error.headers else None)
        said = f" — {detail[:200]}" if detail else ""
        if error.code == _TOO_MANY_REQUESTS:
            # The peer is rate limiting: a failed delivery for every
            # service, retried if a policy says so and a failed sample
            # otherwise. Pacing is the remedy, and the cause says so.
            raise FailedAttempt(
                ServiceDeliveryError(
                    f"service was rate limited: {provider_name} answered "
                    f"HTTP {error.code} at {endpoint}{said}",
                    DeliveryCause.RATE_LIMITED,
                    status=error.code,
                ),
                retryable=True,
                retry_after_ms=asked_wait,
            ) from None
        if error.code >= 500:
            # The service answered that it is failing: a failed
            # delivery, counted as a failed sample with its cause. A 504
            # is the peer stating that *it* timed out waiting on
            # something further upstream — a different fact from our own
            # deadline elapsing, and stated as one.
            raise FailedAttempt(
                ServiceDeliveryError(
                    f"service failed to deliver: {provider_name} answered "
                    f"HTTP {error.code} at {endpoint}{said}",
                    DeliveryCause.PEER_TIMEOUT
                    if error.code == _GATEWAY_TIMEOUT
                    else DeliveryCause.SERVER_ERROR,
                    status=error.code,
                ),
                retryable=True,
                retry_after_ms=asked_wait,
            ) from None
        raise ProviderResponseError(provider_name, error.code, detail, service) from None
    except urllib.error.URLError as error:
        # No response at all — DNS, refused connection: the service is
        # unreachable, which is a failed delivery too. A deadline that
        # strikes while connecting arrives here wrapped, and is the same
        # fact as the branch above: this framework stopped waiting.
        if isinstance(error.reason, TimeoutError):
            raise deadline_elapsed() from None
        raise FailedAttempt(
            ServiceDeliveryError(
                f"service unreachable at {endpoint}: {error.reason}",
                DeliveryCause.UNREACHABLE,
            ),
            # A host that does not resolve will not resolve on the next
            # attempt either; a refused connection may be accepted.
            retryable=not isinstance(error.reason, socket.gaierror),
        ) from None
    except OSError as error:
        # The connection broke while the answer was being read.
        raise FailedAttempt(
            ServiceDeliveryError(
                f"service unreachable at {endpoint}: {error}", DeliveryCause.UNREACHABLE
            ),
            retryable=True,
        ) from None
