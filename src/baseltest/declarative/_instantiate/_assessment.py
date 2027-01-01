"""Canonical assessment identity for contracts with input-bound operands."""

import hashlib
import json
from collections.abc import Mapping, Sequence
from decimal import Decimal
from itertools import pairwise
from typing import TYPE_CHECKING, Any

from baseltest.baseline._bindings import COMPONENT
from baseltest.engine.run.identity import ASSESSMENT_COVARIATE, canonical_input

from .._errors import ContractConfigurationError
from .._parser import ContractDeclaration, Form, FormDeclaration
from ._judges import judge_covariates

if TYPE_CHECKING:
    from .._services import ServiceDefinition


def _encoded(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _decimal(value: Any) -> str:
    text = format(Decimal(str(value)), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def _typed_member(value: Any) -> list[Any]:
    if value is None:
        return ["null", None]
    if isinstance(value, bool):
        return ["boolean", value]
    if isinstance(value, str):
        return ["string", value]
    return ["number", _decimal(value)]


def _members(values: Sequence[Any], *, distinct: bool = True) -> list[list[Any]]:
    members = [_typed_member(value) for value in values]
    if not distinct:
        return sorted(members, key=_encoded)
    by_encoding = {_encoded(member): member for member in members}
    return [by_encoding[k] for k in sorted(by_encoding)]


def _operand(check: FormDeclaration) -> Any:
    op, arg = check.form, check.argument
    if op is Form.JUDGE:
        return check.rubric
    if op in (Form.EQ, Form.NE, Form.GT, Form.GE, Form.LT, Form.LE):
        return _decimal(arg)
    if op is Form.EQUALS_SET:
        return (
            _members(arg)
            if check.distinct_set_equality
            else ["multiset", _members(arg, distinct=False)]
        )
    if op is Form.CONTAINS_SET:
        members = _members(arg, distinct=False)
        # Containment with unique requirements is ordinary membership. Repeated
        # requirements distinguish this reader from a membership-only reader.
        if any(left == right for left, right in pairwise(members)):
            return ["multiset", members]
        return members
    if op is Form.SET_OF:
        return [
            _members(arg["required"]),
            _members(arg["optional"]),
            arg["min-present"],
            arg["refuse-extras"],
        ]
    if op is Form.ONE_OF:
        return sorted(set(arg), key=_encoded)
    return arg


def assessment_fingerprint(declaration: ContractDeclaration) -> str | None:
    """Digest the effective checks paired with each occurrence of each service input."""
    if not any(form.variants for c in declaration.criteria for form in c.forms):
        return None
    extras = {index: forms for index, _, forms in declaration.expected_pairs}
    criteria = sorted(declaration.criteria, key=lambda c: c.name)
    rows = []
    for index, entry in enumerate(declaration.inputs):
        checks = []
        for c in criteria:
            slack = c.optional_slack
            encoded_slack = f"{_decimal(slack)}%" if isinstance(slack, Decimal) else slack
            for ordinal, form in enumerate(c.forms + extras.get(index, ())):
                check = form.variants[index] if form.variants else form
                checks.append(
                    [
                        c.name,
                        ordinal,
                        check.form.value,
                        check.view,
                        check.path,
                        check.argument if check.form is Form.JUDGE else None,
                        check.optional,
                        encoded_slack,
                        _operand(check),
                    ]
                )
        rows.append([canonical_input(entry), checks])
    preimage = _encoded([ASSESSMENT_COVARIATE, sorted(rows, key=_encoded)])
    return hashlib.sha256(preimage.encode("utf-8")).hexdigest()


def assessment_profile(
    declaration: ContractDeclaration,
    services: Mapping[str, "ServiceDefinition"] | None,
    service_provenance: Mapping[str, str],
) -> dict[str, str]:
    """The service, judges and assessment that the writer and every resolver compare."""
    if ASSESSMENT_COVARIATE in service_provenance:
        raise ContractConfigurationError(
            f"Service declares reserved covariate {ASSESSMENT_COVARIATE!r}"
        )
    profile = {**service_provenance, **judge_covariates(declaration, services)}
    fingerprint = assessment_fingerprint(declaration)
    if fingerprint is not None:
        profile[ASSESSMENT_COVARIATE] = fingerprint
    return profile


def judge_bindings(declaration: ContractDeclaration, profile: Mapping[str, str]) -> dict[str, Any]:
    """Enumerate effective slots, including deterministic offsets and skipped forms."""
    extras = {index: forms for index, _, forms in declaration.expected_pairs}
    sites = []
    version = {"version": COMPONENT}
    if not declaration.inputs:
        return {**version, "ineligibleReason": "unresolved-declaration"}
    for criterion in sorted(declaration.criteria, key=lambda c: c.name):
        by_slot: dict[int, list[tuple[str, bool]]] = {}
        for index in range(len(declaration.inputs)):
            for slot, form in enumerate(criterion.forms + extras.get(index, ())):
                check = form.variants[index] if form.variants else form
                if check.form is Form.JUDGE:
                    by_slot.setdefault(slot, []).append((str(check.argument), check.optional))
        for slot, assignments in sorted(by_slot.items()):
            if len(set(assignments)) != 1:
                return {**version, "ineligibleReason": "heterogeneous-site"}
            if len(assignments) != len(declaration.inputs) and not profile.get(
                ASSESSMENT_COVARIATE
            ):
                return {**version, "ineligibleReason": "unproved-applicability"}
            name, optional = assignments[0]
            fingerprint = profile.get("judge:" + name)
            if not fingerprint:
                return {**version, "ineligibleReason": "unresolved-declaration"}
            sites.append(
                dict(
                    criterion=criterion.name,
                    slot=slot,
                    optional=optional,
                    judge=name,
                    fingerprint=fingerprint,
                )
            )
    if {"judge:" + str(s["judge"]) for s in sites} != {
        k for k in profile if k.startswith("judge:")
    }:
        return {**version, "ineligibleReason": "unresolved-declaration"}
    return {**version, "sites": sites}
