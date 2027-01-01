"""The ``inputs:`` block: scalars, flat lists, file-sourced parts, per-input ``expected:``.

An input is a JSON-expressible scalar, a flat list of scalars (splatted
positionally), or a **file-sourced part** — inline text, external text
(``text: {file: …}``), or a media reference (``audio:``/``image:``/
``document:``/``file:``). A media part resolves to a :class:`FileInput`
handed to a bound service; a text part resolves to the decoded ``str``.
An ``{input, expected}`` entry attaches per-input expectations, carrying
each input's structural position for attribution.
"""

import hashlib
from pathlib import Path
from typing import Any

from baseltest.contract import FileInput, MediaKind, MessageParts

from .._roots import Roots  # noqa: TC001 — runtime threading
from ._forms import _parse_form_entry
from ._model import Form, FormDeclaration, JudgedExchange
from ._shape import _fail, _require_mapping

_INPUT_SCALARS = (str, int, float, bool)

# The media kinds delivered to a bound service as a FileInput, single-sourced
# from MediaKind. `text` is handled separately — it resolves to a decoded
# str, never a FileInput.
_MEDIA_KEYS = tuple(kind.value for kind in MediaKind)
_PART_KEYS = ("text", *_MEDIA_KEYS)


def _resolve_and_read(
    raw_path: str, where: str, base_dir: Path | None, roots: "Roots"
) -> tuple[Path, bytes]:
    """Resolve a file-sourced part's path relative to the contract and read it.

    Resolution is relative to the contract file's directory, never the
    working directory. A file that cannot be read — absent, unreadable — is
    a load-time authoring error, surfaced before any invocation (so
    ``basel check`` catches it too).
    """
    rooted = roots.resolve(raw_path, where)
    if rooted is not None:
        resolved = rooted
    else:
        if base_dir is None:
            raise _fail(
                f"{where}: a file-sourced input needs a contract loaded from disk to "
                f"resolve {raw_path!r} relative to it"
            )
        resolved = (base_dir / raw_path).resolve()
    try:
        data = resolved.read_bytes()
    except OSError as error:
        raise _fail(f"{where}: cannot read input file {resolved}: {error}") from error
    return resolved, data


def _text_part(value: Any, where: str, base_dir: Path | None, roots: "Roots") -> str:
    """A ``text:`` part — an inline string, or ``{file: <path>}`` decoded as UTF-8 text."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and set(value) == {"file"} and isinstance(value["file"], str):
        _, data = _resolve_and_read(value["file"], where, base_dir, roots)
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise _fail(f"{where}: `text:` file is not valid UTF-8 text: {error}") from error
    raise _fail(f"{where}: `text:` is a string or a `{{file: <path>}}` mapping")


def _rubric_text(value: Any, where: str, base_dir: Path | None, roots: "Roots") -> str:
    """A ``rubric:`` operand — a non-empty inline string, or ``{file: <path>}``
    decoded as UTF-8 text. The text is guidance for the judge on this input."""
    if isinstance(value, str) and value:
        return value
    if isinstance(value, dict) and set(value) == {"file"} and isinstance(value["file"], str):
        _, data = _resolve_and_read(value["file"], f"{where}: `rubric:`", base_dir, roots)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise _fail(f"{where}: `rubric:` file is not valid UTF-8 text: {error}") from error
        if not text.strip():
            raise _fail(f"{where}: `rubric:` file {value['file']!r} is empty")
        return text
    raise _fail(f"{where}: `rubric:` is a non-empty string or a `{{file: <path>}}` mapping")


def _media_part(
    kind: str, value: Any, where: str, base_dir: Path | None, roots: "Roots"
) -> FileInput:
    """A media part (``audio:``/``image:``/``document:``/``file:``) — a file path
    resolved to a :class:`FileInput`. The framework never interprets the bytes."""
    if not isinstance(value, str) or not value:
        raise _fail(f"{where}: `{kind}:` is a file path string")
    resolved, data = _resolve_and_read(value, where, base_dir, roots)
    content_hash = hashlib.sha256(data).hexdigest()
    return FileInput(path=resolved, kind=MediaKind(kind), data=data, content_hash=content_hash)


def _part_mapping(
    mapping: dict[str, Any], where: str, base_dir: Path | None, roots: "Roots"
) -> Any:
    """A single-key input part mapping — text or a media reference."""
    if len(mapping) != 1:
        keys = ", ".join(sorted(mapping))
        raise _fail(
            f"{where}: an input part is a single-key mapping "
            f"({'/'.join(_PART_KEYS)}), got keys {{{keys}}} — a `{{input, expected}}` "
            "entry attaches expectations instead"
        )
    ((key, value),) = mapping.items()
    if key == "text":
        return _text_part(value, where, base_dir, roots)
    if key in _MEDIA_KEYS:
        return _media_part(key, value, where, base_dir, roots)
    raise _fail(
        f"{where}: unknown input part `{key}:` — a part is one of "
        f"{'/'.join(_PART_KEYS)}, or a `{{input, expected}}` entry"
    )


def _normalised_input(entry: Any, where: str, base_dir: Path | None, roots: "Roots") -> Any:
    """One input value: a scalar, a flat list of scalars, or a file-sourced part.

    Three list-free forms plus two list forms:

    - a scalar (string, number, boolean) — passed through;
    - a single-key mapping — a file-sourced part (``{audio: …}``,
      ``{text: {file: …}}``);
    - a flat list of *scalars* — a tuple splatted across the binding's
      positional parameters (unchanged);
    - a list of *parts* (single-key mappings) — the ordered-parts model. A
      single part is unwrapped to its bare value; several parts become a
      :class:`MessageParts`, an ordered multimodal message.
    """
    if isinstance(entry, _INPUT_SCALARS):
        return entry
    if isinstance(entry, dict):
        return _part_mapping(entry, where, base_dir, roots)
    if isinstance(entry, list):
        if not entry:
            raise _fail(f"{where}: a list-valued input must be non-empty")
        if all(isinstance(item, _INPUT_SCALARS) for item in entry):
            return tuple(entry)
        if all(isinstance(item, dict) for item in entry):
            parts = tuple(_part_mapping(item, where, base_dir, roots) for item in entry)
            return parts[0] if len(parts) == 1 else MessageParts(parts)
        raise _fail(
            f"{where}: a list-valued input is a flat list of scalars (splatted across "
            "the binding's parameters) or a list of parts (text/media), not a mix"
        )
    raise _fail(
        f"{where}: an input is a scalar, a flat list of scalars, or a file-sourced "
        f"part ({'/'.join(_PART_KEYS)}), got {type(entry).__name__}"
    )


_EXCHANGE_KEYS = ("input", "response", "rubric")
# `response:` marks a judged exchange; an entry-level `rubric:` belongs to
# one and is refused without it.
_EXCHANGE_MARKERS = frozenset({"response", "rubric"})


def _judged_exchange(entry: dict[Any, Any], where: str) -> JudgedExchange:
    """An input entry naming what a judge under test is sent.

    The entry takes ``input:``, ``response:``, an optional ``rubric:`` and
    an optional ``expected:``, each of the first three a string. Whether the
    contract's service is a judge is settled where the services file is
    known.
    """
    unknown = sorted(
        str(key) for key in entry if key not in (*_EXCHANGE_KEYS, "expected", "values")
    )
    if unknown:
        raise _fail(
            f"{where}: a judged exchange takes `input:`, `response:`, `rubric:` and "
            f"`expected:`, not {', '.join(f'`{key}:`' for key in unknown)}"
        )
    if "response" not in entry:
        raise _fail(
            f"{where}: `rubric:` beside `input:` belongs to a judged exchange, the input of "
            "a judge under test, which needs `response:`; a rubric for a judged check is "
            "written under `expected:`, beside `judge:`"
        )
    if "input" not in entry:
        raise _fail(f"{where}: a judged exchange needs `input:`, what the judged service was asked")
    for key in _EXCHANGE_KEYS:
        if key in entry and not isinstance(entry[key], str):
            raise _fail(
                f"{where}: `{key}:` of a judged exchange is a string, got "
                f"{type(entry[key]).__name__}"
            )
    return JudgedExchange.of(entry["input"], entry["response"], entry.get("rubric"))


def _parse_inputs(
    value: Any, views: dict[str, str], base_dir: Path | None, roots: "Roots"
) -> tuple[
    tuple[Any, ...],
    tuple[tuple[int, Any, tuple[FormDeclaration, ...]], ...],
    tuple[dict[str, Any], ...],
]:
    if not isinstance(value, list) or not value:
        raise _fail("`inputs:` must be a non-empty list")
    inputs: list[Any] = []
    bindings: list[dict[str, Any]] = []
    pairs: list[tuple[int, Any, tuple[FormDeclaration, ...]]] = []
    for index, entry in enumerate(value, start=1):
        where = f"inputs entry {index}"
        values: dict[str, Any] = {}
        if isinstance(entry, dict) and _EXCHANGE_MARKERS.intersection(entry):
            input_value: Any = _judged_exchange(entry, where)
        elif isinstance(entry, dict) and "values" in entry:
            if "input" not in entry or set(entry) - {"input", "expected", "values"}:
                raise _fail(
                    f"{where}: invalid binding shape: an input with values accepts only "
                    "input, values and expected"
                )
            input_value = _normalised_input(entry["input"], where, base_dir, roots)
        elif isinstance(entry, dict) and set(entry) == {"input", "expected"}:
            input_value = _normalised_input(entry["input"], where, base_dir, roots)
        else:
            input_value = _normalised_input(entry, where, base_dir, roots)
        if isinstance(entry, dict) and "values" in entry:
            values = _require_mapping(entry["values"], f"{where}: values")
            if "" in values:
                raise _fail(f"{where}: a binding name must be non-empty")
        bindings.append(values)
        inputs.append(input_value)
        if not isinstance(entry, dict) or "expected" not in entry:
            continue
        where = f"expected for input {input_value!r}"
        expected = entry["expected"]
        if isinstance(expected, dict):
            expected = [expected]
        if not isinstance(expected, list) or not expected:
            raise _fail(f"{where}: `expected:` is a form or a non-empty list of forms")

        def read_rubric(value: Any, rubric_where: str) -> str:
            return _rubric_text(value, rubric_where, base_dir, roots)

        forms = tuple(
            _parse_form_entry(_require_mapping(form_entry, where), where, views, read_rubric)
            for form_entry in expected
        )
        for declaration in forms:
            if declaration.form is Form.PARSES:
                raise _fail(f"{where}: `parses:` is a criterion-level form")
        # The input's position in the full input list — the structural
        # identity per-input checks carry (entries without `expected:`
        # occupy positions too, so the pair index alone would drift).
        pairs.append((index - 1, input_value, forms))
    return tuple(inputs), tuple(pairs), tuple(bindings)
