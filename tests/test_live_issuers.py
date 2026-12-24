"""Opt-in live checks of `cnmv issuer` commands against the official CNMV website."""

import json
import os
import re
import time

import pytest
from test_live import SMOKE_TIMEOUT, run_cli


@pytest.mark.skipif(
    os.environ.get("CNMV_LIVE_TESTS") != "1",
    reason="set CNMV_LIVE_TESTS=1 to contact the real CNMV website",
)
def test_live_issuer_info_list_distribution_and_search() -> None:
    deadline = time.monotonic() + SMOKE_TIMEOUT

    info = json.loads(
        run_cli("issuer", "info", "--nif", "A08001851", deadline=deadline)
    )
    assert info["nif"] == "A08001851"
    assert re.fullmatch(r"[0-9A-Z]{20}", info["lei"])
    assert info["sector"]
    assert info["short_name"]
    assert info["share_capital"]
    assert info["source_url"].startswith("https://www.cnmv.es/")

    issuers = [
        json.loads(line)
        for line in run_cli("issuer", "list", deadline=deadline).splitlines()
    ]
    assert len(issuers) >= 50
    nifs = {item["nif"] for item in issuers}
    assert {"A08001851", "A08000143"} <= nifs
    assert all(item["name"] and item["detail_url"].startswith("https://www.cnmv.es/") for item in issuers[:20])

    construction = [
        json.loads(line)
        for line in run_cli(
            "issuer", "list", "--sector", "construccion", deadline=deadline
        ).splitlines()
    ]
    construction_nifs = {item["nif"] for item in construction}
    assert 0 < len(construction) < len(issuers)
    assert "A08001851" in construction_nifs
    assert "A08000143" not in construction_nifs

    for by in ("exchange", "sector"):
        rows = [
            json.loads(line)
            for line in run_cli(
                "issuer", "distribution", "--by", by, deadline=deadline
            ).splitlines()
        ]
        assert rows
        assert all(isinstance(row["total_market"], int) and row["group"] for row in rows)

    sabadell = [
        json.loads(line)
        for line in run_cli("issuer", "search", "Sabadell", deadline=deadline).splitlines()
    ]
    assert any(item["nif"] == "A08000143" for item in sabadell)

    acciona = [
        json.loads(line)
        for line in run_cli("issuer", "search", "Acciona", deadline=deadline).splitlines()
    ]
    assert any(item["nif"] == "A08001851" for item in acciona)

    all_sabadell = [
        json.loads(line)
        for line in run_cli(
            "issuer", "search", "Sabadell", "--all-entities", deadline=deadline
        ).splitlines()
    ]
    assert all_sabadell
    assert any(item["entity_id"] == "A08000143" for item in all_sabadell)
