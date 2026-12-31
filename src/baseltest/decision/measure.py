"""Opt-in held-out measurement using the ordinary declarative sampling and baseline writer."""

import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

from baseltest.baseline.reader import load_baseline_document
from baseltest.declarative import run
from baseltest.declarative._instantiate._assessment import assessment_profile
from baseltest.declarative._runner._load import load_for_run
from baseltest.declarative._services._decision_model import require_pinned_revision
from baseltest.engine import inputs_fingerprint

from . import validate
from ._comparison import check_baseline, check_policy_profile

_TRIPLE = ("provider", "model", "endpoint")


def measure_occurrences(
    contract: Path,
    destination: Path,
    *,
    criterion: str,
    occurrence_ids: list[str],
    gold_value: str,
    revision: str,
    repetitions: int = 1,
    candidate_manifest: Path | None = None,
    incumbent_baseline: Path | None = None,
) -> tuple[Path, Path]:
    """Capture one fixed, complete design. The caller supplies its immutable model revision."""
    loaded = load_for_run(contract)
    decl = loaded.declaration
    service = loaded.services[decl.service]
    if service.type.name != "decision-model" or criterion not in {c.name for c in decl.criteria}:
        raise ValueError("expected a declared decision-model criterion")
    profile = assessment_profile(
        decl, loaded.services, service.type.provenance(service.configuration)
    )
    if "mavai:assessment/1" not in profile:
        raise ValueError("comparison requires an input-bound assessment fingerprint")
    require_pinned_revision(service.configuration, revision)
    if revision != profile["model"] or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}", revision
    ):
        raise ValueError("expected pinned model revision")
    if len(occurrence_ids) != len(decl.inputs) or len(set(occurrence_ids)) != len(occurrence_ids):
        raise ValueError("supply a unique identifier for each declared occurrence")
    if (
        type(repetitions) is not int
        or repetitions < 1
        or any(
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}", key) for key in occurrence_ids
        )
    ):
        raise ValueError("invalid occurrence identifier or repetitions")
    inputs = YAML(typ="safe").load(contract)["inputs"]
    slots = sorted(
        [key, item["input"], item["values"][gold_value]]
        for key, item in zip(occurrence_ids, inputs, strict=True)
    )
    digest = hashlib.sha256(json.dumps(slots, ensure_ascii=False).encode()).hexdigest()
    retry = json.loads(profile["retry"])
    design = {
        "corpusRevision": digest,
        "occurrences": sorted(occurrence_ids),
        "responseFormat": "mavai-decision-response/1",
        "retention": "outcomes-only",
        "policy": {
            "deadlineMs": int(profile["deadline-ms"]),
            "pacingMs": int(profile["pacing-ms"]),
            "retry": {"attempts": retry["attempts"], "delayMs": retry["delay-ms"]},
            "termination": "fixed-complete",
            "sampling": "each-occurrence",
            "repetitions": repetitions,
        },
    }
    if (candidate_manifest is None) != (incumbent_baseline is None):
        raise ValueError("candidate measurements require the manifest and its incumbent baseline")
    if candidate_manifest and incumbent_baseline:
        manifest = json.loads(candidate_manifest.read_bytes())
        validate(manifest, "mavai-decision-comparison-manifest-1")
        baseline_record = load_baseline_document(incumbent_baseline)
        validate(baseline_record, "mavai-baseline-1")
        if baseline_record["contentFingerprint"] != manifest["incumbentBaseline"]:
            raise ValueError("incumbent baseline differs from frozen comparison manifest")
        check_policy_profile(manifest)
        check_baseline(manifest, "incumbent", baseline_record)
        identity = {
            "serviceContractId": decl.contract,
            "serviceName": decl.service,
            "inputsIdentity": inputs_fingerprint(decl.inputs),
            "covariateProfile": {k: v for k, v in profile.items() if k not in _TRIPLE},
        }
        if (
            design != manifest["design"]
            or criterion != manifest["criterion"]
            or identity != manifest["identity"]
            or manifest["candidate"] != {k: profile[k] for k in _TRIPLE}
        ):
            raise ValueError("candidate declaration differs from frozen comparison manifest")
    destination.mkdir(parents=True, exist_ok=False)
    result = run(
        contract,
        mode="measure",
        samples=len(slots) * repetitions,
        baseline_dir=destination,
        emit=False,
        loaded=loaded,
    )
    (baseline,) = destination.glob("*.yaml")
    data = YAML(typ="safe").load(baseline)
    question = next(iter(service.configuration["questions"]))
    visits: Counter[str] = Counter()
    rows = []
    for sample in result.samples:
        key = occurrence_ids[sample.input_index]
        visits[key] += 1
        outcome: dict[str, Any]
        if sample.delivery_cause is not None:
            outcome = {
                "status": "delivery-failed",
                "passed": False,
                "cause": sample.delivery_cause.value,
            }
        else:
            status = json.loads(sample.content)["answers"][question]["status"]
            outcome = {"status": status, "passed": dict(sample.criterion_passes)[criterion]}
        usage = None
        if sample.input_tokens is not None and sample.output_tokens is not None:
            usage = {"inputTokens": sample.input_tokens, "outputTokens": sample.output_tokens}
        rows.append(
            {
                "occurrence": key,
                "repetition": visits[key],
                "outcome": outcome,
                "elapsedMs": sample.execution_time_ms,
                "attempts": sample.attempts,
                "usage": usage,
                "costMicrousd": None,
            }
        )
    evidence = {
        "schemaVersion": "mavai-decision-occurrences-1",
        "baseline": data["contentFingerprint"],
        "criterion": criterion,
        "design": design,
        "resolvedRevision": revision,
        "pricing": None,
        "rows": rows,
    }
    validate(evidence, "mavai-decision-occurrences-1")
    path = destination / "evidence.json"
    path.write_text(json.dumps(evidence, indent=2) + "\n")
    return baseline, path
