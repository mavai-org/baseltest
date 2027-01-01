"""Read and resolve family baseline records by their declared measurement identity."""

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from baseltest.engine import LatencyBasis

from ._bindings import VERSION, validate_record
from .writer import FINGERPRINT_KEY, SCHEMA_VERSION, baseline_filename_for


@dataclass(frozen=True, slots=True)
class StoredCriterion:
    """One criterion's recorded evidence, as read back from the artefact."""

    successes: int
    trials: int
    # Trials on which a judge gave no verdict: neither passes nor failures.
    undecided: int = 0


@dataclass(frozen=True, slots=True)
class StoredLatency:
    """The artefact's latency block, read back for bound derivation.

    The sorted vector is the payload a later test derives its bound from;
    the percentiles are the measurement run's descriptive summary.
    """

    basis: LatencyBasis
    contributing_samples: int
    total_samples: int
    percentiles: tuple[tuple[str, float], ...]
    sorted_passing_latencies_ms: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class StoredBaseline:
    """The artefact's content, read back for resolution and judgement."""

    path: Path
    contract_id: str
    service_name: str
    sample_count: int
    inputs_identity: str
    generated_at: str
    covariate_profile: dict[str, str]
    factor_record: dict[str, str]
    criteria: dict[str, StoredCriterion]
    latency: StoredLatency | None = None
    decision_judge_identity: dict[str, dict[str, str]] = field(default_factory=dict)
    judge_bindings: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class BaselineResolution:
    """The outcome of looking for a matching baseline.

    Exactly one of ``baseline`` / ``reason`` is meaningful: a match carries
    the stored baseline; a non-match carries the honest reason.
    """

    baseline: StoredBaseline | None = None
    reason: str | None = None
    mismatched_keys: tuple[str, ...] = field(default=())
    diagnostics: tuple[str, ...] = ()

    @property
    def matched(self) -> bool:
        return self.baseline is not None


def _parse_latency(body: dict[str, Any] | None, *, legacy: bool) -> StoredLatency | None:
    if body is None:
        return None
    percentiles = tuple(
        (key, int(value) if legacy else value)
        for key, value in body.items()
        if (key.startswith("p") and key.endswith("Ms") and (legacy or key[1:-2].isdigit()))
    )
    vector = tuple(int(v) if legacy else v for v in body.get("sortedPassingLatenciesMs", []))
    return StoredLatency(
        basis=LatencyBasis(body["basis"]),
        contributing_samples=int(body["contributingSamples"]),
        total_samples=int(body["totalSamples"]),
        percentiles=percentiles,
        sorted_passing_latencies_ms=vector,
    )


def read_baseline(path: Path) -> StoredBaseline:
    """Read one artefact back.

    Raises:
        ValueError: The file is not a readable baseline artefact (unknown
            schema generation, malformed emission).
        OSError: The file cannot be read.
    """
    return _read_snapshot(path, path.read_bytes())


def _read_snapshot(path: Path, raw: bytes) -> StoredBaseline:
    try:
        return _stored_baseline(path, _parse_document(path, raw))
    except (KeyError, TypeError, AttributeError, OverflowError, RecursionError) as error:
        raise ValueError(f"{path.name}: invalid-record") from error


def load_baseline_document(path: Path) -> dict[str, Any]:
    """Read one snapshot and verify the fingerprint of those exact bytes."""
    return _parse_document(path, path.read_bytes())


def _parse_document(path: Path, raw: bytes) -> dict[str, Any]:
    text = raw.decode("utf-8")
    try:
        data = YAML(typ="safe").load(text)
    except (YAMLError, RecursionError) as error:
        raise ValueError(f"{path.name}: invalid-yaml: malformed YAML") from error
    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: expected a baseline mapping")
    schema = data.get("schemaVersion")
    if not isinstance(schema, str):
        raise ValueError(f"{path.name}: invalid-record")
    if schema == VERSION:
        try:
            validate_record(data)
        except ValueError as error:
            raise ValueError(f"{path.name}: {error}") from error
        lines = raw.splitlines(keepends=True)
        body = [line for line in lines if not line.startswith(b"contentFingerprint:")]
        if len(lines) != len(body) + 1 or data[FINGERPRINT_KEY] != (
            "sha256:" + hashlib.sha256(b"".join(body)).hexdigest()
        ):
            raise ValueError(f"{path.name}: integrity: contentFingerprint mismatch")
    elif schema == SCHEMA_VERSION:
        _verify_fingerprint(path, text, data)
    else:
        code = "remeasure" if schema == "punit-baseline-3" else "unsupported-envelope"
        raise ValueError(
            f"{path.name}: {code}: schema {schema!r} is neither {SCHEMA_VERSION!r} nor "
            f"{VERSION!r}. Re-run `basel measure` against this contract to regenerate it."
        )
    return data


def _stored_baseline(path: Path, data: dict[str, Any]) -> StoredBaseline:
    criteria: dict[str, StoredCriterion] = {}
    for name, body in data.get("criteria", {}).items():
        criteria[name] = StoredCriterion(
            successes=int(body["successes"]),
            trials=int(body["trials"]),
            undecided=int(body.get("undecided", 0)),
        )
    execution = data.get("execution", {})
    return StoredBaseline(
        path=path,
        contract_id=str(data["serviceContractId"]),
        service_name=str(data["serviceName"]),
        sample_count=int(execution["samplesExecuted"]),
        inputs_identity=str(data["inputsIdentity"]),
        generated_at=str(data.get("generatedAt", "")),
        covariate_profile={str(k): str(v) for k, v in data.get("covariateProfile", {}).items()},
        factor_record={str(k): str(v) for k, v in data.get("factorRecord", {}).items()},
        criteria=criteria,
        judge_bindings=data["judgeBindings"] if data["schemaVersion"] == VERSION else None,
        decision_judge_identity=data.get("decisionJudgeIdentity", {}),
        latency=_parse_latency(data.get("latency"), legacy=data["schemaVersion"] == SCHEMA_VERSION),
    )


def _verify_fingerprint(path: Path, text: str, data: dict[str, object]) -> None:
    """Refuse a record whose content does not match its stated fingerprint.

    The fingerprint covers the document with its own line absent, which is
    independent of where the writer placed it.
    """
    stated = data.get(FINGERPRINT_KEY)
    if not stated:
        raise ValueError(f"{path.name}: no {FINGERPRINT_KEY} — the record cannot be trusted")
    key = re.compile(r"""^(?:contentFingerprint|"contentFingerprint"|'contentFingerprint')\s*:""")
    body = "".join(line for line in text.splitlines(keepends=True) if not key.match(line))
    actual = "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()
    if actual != stated:
        raise ValueError(
            f"{path.name}: {FINGERPRINT_KEY} does not match the record's content "
            "— the file has been edited or truncated since it was written"
        )


def resolve_baseline(
    baseline_dir: Path,
    contract_id: str,
    service_name: str,
    inputs_identity: str,
    covariate_profile: dict[str, str],
    decision_judges: dict[str, dict[str, str]] | None = None,
    *,
    judge_bindings: dict[str, Any] | None = None,
) -> BaselineResolution:
    """Find the baseline matching what this run would measure.

    A file is an explicit lookup with no fallback. Pass the active
    judge_bindings (including an empty sites array) for contract-aware
    reuse. Without assignment information only historical v1 lookup is possible.

    Matching is strict identity over the tuple (contract, service, inputs,
    covariate profile). Try the conventional filename first, then search YAML
    files recursively and compare their declared identity. For a near match
    the resolution names the differing covariates.

    The covariate profile is compared as stated, rather than reconstructed
    by subtracting volatile keys from provenance: identity and provenance
    are separate fields in the artefact, so they no longer have to be
    separated again on the way back in.
    """
    explicit = baseline_dir.is_file()
    hint = (
        baseline_dir
        if explicit
        else baseline_dir / baseline_filename_for(contract_id, service_name, inputs_identity)
    )
    paths = (
        []
        if explicit
        else sorted(
            p
            for p in baseline_dir.rglob("*")
            if p.suffix.lower() in {".yml", ".yaml"} and p != hint
        )
    )
    diagnostics: list[str] = []
    nearest: tuple[str, ...] = ()
    unreadable = None
    for path in [hint, *paths]:
        if not path.is_file():
            continue
        raw = b""
        try:
            raw = path.read_bytes()
            stored = _read_snapshot(path, raw)
        except (ValueError, OSError) as error:
            message = f"baseline {path.name} is unreadable: {error}"
            if path == hint or _relevant(raw, contract_id):
                diagnostics.append(message)
            elif not unreadable:
                unreadable = message
            continue
        if stored.contract_id != contract_id and path != hint:
            continue
        theirs = stored.covariate_profile
        differing = tuple(
            sorted(
                k
                for k in theirs.keys() | covariate_profile.keys()
                if theirs.get(k) != covariate_profile.get(k)
            )
        )
        reason = _ineligible(
            stored,
            contract_id,
            service_name,
            inputs_identity,
            judge_bindings,
            differing,
            decision_judges,
        )
        if reason is None:
            return BaselineResolution(baseline=stored, diagnostics=tuple(diagnostics))
        diagnostics.append(f"baseline {path.name}: {reason}")
        if differing and (not nearest or len(differing) < len(nearest)):
            nearest = differing
    if not diagnostics and unreadable:
        diagnostics.append(unreadable)
    return BaselineResolution(
        reason="; ".join(diagnostics) or f"no baseline found (expected {hint.as_posix()})",
        diagnostics=tuple(diagnostics),
        mismatched_keys=nearest,
    )


def _relevant(raw: bytes, contract_id: str) -> bool:
    """Recover the declared contract of an invalid non-hint from the same snapshot."""
    try:
        header = YAML(typ="safe").load(raw.decode("utf-8"))
    except (
        YAMLError,
        ValueError,
        RecursionError,
        OverflowError,
        TypeError,
        KeyError,
        AttributeError,
    ):
        return False
    return (
        isinstance(header, dict)
        and header.get("serviceContractId", header.get("useCaseId")) == contract_id
    )


def _ineligible(
    stored: StoredBaseline,
    contract_id: str,
    service_name: str,
    inputs_identity: str,
    bindings: dict[str, Any] | None,
    differing: tuple[str, ...],
    decision_judges: dict[str, dict[str, str]] | None,
) -> str | None:
    recorded = stored.judge_bindings
    if recorded is None and bindings is not None:
        return "remeasure: legacy baseline lacks judge assignments"
    if recorded is not None and "sites" not in recorded:
        return f"descriptive-only: {recorded['ineligibleReason']}"
    if (stored.contract_id, stored.service_name, stored.inputs_identity) != (
        contract_id,
        service_name,
        inputs_identity,
    ):
        return "identity-mismatch: different contract, service or inputs"
    if bindings is not None and "sites" not in bindings:
        return f"descriptive-only: {bindings.get('ineligibleReason', 'unresolved-declaration')}"
    if recorded != bindings:
        reason = "binding-mismatch"
    elif differing:
        reason = "assessment-mismatch"
    else:
        active = decision_judges or {}
        measured = stored.decision_judge_identity
        if recorded is not None or active:
            if not isinstance(measured, dict) or any(
                not isinstance(row, dict) or row.get("state") != "verified"
                for row in (*active.values(), *measured.values())
            ):
                return "unresolved: decision judge binding unverified; remeasure"
            if measured != active:
                return "revision-mismatch: decision judge binding changed; remeasure"
        return None
    if differing:
        reason += f": different configuration (differing: {', '.join(differing)})"
    return reason
