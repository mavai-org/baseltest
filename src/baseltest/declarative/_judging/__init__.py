"""Judges: language models used as instruments.

A contract's ``judge:`` form hands a decision that comparison cannot make —
is this advice safe, does this answer mean the same as the reference — to a
judge, a language model declared as a service of its own. This package holds
what every judge shares, whatever it is asked: the answer it must give
(``mavai-judgement/1``), the request it is sent (a fixed explanatory text
and one JSON object of strings), the stock instructions shipped with the
framework, and the :class:`Judge` that asks and reads one judgement.

The answer, the request layout and the stock texts are specified once for
the whole framework family and shipped here byte-identical (`_material`).
"""

from baseltest.contract import UndecidedCause

from ._judge import (
    Judge,
    JudgeDefectError,
    Judgement,
    JudgementVerdict,
    read_judgement,
)
from ._material import (
    JUDGEMENT_SCHEMA,
    JUDGEMENT_SCHEMA_VERSION,
    REQUEST_LAYOUT_VERSION,
    RubricUse,
    StockInstruction,
    stock_instruction,
)
from ._request import as_text, judge_request

__all__ = [
    "JUDGEMENT_SCHEMA",
    "JUDGEMENT_SCHEMA_VERSION",
    "REQUEST_LAYOUT_VERSION",
    "Judge",
    "JudgeDefectError",
    "Judgement",
    "JudgementVerdict",
    "RubricUse",
    "StockInstruction",
    "UndecidedCause",
    "as_text",
    "judge_request",
    "read_judgement",
    "stock_instruction",
]
