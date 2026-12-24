"""Opt-in live CNMV E2E checks for compliance warnings, sanctions, and entity registers."""

import json
import os
import time
from urllib.parse import urlparse

import pytest
from test_live import SMOKE_TIMEOUT, run_cli


def _assert_cnmv_https_url(url: str) -> None:
    parsed = urlparse(url)
    assert parsed.scheme == "https", f"Expected HTTPS URL, got {url}"
    assert parsed.hostname and (
        parsed.hostname == "cnmv.es" or parsed.hostname.endswith(".cnmv.es")
    ), f"Expected cnmv.es host, got {url}"


@pytest.mark.skipif(
    os.environ.get("CNMV_LIVE_TESTS") != "1",
    reason="set CNMV_LIVE_TESTS=1 to contact the real CNMV website",
)
def test_live_compliance_warnings_sanctions_and_entities(tmp_path) -> None:
    deadline = time.monotonic() + SMOKE_TIMEOUT
    cache_dir = tmp_path / "cache"

    # 1. Warnings: query across both CNMV & foreign sources + latest listings.
    crypto_warnings = json.loads(
        run_cli(
            "warning",
            "search",
            "crypto",
            "--source",
            "all",
            "--latest",
            "5",
            "--max-pages",
            "2",
            "--json",
            deadline=deadline,
        )
    )
    assert 1 <= len(crypto_warnings) <= 5
    for item in crypto_warnings:
        assert item["source"] in {"cnmv", "foreign"}
        assert item["date"]
        assert item["entity"]
        assert "crypto" in item["entity"].casefold()
        if "url" in item:
            _assert_cnmv_https_url(item["url"])

    latest_cnmv = [
        json.loads(line)
        for line in run_cli(
            "warning",
            "search",
            "--source",
            "cnmv",
            "--latest",
            "3",
            "--cache",
            "auto",
            "--cache-dir",
            str(cache_dir),
            deadline=deadline,
        ).splitlines()
    ]
    assert len(latest_cnmv) == 3
    for item in latest_cnmv:
        assert item["source"] == "cnmv"
        assert item["regulator"] == "CNMV (ESPAÑA)"
        _assert_cnmv_https_url(item["url"])

    # Verify cache-only replay works offline for the cached page.
    cached_cnmv = [
        json.loads(line)
        for line in run_cli(
            "warning",
            "search",
            "--source",
            "cnmv",
            "--latest",
            "3",
            "--cache",
            "only",
            "--cache-dir",
            str(cache_dir),
            deadline=deadline,
        ).splitlines()
    ]
    assert cached_cnmv == latest_cnmv

    # 2. Sanctions: latest listing + --entity filter.
    sanctions = json.loads(
        run_cli(
            "sanction",
            "list",
            "--latest",
            "3",
            "--json",
            deadline=deadline,
        )
    )
    assert len(sanctions) == 3
    for item in sanctions:
        assert item["date"]
        assert item["resolution"]
        _assert_cnmv_https_url(item["url"])

    filtered_sanctions = [
        json.loads(line)
        for line in run_cli(
            "sanction",
            "list",
            "--entity",
            "Resolución",
            "--latest",
            "2",
            "--max-pages",
            "2",
            deadline=deadline,
        ).splitlines()
    ]
    assert len(filtered_sanctions) == 2

    # 3. Authorized entity registers across all supported slugs.
    for registry, extra in (
        ("esi", []),
        ("esi-foreign", []),
        ("eafi", []),
        ("crowdfunding", []),
        ("roft", []),
        ("ecr", ["--max-pages", "1"]),
        ("sgeic", []),
    ):
        entities = json.loads(
            run_cli(
                "entity",
                "list",
                "--registry",
                registry,
                "--latest",
                "3",
                "--json",
                *extra,
                deadline=deadline,
            )
        )
        assert 1 <= len(entities) <= 3, f"Registry {registry} returned no entities"
        for entity in entities:
            assert entity["registry"] == registry
            assert entity["name"]
            _assert_cnmv_https_url(entity["url"])
