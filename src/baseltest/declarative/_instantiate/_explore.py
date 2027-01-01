"""Explore instantiation: one runnable configuration per grid point.

An explore run is a measure run per configuration with a descriptive
posture: every criterion participates, but thresholds are not consulted,
so the engine characterises without judging, at any sample size.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import replace as _replace
from types import MappingProxyType
from typing import Any

from baseltest.contract import ServiceContract
from baseltest.engine import Intent, RunKind, RunPlan

from .._errors import ContractConfigurationError
from .._parser import ContractDeclaration
from .._registry import Registry
from .._services import ServiceDefinition, configuration_values, factor_values
from ._judges import resolve_judges
from ._postconditions import _build_criterion, _expected_postconditions
from ._service import (
    _resolve_service,
    _splat_tuple_invoke,
    _subject_invoker,
    _validate_exchanges,
    _validate_inputs,
    _validate_media,
)
from ._sizing_policy import DEFAULT_SAMPLES, RunSizing
from ._views import _build_views


@dataclass(frozen=True, slots=True)
class ExploreConfiguration:
    """One grid point, ready to run: its factors, contract instance, and plan.

    ``factors`` is the discriminating subset (grid keys that vary — names
    files and labels); ``configuration`` is the full resolved map the
    point runs under, recorded in its artefact. ``base`` marks the point
    the sweep was built around — the services file's own
    ``configuration:``, which the ``explorations:`` entries override.
    ``configuration_name`` is the entry's handle for the reader, ``None``
    where none was declared; it names nothing the run resolves.
    """

    parameters: Any
    factors: dict[str, Any]
    configuration: Mapping[str, Any]
    base: bool
    configuration_name: str | None
    contract: ServiceContract[Any]
    plan: RunPlan

    def __post_init__(self) -> None:
        object.__setattr__(self, "configuration", MappingProxyType(dict(self.configuration)))


def instantiate_explore(
    declaration: ContractDeclaration,
    services: dict[str, ServiceDefinition] | None,
    registry: Registry,
    samples_per_config: int | None = None,
) -> tuple[tuple[ExploreConfiguration, ...], RunSizing, tuple[str, ...]]:
    """Instantiate one runnable configuration per grid point for an explore run.

    An explore run is a measure run per configuration with a descriptive
    posture: every criterion participates, but thresholds are not
    consulted — the instantiated criteria carry no bar, so the engine
    characterises without judging, at any sample size. The per-configuration
    count is the invocation's (``--samples-per-config``), defaulting to a
    deliberately small figure — triage is small by design.

    A grid may span providers with differing structured-output support.
    Where measure and test refuse a schema an unsupporting provider cannot
    honour (population identity is load-bearing there), an exploration
    degrades honestly instead: the schema is not sent for that
    configuration, and the returned notes say so — the developer exploring
    across providers carries the output shape in the system prompt when
    the comparison should stay fair.

    Returns the configurations (baseline first), the run sizing, and the
    ``(note, ...)`` lines the caller should surface before running.

    Raises:
        ContractConfigurationError: The service resolves to a bare binding —
            explore requires a service declared in the services file, whose
            configuration grid is the factor source.
    """
    definition = (services or {}).get(declaration.service)
    if definition is None:
        if registry.find_type(declaration.service) is not None:
            raise ContractConfigurationError(
                f"explore requires a declared service: {declaration.service!r} is a "
                "registered type with no services-file entry, so it carries no "
                "configuration grid to explore — declare a service of this type "
                "(and its `explorations:` entries) in the services file"
            )
        _resolve_service(declaration.service, {}, registry)  # raises the standard refusal
        raise AssertionError("unreachable: unresolvable services are refused above")
    sizing = (
        RunSizing(samples=samples_per_config, provenance="explicit")
        if samples_per_config is not None
        else RunSizing(samples=DEFAULT_SAMPLES, provenance="default")
    )
    transforms = declaration.transforms
    views = _build_views(declaration, registry)
    judges = resolve_judges(declaration, services)
    expected = _expected_postconditions(declaration.expected_pairs, transforms, registry, judges)
    criteria = tuple(
        _replace(
            _build_criterion(entry, declaration.confidence, expected, transforms, registry, judges),
            threshold=None,
        )
        for entry in declaration.criteria
    )
    configurations = []
    notes: list[str] = []
    # The grid states the baseline `configuration:` first, then each
    # `explorations:` entry resolved over it — so the first point IS the
    # authored base, and saying so here is the whole of the fact.
    grid_names = definition.grid_names
    for index, parameters in enumerate(definition.grid):
        # A type's last look at its grid point (e.g. the language model's
        # structured-output degradation): announced, never silent.
        parameters, note = definition.type.prepare_explore_point(parameters)
        if note is not None:
            notes.append(note)
        per_sample = _subject_invoker(definition, parameters, declaration.inputs)
        _validate_exchanges(declaration.service, definition, declaration.inputs)
        _validate_inputs(declaration.service, per_sample, declaration.inputs)
        _validate_media(parameters, declaration.inputs)
        contract = ServiceContract(
            service_name=declaration.service,
            service_model=definition.type.provenance(parameters).get("model", "unnamed"),
            contract_id=declaration.contract,
            invoke=_splat_tuple_invoke(per_sample),
            pacing_ms=int(definition.type.provenance(parameters)["pacing-ms"])
            if definition.type.name == "decision-model"
            else 0,
            criteria=criteria,
            views=views,
        )
        plan = RunPlan(
            samples=sizing.samples,
            inputs=declaration.inputs,
            kind=RunKind.EXPLORE,
            intent=Intent.SMOKE,
        )
        configurations.append(
            ExploreConfiguration(
                parameters=parameters,
                factors=factor_values(definition, parameters),
                configuration=configuration_values(definition, parameters),
                base=index == 0,
                configuration_name=grid_names[index],
                contract=contract,
                plan=plan,
            )
        )
    return tuple(configurations), sizing, tuple(notes)
