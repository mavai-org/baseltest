"""Comparison semantics adapted from the mavai-R decision comparison oracle (Apache-2.0)."""

import json
from collections import Counter
from hashlib import sha256
from typing import Any


class ComparisonRefusedError(ValueError):
    def __init__(self, reason: str, field: str) -> None:
        super().__init__(reason, field)
        self.reason = reason
        self.field = field


def require(condition: bool, reason: str, field: str) -> None:
    if not condition:
        raise ComparisonRefusedError(reason, field)


def fingerprint(data: bytes) -> str:
    return "sha256:" + sha256(data).hexdigest()


def identity(baseline: dict[str, Any]) -> dict[str, Any]:
    return {
        key: baseline[key]
        for key in ("serviceContractId", "serviceName", "inputsIdentity", "covariateProfile")
    }


def same_fields(actual: dict[str, Any], expected: dict[str, Any], prefix: str, reason: str) -> None:
    for key in sorted(actual.keys() | expected.keys()):
        field = prefix + "." + key
        require(key in actual and key in expected, reason, field)
        if isinstance(actual[key], dict) and isinstance(expected[key], dict):
            same_fields(actual[key], expected[key], field, reason)
        else:
            require(actual[key] == expected[key], reason, field)


def check_policy_profile(manifest: dict[str, Any]) -> None:
    policy = manifest["design"]["policy"]
    profile = manifest["identity"]["covariateProfile"]
    # These factors participate in ordinary baseline identity as strings.
    # Compare their resolved values to the independently recorded run policy.
    retry = json.dumps(
        {"attempts": policy["retry"]["attempts"], "delay-ms": policy["retry"]["delayMs"]},
        sort_keys=True,
        separators=(",", ":"),
    )
    for field, value in (
        ("deadline-ms", str(policy["deadlineMs"])),
        ("pacing-ms", str(policy["pacingMs"])),
        ("retry", retry),
    ):
        require(
            profile.get(field) == value,
            "policy-profile-mismatch",
            "identity.covariateProfile." + field,
        )


def keys_for(design: dict[str, Any]) -> list[tuple[str, int]]:
    # Occurrence identifiers are ASCII. Sort only for stable report output.
    return [
        (key, n)
        for key in sorted(design["occurrences"])
        for n in range(1, design["policy"]["repetitions"] + 1)
    ]


def check_baseline(manifest: dict[str, Any], side: str, baseline: dict[str, Any]) -> dict[str, int]:
    shared = manifest["identity"]
    profile = shared["covariateProfile"]
    require(not (profile.keys() & manifest[side].keys()), "reserved-profile-key", "identity")
    expected = {**shared, "covariateProfile": {**profile, **manifest[side]}}
    same_fields(identity(baseline), expected, side, "identity-mismatch")
    criterion = manifest["criterion"]
    require(criterion in baseline["criteria"], "missing-criterion", side + ".criteria")
    measured = baseline["criteria"][criterion]
    execution = baseline["execution"]
    design = manifest["design"]
    planned = len(design["occurrences"]) * design["policy"]["repetitions"]
    require(
        execution["terminationReason"] == "COMPLETED"
        and execution["samplesPlanned"] == execution["samplesExecuted"] == planned,
        "incomplete-measurement",
        side + ".execution",
    )
    require(
        measured["trials"] == planned
        and 0 <= measured["successes"] <= planned
        and measured.get("undecided", 0) == 0,
        "baseline-counts",
        side + ".criteria",
    )
    failures = sum(f["count"] for f in measured.get("failureDistribution", []))
    require(
        failures + measured["successes"] == planned,
        "baseline-counts",
        side + ".criteria.failureDistribution",
    )
    if measured["mode"] == "inferential":
        require(
            measured.get("observedPassRate") == measured["successes"] / planned,
            "baseline-counts",
            side + ".criteria.observedPassRate",
        )
    return {"attempted": planned, "correct": measured["successes"]}


def index_evidence(
    manifest: dict[str, Any], side: str, evidence: dict[str, Any], baseline: dict[str, Any]
) -> dict[tuple[str, int], Any]:
    require(
        evidence["baseline"] == baseline["contentFingerprint"],
        "evidence-baseline-mismatch",
        side + ".baseline",
    )
    require(
        evidence["criterion"] == manifest["criterion"], "criterion-mismatch", side + ".criterion"
    )
    require(
        evidence["resolvedRevision"] == manifest[side]["model"],
        "unverified-revision",
        side + ".resolvedRevision",
    )
    observed = dict(evidence["design"])
    observed["occurrences"] = sorted(observed["occurrences"])
    expected = dict(manifest["design"])
    expected["occurrences"] = sorted(expected["occurrences"])
    same_fields(observed, expected, side + ".design", "design-mismatch")
    occurrences = set(expected["occurrences"])
    repetitions = expected["policy"]["repetitions"]
    indexed = {}
    for row in evidence["rows"]:
        key = row["occurrence"], row["repetition"]
        require(key not in indexed, "duplicate-occurrence", side + ".rows")
        require(
            key[0] in occurrences and 1 <= key[1] <= repetitions,
            "incomplete-pairing",
            side + ".rows",
        )
        require(
            row["attempts"] <= expected["policy"]["retry"]["attempts"],
            "attempt-limit",
            side + ".rows.attempts",
        )
        require(
            row["costMicrousd"] is None or evidence["pricing"] is not None,
            "missing-price-basis",
            side + ".pricing",
        )
        indexed[key] = row
    require(len(indexed) == len(occurrences) * repetitions, "incomplete-pairing", side + ".rows")
    return indexed


def summary(rows: list[dict[str, Any]], pricing: dict[str, Any] | None) -> dict[str, Any]:
    outcomes = [r["outcome"] for r in rows]
    causes = Counter(o["cause"] for o in outcomes if o["status"] == "delivery-failed")
    costs = [r["costMicrousd"] for r in rows if r["costMicrousd"] is not None]
    usages = [r["usage"] for r in rows if r["usage"] is not None]
    return dict(
        attempted=len(rows),
        correct=sum(o["passed"] for o in outcomes),
        delivered=len(rows) - sum(causes.values()),
        deliveryFailures=dict(causes),
        ties=sum(o["status"] == "tie" for o in outcomes),
        abstentions=sum(o["status"] == "abstained" for o in outcomes),
        providerAttempts=sum(r["attempts"] for r in rows),
        totalElapsedMs=sum(r["elapsedMs"] for r in rows),
        usageCoverage=len(usages),
        knownUsage={k: sum(u[k] for u in usages) for k in ("inputTokens", "outputTokens")},
        costCoverage=len(costs),
        totalCostMicrousd=sum(costs) if len(costs) == len(rows) else None,
        pricing=pricing,
    )


def compare(
    manifest: dict[str, Any],
    baselines: dict[str, Any],
    evidence: dict[str, Any],
    sources: dict[str, Any],
) -> dict[str, Any]:
    """Schema checks and baseline integrity checks precede this operation."""
    header = {"schemaVersion": "mavai-decision-comparison-1", "sources": sources}
    try:
        require(
            manifest["incumbentBaseline"] == baselines["incumbent"]["contentFingerprint"],
            "incumbent-baseline-mismatch",
            "incumbentBaseline",
        )
        check_policy_profile(manifest)
        sides = ("incumbent", "candidate")
        totals = {s: check_baseline(manifest, s, baselines[s]) for s in sides}
        require(
            baselines["candidate"]["confidenceLevel"] == baselines["incumbent"]["confidenceLevel"],
            "confidence-mismatch",
            "candidate.confidenceLevel",
        )
        indexes = {}
        summaries = {}
        for side in sides:
            if evidence[side] is None:
                continue
            indexes[side] = index_evidence(manifest, side, evidence[side], baselines[side])
            sums = summary(list(indexes[side].values()), evidence[side]["pricing"])
            summaries[side] = sums
            require(
                all(sums[k] == v for k, v in totals[side].items()),
                "marginal-mismatch",
                side + ".rows",
            )
            criterion = baselines[side]["criteria"][manifest["criterion"]]
            causes: Counter[str] = Counter()
            for failure in criterion.get("failureDistribution", []):
                if failure.get("kind") == "delivery":
                    causes[failure["condition"]] += failure["count"]
            require(causes == sums["deliveryFailures"], "delivery-mismatch", side + ".rows")
        transition = {
            key: {s: manifest[s][key] for s in sides}
            for key in ("provider", "model", "endpoint")
            if manifest["incumbent"][key] != manifest["candidate"][key]
        }
        if len(indexes) < 2:
            return dict(
                header,
                status="aggregate-only",
                reason="occurrence-evidence-unavailable",
                transition=transition,
                **totals,
            )
        pairs = []
        cells = {
            (True, True): "bothCorrect",
            (True, False): "incumbentOnly",
            (False, True): "candidateOnly",
            (False, False): "neitherCorrect",
        }
        counts = dict.fromkeys(cells.values(), 0)
        for key in keys_for(manifest["design"]):
            outcomes = {s: indexes[s][key]["outcome"] for s in sides}
            counts[cells[tuple(outcomes[s]["passed"] for s in sides)]] += 1
            pairs.append(dict(occurrence=key[0], repetition=key[1], **outcomes))
        return dict(
            header,
            status="paired-descriptive",
            rows=pairs,
            counts=counts,
            transition=transition,
            **summaries,
        )
    except ComparisonRefusedError as exc:
        return dict(header, status="refused", reason=exc.reason, field=exc.field)
