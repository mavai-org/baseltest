"""The built-in ``language-model-judge`` service type.

A judge is a language model used as an instrument: a contract's ``judge:``
form names it, and it decides, per trial, whether a response passes. As a
service type it is a curried ``language-model``: every language-model key
under the same name and with the same meaning, except ``response-schema``,
which the type fixes — every judge answers in ``mavai-judgement/1``. Its
``system-prompt`` states the question the judge answers, and may be a stock
instruction shipped with the framework (``{stock: judge/<name>@<version>}``).

A judge has two roles. Named by a ``judge:`` form it is an instrument, and
its identity is its **fingerprint** over what determines a judgement's
content. Named as a contract's ``service:`` it is the service under test,
measured like any other: its inputs are the input, the response and an
optional rubric, and its response is the judgement.
"""

import hashlib
import json
import math
import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

from baseltest.contract import Reply

from .._judging import (
    JUDGEMENT_SCHEMA,
    JUDGEMENT_SCHEMA_VERSION,
    REQUEST_LAYOUT_VERSION,
    Judge,
    StockInstruction,
    stock_instruction,
)
from .._judging._material import is_stock_identifier, stock_identifiers
from .._judging._request import judge_message, template_refusal
from .._providers import ENV_MODEL, build_invoker, can_send_schema, resolve_provider
from .._types import FileValueKind, ServiceTypeContract
from ._language_model import (
    _CONFIGURATION_KEYS,
    _PARAMETER_ORDER,
    LanguageModelParameters,
    _language_model_explore_point,
    _resolved_values,
    _validate_configuration,
    resolved_provenance,
)
from ._model import _fail

JUDGE_TYPE_NAME = "language-model-judge"

REQUEST_TEMPLATE_KEY = "request-template"

_JUDGE_CONFIGURATION_KEYS = (_CONFIGURATION_KEYS - {"response-schema"}) | {REQUEST_TEMPLATE_KEY}
_JUDGE_PARAMETER_ORDER = (
    "system-prompt",
    REQUEST_TEMPLATE_KEY,
    *(key for key in _PARAMETER_ORDER if key not in ("system-prompt", "response-schema")),
)


@dataclass(frozen=True, slots=True)
class JudgeParameters:
    """One judge's configuration.

    Attributes:
        model: The language-model configuration the judge runs under, its
            ``system_prompt`` already resolved to text and its
            ``response_schema`` fixed to the judgement schema.
        stock: The identifier of the stock instruction the prompt was
            resolved from, or ``None`` for the author's own instruction.
        request_template: The judge's own user message, sent in place of
            the default layout with its placeholders replaced, or ``None``
            for a judge sent the default layout.
    """

    model: LanguageModelParameters
    stock: str | None = None
    request_template: str | None = None

    @property
    def stock_instruction(self) -> StockInstruction | None:
        """The stock instruction the judge runs on, when it runs on one."""
        return stock_instruction(self.stock) if self.stock is not None else None


def _resolve_stock(name: str, value: dict[str, Any]) -> StockInstruction:
    """The stock instruction a ``{stock: <identifier>}`` prompt names."""
    identifier = value.get("stock")
    if set(value) != {"stock"} or not isinstance(identifier, str):
        raise _fail(
            f"service {name!r}: the stock form of `system-prompt:` is "
            "`{stock: judge/<name>@<version>}` and holds no other key"
        )
    if not is_stock_identifier(identifier):
        raise _fail(
            f"service {name!r}: `stock: {identifier}` is not a stock identifier — "
            "one has the shape `judge/<name>@<version>`, for example "
            f"`{stock_identifiers()[0]}`"
        )
    instruction = stock_instruction(identifier)
    if instruction is None:
        raise _fail(
            f"service {name!r}: no stock instruction is published as `{identifier}` — "
            f"this release carries: {', '.join(stock_identifiers())}"
        )
    return instruction


def _parse(name: str, configuration: dict[str, Any], where: str) -> JudgeParameters:
    """Validate one resolved judge configuration mapping."""
    if "response-schema" in configuration:
        raise _fail(
            f"service {name!r}: `response-schema:` is not a key of a "
            f"`{JUDGE_TYPE_NAME}` service — the type fixes the answer, and every judge "
            f"gives a judgement ({JUDGEMENT_SCHEMA_VERSION})"
        )
    prompt = configuration.get("system-prompt")
    stock: str | None = None
    if isinstance(prompt, dict):
        instruction = _resolve_stock(name, prompt)
        stock = instruction.identifier
        configuration = {**configuration, "system-prompt": instruction.text}
    elif not isinstance(prompt, str) or not prompt:
        raise _fail(
            f"service {name!r}: `system-prompt:` is required in the {where} — it states "
            "the question the judge answers, inline, as `{file: <path>}`, or as a stock "
            "instruction `{stock: judge/<name>@<version>}`"
        )
    template = _request_template(name, configuration, stock)
    configuration = {
        key: value for key, value in configuration.items() if key != REQUEST_TEMPLATE_KEY
    }
    model = replace(
        _validate_configuration(name, configuration, where), response_schema=JUDGEMENT_SCHEMA
    )
    provider = resolve_provider(model.provider)
    if not can_send_schema(provider):
        raise _fail(
            f"service {name!r}: provider {provider.name!r} has no way to send a schema "
            "in this reader, and a judge's answer is imposed as one — choose a provider "
            "that supports structured output for the judge"
        )
    return JudgeParameters(model=model, stock=stock, request_template=template)


def _request_template(name: str, configuration: dict[str, Any], stock: str | None) -> str | None:
    """The judge's own user message, when it declares one, checked at load."""
    if REQUEST_TEMPLATE_KEY not in configuration:
        return None
    template = configuration[REQUEST_TEMPLATE_KEY]
    if not isinstance(template, str) or not template:
        raise _fail(
            f"service {name!r}: `{REQUEST_TEMPLATE_KEY}:` is the judge's user message, "
            "inline or as `{file: <path>}`, and cannot be empty"
        )
    if stock is not None:
        raise _fail(
            f"service {name!r}: `{REQUEST_TEMPLATE_KEY}:` cannot stand beside the stock "
            f"instruction `{stock}` — a stock instruction is written against the default "
            "request; write the judge's own `system-prompt:` to use a template"
        )
    refusal = template_refusal(template)
    if refusal is not None:
        raise _fail(f"service {name!r}: `{REQUEST_TEMPLATE_KEY}:` is refused: {refusal}")
    return template


def judge_fingerprint(parameters: JudgeParameters) -> str:
    """A judge's identity over what determines a judgement's content.

    A hash over the service type, provider, model, the sampling keys,
    ``thinking``, ``prompt-caching``, ``max-tokens``, ``capabilities``,
    ``deadline-ms``, the resolved instruction text (a stock text included),
    the judgement schema version and the request layout version. A judge
    with its own request template has the template's text in place of the
    layout version: the template is what the judge is sent.

    What only decides whether a judgement *arrives* is left out: the retry
    policy changes how many judgements arrive and none of what they say, so
    tuning it invalidates nothing measured with the judge.
    """
    model = parameters.model
    resolved = {
        "type": JUDGE_TYPE_NAME,
        "provider": model.provider or "openai-compatible",
        "model": model.model or os.environ.get(ENV_MODEL, ""),
        "temperature": model.temperature,
        "top-p": model.top_p,
        "thinking": model.thinking,
        "prompt-caching": model.prompt_caching,
        "max-tokens": model.max_tokens,
        "capabilities": sorted(model.capabilities) if model.capabilities else None,
        "deadline-ms": model.deadline_ms,
        "system-prompt": model.system_prompt,
        "judgement-schema": JUDGEMENT_SCHEMA_VERSION,
        "request-layout": (REQUEST_LAYOUT_VERSION if parameters.request_template is None else None),
        "request-template": parameters.request_template,
    }
    # An unstated key with no default is absent, never null.
    return fingerprint_of({key: value for key, value in resolved.items() if value is not None})


FINGERPRINT_LENGTH = 12


def fingerprint_of(content: dict[str, Any]) -> str:
    """The family's fingerprint of a judge's content-determining configuration.

    The first 12 hexadecimal characters of the SHA-256 digest of the
    canonical text. Every mavai framework computes the same value for the
    same judge, so a verdict's judge can be matched with the judge's own
    records whichever framework wrote them.
    """
    digest = hashlib.sha256(canonical_text(content).encode("utf-8")).hexdigest()
    return digest[:FINGERPRINT_LENGTH]


def canonical_text(value: Any) -> str:
    """``value`` as RFC 8785 writes it: one spelling per JSON value.

    Members sorted by key, no whitespace, numbers in their shortest form
    (``0.0`` is ``0``), strings with the minimal escapes and every other
    character as itself.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _canonical_number(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list | tuple):
        return "[" + ",".join(canonical_text(item) for item in value) + "]"
    if isinstance(value, dict):
        members = (
            json.dumps(key, ensure_ascii=False) + ":" + canonical_text(value[key])
            for key in sorted(value)
        )
        return "{" + ",".join(members) + "}"
    raise TypeError(f"no canonical text for a {type(value).__name__}")


def _canonical_number(value: float) -> str:
    if not math.isfinite(value):
        raise ValueError(f"no canonical text for {value}")
    if value == int(value) and abs(value) < 1e21:
        return str(int(value))
    if not 1e-6 <= abs(value) < 1e21:
        # RFC 8785 writes these with an exponent; no configuration key
        # takes such a value.
        raise ValueError(f"no canonical text for {value}")
    return format(Decimal(repr(value)), "f")


def judge_provenance(parameters: JudgeParameters) -> dict[str, str]:
    """The judge's full resolved configuration, as provenance records it.

    Everything the judge ran under, its retry policy included, beside its
    fingerprint — so a judge's own records and the contracts it judges can
    be seen to concern one instrument.
    """
    entries = resolved_provenance(parameters.model)
    entries["serviceType"] = JUDGE_TYPE_NAME
    # The imposed schema is the type's, stated by its version, not a
    # per-service declaration to fingerprint.
    del entries["responseSchemaFingerprint"]
    entries["judgementSchema"] = JUDGEMENT_SCHEMA_VERSION
    if parameters.request_template is None:
        entries["requestLayout"] = REQUEST_LAYOUT_VERSION
    else:
        entries["requestTemplate"] = parameters.request_template
    if parameters.stock is not None:
        entries["stockInstruction"] = parameters.stock
    entries["judgeFingerprint"] = judge_fingerprint(parameters)
    return entries


def _judge_resolved_values(parameters: JudgeParameters) -> dict[str, Any]:
    values = _resolved_values(parameters.model)
    del values["response-schema"]
    values[REQUEST_TEMPLATE_KEY] = parameters.request_template
    return values


def build_judge(name: str, parameters: JudgeParameters) -> Judge:
    """The judge as an instrument: ready to be asked, once per judged form and trial."""
    ask = build_invoker(resolve_provider(parameters.model.provider), parameters.model)
    return Judge(
        name=name,
        fingerprint=judge_fingerprint(parameters),
        ask=ask,
        stock=parameters.stock_instruction,
        declares_retry=parameters.model.retry is not None,
        request_template=parameters.request_template,
    )


def stock_name_mismatch(name: str, parameters: JudgeParameters) -> str | None:
    """A warning for a judge named like one stock instruction but running another.

    The framework reserves stock identifiers, never service names, so such a
    judge is legal — and most likely a slip. ``None`` when there is nothing
    to say.
    """
    if parameters.stock is None:
        return None
    for identifier in stock_identifiers():
        short = identifier.removeprefix("judge/").split("@", 1)[0]
        if name == short and not parameters.stock.startswith(f"judge/{short}@"):
            return (
                f"judge {name!r} is named like the stock instruction `judge/{short}` "
                f"but its `system-prompt:` resolves to `{parameters.stock}` — it will "
                "judge by that instruction"
            )
    return None


def _judge_under_test_invoker(parameters: JudgeParameters) -> Callable[..., str | Reply]:
    """The judge as the service under test: its response is the judgement.

    A judge whose request template has no ``{{rubric}}`` takes no rubric,
    as an instrument or under test; a contract that gives it one is refused
    where its inputs are checked.

    Its inputs are what it is sent when it judges — the input, the response
    and an optional rubric, which a contract file names — so a contract
    measures it on labelled cases through the same request it uses as an
    instrument.
    """
    ask = build_invoker(resolve_provider(parameters.model.provider), parameters.model)

    def judge(input: str, response: str, rubric: str | None = None) -> str | Reply:  # noqa: A002
        return ask(judge_message(parameters.request_template, input, response, rubric))

    return judge


def _judge_explore_point(parameters: JudgeParameters) -> tuple[JudgeParameters, str | None]:
    model, note = _language_model_explore_point(parameters.model)
    return replace(parameters, model=model), note


def _language_model_judge_type() -> ServiceTypeContract:
    """The built-in judge entry on the generic service-type seam."""
    return ServiceTypeContract(
        name=JUDGE_TYPE_NAME,
        builtin=True,
        addressable=False,
        covariates={},
        parse=_parse,
        parameter_order=lambda keys: tuple(k for k in _JUDGE_PARAMETER_ORDER if k in keys),
        resolved_values=_judge_resolved_values,
        provenance=judge_provenance,
        invoker=_judge_under_test_invoker,
        accepts_configuration_key=lambda key: key in _JUDGE_CONFIGURATION_KEYS,
        prepare_explore_point=_judge_explore_point,
        file_value_keys={
            "system-prompt": FileValueKind.TEXT,
            REQUEST_TEMPLATE_KEY: FileValueKind.TEXT,
        },
    )
