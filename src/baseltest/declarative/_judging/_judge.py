"""One judge: asking for a judgement and reading what comes back.

A judge is an instrument of the test. Its failures are faults in the test's
machinery and never evidence about the service under test, so nothing here
turns one into a failed trial. A judgement that does not arrive, or cannot
be used, leaves the trial **undecided**; a judge that cannot be used at all
as configured stops the run as a defect.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any

from baseltest.contract import (
    DeliveryCause,
    InstrumentDefectError,
    JudgeReference,
    Reply,
    ServiceDeliveryError,
    UndecidedCause,
)

from .._providers import ProviderResponseError
from ._material import StockInstruction
from ._request import as_text, judge_message

# Statuses that say the judge cannot be reached at all as configured: bad
# credentials, no permission, no such model or endpoint. No later request
# could succeed, so the run stops.
_UNUSABLE_AS_CONFIGURED = (401, 403, 404)


class JudgementVerdict(StrEnum):
    """What a judge decides about one response."""

    PASS = "pass"
    FAIL = "fail"
    CANNOT_JUDGE = "cannot-judge"


@dataclass(frozen=True, slots=True)
class Judgement:
    """The outcome of one judge request.

    Attributes:
        verdict: The judge's verdict, or ``None`` when no usable judgement
            arrived.
        reasoning: The judge's stated reasoning, when a judgement arrived.
        delivery_cause: When the request failed to deliver, or delivered an
            answer that cannot be read as a judgement, the delivery cause.
            ``None`` for a request the provider rejected: a rejection has
            no cause in the delivery vocabulary, and none is invented.
        status: The HTTP status of a rejected request, or of a failed
            delivery the provider answered with one.
        message: What went wrong, for a reader, when no judgement arrived.
        attempts: How many requests were made, under the judge's declared
            retry policy.
    """

    verdict: JudgementVerdict | None
    reasoning: str | None = None
    delivery_cause: DeliveryCause | None = None
    status: int | None = None
    message: str | None = None
    attempts: int = 1

    choice_cause: str | None = None
    label: str | None = None
    probability: Decimal | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None

    @property
    def undecided_cause(self) -> UndecidedCause | None:
        """Why the trial is undecided, or ``None`` when the judge decided."""
        if self.verdict is None:
            return UndecidedCause.JUDGE_UNDELIVERED
        if self.verdict is JudgementVerdict.CANNOT_JUDGE:
            return UndecidedCause.CANNOT_JUDGE
        return None


class JudgeDefectError(InstrumentDefectError):
    """A judge cannot be used as configured: the run stops, with no verdict.

    Raised for a request the provider refuses in a way no later request
    could survive — bad credentials, no permission, no such model or
    endpoint — and for any rejection of a judge that has not yet returned an
    answer in the run, which says the request as configured is wrong.
    Continuing would only spend the service's budget.
    """

    def __init__(self, judge: str, provider: str, status: int, detail: str) -> None:
        self.judge = judge
        self.provider = provider
        self.status = status
        self.detail = detail
        super().__init__(
            f"judge {judge!r} cannot be used as configured: provider {provider!r} "
            f"returned HTTP {status}. The run is stopped with no verdict — this is a "
            "fault in the test's own machinery, not a finding about the service. "
            f"The provider said: {detail or '(empty body)'}"
        )


def read_judgement(text: str, attempts: int = 1) -> Judgement:
    """Read a judge's raw answer as a judgement.

    The answer must be one JSON object holding exactly ``reasoning``, a
    string, and ``verdict``, one of ``pass``, ``fail`` and ``cannot-judge``.
    The order of the two fields is not checked. Anything else is an answer
    that cannot be used: the trial is undecided, and the judge is not asked
    again — asking until the answer fits would be sampling the judge twice.
    """
    try:
        answer = json.loads(text)
    except ValueError:
        return _unusable("the judge's answer is not JSON", attempts)
    if not isinstance(answer, dict):
        return _unusable("the judge's answer is not a JSON object", attempts)
    if set(answer) != {"reasoning", "verdict"}:
        return _unusable(
            "the judge's answer does not hold exactly `reasoning` and `verdict`", attempts
        )
    reasoning, verdict = answer["reasoning"], answer["verdict"]
    if not isinstance(reasoning, str):
        return _unusable("the judge's `reasoning` is not a string", attempts)
    if not isinstance(verdict, str) or verdict not in {v.value for v in JudgementVerdict}:
        return _unusable(
            "the judge's `verdict` is not one of pass, fail and cannot-judge", attempts
        )
    return Judgement(verdict=JudgementVerdict(verdict), reasoning=reasoning, attempts=attempts)


def _unusable(message: str, attempts: int) -> Judgement:
    return Judgement(
        verdict=None,
        delivery_cause=DeliveryCause.UNUSABLE_RESPONSE,
        message=message,
        attempts=attempts,
    )


class Judge:
    """A declared judge, ready to be asked.

    Attributes:
        name: The judge's service name, as the contract's ``judge:`` names it.
        fingerprint: The judge's identity over what determines a
            judgement's content.
        stock: The stock instruction the judge runs on, when it runs on one.
        declares_retry: Whether the judge declares a retry policy.
        request_template: The judge's own user message, sent in place of the
            default layout with its placeholders replaced, or ``None``.

    A judge remembers one thing across a run: whether it has yet returned an
    answer. Its first answer serves as the check of its configuration, so a
    rejection before it stops the run and a rejection after it is taken to
    concern that one request.
    """

    def __init__(
        self,
        name: str,
        fingerprint: str,
        ask: Callable[[str], str | Reply],
        stock: StockInstruction | None = None,
        declares_retry: bool = False,
        request_template: str | None = None,
    ) -> None:
        self.name = name
        self.fingerprint = fingerprint
        self.stock = stock
        self.declares_retry = declares_retry
        self.request_template = request_template
        self._ask = ask
        self._answered = False

    @property
    def reference(self) -> JudgeReference:
        """The judge as a run's records name it."""
        return JudgeReference(
            name=self.name, fingerprint=self.fingerprint, declares_retry=self.declares_retry
        )

    def judge(self, input_value: Any, response: Any, rubric: str | None = None) -> Judgement:
        """Ask for one judgement of ``response``, given the input that produced it.

        Raises:
            JudgeDefectError: The judge cannot be used as configured.
        """
        request = self.request(input_value, response, rubric)
        try:
            reply = self._ask(request)
        except ServiceDeliveryError as failure:
            return Judgement(
                verdict=None,
                delivery_cause=failure.cause,
                status=failure.status,
                message=str(failure),
                attempts=failure.attempts,
            )
        except ProviderResponseError as rejection:
            if rejection.status in _UNUSABLE_AS_CONFIGURED or not self._answered:
                raise JudgeDefectError(
                    self.name, rejection.provider, rejection.status, rejection.detail
                ) from None
            return Judgement(verdict=None, status=rejection.status, message=str(rejection))
        self._answered = True
        return self.decode(reply)

    def request(self, input_value: Any, response: Any, rubric: str | None) -> str:
        return judge_message(self.request_template, as_text(input_value), as_text(response), rubric)

    def decode(self, reply: str | Reply) -> Judgement:
        if isinstance(reply, Reply):
            return read_judgement(reply.text, reply.attempts)
        return read_judgement(reply)
