"""Verify bound set equality and the multiset checks with which it can coexist."""

import hashlib
import json
from pathlib import Path

import pytest

from baseltest import Bindings
from baseltest.declarative import run
from baseltest.declarative._instantiate._assessment import assessment_fingerprint
from baseltest.declarative._parser import parse_contract


def _contract(operator, operand, *, source="bound"):
    check = {"path": "$[*]", operator: {"from-input": "members"} if source == "bound" else operand}
    # A second bound check keeps the complete assessment fingerprint active.
    checks = [
        {"parses": "doc"},
        {"path": "$[*]", "count-equals": {"from-input": "count"}, "optional": True},
    ]
    entry = {"input": "query", "values": {"members": operand, "count": 0}}
    if source == "legacy":
        entry["expected"] = check
    else:
        checks.append(check)
    return json.dumps(
        {
            "format": "mavai-contract/1",
            "contract": "membership",
            "service": "catalogue",
            "transforms": {"doc": "json"},
            "inputs": [entry],
            "criteria": [{"name": "selected", "postconditions": checks, "optional-slack": 1}],
        }
    )


@pytest.mark.parametrize(
    ("operator", "source", "operand", "selected", "passed"),
    [
        ("equals-set", "bound", ["h", "h"], ["h"], True),
        ("equals-set", "bound", ["h"], ["h", "h"], True),
        ("equals-set", "bound", [None, True, 1, "1", 1.0], ["1", 1, True, None], True),
        ("equals-set", "bound", [True], [1], False),
        ("equals-set", "bound", [1], ["1"], False),
        ("equals-set", "bound", [None], ["null"], False),
        ("equals-set", "bound", ["h"], ["h", "x"], False),
        ("equals-set", "bound", ["h"], [{"h": 1}], False),
        ("equals-set", "literal", ["h", "h"], ["h"], False),
        ("equals-set", "literal", ["h"], ["h", "h"], False),
        ("equals-set", "legacy", ["h", "h"], ["h"], False),
        ("equals-set", "legacy", ["h"], ["h", "h"], False),
        ("contains-set", "bound", ["h", "h"], ["h"], False),
        ("contains-set", "bound", ["h"], ["h", "h"], True),
        ("contains-set", "literal", ["h", "h"], ["h"], False),
        ("contains-set", "legacy", ["h", "h"], ["h"], False),
    ],
)
def test_selection_membership(tmp_path: Path, operator, source, operand, selected, passed):
    bindings = Bindings()

    @bindings.binding("catalogue")
    def catalogue(question: str) -> str:
        return json.dumps(selected)

    contract = tmp_path / "contract.yaml"
    contract.write_text(_contract(operator, operand, source=source))
    result = run(
        contract,
        mode="measure",
        samples=1,
        bindings=bindings,
        baseline_dir=tmp_path / "out",
        emit=False,
    )
    assert result.overall_successes == int(passed)
    rows = result.criterion_results[0].standings
    assert (rows[-1].passed, rows[-1].failed) == (int(passed), int(not passed))


def test_fingerprint_identifies_the_comparison_and_its_operand():
    def digest(operator, values, source="bound"):
        return assessment_fingerprint(parse_contract(_contract(operator, values, source=source)))

    assert digest("equals-set", ["h", "z"]) == digest("equals-set", ["z", "h", "h"])
    assert digest("equals-set", ["h"]) != digest("equals-set", ["h"], "literal")
    for source in ("literal", "legacy"):
        assert digest("equals-set", ["h"], source) != digest("equals-set", ["h", "h"], source)
    for source in ("bound", "literal", "legacy"):
        assert digest("contains-set", ["h"], source) != digest("contains-set", ["h", "h"], source)


@pytest.mark.parametrize(
    ("operator", "source", "values", "operand"),
    [
        ("equals-set", "bound", ["h", "h"], [["string", "h"]]),
        ("equals-set", "literal", ["h"], ["multiset", [["string", "h"]]]),
        ("equals-set", "legacy", ["h", "h"], ["multiset", [["string", "h"], ["string", "h"]]]),
        ("contains-set", "bound", ["h"], [["string", "h"]]),
        ("contains-set", "bound", ["h", "h"], ["multiset", [["string", "h"], ["string", "h"]]]),
    ],
)
def test_canonical_multiset_operand(operator, source, values, operand):
    declaration = parse_contract(_contract(operator, values, source=source))
    checks = [
        ["selected", 0, "parses", "raw", None, None, False, 1, "doc"],
        ["selected", 1, "count-equals", "doc", "$[*]", None, True, 1, 0],
        ["selected", 2, operator, "doc", "$[*]", None, False, 1, operand],
    ]
    preimage = json.dumps(["mavai:assessment/1", [["query", checks]]], ensure_ascii=False)
    assert assessment_fingerprint(declaration) == hashlib.sha256(preimage.encode()).hexdigest()
