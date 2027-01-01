"""Read service delivery counts from the PUnit verdict 1.16 interoperability fixtures."""

from pathlib import Path

import pytest

from baseltest.reporting.verdict_reader import parse_verdict_record, read_verdict_directory

_FIXTURES = Path(__file__).parent / "fixtures" / "verdict-1.16"
_EMPTY = "<service-delivery></service-delivery>"
_ZERO = (_FIXTURES / "zero.xml").read_text(encoding="utf-8")


def test_actual_producer_rows_keep_service_counts_separate_from_judge_outages() -> None:
    """Both criteria lost the same three trials; only the judge was rate-limited."""
    record = parse_verdict_record((_FIXTURES / "mixed.xml").read_text(encoding="utf-8"))
    assert [(row.criterion_id, row.passes, row.fails, row.total) for row in record.criteria] == [
        ("agrees", 55, 4, 60),
        ("present", 56, 4, 60),
    ]
    for row in record.criteria:
        assert row.service_undelivered_by_cause == (("client-deadline", 2), ("server-error", 1))


def test_unavailable_is_distinct_from_observed_zero() -> None:
    """The same judge outage does not imply an undelivered service call."""
    historical = _ZERO.replace('version="1.16"', 'version="1.15"').replace(_EMPTY, "")
    assert parse_verdict_record(historical).criteria[0].service_undelivered_by_cause is None
    assert parse_verdict_record(_ZERO).criteria[0].service_undelivered_by_cause == ()


@pytest.mark.parametrize(
    "cause",
    [
        "unreachable",
        "client-deadline",
        "peer-timeout",
        "server-error",
        "rate-limited",
        "unusable-response",
    ],
)
def test_one_undecided_trial_allows_one_cause(cause: str) -> None:
    """Delivery is descriptive even when the trial is recorded as undecided."""
    coverage = f'<service-delivery><undelivered cause="{cause}" count="1"/></service-delivery>'
    record = parse_verdict_record(_ZERO.replace(_EMPTY, coverage))
    assert record.criteria[0].service_undelivered_by_cause == ((cause, 1),)


@pytest.mark.parametrize(
    "coverage",
    [
        "",
        _EMPTY * 2,
        _EMPTY + "<judge/>",
        '<service-delivery bad="true"/>',
        '<service-delivery><undelivered cause="unreachable" count="1.5"/></service-delivery>',
        '<service-delivery><undelivered cause="unreachable" count="1_0"/></service-delivery>',
        '<service-delivery><undelivered cause="unknown" count="1"/></service-delivery>',
        '<service-delivery><undelivered cause="unreachable" count="0"/></service-delivery>',
        '<service-delivery><undelivered cause="unreachable" count="-1"/></service-delivery>',
        '<service-delivery><undelivered cause="unreachable" count="2"/></service-delivery>',
        '<service-delivery><undelivered cause="unreachable"/></service-delivery>',
        '<service-delivery><undelivered count="1"/></service-delivery>',
        '<service-delivery><other cause="unreachable" count="1"/></service-delivery>',
        '<service-delivery><undelivered cause="unreachable" count="1"/>'
        '<undelivered cause="server-error" count="1"/></service-delivery>',
    ],
)
def test_malformed_or_excessive_service_counts_are_rejected(coverage: str) -> None:
    """A corrupt breakdown must not read as zero or exceed the affected population."""
    with pytest.raises(ValueError):
        parse_verdict_record(_ZERO.replace(_EMPTY, coverage))


def test_repeated_cause_is_rejected_even_within_the_population() -> None:
    """Do not overwrite or combine duplicate entries."""
    mixed = (_FIXTURES / "mixed.xml").read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        parse_verdict_record(mixed.replace('cause="server-error"', 'cause="client-deadline"'))


def test_older_document_cannot_claim_service_coverage(tmp_path: Path) -> None:
    """The directory reader names the invalid file while preserving valid records."""
    (tmp_path / "legacy.xml").write_text(_ZERO.replace('version="1.16"', 'version="1.15"'))
    (tmp_path / "valid.xml").write_text(_ZERO)
    sweep = read_verdict_directory(tmp_path)
    assert sweep.skipped == ("legacy.xml",)
    assert len(sweep.records) == 1
    assert sweep.records[0].criteria[0].service_undelivered_by_cause == ()
