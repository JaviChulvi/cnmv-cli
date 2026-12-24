"""Opt-in live E2E checks for ESEF/iXBRL extraction and block comparison on CNMV."""

from __future__ import annotations

import json
import math
import os
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from test_live import SMOKE_TIMEOUT, run_cli

ACCIONA_NIF = "A08001851"


@pytest.mark.skipif(
    os.environ.get("CNMV_LIVE_TESTS") != "1",
    reason="set CNMV_LIVE_TESTS=1 to contact the real CNMV website",
)
def test_live_xbrl_and_block_compare(tmp_path: Path) -> None:
    deadline = time.monotonic() + SMOKE_TIMEOUT
    cache_dir = tmp_path / "cache"

    filings = [
        json.loads(line)
        for line in run_cli("filing", "list", "--nif", ACCIONA_NIF, deadline=deadline).splitlines()
    ]
    assert filings, f"CNMV returned no filings for {ACCIONA_NIF}"

    sorted_filings = sorted(
        filings,
        key=lambda item: (
            datetime.strptime(item["period_end"], "%d/%m/%Y").replace(tzinfo=UTC),
            datetime.strptime(item["publication_date"], "%d/%m/%Y").replace(tzinfo=UTC),
        ),
        reverse=True,
    )

    xhtml_url = zip_url = None
    years: list[int] = []
    for filing in sorted_filings:
        docs = {doc["role"]: doc["url"] for doc in filing["documents"]}
        if xhtml_url is None and "consolidated_xhtml" in docs and "consolidated_zip" in docs:
            xhtml_url, zip_url = docs["consolidated_xhtml"], docs["consolidated_zip"]
        if "consolidated_xhtml" in docs or "consolidated_zip" in docs:
            year = datetime.strptime(filing["period_end"], "%d/%m/%Y").replace(tzinfo=UTC).year
            if year not in years:
                years.append(year)
    assert xhtml_url and zip_url, "Missing a filing with both consolidated_xhtml and consolidated_zip"
    assert len(years) >= 2, "Need at least two distinct consolidated years on CNMV"
    newer_year, older_year = years[0], years[1]

    extracted_by_role: dict[str, list[tuple[object, ...]]] = {}
    for label, url in (("consolidated_xhtml", xhtml_url), ("consolidated_zip", zip_url)):
        raw = run_cli(
            "filing",
            "xbrl",
            "--url",
            url,
            "--numeric-only",
            "--cache",
            "auto",
            "--cache-dir",
            str(cache_dir),
            timeout=360,
            deadline=deadline,
        )
        facts = [json.loads(line) for line in raw.splitlines()]
        valid_ifrs = [
            f
            for f in facts
            if f["kind"] == "numeric"
            and f["concept"].startswith("ifrs-full:")
            and f["value"] is not None
            and Decimal(f["value"]).is_finite()
            and f["unit"]
            and f["period"]
            and len(f["document_sha256"]) == 64
        ]
        assert len(valid_ifrs) >= 50, f"{label}: expected >=50 valid IFRS numeric facts, got {len(valid_ifrs)}"
        extracted_by_role[label] = sorted(
            (
                f["concept"],
                f["context_id"],
                tuple(sorted(f["period"].items())),
                tuple(sorted(f["dimensions"].items())),
                f["unit"],
                f["value"],
                f["decimals"],
                f["scale"],
            )
            for f in facts
        )
        print(f"Live {label}: {len(facts)} numeric facts ({len(valid_ifrs)} valid IFRS)", flush=True)
    assert extracted_by_role["consolidated_xhtml"] == extracted_by_role["consolidated_zip"]

    blocks_raw = run_cli(
        "filing",
        "xbrl",
        "--url",
        xhtml_url,
        "--blocks-only",
        "--cache",
        "only",
        "--cache-dir",
        str(cache_dir),
        timeout=120,
        deadline=deadline,
    )
    blocks = [json.loads(line) for line in blocks_raw.splitlines()]
    assert len(blocks) >= 10, f"expected >=10 narrative blocks, got {len(blocks)}"
    assert all(b["kind"] == "block" and len(b["document_sha256"]) == 64 for b in blocks)
    assert sum(1 for b in blocks if b["text"]) >= 10

    comparison = json.loads(
        run_cli(
            "filing",
            "compare",
            "--nif",
            ACCIONA_NIF,
            "--years",
            str(older_year),
            str(newer_year),
            "--mode",
            "blocks",
            "--cache",
            "auto",
            "--cache-dir",
            str(cache_dir),
            timeout=600,
            deadline=deadline,
        )
    )
    assert comparison["mode"] == "blocks"
    for side in ("older", "newer"):
        assert comparison[side]["url"]
        assert len(comparison[side]["sha256"]) == 64
        assert comparison[side]["byte_count"] > 0
    assert isinstance(comparison["change_count"], int)
    assert comparison["change_count"] >= len(comparison["changes"])
    assert len(comparison["changes"]) <= 100
    assert any(c["older_text"] is not None for c in comparison["changes"]), (
        "expected matched prior-year blocks across consecutive filings"
    )
    for change in comparison["changes"]:
        assert change["concept"]
        assert isinstance(change["dimensions"], dict)
        assert change["new_text"]
        assert change["older_text"] is None or isinstance(change["older_text"], str)
        assert math.isfinite(change["distance"])
    print(
        json.dumps(
            {
                "years": [older_year, newer_year],
                "change_count": comparison["change_count"],
                "sample_concepts": [c["concept"] for c in comparison["changes"][:5]],
            }
        ),
        flush=True,
    )
