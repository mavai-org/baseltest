"""Stock transforms and path-qualified checks: the structured-response machinery.

Implements the format's pinned standards: RFC 9535 JSONPath for ``json``
(and for ``yaml``, over its JSON-model projection), XPath 1.0 for ``xml``.
Selection semantics: an empty selection is a failed trial with its own
reason; a non-empty selection requires every selected value to satisfy the
form; scalars compare by content (strings) or by their JSON text (numbers,
booleans, null); selecting a JSON object or array under a string form is a
per-trial type failure — structure is selected through, not compared as
text.

Views produced by custom transformations are structurally addressable too:
the path expression's syntax picks the language (``$``-rooted is JSONPath,
anything else XPath 1.0), and because a custom transform's return type has
no load-time guarantee, the value must match the chosen language on every
trial — a dict or list for JSONPath, a parsed XML element for XPath — with
a mismatch failing the trial, reason naming the type it found.
"""

import io
import json
import xml.etree.ElementTree as ElementTree
from collections.abc import Callable
from typing import Any

import elementpath
import jsonpath_rfc9535
from elementpath.xpath1 import XPath1Parser
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from baseltest.contract import Postcondition, PostconditionResult, TransformError

from ._errors import ContractConfigurationError

_YAML_NODE_BUDGET = 1_000_000


def json_transform(raw: str) -> Any:
    """Stock ``transform: json``.

    Broad by design: ``json.loads`` raises bare ``ValueError`` — not always
    ``JSONDecodeError`` — on degenerate draws such as an unrealisable integer.
    """
    try:
        return json.loads(raw)
    except ValueError as error:
        raise TransformError(f"response did not yield a usable JSON value: {error}") from error


def xml_transform(raw: str) -> ElementTree.Element:
    """Stock ``transform: xml``."""
    try:
        return ElementTree.fromstring(raw)
    except ElementTree.ParseError as error:
        raise TransformError(f"response does not parse as xml: {error}") from error


def _check_yaml_projection(value: Any, budget: list[int]) -> None:
    """Enforce the JSON-model projection rules and the expansion budget."""
    budget[0] -= 1
    if budget[0] <= 0:
        raise TransformError("yaml document exceeds the expansion budget")
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise TransformError(
                    f"yaml mapping key {key!r} is not a string; the document does "
                    "not project into the JSON data model"
                )
            _check_yaml_projection(item, budget)
    elif isinstance(value, list):
        for item in value:
            _check_yaml_projection(item, budget)
    elif value is not None and not isinstance(value, str | int | float | bool):
        raise TransformError(f"yaml value of type {type(value).__name__} has no JSON-model image")


def yaml_transform(raw: str) -> Any:
    """Stock ``transform: yaml``: YAML 1.2 Core Schema, projected to the JSON model.

    Safe construction only; a multi-document stream, a non-core tag, a
    non-string mapping key, or an expansion beyond the budget is a failed
    trial.
    """
    yaml = YAML(typ="safe", pure=True)
    yaml.version = (1, 2)
    try:
        value = yaml.load(io.StringIO(raw))
    except YAMLError as error:
        raise TransformError(f"response does not parse as yaml: {error}") from error
    _check_yaml_projection(value, [_YAML_NODE_BUDGET])
    return value


STOCK_TRANSFORMS: dict[str, Callable[[str], Any]] = {
    "json": json_transform,
    "xml": xml_transform,
    "yaml": yaml_transform,
}


def _json_scalar_text(value: Any) -> str | None:
    """The comparison text of a selected JSON-model value; None for structure."""
    if isinstance(value, str):
        return value
    if value is None or isinstance(value, bool | int | float):
        return json.dumps(value)
    return None


def compile_jsonpath(expression: str, where: str) -> Any:
    """Compile a JSONPath expression eagerly; a bad expression is a load-time refusal."""
    try:
        return jsonpath_rfc9535.compile(expression)
    except Exception as error:
        raise ContractConfigurationError(
            f"{where}: `path: {expression}` is not a valid JSONPath (RFC 9535) expression: {error}"
        ) from error


def compile_xpath(expression: str, where: str) -> Any:
    """Validate an XPath 1.0 expression eagerly; a bad expression is a load-time refusal."""
    try:
        elementpath.Selector(expression, parser=XPath1Parser)
    except Exception as error:
        raise ContractConfigurationError(
            f"{where}: `path: {expression}` is not a valid XPath 1.0 expression: {error}"
        ) from error
    return expression


def _xpath_values(document: Any, expression: str) -> list[str]:
    """Selected values as XPath 1.0 string projections."""
    selected = elementpath.select(document, expression, parser=XPath1Parser)
    if not isinstance(selected, list):
        selected = [selected]
    values: list[str] = []
    for item in selected:
        if isinstance(item, ElementTree.Element):
            values.append("".join(item.itertext()))
        elif isinstance(item, bool):
            values.append("true" if item else "false")
        elif isinstance(item, float) and item.is_integer():
            values.append(str(int(item)))
        else:
            values.append(str(item))
    return values


def _value_type_mismatch(language: str, expression: str, value: Any) -> PostconditionResult | None:
    """The per-trial failure when a custom view's value cannot take the path.

    A custom transformation gives no load-time guarantee about what its view
    holds, so the value's type is checked on every trial: a ``$``-rooted
    (JSONPath) expression addresses a dict or list, an XPath expression
    addresses a parsed XML element. Anything else — notably a transformation
    returning plain text, or XML as an unparsed string — fails the trial
    with the type it found, mirroring the empty-selection semantics.
    """
    if language == "jsonpath" and not isinstance(value, dict | list):
        return PostconditionResult.failed(
            f"path {expression}: view holds {type(value).__name__}, not a JSON "
            "structure — a `$`-rooted path addresses an object or array"
        )
    if language == "xpath" and not isinstance(value, ElementTree.Element):
        return PostconditionResult.failed(
            f"path {expression}: view holds {type(value).__name__}, not a parsed "
            "XML element — an XPath addresses a parsed element, not xml text"
        )
    return None


def path_qualified(
    language: str,
    expression: str,
    compiled: Any,
    inner: Postcondition,
    view: str = "raw",
    check_value_type: bool = False,
) -> Postcondition:
    """Wrap a string-form postcondition to judge the values a path selects.

    ``language`` is ``"jsonpath"`` (for json and yaml views) or ``"xpath"``.
    The wrapped check applies the inner form to every selected value's
    string projection; empty selections and structural values under a
    string form are per-trial failures with their own reasons. The check's
    subject is the named view's document. ``check_value_type`` is set for
    views produced by custom transformations, whose value type has no
    load-time guarantee and is verified per trial.
    """

    def check(value: Any) -> PostconditionResult:
        if check_value_type:
            mismatch = _value_type_mismatch(language, expression, value)
            if mismatch is not None:
                return mismatch
        if language == "jsonpath":
            selected = [node.value for node in compiled.find(value)]
            texts: list[str] = []
            for item in selected:
                text = _json_scalar_text(item)
                if text is None:
                    return PostconditionResult.failed(
                        f"path {expression} selected a {type(item).__name__}, not a "
                        "scalar — a string form cannot compare structure"
                    )
                texts.append(text)
        else:
            texts = _xpath_values(value, expression)
            selected = texts
        if not texts:
            return PostconditionResult(
                passed=False,
                reason=f"path {expression} selected nothing",
                no_value_at_path=True,
            )
        obtained = selected[0] if len(selected) == 1 else selected
        for text in texts:
            result = inner.check(text)
            if not result.passed:
                return PostconditionResult(
                    passed=False,
                    reason=f"path {expression}: {result.reason}",
                    obtained=obtained,
                    selected_null=obtained is None,
                )
        return PostconditionResult(passed=True, obtained=obtained, selected_null=obtained is None)

    return Postcondition(
        name=f"{inner.name} at {expression}",
        check=check,
        view=view,
        path=expression,
        form=inner.form,
        expected=inner.expected,
    )


def _selected_values(language: str, expression: str, compiled: Any, value: Any) -> list[Any]:
    """The values a path selects, typed for the value-comparison forms.

    A JSONPath selection yields the JSON-model values themselves (so a JSON
    ``null`` stays ``None``, distinct from the string ``"null"``, and a
    number stays a number); an XPath 1.0 selection yields string
    projections — XML carries no types, so numeric forms interpret the text
    and set operands match against strings.
    """
    if language == "jsonpath":
        return [node.value for node in compiled.find(value)]
    return list(_xpath_values(value, expression))


def path_selection(
    language: str, expression: str, compiled: Any, value: Any, check_value_type: bool = False
) -> list[Any] | PostconditionResult:
    """The values a path selects from a view, or the trial's failure to select any.

    For a check that takes the selection whole and must have something to
    take: a view whose value cannot take the path, and a path that selects
    nothing, are each a failed postcondition with its own reason — the
    response does not hold what the check was to assess.
    """
    if check_value_type:
        mismatch = _value_type_mismatch(language, expression, value)
        if mismatch is not None:
            return mismatch
    selected = _selected_values(language, expression, compiled, value)
    if not selected:
        return PostconditionResult(
            passed=False, reason=f"path {expression} selected nothing", no_value_at_path=True
        )
    return selected


def path_each_value(
    language: str,
    expression: str,
    compiled: Any,
    inner: Postcondition,
    view: str = "raw",
    check_value_type: bool = False,
    empty_selection_holds: bool = False,
) -> Postcondition:
    """Fan a scalar value-comparison form across the values a path selects.

    Universal like the string forms — every selected value must satisfy —
    but the inner check receives the selected *value*, never its text
    projection. ``empty_selection_holds`` is ``is-null``'s carve-out: null
    or absent is the one condition, so a path that selects nothing holds;
    every other scalar form fails an empty selection with its own reason.
    """

    def check(value: Any) -> PostconditionResult:
        if check_value_type:
            mismatch = _value_type_mismatch(language, expression, value)
            if mismatch is not None:
                return mismatch
        selected = _selected_values(language, expression, compiled, value)
        if not selected:
            # Nothing at the path is a distinct defect from a wrong value,
            # and only the check knows which occurred.
            if empty_selection_holds:
                return PostconditionResult(passed=True, no_value_at_path=True)
            return PostconditionResult(
                passed=False,
                reason=f"path {expression} selected nothing",
                no_value_at_path=True,
            )
        obtained = selected[0] if len(selected) == 1 else selected
        for item in selected:
            result = inner.check(item)
            if not result.passed:
                return PostconditionResult(
                    passed=False,
                    reason=f"path {expression}: {result.reason}",
                    obtained=obtained,
                    selected_null=obtained is None,
                )
        return PostconditionResult(passed=True, obtained=obtained, selected_null=obtained is None)

    return Postcondition(
        name=f"{inner.name} at {expression}",
        check=check,
        view=view,
        path=expression,
        form=inner.form,
        expected=inner.expected,
    )


def path_collective(
    language: str,
    expression: str,
    compiled: Any,
    inner: Postcondition,
    view: str = "raw",
    check_value_type: bool = False,
) -> Postcondition:
    """Hand a set form the whole selection at once.

    The collective forms judge the selected values as one collection — the
    only way to state a cross-element condition — so the inner check
    receives the list itself. An empty selection is the empty collection
    (``count-equals: 0`` holds; a set form with a non-empty operand fails
    with its own reason), not a selection failure.
    """

    def check(value: Any) -> PostconditionResult:
        if check_value_type:
            mismatch = _value_type_mismatch(language, expression, value)
            if mismatch is not None:
                return mismatch
        selected = _selected_values(language, expression, compiled, value)
        # A collective form judges the selection as one collection, so the
        # selection itself is what was obtained; an empty one is the empty
        # collection, which is still "nothing at the path".
        result = inner.check(selected)
        if result.passed:
            return PostconditionResult(
                passed=True, obtained=selected, no_value_at_path=not selected
            )
        return PostconditionResult(
            passed=False,
            reason=f"path {expression}: {result.reason}",
            obtained=selected,
            no_value_at_path=not selected,
        )

    return Postcondition(
        name=f"{inner.name} at {expression}",
        check=check,
        view=view,
        path=expression,
        form=inner.form,
        expected=inner.expected,
    )
