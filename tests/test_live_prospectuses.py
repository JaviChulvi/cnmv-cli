"""Opt-in live checks of `cnmv prospectus` against the official CNMV website."""

import json
import os
import time
from datetime import UTC, datetime

import pytest
from test_live import SMOKE_TIMEOUT, run_cli

from cnmv_cli._http import validate_cnmv_url


@pytest.mark.skipif(
    os.environ.get("CNMV_LIVE_TESTS") != "1",
    reason="set CNMV_LIVE_TESTS=1 to contact the real CNMV website",
)
def test_live_prospectus_list() -> None:
    deadline = time.monotonic() + SMOKE_TIMEOUT

    all_records = [
        json.loads(line)
        for line in run_cli(
            "prospectus",
            "list",
            "--nif",
            "A08001851",
            "--kind",
            "all",
            deadline=deadline,
        ).splitlines()
    ]
    admissions = [r for r in all_records if r["kind"] == "admission"]
    issuances = [r for r in all_records if r["kind"] == "issuance"]
    book_entries = [r for r in all_records if r["kind"] == "book-entry"]
    assert len(admissions) >= 2, "Expected >=2 admission prospectuses for A08001851"
    assert len(issuances) >= 1, "Expected >=1 issuance prospectus for A08001851"
    assert len(book_entries) >= 1, "Expected >=1 book-entry registration for A08001851"

    for record in all_records:
        assert {
            "kind",
            "registration_date",
            "registration_number",
            "documents",
        } <= record.keys()
        datetime.strptime(record["registration_date"], "%d/%m/%Y").replace(tzinfo=UTC)
        assert record["registration_number"]
        for field in ("detail_url", "prospectus_url", "summary_url", "document_url"):
            if field in record:
                validate_cnmv_url(record[field])
        for doc in record["documents"]:
            validate_cnmv_url(doc["url"])

    latest_admissions = [
        json.loads(line)
        for line in run_cli(
            "prospectus",
            "list",
            "--nif",
            "A08001851",
            "--kind",
            "admission",
            "--latest",
            "2",
            deadline=deadline,
        ).splitlines()
    ]
    assert len(latest_admissions) == 2
    assert all(r["kind"] == "admission" and r.get("title") for r in latest_admissions)
    dates = [
        datetime.strptime(r["registration_date"], "%d/%m/%Y").replace(tzinfo=UTC)
        for r in latest_admissions
    ]
    assert dates[0] >= dates[1]
    for record in latest_admissions:
        if "detail_url" in record:
            validate_cnmv_url(record["detail_url"])

    # BBVA (A48265169) has a live admission row with blank Denominación folleto (&nbsp;).
    bbva_admissions = [
        json.loads(line)
        for line in run_cli(
            "prospectus",
            "list",
            "--nif",
            "A48265169",
            "--kind",
            "admission",
            "--latest",
            "2",
            deadline=deadline,
        ).splitlines()
    ]
    assert len(bbva_admissions) == 2
    for record in bbva_admissions:
        assert record["kind"] == "admission"
        datetime.strptime(record["registration_date"], "%d/%m/%Y").replace(tzinfo=UTC)
        assert record["registration_number"]
        for field in ("detail_url", "prospectus_url", "summary_url"):
            if field in record:
                validate_cnmv_url(record[field])
        for doc in record["documents"]:
            validate_cnmv_url(doc["url"])
