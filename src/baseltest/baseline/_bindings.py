"""Structural and cross-field constraints for family measurement identity."""

import json
import math
from importlib.resources import files
from typing import Any

from jsonschema import Draft202012Validator

VERSION = "mavai-baseline-2"
COMPONENT = "check-judge/1"
_SCHEMA = Draft202012Validator(
    json.loads(files("baseltest.baseline").joinpath(f"{VERSION}.schema.json").read_bytes())
)


def _check_json(value: object, seen: set[int]) -> None:
    """Only JSON values can be validated by the interchange schema."""
    if isinstance(value, (list, dict)):
        if id(value) in seen:
            raise ValueError("invalid-record: recursive YAML")
        seen.add(id(value))
        if isinstance(value, dict):
            for key, child in value.items():
                if not isinstance(key, str):
                    raise ValueError("invalid-mapping")
                _check_json(child, seen)
        else:
            for child in value:
                _check_json(child, seen)
        seen.remove(id(value))
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("invalid-record: non-finite number")
    elif value is not None and not isinstance(value, (str, int)):
        raise ValueError("invalid-record: non-JSON value")


def validate_record(document: dict[str, Any]) -> None:
    """Reject invalid records before interpreting any of their sample counts."""
    _check_json(document, set())
    block = document.get("judgeBindings")
    if isinstance(block, dict) and block.get("version", COMPONENT) != COMPONENT:
        raise ValueError("unsupported-component")
    error = next(_SCHEMA.iter_errors(document), None)
    if error is not None:
        raise ValueError(f"invalid-record at {error.json_path}")
    block = document["judgeBindings"]
    if "sites" not in block:
        return
    sites = block["sites"]
    keys = [(s["criterion"], s["slot"]) for s in sites]
    criteria = document["criteria"]
    if keys != sorted(set(keys)) or any(name not in criteria for name, _ in keys):
        raise ValueError("invalid-site")
    profile = document["covariateProfile"]
    names = {k for k in profile if k.startswith("judge:")}
    if names != {"judge:" + s["judge"] for s in sites} or any(
        profile["judge:" + s["judge"]] != s["fingerprint"] for s in sites
    ):
        raise ValueError("instrument-conflict")
    indexed = dict(zip(keys, sites, strict=True))
    for name, result in criteria.items():
        for group in result.get("judgeEvidence", ()):
            site = indexed.get((name, group["checkIndex"]))
            if not site or any(site[k] != group[k] for k in ("judge", "fingerprint")):
                raise ValueError("evidence-conflict")
