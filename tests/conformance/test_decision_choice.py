"""System One decision deliveries checked against the mavai-R choice corpus."""

import json
from decimal import Decimal
from pathlib import Path

import pytest

from baseltest.declarative._services._decision_model import _choice

VECTORS = json.loads((Path(__file__).parent / "decision/normalisation.json").read_bytes())


@pytest.mark.parametrize(
    "case", [c for c in VECTORS["cases"] if "responseJson" in c], ids=lambda case: case["id"]
)
def test_system_one_choice(case):
    request = VECTORS["request"]
    labels = request["questions"]["route"]["criteria"]
    payload = case["responseJson"].encode()
    if "error" in case:
        with pytest.raises((KeyError, TypeError, ValueError)):
            _choice(payload, request["model"], "route", labels)
    else:
        reply = _choice(payload, request["model"], "route", labels)
        assert json.loads(reply.text, parse_float=Decimal) == json.loads(
            case["canonicalJson"], parse_float=Decimal
        )
