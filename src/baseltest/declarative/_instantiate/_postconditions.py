"""Postconditions and criteria: a declaration's checks made runnable.

The declarative ``expected:``/``forms:`` vocabulary — the string forms
(``equals``, ``contains``, ``matches``, ``one-of``), ``satisfies``,
``parses``, and the value-comparison forms (``eq``/``ne``/``lt``/``le``/
``gt``/``ge``, ``not-equals``, ``equals-ci``, ``is-null``, and the
collective ``equals-set``/``contains-set``/``count-equals``) — is built
into :class:`Postcondition` objects here, scoped per input where the
declaration is per input, and assembled into the :class:`Criterion` the
engine judges.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from decimal import Decimal
from typing import Any

from baseltest.contract import (
    Criterion,
    OptionalSlack,
    Postcondition,
    PostconditionResult,
    ThresholdProvenance,
    contains,
    contains_set,
    count_equals,
    eq,
    equals,
    equals_ci,
    equals_set,
    ge,
    gt,
    is_,
    is_null,
    le,
    lt,
    matches,
    ne,
    not_equals,
    one_of,
    satisfies,
    set_of,
)
from baseltest.engine.naming import bounded_excerpt, per_input_name

from .._judging import Judge
from .._parser import RAW_VIEW, CriterionDeclaration, Form, FormDeclaration
from .._registry import Registry
from .._structured import (
    compile_jsonpath,
    compile_xpath,
    path_collective,
    path_each_value,
    path_qualified,
)
from ._judges import NO_JUDGES, judged_postcondition

_STRING_FORMS: dict[str, Callable[..., Postcondition]] = {
    "equals": lambda arg, view: equals(str(arg), view=view),
    "contains": lambda arg, view: contains(str(arg), view=view),
    "matches": lambda arg, view: matches(str(arg), view=view),
    "one-of": lambda arg, view: one_of([str(item) for item in arg], view=view),
}

# Scalar value-comparison forms: universal over a selection, judging the
# selected value itself (never a text projection — `is-null` distinguishes
# JSON null from the string "null", the numeric forms compare decimals).
_SCALAR_VALUE_FORMS: dict[str, Callable[..., Postcondition]] = {
    "eq": lambda arg, view: eq(arg, view=view),
    "ne": lambda arg, view: ne(arg, view=view),
    "lt": lambda arg, view: lt(arg, view=view),
    "le": lambda arg, view: le(arg, view=view),
    "gt": lambda arg, view: gt(arg, view=view),
    "ge": lambda arg, view: ge(arg, view=view),
    "not-equals": lambda arg, view: not_equals(str(arg), view=view),
    "equals-ci": lambda arg, view: equals_ci(str(arg), view=view),
    "is-null": lambda arg, view: is_null(view=view),
    "is": lambda arg, view: is_(bool(arg), view=view),
}

# Collective set forms: the whole selection at once. The parser guarantees
# a declared view and a path; set-of arrives normalised (lists deduped,
# min-present resolved to a count, refuse-extras defaulted).
_SET_FORMS: dict[str, Callable[..., Postcondition]] = {
    "contains-set": lambda arg, view: contains_set(list(arg), view=view),
    "count-equals": lambda arg, view: count_equals(int(arg), view=view),
    "set-of": lambda arg, view: set_of(
        arg["required"],
        arg["optional"],
        min_present=arg["min-present"],
        refuse_extras=arg["refuse-extras"],
        view=view,
    ),
}


def _parses_postcondition(view: str) -> Postcondition:
    """``parses: <view>``: forcing the view's computation is the whole check."""
    return Postcondition(
        name=f"parses as {view}",
        check=lambda _subject: PostconditionResult.ok(),
        view=view,
        form="parses",
        expected=view,
    )


def _compiled_path(
    path: str, view: str, transforms: dict[str, str], where: str
) -> tuple[str, str, Any, bool]:
    """The path's language, display expression, compiled form, and whether the
    view's value type must be verified per trial.

    A stock transformation pins the language (``json``/``yaml`` → JSONPath,
    ``xml`` → XPath 1.0). A custom transformation names no path language, so
    the expression's syntax decides: RFC 9535 mandates ``$``-rooted JSONPath,
    and a ``$``-initial XPath is a variable reference no contract can bind —
    everything else validates as XPath 1.0. The custom view's value type is
    then checked per trial; load time cannot know what the transform returns.
    """
    transformation = transforms.get(view)
    if transformation in ("json", "yaml"):
        return "jsonpath", path, compile_jsonpath(path, where), False
    if transformation == "xml":
        expression = compile_xpath(path, where)
        return "xpath", expression, expression, False
    if path.startswith("$"):
        return "jsonpath", path, compile_jsonpath(path, where), True
    expression = compile_xpath(path, where)
    return "xpath", expression, expression, True


def _build_form(
    declaration: FormDeclaration,
    transforms: dict[str, str],
    where: str,
    registry: Registry,
    judges: Mapping[str, Judge] = NO_JUDGES,
) -> Postcondition:
    built = _build_form_check(declaration, transforms, where, registry, judges)
    # The optional mark travels on the built check; the parser has already
    # refused it on `parses:` (where the transform-failure rule makes it inert).
    return replace(built, required=False) if declaration.optional else built


def _build_form_check(
    declaration: FormDeclaration,
    transforms: dict[str, str],
    where: str,
    registry: Registry,
    judges: Mapping[str, Judge] = NO_JUDGES,
) -> Postcondition:
    # The parser resolves the path-conditional default before a declaration
    # reaches instantiation — an unresolved subject cannot arrive here.
    view = declaration.view
    assert view is not None
    if declaration.form is Form.SATISFIES:
        name = str(declaration.argument)
        return satisfies(name, registry.resolve_check(name), view=view)
    if declaration.form is Form.PARSES:
        return _parses_postcondition(str(declaration.argument))
    if declaration.form is Form.JUDGE:
        # Every judge a contract names is resolved before a check is built.
        judge = judges[str(declaration.argument)]
        selection = (
            _compiled_path(declaration.path, view, transforms, where)
            if declaration.path is not None
            else None
        )
        return judged_postcondition(declaration, judge, view, selection)
    form_key = declaration.form.value
    if declaration.form is Form.EQUALS_SET or form_key in _SET_FORMS:
        # The parser guarantees a declared view and a path — a collection
        # only exists as a selection.
        assert declaration.path is not None
        if declaration.form is Form.EQUALS_SET:
            inner = equals_set(
                declaration.argument, view=RAW_VIEW, distinct=declaration.distinct_set_equality
            )
        else:
            inner = _SET_FORMS[form_key](declaration.argument, RAW_VIEW)
        language, expression, compiled, check_value_type = _compiled_path(
            declaration.path, view, transforms, where
        )
        return path_collective(
            language,
            expression,
            compiled,
            inner,
            view=view,
            check_value_type=check_value_type,
        )
    if form_key in _SCALAR_VALUE_FORMS:
        builder = _SCALAR_VALUE_FORMS[form_key]
        if declaration.path is None:
            return builder(declaration.argument, view)
        inner = builder(declaration.argument, RAW_VIEW)
        language, expression, compiled, check_value_type = _compiled_path(
            declaration.path, view, transforms, where
        )
        return path_each_value(
            language,
            expression,
            compiled,
            inner,
            view=view,
            check_value_type=check_value_type,
            # is-null is null-or-absent: a path that selects nothing holds.
            empty_selection_holds=declaration.form is Form.IS_NULL,
        )
    builder = _STRING_FORMS[declaration.form]
    if declaration.path is None:
        return builder(declaration.argument, view)
    inner = builder(declaration.argument, RAW_VIEW)
    language, expression, compiled, check_value_type = _compiled_path(
        declaration.path, view, transforms, where
    )
    return path_qualified(
        language,
        expression,
        compiled,
        inner,
        view=view,
        check_value_type=check_value_type,
    )


def _expected_postconditions(
    pairs: Sequence[tuple[int, Any, tuple[FormDeclaration, ...]]],
    transforms: dict[str, str],
    registry: Registry,
    judges: Mapping[str, Judge] = NO_JUDGES,
) -> list[Postcondition]:
    """Per-input expectations: each check applies only to its own input."""
    dispatching: list[Postcondition] = []
    for input_index, input_value, declarations in pairs:
        for declaration in declarations:
            where = f"expected for input {input_index} ({bounded_excerpt(str(input_value), 64)!r})"
            inner = _build_form(declaration, transforms, where, registry, judges)
            dispatching.append(_dispatch_on_input(input_index, inner))
    return dispatching


def _dispatch_on_input(input_index: int, inner: Postcondition) -> Postcondition:
    """A per-input expectation: the inner check scoped to one input.

    Scoping is declarative — ``applies_to_input`` carries the index, and the
    engine gates on the trial's own input index — so nothing here reads shared
    run state, and inputs with equal values are never conflated.
    """

    def check(subject: Any, driving_input: Any) -> PostconditionResult:
        result = inner.evaluate(subject, driving_input)
        if result.passed:
            return result
        # Attribute the failure to its input structurally: identities and
        # reasons carry the input's position, never its text — reasons
        # become artefact mapping keys downstream, and the key discipline
        # forbids input-derived key content (the input list is the
        # developer's own; the index is the reference).
        reason = result.reason or f"postcondition {inner.name!r} not satisfied"
        return PostconditionResult(
            passed=False,
            reason=f"input {input_index}: {reason}",
            undecided=result.undecided,
            judge_report=result.judge_report,
            defect=result.defect,
        )

    return Postcondition(
        name=per_input_name(inner.name, input_index),
        check=check,
        view=inner.view,
        applies_to_input=input_index,
        required=inner.required,
        path=inner.path,
        form=inner.form,
        expected=inner.expected,
        takes_input=True,
        judge=inner.judge,
    )


def _build_criterion(
    declaration: CriterionDeclaration,
    confidence: float,
    expected: Sequence[Postcondition],
    transforms: dict[str, str],
    registry: Registry,
    judges: Mapping[str, Judge] = NO_JUDGES,
) -> Criterion:
    where = f"criterion {declaration.name}"
    # Declared order is evaluation order: the criterion's own forms, then
    # the input's expectations.
    postconditions = []
    binds_inputs = any(form.variants for form in declaration.forms)
    for ordinal, form in enumerate(declaration.forms):
        name = f"postconditions[{ordinal}].{form.form.value}"
        if not form.variants:
            literal = _build_form(form, transforms, where, registry, judges)
            if binds_inputs or (
                literal.judge is not None and literal.judge.choice_model is not None
            ):
                literal = replace(literal, name=name)
                if form.form is Form.PARSES:
                    literal = replace(literal, expected=None)
            postconditions.append(literal)
            continue
        variants = []
        for variant in form.variants:
            concrete = _build_form(variant, transforms, where, registry, judges)
            if variant.form is not Form.JUDGE:
                concrete = replace(
                    concrete,
                    expected=bounded_excerpt(json.dumps(variant.argument, ensure_ascii=False)),
                )
            variants.append(replace(concrete, name=name, bound_operand=True))
        postconditions.append(replace(variants[0], variants=tuple(variants)))
    postconditions.extend(expected)
    provenance = ThresholdProvenance(
        origin=declaration.threshold_origin or "unspecified",
        contract_ref=declaration.contract_ref,
    )
    slack = None
    if isinstance(declaration.optional_slack, int):
        slack = OptionalSlack(count=declaration.optional_slack)
    elif isinstance(declaration.optional_slack, Decimal):
        slack = OptionalSlack(percent=declaration.optional_slack)
    if declaration.zero_failures:
        # Observational: no rule decides it, so the contract-level
        # confidence does not apply and the criterion keeps the default.
        return Criterion(
            name=declaration.name,
            postconditions=tuple(postconditions),
            provenance=provenance,
            optional_slack=slack,
            zero_failures=True,
        )
    return Criterion(
        name=declaration.name,
        postconditions=tuple(postconditions),
        threshold=declaration.threshold,
        # A criterion-level `confidence:` overrides the contract-level one.
        confidence=declaration.confidence if declaration.confidence is not None else confidence,
        provenance=provenance,
        optional_slack=slack,
    )
