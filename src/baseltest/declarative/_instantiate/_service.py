"""Service resolution and the inputs ↔ binding join.

Resolving a service reference to the per-sample callable, splatting a
tuple-valued input across positional parameters, and checking the
inputs against the binding's signature before any sample runs.
"""

import inspect
from collections.abc import Callable, Sequence
from typing import Any

from baseltest.contract import FileInput, MessageParts, Reply

from .._errors import ContractConfigurationError
from .._judging._request import template_reads_rubric
from .._parser._model import JudgedExchange
from .._providers import require_media, resolve_provider
from .._registry import Registry
from .._services import LanguageModelParameters, ServiceDefinition, _decision_judge
from .._services._decision_model import _invoker
from .._services._language_model_judge import JUDGE_TYPE_NAME
from .._signatures import value_fits as _value_fits


def _splat_tuple_invoke(invoke: Callable[..., str | Reply]) -> Callable[[Any], str | Reply]:
    """Splat a tuple-valued input across the service's positional parameters;
    a scalar input passes straight through."""

    def wrapped(value: Any) -> str | Reply:
        return invoke(*value) if isinstance(value, tuple) else invoke(value)

    return wrapped


def _subject_invoker(
    definition: ServiceDefinition, parameters: Any, inputs: Sequence[Any]
) -> Callable[..., str | Reply]:
    if definition.type.name == "decision-model" and any(
        isinstance(v, JudgedExchange) for v in inputs
    ):
        _decision_judge.judge_question(parameters)
        invoke = _invoker(
            parameters,
            judge=definition.name,
            revision=_decision_judge.identity(parameters)["revision"],
        )

        def qualify(input_value: str, response: str, rubric: str | None = None) -> Reply:
            return invoke(_decision_judge.state(input_value, response, rubric))

        return qualify
    return definition.type.invoker(parameters)


def _validate_exchanges(
    service: str, definition: ServiceDefinition | None, inputs: Sequence[Any]
) -> None:
    """A judge under test takes judged exchanges, and nothing else does.

    A judged exchange names what a judge is sent (``input:``, ``response:``
    and an optional ``rubric:``). A judge given another shape, a positional
    list among them, is refused; so is a judged exchange given to a service
    that is not a judge.
    """
    judge = definition is not None and definition.type.name == JUDGE_TYPE_NAME
    qualification = (
        definition is not None
        and definition.type.name == "decision-model"
        and any(isinstance(v, JudgedExchange) for v in inputs)
    )
    for index, value in enumerate(inputs, start=1):
        named = isinstance(value, JudgedExchange)
        if (judge or qualification) and not named:
            raise ContractConfigurationError(
                f"service {service!r} is a judge: input {index} ({value!r}) must name what "
                "the judge is sent, as an entry with `input:`, `response:` and an optional "
                "`rubric:`"
            )
        if named and judge and len(value) == 3:
            template = definition.configuration.request_template  # type: ignore[union-attr]
            if template is not None and not template_reads_rubric(template):
                raise ContractConfigurationError(
                    f"service {service!r} declares a `request-template:` with no "
                    f"`{{{{rubric}}}}` placeholder, so it takes no rubric: input {index} "
                    "gives one — remove the `rubric:`, or add `{{rubric}}` to the template"
                )
        if named and not (judge or qualification):
            raise ContractConfigurationError(
                f"service {service!r} is not a judge: input {index} is a judged exchange "
                "(an entry with `response:`), which is the input of a judge under test"
            )


def _validate_inputs(service: str, fn: Callable[..., str | Reply], inputs: Sequence[Any]) -> None:
    """The inputs ↔ per-sample-callable join, checked before any sample runs.

    Arity is always checked; scalar-annotated parameters are checked where
    the signature declares them; unannotated parameters pass through
    untyped. The message carries the introspected signature — the binding's
    signature is the contract, and the reader should never have to go and
    find it.
    """
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):  # no introspectable signature to join against
        return
    rendered = f"{service}{signature}"
    for index, value in enumerate(inputs, start=1):
        arguments = value if isinstance(value, tuple) else (value,)
        try:
            bound = signature.bind(*arguments)
        except TypeError:
            count = f"{len(arguments)} value{'s' if len(arguments) != 1 else ''}"
            raise ContractConfigurationError(
                f"service {service!r}: input {index} ({value!r}) supplies {count} for "
                f"the binding's signature {rendered} — each input must match the "
                "binding's parameters (a list-valued input is splatted positionally)"
            ) from None
        for name, argument in bound.arguments.items():
            parameter = signature.parameters[name]
            if parameter.kind is not inspect.Parameter.POSITIONAL_OR_KEYWORD:
                continue
            annotation = parameter.annotation
            if annotation is str and isinstance(argument, FileInput | MessageParts):
                supplied = (
                    f"file content ({argument.kind}: {argument.path.name})"
                    if isinstance(argument, FileInput)
                    else "a multi-part message"
                )
                raise ContractConfigurationError(
                    f"service {service!r}: input {index} supplies {supplied} to "
                    f"parameter {name!r}, which is typed `str`. A text parameter "
                    "cannot receive file-sourced or multi-part content — annotate the "
                    f"parameter to receive it (`baseltest.FileInput`), or give a text "
                    f"input. The binding's signature is {rendered}"
                )
            if annotation in (str, int, float, bool) and not _value_fits(argument, annotation):
                raise ContractConfigurationError(
                    f"service {service!r}: input {index}: parameter {name!r} expects "
                    f"{annotation.__name__}, got {type(argument).__name__} "
                    f"({argument!r}) — the binding's signature is {rendered}"
                )


def _validate_media(config: Any, inputs: Sequence[Any]) -> None:
    """Refuse, before sampling, a media input a language-model service cannot carry.

    Only a language-model configuration constrains media: a bound service
    opens any file itself (deliver-to-binding), so it accepts every kind and
    needs no check here. For an LLM configuration — the one under test, or an
    explore/optimize point's own — the provider is resolved and each input's
    media parts are put to the capability gate.
    """
    if not isinstance(config, LanguageModelParameters):
        return
    provider = resolve_provider(config.provider)
    for value in inputs:
        require_media(provider, config.capabilities, value)


def _resolve_service(
    reference: str,
    services: dict[str, ServiceDefinition],
    registry: Registry,
    inputs: Sequence[Any] = (),
) -> tuple[Callable[..., str | Reply], dict[str, str]]:
    """Resolve a service reference: definitions first, then the type registry.

    Service names (services-file keys) and type names (the registry) are
    separate namespaces. A definition is a configured instance of a type;
    an *addressable* type — a bare ``@binding`` — is directly usable as a
    service of the same name, the degenerate zero-configuration instance.
    """
    definition = services.get(reference)
    if definition is not None:
        return (
            _subject_invoker(definition, definition.configuration, inputs),
            definition.type.provenance(definition.configuration),
        )
    type_contract = registry.find_type(reference)
    if type_contract is None or type_contract.builtin:
        raise ContractConfigurationError(
            f"service {reference!r} matches no service definition and no registered "
            f"binding. Register the code that invokes your service with "
            f"@bindings.binding({reference!r}) in mavai-bindings.py, or define the service in "
            "mavai-services.yaml, before running the contract."
        )
    if not type_contract.addressable:
        raise ContractConfigurationError(
            f"service {reference!r} names a configurable type directly — a "
            "configurable type is instantiated by a services-file entry; declare a "
            f"service with `type: {reference}` (and its `configuration:`) in "
            "mavai-services.yaml"
        )
    return type_contract.invoker(None), dict(type_contract.covariates)
