"""Opt-in live checks of `cnmv governance` against the official CNMV website."""

import hashlib
import json
import os
import time

import pytest
from test_live import SMOKE_TIMEOUT, run_cli


@pytest.mark.skipif(
    os.environ.get("CNMV_LIVE_TESTS") != "1",
    reason="set CNMV_LIVE_TESTS=1 to contact the real CNMV website",
)
def test_live_governance_iagc_iarc_oirc(tmp_path) -> None:
    deadline = time.monotonic() + SMOKE_TIMEOUT
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")

    iagc_rows = [
        json.loads(line)
        for line in run_cli(
            "governance",
            "iagc",
            "--nif",
            "A08001851",
            "--latest",
            "3",
            deadline=deadline,
            summary_path=summary_path,
        ).splitlines()
    ]
    assert len(iagc_rows) == 3
    for row in iagc_rows:
        assert {
            "issuer_name",
            "registration_number",
            "registration_date",
            "fiscal_year",
            "modification_date",
            "modified_sections",
            "extension",
            "document_url",
            "report_kind",
        } <= row.keys()
        assert row["report_kind"] == "iagc"
        assert isinstance(row["document_url"], str)
        assert row["document_url"].startswith("https://www.cnmv.es/")

    output = tmp_path / "iagc.pdf"
    downloaded = json.loads(
        run_cli(
            "filing",
            "download",
            "--url",
            iagc_rows[0]["document_url"],
            "--output",
            str(output),
            "--cache",
            "off",
            timeout=240,
            deadline=deadline,
            summary_path=summary_path,
        )
    )
    content = output.read_bytes()
    assert downloaded["byte_count"] == len(content) > 0
    assert downloaded["sha256"] == hashlib.sha256(content).hexdigest()

    iagc_add_rows = [
        json.loads(line)
        for line in run_cli(
            "governance",
            "iagc",
            "--nif",
            "A08001851",
            "--include-additional",
            "--latest",
            "3",
            deadline=deadline,
            summary_path=summary_path,
        ).splitlines()
    ]
    assert len(iagc_add_rows) == 3
    for row in iagc_add_rows:
        assert row["report_kind"] in {"iagc", "iagc_additional"}
        assert row["document_url"].startswith("https://www.cnmv.es/")

    iarc_rows = [
        json.loads(line)
        for line in run_cli(
            "governance",
            "iarc",
            "--nif",
            "A08001851",
            "--latest",
            "3",
            deadline=deadline,
            summary_path=summary_path,
        ).splitlines()
    ]
    assert len(iarc_rows) == 3
    for row in iarc_rows:
        assert row["report_kind"] == "iarc"
        assert isinstance(row["document_url"], str)
        assert row["document_url"].startswith("https://www.cnmv.es/")

    agm_rows = [
        json.loads(line)
        for line in run_cli(
            "governance",
            "oirc",
            "--nif",
            "A08001851",
            "--type",
            "agm",
            "--latest",
            "3",
            deadline=deadline,
            summary_path=summary_path,
        ).splitlines()
    ]
    assert len(agm_rows) >= 1
    for row in agm_rows:
        assert row["oirc_type"] == "agm"
        assert row["registration_date"]
        assert row["title"]
        assert isinstance(row["document_url"], str)
        assert row["document_url"].startswith("https://www.cnmv.es/")

    parity_out = run_cli(
        "governance",
        "oirc",
        "--nif",
        "A08001851",
        "--type",
        "parity",
        deadline=deadline,
        summary_path=summary_path,
    )
    for line in parity_out.splitlines():
        record = json.loads(line)
        assert record["oirc_type"] == "parity"
        assert record["document_url"].startswith("https://www.cnmv.es/")

    for loyalty_type in ("loyalty-regime", "loyalty-register"):
        loyalty_rows = [
            json.loads(line)
            for line in run_cli(
                "governance",
                "oirc",
                "--nif",
                "A62338827",
                "--type",
                loyalty_type,
                "--latest",
                "2",
                deadline=deadline,
                summary_path=summary_path,
            ).splitlines()
        ]
        assert len(loyalty_rows) >= 1
        for row in loyalty_rows:
            assert row["oirc_type"] == loyalty_type
            assert row["registration_date"]
            assert row["document_url"].startswith("https://www.cnmv.es/")
