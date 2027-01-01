"""One named System One choice question over a text input."""

import hashlib
import json
import math
import os
import re
import urllib.request
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from typing import Any

from baseltest.contract import DeliveryCause, Reply, ServiceDeliveryError

from .._errors import ContractConfigurationError
from .._judging import JudgeDefectError
from .._providers import read_http
from .._providers._retry import FailedAttempt, call_with_retry
from .._types import ServiceTypeContract
from ._language_model import _parse_retry, _validate_deadline

_KEYS = ("provider", "model", "questions", "deadline-ms", "retry", "pacing")


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value)


def _parse(service: str, raw: dict[str, Any], where: str) -> dict[str, Any]:
    def invalid(detail: str) -> ContractConfigurationError:
        return ContractConfigurationError(f"service {service!r}: {where}: {detail}")

    if set(raw).difference(_KEYS) or not all(_text(raw.get(k)) for k in ("provider", "model")):
        raise invalid("expected decision-model provider, model and choice configuration")
    questions = raw.get("questions")
    if not isinstance(questions, dict) or len(questions) != 1:
        raise invalid("expected one named choice question")
    name, q = next(iter(questions.items()))
    if not (
        _text(name)
        and isinstance(q, dict)
        and set(q) == {"type", "instructions", "labels"}
        and q["type"] == "choice"
        and _text(q["instructions"])
    ):
        raise invalid("invalid choice question")
    labels = q["labels"]
    if not (
        isinstance(labels, dict)
        and 1 <= len(labels) <= 255
        and all(_text(k) and _text(v) for k, v in labels.items())
    ):
        raise invalid("expected 1 to 255 named labels with descriptions")
    _pacing(raw)
    _parse_retry(service, raw)
    _validate_deadline(service, raw)
    return raw


def _pacing(config: dict[str, Any]) -> int:
    if "pacing" not in config:
        return 0
    pacing = config["pacing"]
    units = {
        "max-requests-per-second": 1000,
        "max-requests-per-minute": 60000,
        "min-ms-per-sample": 1,
    }
    if not isinstance(pacing, dict) or not pacing or set(pacing).difference(units):
        raise ContractConfigurationError("invalid decision-model pacing policy")
    delays = []
    for key, value in pacing.items():
        if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
            raise ContractConfigurationError("pacing requires finite positive values")
        if key == "min-ms-per-sample" and type(value) is not int:
            raise ContractConfigurationError("min-ms-per-sample requires whole milliseconds")
        delays.append(value if key == "min-ms-per-sample" else math.ceil(units[key] / value))
    return int(max(delays))


def _compact(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _profile(config: dict[str, Any]) -> dict[str, str]:
    retry = _parse_retry("", config)
    return {
        "serviceType": "decision-model",
        "provider": config["provider"],
        "model": config["model"],
        "endpoint": _deployment(config)[0],
        "questions": hashlib.sha256(_compact(config["questions"]).encode()).hexdigest(),
        "deadline-ms": str(_validate_deadline("", config)),
        "pacing-ms": str(_pacing(config)),
        "retry": _compact(
            {"attempts": retry.attempts if retry else 1, "delay-ms": retry.delay_ms if retry else 0}
        ),
    }


def _deployment(
    config: dict[str, Any], *, allow_unresolved: bool = False
) -> tuple[str, str, set[str]]:
    """Resolve only the explicitly configured provider's public deployment and URL."""
    try:
        profiles = json.loads(os.environ.get("BASELTEST_SYSTEM_ONE_PROFILES", "{}"))
        entry = profiles[config["provider"]]
        name, endpoint = entry.get("deployment", ""), entry["url"]
        if not (
            isinstance(name, str)
            and (
                (allow_unresolved and not name)
                or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}", name)
            )
            and _text(endpoint)
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise ContractConfigurationError(
            f"configure deployment and url for {config['provider']!r} "
            "in BASELTEST_SYSTEM_ONE_PROFILES"
        ) from exc
    pins = entry.get("pinned-revisions", [])
    if not isinstance(pins, list) or not all(_text(pin) for pin in pins):
        raise ContractConfigurationError("pinned-revisions must list immutable model identifiers")
    return name, endpoint, set(pins)


def require_pinned_revision(config: dict[str, Any], revision: str) -> None:
    if revision != config["model"] or revision not in _deployment(config)[2]:
        raise ValueError("expected a model revision pinned by the deployment profile")


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _prob(value: Any) -> bool:
    return type(value) in (int, Decimal) and 0 <= value <= 1


def _choice(
    raw: bytes,
    model: str,
    name: str,
    labels: dict[str, str],
    *,
    judge: str | None = None,
    revision: str | None = None,
    provider: str = "",
) -> Reply:
    def reject(_: str) -> None:
        raise ValueError("non-finite JSON number")

    body = json.loads(raw, parse_float=Decimal, object_pairs_hook=_unique, parse_constant=reject)
    if (
        judge
        and isinstance(body, dict)
        and (
            ("model" in body and body["model"] != model)
            or (revision is not None and "revision" in body and body["revision"] != revision)
        )
    ):
        raise JudgeDefectError(
            judge, provider, 200, "returned model identity differs from the judge deployment"
        )
    if body["model"] != model or set(body["answers"]) != {name}:
        raise ValueError("unexpected model revision or question")
    usage = body["usage"]
    counts = [usage[k] for k in ("input_tokens", "output_tokens")]
    if any(type(n) is not int or n < 0 for n in counts):
        raise ValueError("invalid token counts")
    answer = body["answers"][name]
    scores = answer["probabilities"]
    if (
        answer["type"] != "choice"
        or not _prob(answer["confidence"])
        or not isinstance(scores, dict)
        or scores.keys() != labels.keys()
        or not all(_prob(p) for p in scores.values())
        or abs(sum((Fraction(v) for v in scores.values()), start=Fraction(0)) - 1)
        > Fraction(1, 1000000)
    ):
        raise ValueError("invalid choice distribution")
    maximum = max(scores.values())
    winners = [k for k, v in scores.items() if v == maximum]
    if answer["choice"] not in winners:
        raise ValueError("provider choice is outside the maximum")
    selected = len(winners) == 1
    # Emit validated JSON numbers without a binary-float round trip.
    distribution = ",".join(f"{json.dumps(k)}:{v}" for k, v in scores.items())
    decision = _compact(
        {"label": winners[0] if selected else None, "status": "selected" if selected else "tie"}
    )[:-1]
    text = (
        '{"answers":{'
        + json.dumps(name)
        + ":"
        + decision
        + ',"probabilities":{'
        + distribution
        + "}}}}"
    )
    return Reply(text=text, input_tokens=counts[0], output_tokens=counts[1])


def _invoker(
    config: dict[str, Any], *, judge: str | None = None, revision: str | None = None
) -> Callable[[str], Reply]:
    _, url, _ = _deployment(config, allow_unresolved=judge is not None)
    name, q = next(iter(config["questions"].items()))
    model = config["model"]
    deadline = _validate_deadline("", config)
    retry = _parse_retry("", config)
    labels = (
        {key: q["labels"][key] for key in ("pass", "fail", "cannot-judge")}
        if judge is not None
        else q["labels"]
    )
    questions = {name: {"type": "choice", "instructions": q["instructions"], "criteria": labels}}

    def invoke(state: str) -> Reply:
        if not isinstance(state, str):
            raise ContractConfigurationError("System One state must be text")
        request = urllib.request.Request(
            url,
            data=json.dumps(
                {"model": model, "state": state, "questions": questions},
                sort_keys=judge is None,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode(),
            headers={"Content-Type": "application/json"},
        )

        def attempt() -> Reply:
            raw = read_http(request, deadline, config["provider"], model)
            try:
                return _choice(
                    raw,
                    model,
                    name,
                    q["labels"],
                    judge=judge,
                    revision=revision,
                    provider=config["provider"],
                )
            except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
                raise FailedAttempt(
                    ServiceDeliveryError(
                        "invalid System One choice: " + str(exc), DeliveryCause.UNUSABLE_RESPONSE
                    ),
                    retryable=False,
                ) from None

        reply, attempts = call_with_retry(attempt, retry)
        return replace(reply, attempts=attempts)

    return invoke


def decision_model_type() -> ServiceTypeContract:
    return ServiceTypeContract(
        name="decision-model",
        builtin=True,
        addressable=False,
        covariates={},
        parse=_parse,
        parameter_order=lambda keys: tuple(k for k in _KEYS if k in keys),
        resolved_values=dict,
        provenance=_profile,
        invoker=_invoker,
        accepts_configuration_key=lambda key: key in _KEYS,
    )
