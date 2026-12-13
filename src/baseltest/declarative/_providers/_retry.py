"""Declared retry: the one retry a language-model invocation ever performs.

An invocation never retries on its own initiative — a silently retried
failure is a resampled trial. The exception is the policy a service
*declares* (``retry:``): a service with a retry policy is a different
service from the raw one, and one trial of it is the whole call, every
attempt and every wait included.

Only a failed *delivery* is retried, and only where trying again could
help. What is worth retrying is fixed by the services format for every
reader:

=====================================================  =======
Failure                                                Retried
=====================================================  =======
HTTP 429                                               yes
HTTP 5xx                                               yes
any other 4xx                                          no — a rejection
a timeout, this framework's own deadline included      yes
connection refused; another I/O error                  yes
unknown host                                           no
=====================================================  =======

A response that arrived is never asked for again, whatever it holds. A
retry resends the identical request. A ``Retry-After`` header on a 429 or a
5xx is honoured when it is longer than the declared delay, with no upper
bound.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import TypeVar

from baseltest.contract import ServiceDeliveryError

_T = TypeVar("_T")


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """A service's declared retry policy.

    Attributes:
        attempts: The requests made in all, the first included; at least 1.
        delay_ms: The fixed wait between attempts, in whole milliseconds;
            zero means the next attempt follows at once.
    """

    attempts: int
    delay_ms: int = 0

    def declared(self) -> dict[str, int]:
        """The policy as its author wrote it: the keys of ``retry:``."""
        return {"attempts": self.attempts, "delay-ms": self.delay_ms}

    def spelled(self) -> str:
        """A one-line spelling for provenance, stable across runs."""
        return f"attempts={self.attempts};delay-ms={self.delay_ms}"


class FailedAttempt(Exception):  # noqa: N818 — a signal between attempts, not an error raised to a caller
    """One attempt that did not deliver, with whether another may follow.

    Attributes:
        error: The delivery failure this attempt would report if it is the
            last one made.
        retryable: Whether the services format's table retries this kind
            of failure under a declared policy.
        retry_after_ms: The wait the peer asked for, when it stated one.
    """

    def __init__(
        self, error: ServiceDeliveryError, *, retryable: bool, retry_after_ms: int | None = None
    ) -> None:
        self.error = error
        self.retryable = retryable
        self.retry_after_ms = retry_after_ms
        super().__init__(str(error))


def retry_after_ms(header: str | None, now: datetime | None = None) -> int | None:
    """A ``Retry-After`` header as whole milliseconds, or ``None``.

    The header is a count of seconds or an HTTP date. A value that is
    neither, or a date already past, states no wait.
    """
    if header is None:
        return None
    text = header.strip()
    if text.isdigit():
        return int(text) * 1000
    try:
        moment = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    wait = (moment - (now or datetime.now(tz=UTC))).total_seconds()
    return round(wait * 1000) if wait > 0 else None


def call_with_retry(
    attempt: Callable[[], _T],
    policy: RetryPolicy | None,
) -> tuple[_T, int]:
    """Make the call, again as the policy allows, and say how many attempts it took.

    Returns the attempt's value and the number of attempts made. When no
    attempt delivers, raises the last attempt's
    :class:`~baseltest.contract.ServiceDeliveryError`, carrying the number
    of attempts made. Without a policy there is exactly one attempt.
    """
    allowed = policy.attempts if policy is not None else 1
    made = 0
    while True:
        made += 1
        try:
            return attempt(), made
        except FailedAttempt as failed:
            if policy is None or not failed.retryable or made >= allowed:
                failed.error.attempts = made
                raise failed.error from None
            wait_ms = max(policy.delay_ms, failed.retry_after_ms or 0)
            if wait_ms > 0:
                time.sleep(wait_ms / 1000)
