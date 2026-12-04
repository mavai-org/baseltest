"""The baseltest exception family: the base every domain error shares.

Anticipated, on-purpose failures — a rejected contract, an infeasible run, a
provider that did not deliver, a transform that could not parse — derive from
:class:`BaseltestError`, so a caller can catch the whole family with a single
``except``. Genuine defects (a bug in the testing machinery) deliberately do
*not* derive from it: they travel on their own exception types, so ``except
BaseltestError`` can never silently swallow a bug.
"""


class BaseltestError(Exception):
    """Base of every anticipated error baseltest raises on purpose."""


class PreconditionError(BaseltestError):
    """A public routine's precondition was violated at the trust boundary."""


class ContractValidationError(BaseltestError):
    """A declared contract failed validation at the trust boundary."""


class InstrumentDefectError(BaseltestError):
    """An instrument of the test itself cannot be used as configured.

    Raised from a postcondition whose evaluation depends on machinery of
    its own — a judge that cannot be reached with its credentials — when no
    later trial could fare better. It says nothing about the service under
    test: the run stops with no verdict, and the error names the instrument
    and what refused it. Evaluation lets it through as it is, rather than
    diagnosing it as a bug in a check.

    Attributes:
        stopped_run: What the run had produced when it stopped — its
            samples so far, with the reason it stopped — when the engine
            stopped a run on this error. ``None`` until then.
    """

    stopped_run: object | None = None
