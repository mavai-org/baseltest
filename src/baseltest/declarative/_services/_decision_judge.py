"""The three-label decision profile when a contract asks it for a judgement."""

import hashlib
import json
import os
import time
from decimal import Decimal
from typing import Any

from baseltest.contract import JudgeReference, Reply

from .._errors import ContractConfigurationError
from .._judging import Judge, Judgement, JudgementVerdict
from ._decision_model import _compact, _deployment, _invoker, _pacing
from ._language_model import _validate_deadline

REQUEST_LAYOUT = "mavai-decision-judge-state/1"


def judge_question(config: dict[str, Any]) -> str:
    name, question = next(iter(config["questions"].items()))
    if set(question["labels"]) != {v.value for v in JudgementVerdict}:
        raise ContractConfigurationError(
            "a decision-model judge requires pass, fail and cannot-judge"
        )
    return str(name)


def identity(config: dict[str, Any]) -> dict[str, Any]:
    deployment, _, pins = _deployment(config, allow_unresolved=True)
    profile = json.loads(os.environ["BASELTEST_SYSTEM_ONE_PROFILES"])[config["provider"]]
    model = config["model"]
    revisions = profile.get("model-revisions", {})
    if not isinstance(revisions, dict) or not all(
        isinstance(v, str) and v for v in revisions.values()
    ):
        raise ContractConfigurationError(
            "model-revisions must map model names to immutable revisions"
        )
    return {
        "type": "decision-model",
        "role": "judge",
        "request-layout": REQUEST_LAYOUT,
        "selection": "unique-maximum/1",
        "deployment": deployment,
        "revision": revisions.get(model, model if model in pins else None),
        "model": model,
        "provider": config["provider"],
        "questions": config["questions"],
        "deadline-ms": _validate_deadline("", config),
    }


def fingerprint(config: dict[str, Any]) -> str:
    profile = identity(config)
    if not profile["deployment"] or profile["revision"] is None:
        return "unresolved"
    return hashlib.sha256(_compact(profile).encode()).hexdigest()[:12]


def state(input_value: Any, response: Any, rubric: str | None = None) -> str:
    def text(value: Any) -> str:
        return value if isinstance(value, str) else _compact(value)

    exchange = {"input": text(input_value), "response": text(response)}
    if rubric is not None:
        exchange["rubric"] = rubric
    return _compact(exchange)


class DecisionJudge(Judge):
    def __init__(self, name: str, config: dict[str, Any]) -> None:
        self.model = config["model"]
        self.question = judge_question(config)
        self.delay = _pacing(config) / 1000
        self.next_request = 0.0
        super().__init__(
            name,
            fingerprint(config),
            _invoker(config, judge=name, revision=identity(config)["revision"]),
            declares_retry="retry" in config,
        )

    @property
    def reference(self) -> JudgeReference:
        return JudgeReference(self.name, self.fingerprint, self.declares_retry, self.model)

    def request(self, input_value: Any, response: Any, rubric: str | None) -> str:
        wait = self.next_request - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.next_request = time.monotonic() + self.delay
        return state(input_value, response, rubric)

    def decode(self, reply: str | Reply) -> Judgement:
        assert isinstance(reply, Reply)
        answer = json.loads(reply.text, parse_float=Decimal)["answers"][self.question]
        label = answer["label"]
        status = answer["status"]
        return Judgement(
            verdict=JudgementVerdict(label)
            if status == "selected"
            else JudgementVerdict.CANNOT_JUDGE,
            attempts=reply.attempts,
            choice_cause=status,
            label=label,
            probability=answer["probabilities"][label] if label is not None else None,
            input_tokens=reply.input_tokens,
            output_tokens=reply.output_tokens,
        )
