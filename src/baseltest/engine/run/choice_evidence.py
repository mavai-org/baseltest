"""Bounded evidence per declared decision check in trial order."""

import json
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from baseltest.contract import JudgeReport


def flow(value: Any) -> str:
    """A YAML-compatible JSON flow value preserving exact decimal probabilities."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return "{" + ",".join(json.dumps(k) + ":" + flow(v) for k, v in value.items()) + "}"
    if isinstance(value, (tuple, list)):
        return "[" + ",".join(flow(v) for v in value) + "]"
    return json.dumps(value, ensure_ascii=False)


@dataclass
class ChoiceCheck:
    judge: str
    fingerprint: str
    index: int
    model: str
    counts: Counter[str] = field(default_factory=Counter)
    examples: list[dict[str, Any]] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    elapsed_ms: int = 0

    def record(self, trial: int, index: int, report: JudgeReport) -> None:
        cause = report.choice_cause or report.delivery_cause or "unusable-response"
        self.counts[report.label or cause] += 1
        self.input_tokens += report.input_tokens or 0
        self.output_tokens += report.output_tokens or 0
        self.elapsed_ms += report.elapsed_ms
        if len(self.examples) == 3:
            return
        outcome = report.label if report.label in ("pass", "fail") else "undecided"
        evidence: dict[str, Any] = {"kind": "choice", "outcome": outcome, "cause": cause}
        if report.label is not None:
            evidence.update(label=report.label, probability=report.probability)
        self.examples.append({"trial": trial, "inputIndex": index, "evidence": evidence})

    def group(self) -> dict[str, Any]:
        return {
            "judge": self.judge,
            "fingerprint": self.fingerprint,
            "checkIndex": self.index,
            "total": self.counts.total(),
            "counts": dict(self.counts),
            "examples": self.examples,
        }


def token_rows(
    checks: list[ChoiceCheck], service: str, model: str, subject_tokens: int
) -> list[dict[str, Any]]:
    rows: dict[tuple[str, str], Counter[str]] = {}
    for check in checks:
        usage = rows.setdefault((check.judge, check.model), Counter())
        usage.update(input=check.input_tokens, output=check.output_tokens)
    return [{"caller": service, "model": model, "kind": "service", "unsplit": subject_tokens}] + [
        {"caller": name, "kind": "judge", "model": model, **counts}
        for (name, model), counts in rows.items()
    ]
