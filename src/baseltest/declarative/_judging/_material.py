"""The judge material shipped with the framework, read from package data.

Three things, each versioned, each identical in every framework of the
family: the schema of a judge's answer, the fixed text that opens every
judge request, and the stock instructions. A published identifier's text
never changes; an improved text is a new version beside the old one.
"""

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from importlib import resources
from typing import Any

JUDGEMENT_SCHEMA_VERSION = "mavai-judgement/1"
REQUEST_LAYOUT_VERSION = "mavai-judge-request/1"

_MATERIAL = "material"
_STOCK_IDENTIFIER = re.compile(r"^judge/[a-z0-9]+(?:-[a-z0-9]+)*@[1-9][0-9]*$")


def _read(*path: str) -> str:
    resource = resources.files(__package__).joinpath(_MATERIAL, *path)
    return resource.read_text(encoding="utf-8")


@cache
def _judgement_schema() -> dict[str, Any]:
    schema: dict[str, Any] = json.loads(_read("mavai-judgement-1.schema.json"))
    return schema


@cache
def fixed_request_text() -> str:
    """The explanatory text that opens the user message of every judge request."""
    return _read("fixed-text-1.txt").rstrip("\n")


JUDGEMENT_SCHEMA: dict[str, Any] = _judgement_schema()
"""The answer every judge gives: ``reasoning``, then ``verdict``."""


class RubricUse(StrEnum):
    """What a stock instruction states about the rubric.

    ``REQUIRED``: the instruction reads a rubric, and a contract that names
    a judge on it without one is refused. ``NONE``: the instruction takes no
    rubric, and a contract that gives it one is refused.
    """

    REQUIRED = "required"
    NONE = "none"


@dataclass(frozen=True, slots=True)
class StockInstruction:
    """One stock instruction: its identifier, its text, its rubric statement."""

    identifier: str
    text: str
    rubric: RubricUse


# The stock instructions of this release, and what each states about the rubric.
_STOCK: dict[str, tuple[str, RubricUse]] = {
    "judge/equivalent@1": ("equivalent@1.md", RubricUse.REQUIRED),
    "judge/answers-the-question@1": ("answers-the-question@1.md", RubricUse.NONE),
    "judge/refused@1": ("refused@1.md", RubricUse.NONE),
}


def is_stock_identifier(value: str) -> bool:
    """Whether the text has the shape ``judge/<name>@<version>``."""
    return bool(_STOCK_IDENTIFIER.match(value))


def stock_identifiers() -> tuple[str, ...]:
    """The identifiers of the stock instructions shipped with this release."""
    return tuple(_STOCK)


@cache
def stock_instruction(identifier: str) -> StockInstruction | None:
    """The stock instruction published under this identifier, or ``None``."""
    entry = _STOCK.get(identifier)
    if entry is None:
        return None
    file_name, rubric = entry
    return StockInstruction(identifier=identifier, text=_read("stock", file_name), rubric=rubric)
