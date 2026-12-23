"""Opt-in live E2E checks of `cnmv ownership` against the official CNMV website."""

import hashlib
import json
import os
import time

import pytest
from test_live import SMOKE_TIMEOUT, run_cli

from cnmv_cli._http import validate_cnmv_url


@pytest.mark.skipif(
    os.environ.get("CNMV_LIVE_TESTS") != "1",
    reason="set CNMV_LIVE_TESTS=1 to contact the real CNMV website",
)
def test_live_ownership_registers_and_document_download(tmp_path) -> None:
    deadline = time.monotonic() + SMOKE_TIMEOUT

    shareholders = [
        json.loads(line)
        for line in run_cli(
            "ownership", "shareholders", "--nif", "A08001851", deadline=deadline
        ).splitlines()
    ]
    assert shareholders, "Expected significant shareholders for A08001851"
    for row in shareholders:
        assert {
            "holder",
            "voting_rights_shares_pct",
            "direct_pct",
            "indirect_pct",
            "financial_instruments_pct",
            "total_pct",
            "filing_date",
        } <= row.keys()
        for key in ("document_url", "history_url"):
            if key in row:
                validate_cnmv_url(row[key])

    treasury = [
        json.loads(line)
        for line in run_cli(
            "ownership", "treasury", "--nif", "A08001851", deadline=deadline
        ).splitlines()
    ]
    assert treasury, "Expected treasury rows for A08001851"
    for row in treasury:
        assert {"direct_pct", "indirect_pct", "total_pct", "filing_date"} <= row.keys()
        for key in ("document_url", "history_url"):
            if key in row:
                validate_cnmv_url(row[key])

    holdings = [
        json.loads(line)
        for line in run_cli(
            "ownership", "holdings", "--nif", "A08001851", deadline=deadline
        ).splitlines()
    ]
    for row in holdings:
        assert {
            "company",
            "voting_rights_shares_pct",
            "financial_instruments_pct",
            "total_pct",
            "filing_date",
        } <= row.keys()
        if "document_url" in row:
            validate_cnmv_url(row["document_url"])

    pacts = [
        json.loads(line)
        for line in run_cli(
            "ownership", "pacts", "--nif", "A08001851", "--latest", "2", deadline=deadline
        ).splitlines()
    ]
    assert 1 <= len(pacts) <= 2, "Expected shareholder pacts for A08001851"
    for row in pacts:
        assert {"registration_date", "registration_number", "description"} <= row.keys()
        if "document_url" in row:
            validate_cnmv_url(row["document_url"])

    # Verify clean exit 0 and strictly empty output for an issuer with no CNMV ownership data.
    empty_out = run_cli(
        "ownership", "holdings", "--nif", "ZZZZZZZZZ", deadline=deadline
    )
    assert empty_out == ""

    # Download 1 real ownership document via `cnmv filing download` and verify SHA-256.
    doc_url = next(
        (
            row["document_url"]
            for group in (shareholders, treasury, pacts)
            for row in group
            if "document_url" in row
        ),
        None,
    )
    assert doc_url is not None, "Expected at least one official ownership document_url"

    output = tmp_path / "ownership-doc.bin"
    downloaded = json.loads(
        run_cli(
            "filing",
            "download",
            "--url",
            doc_url,
            "--output",
            str(output),
            "--cache",
            "off",
            timeout=180,
            deadline=deadline,
        )
    )
    content = output.read_bytes()
    assert downloaded["byte_count"] == len(content) > 0
    assert downloaded["sha256"] == hashlib.sha256(content).hexdigest()
    assert downloaded["output_path"] == str(output)
    validate_cnmv_url(downloaded["final_url"], final=True)
    print(
        json.dumps(
            {
                "shareholders": len(shareholders),
                "treasury": len(treasury),
                "holdings": len(holdings),
                "pacts_latest_2": len(pacts),
                "downloaded_sha256": downloaded["sha256"],
                "downloaded_bytes": downloaded["byte_count"],
            }
        ),
        flush=True,
    )
