"""The built-in ``language-model`` service type: validation, provenance, invoker.

The first entry on the generic service-type seam: it validates a resolved
configuration mapping, projects a configuration into provenance and resolved
values, builds the per-sample invoker via the provider adapters, and
announces (never silently drops) per-provider capability degradation when an
explore grid spans providers.
"""

import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from dataclasses import replace as _replace
from typing import Any

from baseltest.contract import Reply

from .._providers import (
    CAPABILITY_NAMES,
    ENV_MODEL,
    Provider,
    RetryPolicy,
    build_invoker,
    can_send_schema,
    declarable_capabilities,
    honours,
    resolve_provider,
)
from .._types import FileValueKind, ServiceTypeContract
from ._model import _fail

_CONFIGURATION_KEYS = {
    "system-prompt",
    "provider",
    "capabilities",
    "model",
    "temperature",
    "top-p",
    "thinking",
    "prompt-caching",
    "response-schema",
    "max-tokens",
    "deadline-ms",
    "retry",
}
# Canonical parameter order: stems and factor blocks list swept covariates
# in this order so artefacts from one grid stay field-for-field diffable.
_PARAMETER_ORDER = (
    "system-prompt",
    "provider",
    "capabilities",
    "model",
    "temperature",
    "top-p",
    "thinking",
    "prompt-caching",
    "response-schema",
    "max-tokens",
    "deadline-ms",
    "retry",
)

_RETRY_KEYS = ("attempts", "delay-ms")

_THINKING_VALUES = ("adaptive", "none")

# The output ceiling is a resolved-and-recorded parameter, never a hidden
# constant: unstated, it defaults to DEFAULT_MAX_TOKENS uniformly across
# providers (so a provider grid holds it constant), and the resolved value
# is fingerprinted into identity and the artefact. The upper bound is the
# largest ceiling the non-streaming adapters can carry without risking an
# HTTP timeout; larger ceilings await streaming support. Under
# `thinking: adaptive` the ceiling bounds thinking and answer together, so a
# value at or below the model's thinking floor leaves no room to answer.
DEFAULT_MAX_TOKENS = 4096
MAX_TOKENS_CEILING = 16000
_THINKING_MIN_MAX_TOKENS = 1024

# How long this framework is willing to wait for one response, in whole
# milliseconds. Like the output ceiling, it is resolved-and-recorded rather
# than a hidden constant — and unlike it, the value it replaces was not a
# smaller number but *no bound at all*: Python's `urlopen` defaults to
# waiting forever, and a run has been observed blocking for 94 minutes on a
# peer that accepted the request and then went silent.
#
# The default is deliberately generous. It is not a service-level
# expectation — a contract states those as latency ceilings, judged — but
# the point past which the framework stops believing an answer is coming.
# Ten minutes is an order of magnitude above what a non-streaming completion
# at the 16000-token ceiling takes even on the slowest 397B-class
# configurations in use, so it manufactures no failures, and an order of
# magnitude below the hang it exists to end. An author measuring less
# patience states it.
DEFAULT_DEADLINE_MS = 600_000


@dataclass(frozen=True, slots=True)
class LanguageModelParameters:
    """One language-model service configuration: its complete covariate values."""

    system_prompt: str
    provider: str | None = None
    capabilities: frozenset[str] | None = None
    model: str | None = None
    temperature: float | None = None
    top_p: float | None = None
    thinking: str | None = None
    prompt_caching: bool | None = None
    response_schema: dict[str, Any] | None = None
    max_tokens: int = DEFAULT_MAX_TOKENS
    deadline_ms: int = DEFAULT_DEADLINE_MS
    # The declared retry policy, or None: no key, no retry.
    retry: RetryPolicy | None = None
    # The name of the service this configuration belongs to, so that a
    # rejected request can say whose it was. Not a covariate: two services
    # with one configuration are one population.
    service: str = field(default="", compare=False)


def _validate_configuration(
    name: str, configuration: dict[str, Any], where: str
) -> LanguageModelParameters:
    """Validate one resolved language-model configuration mapping."""
    for key in configuration:
        if key not in _CONFIGURATION_KEYS:
            raise _fail(f"service {name!r}: {where} has unknown key `{key}:`")
    system_prompt = configuration.get("system-prompt")
    if isinstance(system_prompt, dict) and "stock" in system_prompt:
        raise _fail(
            f"service {name!r}: `system-prompt: {{stock: …}}` names a stock judge "
            "instruction, which belongs to a service of `type: language-model-judge` — "
            "a language-model service takes its prompt inline or as `{file: <path>}`"
        )
    if not isinstance(system_prompt, str) or not system_prompt:
        raise _fail(
            f"service {name!r}: `system-prompt:` is required in the {where} — "
            "a language-model service is a model given a job; without a system "
            "prompt there is a model, but no service to test"
        )
    provider_name = configuration.get("provider")
    # Resolve once (unknown names refused at load; GENERIC when omitted) so the
    # capability allowance can be checked against what the adapter can encode.
    provider = resolve_provider(str(provider_name) if provider_name is not None else None)
    capabilities = _parse_capabilities(name, configuration, provider)
    top_p = configuration.get("top-p")
    if top_p is not None and (
        isinstance(top_p, bool) or not isinstance(top_p, int | float) or not 0 < top_p <= 1
    ):
        raise _fail(
            f"service {name!r}: `top-p:` must be a number in (0, 1] — the "
            "cumulative probability mass nucleus sampling draws from"
        )
    thinking = configuration.get("thinking")
    if thinking is not None and thinking not in _THINKING_VALUES:
        values = ", ".join(_THINKING_VALUES)
        raise _fail(f"service {name!r}: `thinking:` must be one of: {values}")
    prompt_caching = configuration.get("prompt-caching")
    if prompt_caching is not None and not isinstance(prompt_caching, bool):
        raise _fail(f"service {name!r}: `prompt-caching:` must be a boolean")
    response_schema = configuration.get("response-schema")
    if response_schema is not None and not isinstance(response_schema, dict):
        raise _fail(
            f"service {name!r}: `response-schema:` must be a mapping (the JSON "
            "Schema the model is instructed to satisfy)"
        )
    max_tokens = configuration.get("max-tokens", DEFAULT_MAX_TOKENS)
    if (
        isinstance(max_tokens, bool)
        or not isinstance(max_tokens, int)
        or not 1 <= max_tokens <= MAX_TOKENS_CEILING
    ):
        raise _fail(
            f"service {name!r}: `max-tokens:` must be a whole number of output tokens "
            f"between 1 and {MAX_TOKENS_CEILING} — the ceiling on what the model may "
            "return; ceilings above this need streaming, which this reader does not yet "
            f"do. Unstated, it defaults to {DEFAULT_MAX_TOKENS} and is recorded as such."
        )
    if thinking == "adaptive" and max_tokens <= _THINKING_MIN_MAX_TOKENS:
        raise _fail(
            f"service {name!r}: `max-tokens: {max_tokens}` is too small for "
            "`thinking: adaptive` — the ceiling bounds thinking and answer together, so "
            f"at or below the model's {_THINKING_MIN_MAX_TOKENS}-token thinking floor the "
            "reasoning consumes the whole budget and the answer is truncated to nothing. "
            "Raise the ceiling or set `thinking: none`."
        )
    deadline_ms = _validate_deadline(name, configuration)
    return LanguageModelParameters(
        system_prompt=system_prompt,
        provider=provider_name,
        capabilities=capabilities,
        model=configuration.get("model"),
        temperature=configuration.get("temperature"),
        top_p=top_p,
        thinking=thinking,
        prompt_caching=prompt_caching,
        response_schema=response_schema,
        max_tokens=max_tokens,
        deadline_ms=deadline_ms,
        retry=_parse_retry(name, configuration),
        service=name,
    )


def _parse_retry(name: str, configuration: dict[str, Any]) -> RetryPolicy | None:
    """The declared retry policy: ``attempts`` and an optional ``delay-ms``.

    No key, no retry. ``attempts`` counts the requests in all, the first
    included, so ``attempts: 1`` is a declared policy of one request.
    """
    raw = configuration.get("retry")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise _fail(
            f"service {name!r}: `retry:` is a mapping of `attempts:` and an optional "
            "`delay-ms:` — the one retry this reader performs is the one declared here"
        )
    for key in raw:
        if key not in _RETRY_KEYS:
            raise _fail(
                f"service {name!r}: `retry:` has unknown key `{key}:` — its keys are "
                f"{', '.join(_RETRY_KEYS)}"
            )
    attempts = raw.get("attempts")
    if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 1:
        raise _fail(
            f"service {name!r}: `retry:` requires `attempts:`, a whole number of at "
            "least 1 — the requests made in all, the first included"
        )
    delay = raw.get("delay-ms", 0)
    if isinstance(delay, bool) or not isinstance(delay, int) or delay < 0:
        raise _fail(
            f"service {name!r}: `retry:` `delay-ms:` must be a whole number of "
            "milliseconds, zero or more — the fixed wait between attempts"
        )
    return RetryPolicy(attempts=attempts, delay_ms=delay)


def _validate_deadline(name: str, configuration: dict[str, Any]) -> int:
    """The declared wait, in whole milliseconds, or the recorded default."""
    deadline = configuration.get("deadline-ms", DEFAULT_DEADLINE_MS)
    if isinstance(deadline, bool) or not isinstance(deadline, int) or deadline < 1:
        raise _fail(
            f"service {name!r}: `deadline-ms:` must be a whole number of milliseconds "
            "greater than zero — how long this framework waits for one response before "
            "recording a failed delivery. It bounds the whole exchange, not just the "
            f"connection. Unstated, it defaults to {DEFAULT_DEADLINE_MS} and is recorded "
            "as such; it is part of the service's identity, so a baseline measured "
            "under one deadline does not resolve a test run under another."
        )
    return deadline


def _parse_capabilities(
    name: str, configuration: dict[str, Any], provider: Provider
) -> frozenset[str] | None:
    """The author-declared capability allowance, validated against the adapter.

    A gateway adapter cannot infer from its OpenAI-compatible protocol which
    capabilities the aliased upstream honours, so the author declares them.
    The list is checked twice, both at load with zero samples: every name
    against the vocabulary, then the set against what the resolved adapter can
    actually encode. Declaring a capability the adapter has no wire form for —
    prompt caching or thinking on the generic body, structured output on the
    endpoint apertus deliberately declines — is a refusal, never a silent
    no-op. Declaring one the adapter already supports statically is a redundant
    no-op, accepted.
    """
    raw = configuration.get("capabilities")
    if raw is None:
        return None
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise _fail(
            f"service {name!r}: `capabilities:` must be a list of capability names "
            f"(any of: {', '.join(CAPABILITY_NAMES)})"
        )
    unknown = [item for item in raw if item not in CAPABILITY_NAMES]
    if unknown:
        raise _fail(
            f"service {name!r}: unknown capability {unknown} — "
            f"supported names: {', '.join(CAPABILITY_NAMES)}"
        )
    declared = frozenset(raw)
    unencodable = declared - declarable_capabilities(provider)
    if unencodable:
        keys = ", ".join(sorted(unencodable))
        raise _fail(
            f"service {name!r}: provider {provider.name!r} cannot encode "
            f"`capabilities: [{keys}]` — its request body has no wire form for "
            "that. Declare a capability only on an adapter that can send it "
            "(a gateway adapter such as `litellm`), or remove it."
        )
    return declared


def resolved_provenance(parameters: LanguageModelParameters) -> dict[str, str]:
    """The provenance entries a language-model-resolved run must carry."""
    entries = {
        "serviceType": "language-model",
        "provider": parameters.provider or "openai-compatible",
        "systemPrompt": parameters.system_prompt,
        "model": parameters.model or os.environ.get(ENV_MODEL, ""),
    }
    # The capability allowance is part of identity: widening what a service was
    # permitted to send (a new cache marker, a reasoning parameter) changes what
    # was measured, so a later test refuses against a baseline taken without it.
    # Recorded sorted for a deterministic fingerprint.
    if parameters.capabilities:
        entries["capabilities"] = ",".join(sorted(parameters.capabilities))
    if parameters.temperature is not None:
        entries["temperature"] = str(parameters.temperature)
    if parameters.top_p is not None:
        entries["topP"] = str(parameters.top_p)
    if parameters.thinking is not None:
        entries["thinking"] = parameters.thinking
    if parameters.prompt_caching is not None:
        entries["promptCaching"] = "true" if parameters.prompt_caching else "false"
    if parameters.response_schema is not None:
        canonical = json.dumps(parameters.response_schema, sort_keys=True)
        entries["responseSchemaFingerprint"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    # The output ceiling shapes the response as strongly as any sampling
    # parameter, so it is fingerprinted like one: a baseline taken under a
    # different ceiling is a different population, and a later test refuses
    # against it, naming the drifted key.
    entries["maxTokens"] = str(parameters.max_tokens)
    # How long the framework was willing to wait moves the boundary between a
    # delivered slow response and a failed delivery, so it changes the stream
    # being sampled: a run measured under one deadline is not a run measured
    # under another, and a baseline taken before this key existed was taken
    # under no bound at all. Recorded even when defaulted — an unstated
    # default is exactly the hidden constant this key exists to abolish.
    entries["deadlineMs"] = str(parameters.deadline_ms)
    # A service with a retry policy is a different service from the raw one:
    # one trial of it is the whole call, every attempt included, so its pass
    # rate is not the raw service's. The policy is therefore part of the
    # identity, and a baseline measured without it, or under another, does
    # not resolve a run under this one.
    if parameters.retry is not None:
        entries["retry"] = parameters.retry.spelled()
    return entries


def _resolved_values(parameters: LanguageModelParameters) -> dict[str, Any]:
    return {
        "system-prompt": parameters.system_prompt,
        "provider": parameters.provider,
        "capabilities": sorted(parameters.capabilities) if parameters.capabilities else None,
        "model": parameters.model or os.environ.get(ENV_MODEL) or None,
        "temperature": parameters.temperature,
        "top-p": parameters.top_p,
        "thinking": parameters.thinking,
        "prompt-caching": parameters.prompt_caching,
        "response-schema": parameters.response_schema,
        "max-tokens": parameters.max_tokens,
        "deadline-ms": parameters.deadline_ms,
        "retry": parameters.retry.declared() if parameters.retry is not None else None,
    }


def language_model_invoker(parameters: LanguageModelParameters) -> "Callable[[Any], str | Reply]":
    """Build the invocation callable for a language-model service.

    Delegates to the named provider adapter (or the generic
    OpenAI-compatible one): one plain request per invocation, and no retry
    but the one the configuration declares. A failed delivery is a failed
    sample with its cause; a rejected request is a defect and aborts; an
    anticipated bad *answer* is simply the response, judged by the criteria.
    An endpoint that reports token usage answers with a
    :class:`~baseltest.contract.Reply`, which the engine unwraps at the
    sample boundary.
    """
    return build_invoker(resolve_provider(parameters.provider), parameters)


def _language_model_explore_point(
    parameters: LanguageModelParameters,
) -> tuple[LanguageModelParameters, str | None]:
    """Announced degradation, never silent: a grid may span providers with
    differing structured-output, prompt-caching, or thinking support, and
    the configuration that actually runs — and its artefact — carries only
    what its provider honoured."""
    provider = resolve_provider(parameters.provider)
    capabilities = parameters.capabilities
    notes: list[str] = []
    if parameters.response_schema is not None and not can_send_schema(provider):
        parameters = _replace(parameters, response_schema=None)
        notes.append(
            f"provider {parameters.provider!r} has no structured-output "
            "support in this reader — the response-schema is not sent for "
            "this configuration; carry the output shape in the system "
            "prompt if the comparison should stay fair"
        )
    if parameters.prompt_caching and not honours(provider, capabilities, "prompt-caching"):
        parameters = _replace(parameters, prompt_caching=None)
        notes.append(
            f"provider {parameters.provider!r} has no prompt-caching support "
            "in this reader — `prompt-caching:` is not sent for this "
            "configuration; its latency is measured uncached"
        )
    if parameters.thinking == "adaptive" and not honours(provider, capabilities, "thinking"):
        parameters = _replace(parameters, thinking=None)
        notes.append(
            f"provider {parameters.provider!r} has no thinking support in "
            "this reader — `thinking:` is not sent for this configuration; "
            "its responses are sampled without deliberation"
        )
    return parameters, "; ".join(notes) if notes else None


def _language_model_type() -> ServiceTypeContract:
    """The built-in language-model entry: the first type on the generic seam."""
    return ServiceTypeContract(
        name="language-model",
        builtin=True,
        addressable=False,
        covariates={},
        parse=_validate_configuration,
        parameter_order=lambda keys: tuple(k for k in _PARAMETER_ORDER if k in keys),
        resolved_values=_resolved_values,
        provenance=resolved_provenance,
        invoker=language_model_invoker,
        accepts_configuration_key=lambda key: key in _CONFIGURATION_KEYS,
        prepare_explore_point=_language_model_explore_point,
        file_value_keys={
            "system-prompt": FileValueKind.TEXT,
            "response-schema": FileValueKind.MAPPING,
        },
    )
