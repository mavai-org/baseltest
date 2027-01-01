"""Read and resolve family baseline records by their declared measurement identity."""

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from baseltest.engine import LatencyBasis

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
    percentiles: tuple[tuple[str, int], ...]
    sorted_passing_latencies_ms: tuple[int, ...]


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


@dataclass(frozen=True, slots=True)
class BaselineResolution:
    """The outcome of looking for a matching baseline.

    Exactly one of ``baseline`` / ``reason`` is meaningful: a match carries
    the stored baseline; a non-match carries the honest reason.
    """

    baseline: StoredBaseline | None = None
    reason: str | None = None
    mismatched_keys: tuple[str, ...] = field(default=())

    @property
    def matched(self) -> bool:
        return self.baseline is not None


def _parse_latency(body: dict[str, Any] | None) -> StoredLatency | None:
    if body is None:
        return None
    percentiles = tuple(
        (key, int(value))
        for key, value in body.items()
        if key.startswith("p") and key.endswith("Ms")
    )
    vector = tuple(int(v) for v in body.get("sortedPassingLatenciesMs", []))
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
    data = load_baseline_document(path)
    return _stored_baseline(path, data)


def load_baseline_document(path: Path) -> dict[str, Any]:
    """Read one snapshot and verify the fingerprint of those exact bytes."""
    text = path.read_bytes().decode("utf-8")
    try:
        data = YAML(typ="safe").load(text)
    except YAMLError as error:
        raise ValueError(f"{path.name}: malformed YAML") from error
    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: expected a baseline mapping")
    schema = data.get("schemaVersion")
    if schema != SCHEMA_VERSION:
        # The whole migration experience is this sentence: what was found,
        # what is expected, and the verb that regenerates the artefact.
        raise ValueError(
            f"{path.name}: schema {schema!r} is not {SCHEMA_VERSION!r}. "
            "Baselines written by an earlier baseltest are not read: re-run "
            "`basel measure` against this contract to regenerate it."
        )
    _verify_fingerprint(path, text, data)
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
        decision_judge_identity=data.get("decisionJudgeIdentity", {}),
        latency=_parse_latency(data.get("latency")),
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
) -> BaselineResolution:
    """Find the baseline matching what this run would measure.

    Matching is strict identity over the tuple (contract, service, inputs,
    covariate profile). Try the conventional filename first, then search YAML
    files recursively and compare their declared identity. For a near match
    the resolution names the differing covariates.

    The covariate profile is compared as stated, rather than reconstructed
    by subtracting volatile keys from provenance: identity and provenance
    are separate fields in the artefact, so they no longer have to be
    separated again on the way back in.
    """
    hint = baseline_dir / baseline_filename_for(contract_id, service_name, inputs_identity)
    paths = sorted(
        p for p in baseline_dir.rglob("*") if p.suffix.lower() in {".yml", ".yaml"} and p != hint
    )
    nearest = BaselineResolution(reason=f"no baseline found (expected {hint.as_posix()})")
    for path in [hint, *paths]:
        if not path.is_file():
            continue
        try:
            stored = read_baseline(path)
        except (ValueError, OSError, KeyError, TypeError, AttributeError) as error:
            if path == hint:
                nearest = BaselineResolution(reason=f"baseline {path.name} is unreadable: {error}")
            continue
        if (stored.contract_id, stored.service_name, stored.inputs_identity) != (
            contract_id,
            service_name,
            inputs_identity,
        ):
            if path == hint:
                nearest = BaselineResolution(
                    reason=f"baseline {path.name} records a different contract, service or inputs"
                )
            continue
        theirs = stored.covariate_profile
        if theirs == covariate_profile:
            if decision_judges and (
                stored.decision_judge_identity != decision_judges
                or any(row["state"] != "verified" for row in decision_judges.values())
            ):
                nearest = BaselineResolution(
                    reason="decision judge binding changed or is unverified; remeasure"
                )
                continue
            return BaselineResolution(baseline=stored)
        differing = tuple(
            sorted(
                k
                for k in theirs.keys() | covariate_profile.keys()
                if theirs.get(k) != covariate_profile.get(k)
            )
        )
        if not nearest.mismatched_keys or len(differing) < len(nearest.mismatched_keys):
            nearest = BaselineResolution(
                reason=(
                    f"baseline {path.name} was measured under a different configuration "
                    f"(differing: {', '.join(differing)})"
                ),
                mismatched_keys=differing,
            )
    return nearest
