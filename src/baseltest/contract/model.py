"""Core value types: the service contract, its criteria, and their metadata."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Generic, Protocol, TypeVar

from baseltest.statistics import (
    DEFAULT_CONFIDENCE_LEVEL,
    DecisionRule,
    Intent,
    ThresholdSource,
    alpha_from_confidence,
    requirement_rule,
)

from .errors import BaseltestError
from .errors import InstrumentDefectError as InstrumentDefectError
from .postconditions import Postcondition
from .reply import Reply

_RequestContra = TypeVar("_RequestContra", contravariant=True)


class Service(Protocol[_RequestContra]):
    """The stochastic service under test: one request in, one response out.

    Structural, so an author's plain function or lambda ``(request) -> str``
    is a ``Service`` without inheriting anything. A service with token usage
    to report returns a :class:`Reply` in place of the bare string — the
    text is judged identically; the counts land on the sample outcome. An
    anticipated bad response is *returned* for the criteria to judge; only
    a genuine defect raises, aborting the run.
    """

    def __call__(self, request: _RequestContra, /) -> str | Reply: ...


RequestT = TypeVar("RequestT")


class TransformError(BaseltestError):
    """An anticipated transformation failure: the response could not be turned
    into the value under judgement.

    Raised by a transform callable when the response does not parse or does
    not yield the expected value -- a malformed JSON body, an unexpected
    document shape. The evaluation counts it as a failed trial with a
    transform-failure reason; it never aborts a run. Any *other* exception
    escaping a transform is treated as a defect and propagates.
    """


class FailureKind(StrEnum):
    """Whether a failure's trials were judged, or never delivered anything to judge.

    Stated because the two are opposite findings that the artefacts used to
    serialise identically: a run at 0.000 whose every sample was evaluated
    and failed says the service is bad at its job, and one whose every
    sample went undelivered says nothing about the service at all.

    Diagnostic only — the counting rule is untouched. An undelivered trial
    is one failed trial counted against every criterion, as it was before.
    """

    EVALUATED = "evaluated"
    DELIVERY = "delivery"


class DeliveryCause(StrEnum):
    """Why a delivery failed, from the family's closed vocabulary.

    A message says what happened to a reader; a cause says it to a
    consumer. The artefact carries this one, because a free-text message is
    neither groupable — three configurations failing on three different
    endpoints share no string — nor bounded, and an identity that
    interpolates an endpoint is not an identity at all.

    **No emitter states a cause it cannot know.** ``CLIENT_DEADLINE`` says
    *this framework stopped waiting*, which only a framework holding a
    deadline of its own may claim; ``PEER_TIMEOUT`` says the peer stated
    that it did. The same elapsed seconds, and two different facts about
    who gave up — which is why one ``timeout`` token would have been a
    place for them to be confused. ``RATE_LIMITED`` says the peer refused
    the request for arriving too soon after others (HTTP 429): the request
    was sound and the service did not deliver.
    """

    UNREACHABLE = "unreachable"
    CLIENT_DEADLINE = "client-deadline"
    PEER_TIMEOUT = "peer-timeout"
    SERVER_ERROR = "server-error"
    RATE_LIMITED = "rate-limited"
    UNUSABLE_RESPONSE = "unusable-response"


class ServiceDeliveryError(BaseltestError):
    """An anticipated delivery failure: the service did not produce a response.

    Raised by an invocation when the service could not be reached or
    answered with a server-side error — a failed delivery, which is a
    *failed sample*: the engine counts it against every criterion with
    this failure's message as the reason, and the run completes to a
    verdict. An unreachable service is a failed service; hiding that
    behind an abort would leave the cause buried and the rate unjudged.

    The optional ``cause`` is what the artefact states; the message is what
    the reader reads. An author raising this from their own binding may
    leave it unstated, and unstated is what the artefact then says — the
    framework never guesses which cause a message describes.

    ``attempts`` is how many requests the invocation made before giving
    up: one unless the service declares a retry policy, in which case the
    whole call, every attempt included, is the one sample.

    ``status`` is the HTTP status the service answered with, when the
    failure was an answer: stated beside the cause, never instead of it.

    Reserve other exceptions for genuine defects (misconfiguration, a bug
    in a binding) — those still abort the run.
    """

    def __init__(
        self,
        message: str,
        cause: DeliveryCause | None = None,
        attempts: int = 1,
        status: int | None = None,
    ) -> None:
        self.cause = cause
        self.attempts = attempts
        self.status = status
        super().__init__(message)


class MediaKind(StrEnum):
    """The declared content class of a file-sourced media input part.

    A closed set, named by the author (never sniffed) and parsed once at the
    contract boundary, so a wrong kind is unrepresentable downstream rather
    than a string checked in several places.
    """

    FILE = "file"
    AUDIO = "audio"
    IMAGE = "image"
    DOCUMENT = "document"


# mavai-ref: JVI-AKTS3TT — do not remove (resolves in mavai-orchestrator)
@dataclass(frozen=True, slots=True)
class FileInput:
    """A file-sourced input part, handed to a bound service verbatim.

    The typed reference the framework delivers for a media (or otherwise
    file-sourced) input part: the resolved ``path``, the declared ``kind``,
    the ``data`` bytes read once at load time, and their SHA-256
    ``content_hash``. A bound service opens or forwards it and calls whatever
    it likes -- an STT SDK, a cloud API -- and the framework never interprets
    the bytes.

    A *text* input part is deliberately not a ``FileInput``: it resolves to
    the decoded ``str``, so ``FileInput`` always carries opaque/binary
    content. Only the content (via ``content_hash``), never the path, feeds
    a baseline's inputs identity -- a file that drifts behind a stable path
    changes the identity, so a baseline cannot be silently reused over
    other bytes.
    """

    path: Path
    kind: MediaKind
    data: bytes = field(repr=False)
    content_hash: str

    def __str__(self) -> str:
        """The document's name — what a reader calls this input.

        A text input's excerpt is its text, so a file input's must be
        something a reader recognises too, and the dataclass repr is not:
        it spells a Python type into artefacts that punit and feotest also
        write, and it carries the authoring machine's absolute path into a
        document meant to be published and compared elsewhere. The name is
        what a reader points at; identity remains the content hash, which
        is why dropping the path costs nothing (see ``identity``).
        """
        return self.path.name

    def identity(self) -> dict[str, str]:
        """The canonical identity fragment folded into a baseline's inputs
        identity: content hash and kind, never the path."""
        return {"kind": self.kind, "sha256": self.content_hash}


@dataclass(frozen=True, slots=True)
class MessageParts:
    """An ordered multi-part input: text and media forming one message.

    The multimodal shape -- an instruction beside an image, a question beside
    a document. Each part is a text ``str`` or a :class:`FileInput`; part
    **order is significant** (it is the order the model receives them) and is
    preserved in the inputs identity, unlike the order-insensitive input list.
    A single-part input is not wrapped -- it stays a bare ``str`` or
    ``FileInput`` -- so this type only appears when an input genuinely mixes
    parts. Assembling the parts into a provider message is the language-model
    service's concern.
    """

    parts: tuple[str | FileInput, ...]


@dataclass(frozen=True, slots=True)
class ThresholdProvenance:
    """Where a criterion's declared threshold comes from.

    Pure metadata for reporting and audit-facing exports; never affects
    evaluation.

    Attributes:
        origin: The category of source, e.g. ``"sla"``, ``"slo"``,
            ``"policy"``, or ``"unspecified"``.
        contract_ref: A document reference for the stipulation, e.g.
            ``"Payment Provider SLA v2.0 §4.1"``, when one was declared.
    """

    origin: str = "unspecified"
    contract_ref: str | None = None


@dataclass(frozen=True, slots=True)
class OptionalSlack:
    """A criterion's optional-check failure budget: a count, or a percentage.

    Exactly one of the two shapes is set. A percentage resolves by **floor**
    of the trial's applicable optional-check count — the conservative
    reading — computed in decimal so the resolved allowance never turns on a
    binary-float artefact. A budget larger than the optional set simply
    means all may fail; the shape cannot express an impossible state.
    """

    count: int | None = None
    percent: Decimal | None = None

    def __post_init__(self) -> None:
        if (self.count is None) == (self.percent is None):
            raise ValueError("optional slack is a count or a percentage, exactly one")
        if self.count is not None and self.count < 0:
            raise ValueError(f"optional slack count must be non-negative, got {self.count}")
        if self.percent is not None and self.percent < 0:
            raise ValueError(f"optional slack percentage must be non-negative, got {self.percent}")

    def allowance(self, optional_count: int) -> int:
        """How many of ``optional_count`` applicable optional checks may fail."""
        if self.count is not None:
            return self.count
        assert self.percent is not None
        return int(self.percent * optional_count / 100)

    @property
    def declared(self) -> str:
        """The budget's canonical spelling, as authored.

        Digits for a count (``"2"``), digits plus ``%`` for a percentage
        (``"20%"``) — one spelling per declaration, identical across every
        artefact that states it.
        """
        if self.count is not None:
            return str(self.count)
        assert self.percent is not None
        return f"{self.percent}%"


@dataclass(frozen=True, slots=True)
class BaselineCount:
    """The baseline evidence an empirical criterion is judged against.

    Attributes:
        successes: ``K_b``, the baseline samples that passed the criterion.
        trials: ``n_b``, the baseline run's sample size — every trial counts.
        undecided: The baseline samples on which a judge gave no verdict:
            neither passed nor failed, and counted among neither. Zero for a
            criterion no judge decides.
    """

    successes: int
    trials: int
    undecided: int = 0

    def __post_init__(self) -> None:
        if self.trials <= 0:
            raise ValueError(f"baseline trials must be positive, got {self.trials}")
        if not 0 <= self.successes <= self.trials:
            raise ValueError(
                f"baseline successes must be in 0..{self.trials}, got {self.successes}"
            )
        if not 0 <= self.undecided <= self.trials - self.successes:
            raise ValueError(
                f"baseline undecided must be in 0..{self.trials - self.successes}, "
                f"got {self.undecided}"
            )

    @property
    def rate(self) -> float:
        """The baseline's observed rate ``K_b / n_b``: with undecided
        samples, the rate with those counted as not passed."""
        return self.successes / self.trials


@dataclass(frozen=True, slots=True)
class Criterion:
    """One criterion: a single Bernoulli stream with its own bar.

    A response passes the criterion iff every required postcondition holds
    and no more optional postconditions fail than the declared
    ``optional_slack`` allows (with no slack declared, none may — exactly
    the historical whole-conjunction). Each postcondition names the view it
    judges; the views themselves are declared on the contract and computed
    at most once per response, shared across criteria.

    A criterion is judged by at most one rule, selected by its threshold's
    origin: a declared ``threshold`` (a given requirement) by
    ``compliance/exact-binomial``, a ``baseline`` (the evidence of a measured
    baseline) by ``regression/fisher``. A service judged against both a
    requirement and its baseline carries two criteria over the same
    postconditions, one of each. A **zero-failures** criterion
    (``zero_failures=True``) is decided by no rule at all: it is observational
    (§1.4.5) — PASS iff no trial failed — and carries no threshold, baseline,
    confidence level or design alternative.

    Attributes:
        name: The criterion's stable identifier within its contract.
        postconditions: The checks, evaluated in declaration order.
        threshold: The declared requirement ``p_req`` in ``(0, 1)``, for a
            normative criterion; ``None`` otherwise.
        baseline: The baseline evidence, for an empirical criterion; its
            cutoff is derived at the run's own size.
        confidence: ``1 - alpha``, the confidence level of the verdict.
        design_alternative_rate: For an empirical criterion, the true rate
            at which the test is to reach its target power — reported with
            the design and resolved powers; never a tolerance.
        provenance: Where the threshold comes from, when one is declared.
        optional_slack: The optional-check failure budget. ``None`` (the
            default) is a budget of zero: an optional check must still pass
            — leniency is a second, deliberate declaration.
        zero_failures: Whether the criterion is a zero-failures criterion:
            it must hold on every trial, and no rate is estimated.
    """

    name: str
    postconditions: tuple[Postcondition, ...]
    threshold: float | None = None
    baseline: BaselineCount | None = None
    confidence: float = DEFAULT_CONFIDENCE_LEVEL
    design_alternative_rate: float | None = None
    provenance: ThresholdProvenance = field(default_factory=ThresholdProvenance)
    optional_slack: OptionalSlack | None = None
    zero_failures: bool = False

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("criterion name must be non-empty")
        if not self.postconditions:
            raise ValueError(f"criterion {self.name!r} declares no postconditions")
        if self.zero_failures:
            self._refuse_rate_attributes()
        if self.threshold is not None and self.baseline is not None:
            raise ValueError(
                f"criterion {self.name!r}: a criterion is judged against a requirement or "
                "against a baseline, not both — declare two criteria over the same "
                "postconditions"
            )
        if self.threshold is not None and not 0.0 < self.threshold < 1.0:
            raise ValueError(
                f"criterion {self.name!r}: threshold must be in (0, 1), got {self.threshold}"
            )
        if not 0.0 < self.confidence < 1.0:
            raise ValueError(
                f"criterion {self.name!r}: confidence must be in (0, 1), got {self.confidence}"
            )
        if self.design_alternative_rate is not None:
            if self.baseline is None:
                raise ValueError(
                    f"criterion {self.name!r}: a design alternative rate belongs to a "
                    "criterion judged against a baseline"
                )
            if not 0.0 < self.design_alternative_rate < 1.0:
                raise ValueError(
                    f"criterion {self.name!r}: design alternative rate must be in (0, 1), "
                    f"got {self.design_alternative_rate}"
                )

    def _refuse_rate_attributes(self) -> None:
        """A zero-failures criterion estimates no rate, so nothing that
        parameterises a rate belongs on it."""
        refused = [
            (self.threshold is not None, "threshold — it has no rate to require"),
            (self.baseline is not None, "baseline — it does not regress against one"),
            (
                self.design_alternative_rate is not None,
                "design alternative rate — it has no power to plan",
            ),
            (
                self.confidence != DEFAULT_CONFIDENCE_LEVEL,
                "confidence level — no rule decides it",
            ),
        ]
        for present, what in refused:
            if present:
                raise ValueError(
                    f"criterion {self.name!r}: a zero-failures criterion takes no {what}"
                )

    def rule_under(self, intent: Intent) -> DecisionRule | None:
        """The rule that decides this criterion under a test's intent; ``None``
        when it is characterised only, or decided by observation.

        A requirement's rule is the intent's (§5.7.3); a baseline is decided
        by ``regression/fisher`` under either; a zero-failures criterion by
        no rule.
        """
        if self.threshold is not None:
            return requirement_rule(intent)
        if self.baseline is not None:
            return DecisionRule.REGRESSION_FISHER
        return None

    @property
    def is_judged(self) -> bool:
        """Whether this criterion receives a verdict: it has a bar, or it is
        a zero-failures criterion."""
        return self.zero_failures or self.threshold is not None or self.baseline is not None

    @property
    def alpha(self) -> float:
        """The one-sided level ``1 - confidence``."""
        return alpha_from_confidence(self.confidence)

    def postconditions_for(self, input_index: int) -> tuple[Postcondition, ...]:
        """The postconditions a sample driven by this input is judged against.

        A criterion pools every input into one Bernoulli stream, so its
        ``postconditions`` tuple carries the checks for *all* inputs. A single
        sample is driven by one input and is judged against exactly the checks
        that apply to it — the always-on ones (``applies_to_input is None``)
        and the per-input expectation tagged with this input's index, in
        declaration order. The checks belonging to other inputs are not part
        of this trial at all: they neither run nor appear in its projection.
        """
        return tuple(
            postcondition.for_input(input_index)
            for postcondition in self.postconditions
            if postcondition.applies_to_input is None
            or postcondition.applies_to_input == input_index
        )

    def optional_allowance(self, optional_count: int) -> int:
        """How many of a trial's applicable optional checks may fail.

        Zero without a declared ``optional_slack`` — marking a check
        optional alone weakens nothing (the double opt-in).
        """
        if self.optional_slack is None:
            return 0
        return self.optional_slack.allowance(optional_count)


# The supported percentile levels, in tail order. The latency dimension's
# vocabulary throughout the framework: bounds are declared, evaluated, and
# reported against these labels.
PERCENTILE_LEVELS: Mapping[str, float] = {"p50": 0.50, "p90": 0.90, "p95": 0.95, "p99": 0.99}


@dataclass(frozen=True, slots=True)
class LatencyBound:
    """One asserted latency constraint: a percentile and, when explicit, its ceiling.

    Attributes:
        percentile: One of the supported labels (``p50``/``p90``/``p95``/``p99``).
        threshold_ms: For an explicit requirement, the declared ceiling in
            milliseconds; ``None`` for a baseline-derived constraint, whose
            threshold is derived after the run for the number of successful
            latencies it actually returned (``latency/precedence``).
    """

    percentile: str
    threshold_ms: int | None = None

    def __post_init__(self) -> None:
        if self.percentile not in PERCENTILE_LEVELS:
            supported = ", ".join(PERCENTILE_LEVELS)
            raise ValueError(f"unknown percentile {self.percentile!r} (supported: {supported})")
        if self.threshold_ms is not None and self.threshold_ms <= 0:
            raise ValueError(
                f"{self.percentile}: threshold must be positive, got {self.threshold_ms}"
            )

    @property
    def level(self) -> float:
        """The percentile as a fraction (``0.95`` for ``p95``)."""
        return PERCENTILE_LEVELS[self.percentile]


@dataclass(frozen=True, slots=True)
class LatencyBaseline:
    """The measured baseline a baseline-derived latency bar is judged against.

    Attributes:
        sorted_latencies_ms: The baseline's successful latencies — those of
            the samples that passed every functional criterion — ascending.
        samples: The baseline run's sample size ``N_b``: the sampling the
            design rule compares a test's planned size with, and the
            denominator of the baseline's passing rate.
    """

    sorted_latencies_ms: tuple[float, ...]
    samples: int

    def __post_init__(self) -> None:
        if not self.sorted_latencies_ms:
            raise ValueError("a latency baseline records at least one successful latency")
        if not len(self.sorted_latencies_ms) <= self.samples:
            raise ValueError("a latency baseline cannot have more latencies than samples")
        if list(self.sorted_latencies_ms) != sorted(self.sorted_latencies_ms):
            raise ValueError("baseline latencies must be sorted ascending")

    @property
    def passing_rate(self) -> float:
        """The fraction of the baseline's samples that were successful (§12.5.3)."""
        return len(self.sorted_latencies_ms) / self.samples


@dataclass(frozen=True, slots=True)
class LatencyBar:
    """The contract's latency dimension: one enforced constraint per percentile.

    Latency is conditioned on functional success — only the latencies of
    samples that passed every functional criterion are judged. Each
    constraint is decided by the rule for its threshold source: explicit
    ceilings by ``latency/compliance-exact-binomial``, baseline-derived ones
    by ``latency/precedence``. The latency verdict composes them, and the
    test's verdict composes it with the functional one. Declaring the bar
    is the opt-in: every constraint is enforced.

    Attributes:
        bounds: The asserted constraints, one per percentile, in tail order.
        origin: Where the thresholds come from.
        confidence: ``1 - alpha``, the level every constraint is decided at.
        baseline: The measured baseline, for a baseline-derived bar.
        provenance: Where the declaration comes from (SLA reference, the
            baseline artefact's name, ...).
    """

    bounds: tuple[LatencyBound, ...]
    origin: ThresholdSource = ThresholdSource.EXPLICIT
    confidence: float = DEFAULT_CONFIDENCE_LEVEL
    baseline: LatencyBaseline | None = None
    provenance: ThresholdProvenance = field(default_factory=ThresholdProvenance)

    def __post_init__(self) -> None:
        # Parsed once at the boundary: the origin is a closed set.
        object.__setattr__(self, "origin", ThresholdSource(self.origin))
        if not self.bounds:
            raise ValueError("a latency bar declares at least one bound")
        if not 0.0 < self.confidence < 1.0:
            raise ValueError(f"latency confidence must be in (0, 1), got {self.confidence}")
        labels = [bound.percentile for bound in self.bounds]
        if len(labels) != len(set(labels)):
            raise ValueError("a latency bar asserts each percentile at most once")
        ordered = sorted(self.bounds, key=lambda b: PERCENTILE_LEVELS[b.percentile])
        if list(self.bounds) != ordered:
            raise ValueError("latency bounds must be declared in percentile order")
        explicit = self.origin is ThresholdSource.EXPLICIT
        if explicit != (self.baseline is None):
            raise ValueError("a baseline-derived latency bar, and only one, carries its baseline")
        if any((bound.threshold_ms is None) == explicit for bound in self.bounds):
            raise ValueError(
                "explicit latency bounds declare their ceilings; baseline-derived ones "
                "derive them after the run"
            )
        thresholds = [bound.threshold_ms for bound in self.bounds]
        if explicit and thresholds != sorted(thresholds):  # type: ignore[type-var]
            raise ValueError(
                "latency thresholds must be non-decreasing across percentiles: a "
                "tighter bound on a higher percentile contradicts itself"
            )

    @property
    def alpha(self) -> float:
        """The one-sided level ``1 - confidence``."""
        return alpha_from_confidence(self.confidence)


@dataclass(frozen=True, slots=True)
class ServiceContract(Generic[RequestT]):
    """A stochastic service under test: identity, invocation, and criteria.

    Attributes:
        contract_id: The contract's stable identifier; names run artefacts.
        invoke: The service under test (a :class:`Service`) -- accepts one
            input value (opaque to the engine; the declarative layer splats a
            tuple-valued input as positional arguments before it gets here),
            returns one response. An anticipated bad response is *returned*
            (for the criteria to judge); only genuine defects raise, and a
            raising invocation aborts the run.
        criteria: One or more criteria, each judged independently over the
            same samples.
        views: Named transformations of the response -- the transformation
            stage, declared once and shared: each view is computed at most
            once per response, lazily, by every consumer that names it.
            ``"raw"`` is reserved for the untransformed response and never
            appears here.
        latency: The contract's latency dimension, when one is asserted:
            per-percentile constraints judged over the passing samples'
            durations, composed with the functional criteria into the
            test's verdict.
    """

    contract_id: str
    invoke: Service[RequestT]
    criteria: tuple[Criterion, ...]
    views: Mapping[str, Callable[[str], object]] = field(default_factory=dict)
    latency: LatencyBar | None = None
    pacing_ms: int = 0
    service_name: str = ""
    service_model: str = "unnamed"
    uses_bound_operands: bool = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if not self.contract_id:
            raise ValueError("contract_id must be non-empty")
        if not self.criteria:
            raise ValueError(f"contract {self.contract_id!r} declares no criteria")
        names = [criterion.name for criterion in self.criteria]
        if len(names) != len(set(names)):
            raise ValueError(f"contract {self.contract_id!r} has duplicate criterion names")
        if "raw" in self.views:
            raise ValueError("'raw' is the reserved name of the untransformed response")
        object.__setattr__(
            self,
            "uses_bound_operands",
            any(p.bound_operand for c in self.criteria for p in c.postconditions),
        )
        declared = set(self.views) | {"raw"}
        for criterion in self.criteria:
            for postcondition in criterion.postconditions:
                if postcondition.view not in declared:
                    raise ValueError(
                        f"criterion {criterion.name!r}: postcondition "
                        f"{postcondition.name!r} names undeclared view "
                        f"{postcondition.view!r}"
                    )
        object.__setattr__(self, "views", MappingProxyType(dict(self.views)))

    @property
    def judged_criteria(self) -> tuple[Criterion, ...]:
        """The criteria that carry a bar and therefore receive verdicts."""
        return tuple(c for c in self.criteria if c.is_judged)
