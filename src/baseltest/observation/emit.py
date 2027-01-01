"""Deterministic emission of a run observation's YAML blocks.

The ``execution`` / ``statistics`` / ``cost`` / gated ``latency`` /
``resultProjection`` blocks a descriptive artefact carries for one
configuration's run — everything downstream of the ``factors:`` block,
rendered at a caller-chosen indent so the explore and optimize writers can
each embed it in their own schema.
"""

import hashlib
import json

from baseltest.engine.artefact import latency_lines, quote
from baseltest.engine.naming import bounded_excerpt, bounded_key
from baseltest.engine.run.choice_evidence import flow, token_rows

from .record import RunObservation


def input_lines(inputs: tuple[str, ...], indent: str = "") -> list[str]:
    """The ``inputs`` block: what each input the run drove presents as.

    A document-level block rather than part of the observation, because an
    optimize document embeds many observations and they all drove the same
    inputs — stating them per iteration would repeat one fact as many times
    as the search ran.

    Correlates by index with the ``inputIndex`` a failure entry carries, so
    a consumer that reads failure entries needs nothing new to read this.
    """
    if not inputs:
        return []
    # One JSON object per line — a YAML flow mapping to any parser, and a
    # single scalar line to this package's own baseline reader, whose
    # grammar reads a list item with json.loads. The standings block states
    # its rows the same way, for the same reason.
    lines = [f"{indent}inputs:"]
    for index, excerpt in enumerate(inputs):
        entry = json.dumps({"inputIndex": index, "inputExcerpt": excerpt}, ensure_ascii=False)
        lines.append(f"{indent}  - {entry}")
    return lines


def observation_lines(record: RunObservation, indent: str = "") -> list[str]:
    """One configuration's descriptive observation blocks, shared by the
    experiment emitters: execution, statistics, cost, the gated latency
    block, and the result projection — everything downstream of the
    factors, rendered deterministically at the given indent."""
    lines = [
        f"{indent}execution:",
        f"{indent}  samplesPlanned: {record.samples_planned}",
        f"{indent}  samplesExecuted: {record.samples_executed}",
        f'{indent}  terminationReason: "COMPLETED"',
        f"{indent}statistics:",
        f"{indent}  observed: {record.observed_rate:.6f}",
        f"{indent}  successes: {record.successes}",
        # Trials a judge left undecided are neither successes nor failures.
        f"{indent}  failures: {record.samples_executed - record.successes - record.undecided}",
    ]
    if record.failure_distribution:
        lines.append(f"{indent}  failureDistribution:")
        for entry in record.failure_distribution:
            lines.append(f"{indent}    - condition: {quote(entry.condition)}")
            if entry.kind is not None:
                lines.append(f"{indent}      kind: {quote(str(entry.kind))}")
            if entry.input_index is not None:
                lines.append(f"{indent}      inputIndex: {entry.input_index}")
            if entry.input_excerpt is not None:
                lines.append(f"{indent}      inputExcerpt: {quote(entry.input_excerpt)}")
            lines.append(f"{indent}      count: {entry.count}")
    lines.append(f"{indent}  criteria:")
    for name, statistics in record.criteria.items():
        lines.extend(
            [
                f"{indent}    {quote(bounded_key(name))}:",
                f"{indent}      observedPassRate: {statistics.observed_rate:.6f}",
                f"{indent}      pass: {statistics.passes}",
                f"{indent}      fail: {statistics.fails}",
                f"{indent}      inconclusive: 0",
            ]
        )
        if statistics.undecided:
            lines.append(f"{indent}      undecided: {statistics.undecided}")
        if statistics.failure_distribution:
            lines.append(f"{indent}      failureDistribution:")
            for entry in statistics.failure_distribution:
                lines.append(f"{indent}        - condition: {quote(entry.condition)}")
                if entry.input_index is not None:
                    lines.append(f"{indent}          inputIndex: {entry.input_index}")
                lines.append(f"{indent}          count: {entry.count}")
        if statistics.choice_checks:
            lines.append(f"{indent}      judgeEvidence:")
            lines.extend(
                f"{indent}        - {flow(check.group())}" for check in statistics.choice_checks
            )
        if statistics.standings:
            # The binding standings block (amendment 2026-07-28): counts
            # and the observed fraction only, the optional flag stated on
            # every row, the declared slack verbatim and only when declared.
            lines.append(f"{indent}      standings:")
            if statistics.optional_slack is not None:
                lines.append(f"{indent}        optionalSlack: {quote(statistics.optional_slack)}")
            lines.append(f"{indent}        rows:")
            for row in statistics.standings:
                lines.extend(
                    [
                        f"{indent}          - inputIndex: {row.input_index}",
                        f"{indent}            check: {quote(bounded_key(row.postcondition))}",
                        # Who stated the check (amendment 2026-08-10). Stated
                        # on every row rather than only the input ones: a
                        # consumer reading absence as "criterion" is reading a
                        # default, and a default is worth less than a fact
                        # when the two kinds sit in one list.
                        f"{indent}            provenance: {quote(row.provenance)}",
                        f"{indent}            optional: {'true' if row.optional else 'false'}",
                        f"{indent}            passed: {row.passed}",
                        f"{indent}            failed: {row.failed}",
                        f"{indent}            skipped: {row.skipped}",
                        f"{indent}            observedFraction: {row.observed_fraction:.6f}",
                    ]
                )
                # On a judged check, the trials its judge left undecided, by
                # cause; stated only when there are any.
                if row.cannot_judge:
                    lines.append(f"{indent}            cannotJudge: {row.cannot_judge}")
                if row.judge_undelivered:
                    lines.append(f"{indent}            judgeUndelivered: {row.judge_undelivered}")
                # The check's stated structure and obtained-value exemplars
                # (structured-row amendment): content in values only.
                if row.path is not None:
                    lines.append(f"{indent}            path: {quote(bounded_excerpt(row.path))}")
                if row.form is not None:
                    lines.append(f"{indent}            form: {quote(bounded_excerpt(row.form))}")
                if row.expected is not None:
                    lines.append(
                        f"{indent}            expected: {quote(bounded_excerpt(row.expected))}"
                    )
                if row.observed:
                    lines.append(f"{indent}            observed:")
                    for exemplar in row.observed:
                        lines.extend(
                            [
                                f"{indent}              - excerpt: {quote(exemplar.excerpt)}",
                                f"{indent}                count: {exemplar.count}",
                                f"{indent}                held: "
                                + ("true" if exemplar.held else "false"),
                            ]
                        )
                if row.elided:
                    lines.append(f"{indent}            elided: {row.elided}")
    average = (
        round(record.total_time_ms / record.samples_executed) if record.samples_executed else 0
    )
    lines.extend(
        [
            f"{indent}cost:",
            f"{indent}  totalTimeMs: {record.total_time_ms}",
            f"{indent}  avgTimePerSampleMs: {average}",
        ]
    )
    checks = [check for c in record.criteria.values() for check in c.choice_checks]
    if checks:
        lines.append(
            f"{indent}  tokens: "
            + flow(
                token_rows(checks, record.service_name, record.service_model, record.total_tokens)
            )
        )
    if record.total_tokens > 0:
        # Stated only when a reply carried usage: token-less runs keep
        # their existing cost shape (the fields are informational).
        avg_tokens = (
            round(record.total_tokens / record.samples_executed) if record.samples_executed else 0
        )
        lines.extend(
            [
                f"{indent}  totalTokens: {record.total_tokens}",
                f"{indent}  avgTokensPerSample: {avg_tokens}",
            ]
        )
    if record.latency is not None:
        lines.extend(latency_lines(record.latency, indent))
    if record.samples:
        lines.append(f"{indent}resultProjection:")
        for index, sample in enumerate(record.samples):
            # Content-deterministic diff anchor: same sample position and
            # input index → same anchor, so a diff between two artefacts of
            # one grid aligns at sample boundaries.
            anchor = hashlib.sha256(f"{index}:{sample.input_index}".encode()).hexdigest()[:8]
            lines.append(f"{indent}  # ────── anchor:{anchor} ──────")
            lines.append(f'{indent}  "sample[{index}]":')
            lines.append(f"{indent}    inputIndex: {sample.input_index}")
            lines.append(f"{indent}    postconditions:")
            for name, status in sample.postconditions:
                lines.append(f"{indent}      {quote(bounded_key(name))}: {quote(status)}")
            lines.append(f"{indent}    executionTimeMs: {sample.execution_time_ms}")
            lines.append(f"{indent}    content: {quote(sample.content)}")
    return lines
