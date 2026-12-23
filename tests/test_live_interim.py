"""Opt-in live E2E test for interim financial reports (IFI) against CNMV."""

import hashlib
import json
import os
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime

import pytest
from test_live import SMOKE_TIMEOUT, run_cli

from cnmv_cli._http import validate_cnmv_url


@pytest.mark.skipif(
    os.environ.get("CNMV_LIVE_TESTS") != "1",
    reason="set CNMV_LIVE_TESTS=1 to contact the real CNMV website",
)
def test_live_interim_list_and_download(tmp_path) -> None:
    deadline = time.monotonic() + SMOKE_TIMEOUT
    filings = [
        json.loads(line)
        for line in run_cli(
            "filing",
            "interim",
            "--nif",
            "A08001851",
            "--latest",
            "3",
            "--include-docs",
            deadline=deadline,
        ).splitlines()
    ]

    assert 2 <= len(filings) <= 3
    parsed_dates = []
    role_samples: dict[str, dict[str, str]] = {}
    for filing in filings:
        assert {
            "registration_number",
            "publication_date",
            "report_type",
            "detail_url",
            "period_start",
            "period_end",
            "fiscal_year",
            "documents",
        } <= filing.keys()
        assert filing["registration_number"].isascii()
        assert filing["registration_number"].isdecimal()
        assert filing["report_type"]
        parsed_dates.append(
            datetime.strptime(filing["publication_date"], "%d/%m/%Y").replace(
                tzinfo=UTC
            )
        )
        validate_cnmv_url(filing["detail_url"])
        assert filing["documents"], f"no documents for {filing['registration_number']}"
        for doc in filing["documents"]:
            assert doc["role"] in {"pdf", "xbrl_xml"}
            assert doc["description"]
            validate_cnmv_url(doc["url"])
            role_samples.setdefault(doc["role"], doc)

    assert parsed_dates == sorted(parsed_dates, reverse=True)
    assert set(role_samples) == {"pdf", "xbrl_xml"}

    for role, doc in role_samples.items():
        output = tmp_path / f"interim-{role}"
        downloaded = json.loads(
            run_cli(
                "filing",
                "download",
                "--url",
                doc["url"],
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
        if role == "pdf":
            assert content.startswith(b"%PDF-")
        else:
            root = ET.fromstring(content.lstrip(b"\xef\xbb\xbf"))
            assert root.tag == "{http://www.xbrl.org/2003/instance}xbrl"
