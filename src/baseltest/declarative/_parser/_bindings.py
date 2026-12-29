"""Resolve whole-operand references to checked literal forms before sampling."""

import re
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ._forms import _FORM_KEYS, _parse_form_entry
from ._inputs import _rubric_text
from ._model import FormDeclaration
from ._shape import _fail

if TYPE_CHECKING:
    from .._roots import Roots

_BINDABLE = frozenset(_FORM_KEYS) - {"satisfies", "parses", "judge", "is-null"} | {"rubric"}


def bind_criterion_form(
    entry: dict[str, Any],
    where: str,
    views: dict[str, str],
    bindings: tuple[dict[str, Any], ...],
    base_dir: Path | None,
    roots: "Roots",
) -> FormDeclaration:
    """Bind one operand by occurrence, reusing the literal parser and its resource rules."""
    references = [
        key for key, value in entry.items() if isinstance(value, dict) and "from-input" in value
    ]
    if not references:
        return _parse_form_entry(entry, where, views)
    if len(references) != 1 or references[0] not in _BINDABLE:
        raise _fail(
            f"{where}: invalid binding shape: from-input is only allowed as a comparison "
            "operand or judge rubric"
        )
    key = references[0]
    reference = entry[key]
    name = reference["from-input"]
    if set(reference) != {"from-input"} or not isinstance(name, str) or not name:
        raise _fail(
            f"{where}: invalid binding shape: from-input requires one non-empty binding name"
        )

    def read_rubric(value: Any, location: str) -> str:
        return _rubric_text(value, location, base_dir, roots)

    if key == "rubric" and "judge" not in entry:
        raise _fail(f"{where}: invalid binding shape: a bound rubric requires a judge")

    variants = []
    for index, values in enumerate(bindings):
        location = f"{where}, inputs[{index}], {key} from-input {name!r}"
        if name not in values:
            raise _fail(f"{location}: missing binding")
        concrete = _parse_form_entry(
            {**entry, key: values[name]}, location, views, read_rubric if key == "rubric" else None
        )
        if key == "matches":
            try:
                re.compile(concrete.argument)
            except re.error as exc:
                raise _fail(f"{location}: invalid regular expression: {exc}") from exc
        variants.append(replace(concrete, distinct_set_equality=key == "equals-set"))
    return replace(variants[0], variants=tuple(variants))
