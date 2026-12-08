"""A scripted language-model endpoint for the judging tests.

``endpoint`` replaces ``urlopen`` with a script: each entry answers one
request, in order, and every request is recorded. No request leaves the
process.
"""

import io
import json
import urllib.error
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import Message
from typing import Any

import pytest

from baseltest.declarative._providers import ENV_ENDPOINT, ENV_MODEL

URL = "https://example.invalid/v1/chat/completions"


def judgement(verdict: str, reasoning: str = "because") -> str:
    """A judge's answer in the judgement schema, as JSON text."""
    return json.dumps({"reasoning": reasoning, "verdict": verdict})


def status(code: int, body: str = "", retry_after: str | None = None) -> urllib.error.HTTPError:
    """An HTTP error answer."""
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError(URL, code, "err", hdrs=headers, fp=io.BytesIO(body.encode()))


@dataclass
class Endpoint:
    """The scripted endpoint: what it will answer, and what it was sent.

    ``script`` entries are consumed one per request: a string is the
    assistant's content, a dict a whole response body, an exception is
    raised, and a callable is given the request body and returns one of
    those. With the script exhausted, ``default`` answers.
    """

    script: list[Any] = field(default_factory=list)
    default: Any = "ok"
    requests: list[dict[str, Any]] = field(default_factory=list)
    sleeps: list[float] = field(default_factory=list)

    def user_messages(self) -> list[str]:
        return [request["messages"][1]["content"] for request in self.requests]

    def answer(self, request: Any, **_: Any) -> Any:
        body = json.loads(request.data.decode("utf-8"))
        self.requests.append(body)
        step = self.script.pop(0) if self.script else self.default
        if callable(step):
            step = step(body)
        if isinstance(step, BaseException):
            raise step
        if isinstance(step, str):
            step = {"choices": [{"message": {"content": step}}]}
        return _Response(json.dumps(step).encode("utf-8"))


class _Response(io.BytesIO):
    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


@pytest.fixture()
def endpoint(monkeypatch: pytest.MonkeyPatch) -> Endpoint:
    scripted = Endpoint()
    monkeypatch.setenv(ENV_ENDPOINT, URL)
    monkeypatch.setenv(ENV_MODEL, "mock/default")
    monkeypatch.setattr("urllib.request.urlopen", scripted.answer)
    monkeypatch.setattr("time.sleep", scripted.sleeps.append)
    return scripted


Script = Callable[[dict[str, Any]], Any]
