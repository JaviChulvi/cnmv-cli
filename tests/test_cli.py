import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from cnmv_cli import cli
from cnmv_cli._http import CacheMode
from cnmv_cli.compliance import EntityRegistry, WarningSource
from cnmv_cli.filing_delta import DeltaStoreError
from cnmv_cli.filings import MalformedPageError, UpstreamError

runner = CliRunner()


def test_help_lists_filing_commands() -> None:
    result = runner.invoke(cli.app, ["--help"])

    assert result.exit_code == 0
    for group in ("filing", "warning", "sanction", "entity"):
        assert group in result.stdout


def test_filing_list_emits_json_lines_by_default(monkeypatch) -> None:
    filings = [
        {
            "registration_number": "2",
            "period_end": "31/12/2025",
            "publication_date": "01/03/2026",
            "auditor": "Auditor dos",
            "documents": [],
        },
        {
            "registration_number": "1",
            "period_end": "31/12/2024",
            "publication_date": "01/03/2025",
            "auditor": "Auditor uno",
            "observations": "Sustitutiva",
            "documents": [],
        },
    ]
    seen: list[str] = []

    def fake_fetch(nif: str):
        seen.append(nif)
        return filings

    monkeypatch.setattr(cli, "fetch_filings", fake_fetch)
    result = runner.invoke(cli.app, ["filing", "list", "--nif", "A12345678"])

    assert result.exit_code == 0
    assert seen == ["A12345678"]
    assert [json.loads(line) for line in result.stdout.splitlines()] == filings


def test_filing_list_supports_filters(monkeypatch) -> None:
    filings = [
        {
            "registration_number": "3",
            "period_end": "31/12/2025",
            "publication_date": "26/02/2026",
            "auditor": "KPMG",
            "documents": [{"role": "consolidated_xhtml", "url": "https://www.cnmv.es/3"}],
            "audit_flags": {"has_salvedades": False, "has_emphasis": False, "auditor_changed": False},
        },
        {
            "registration_number": "2",
            "period_end": "31/12/2024",
            "publication_date": "28/02/2025",
            "auditor": "KPMG",
            "documents": [{"role": "consolidated_xhtml", "url": "https://www.cnmv.es/2"}],
            "audit_flags": {"has_salvedades": True, "has_emphasis": False, "auditor_changed": False},
        },
        {
            "registration_number": "1",
            "period_end": "31/12/2023",
            "publication_date": "01/03/2024",
            "auditor": "EY",
            "documents": [{"role": "individual_xhtml", "url": "https://www.cnmv.es/1"}],
            "audit_flags": {"has_salvedades": True, "has_emphasis": False, "auditor_changed": None},
        },
    ]
    monkeypatch.setattr(cli, "fetch_filings", lambda nif: filings)

    result = runner.invoke(
        cli.app,
        [
            "filing",
            "list",
            "--nif",
            "A12345678",
            "--since",
            "2024-01-01",
            "--role",
            "consolidated_xhtml",
            "--only-qualified",
            "--latest",
            "1",
        ],
    )
    assert result.exit_code == 0
    assert [json.loads(line)["registration_number"] for line in result.stdout.splitlines()] == ["2"]

    bad_date = runner.invoke(
        cli.app, ["filing", "list", "--nif", "A12345678", "--since", "2024/01/01"]
    )
    assert bad_date.exit_code == 1
    assert "YYYY-MM-DD" in bad_date.stderr


@pytest.mark.parametrize(
    "bad_args",
    [
        ["--year", "-2024"],
        ["--year", "0"],
        ["--latest", "0"],
    ],
)
def test_filing_list_rejects_out_of_range_year_and_latest(bad_args: list[str]) -> None:
    result = runner.invoke(cli.app, ["filing", "list", "--nif", "A12345678", *bad_args])
    assert result.exit_code != 0


def test_filing_list_returns_nonzero_for_clear_service_errors(monkeypatch) -> None:
    for error in (
        UpstreamError("CNMV request failed: 503"),
        UpstreamError.from_request(httpx.ReadTimeout(""), "https://www.cnmv.es/list"),
        MalformedPageError("missing table"),
    ):
        monkeypatch.setattr(
            cli, "fetch_filings", lambda nif, error=error: (_ for _ in ()).throw(error)
        )

        result = runner.invoke(cli.app, ["filing", "list", "--nif", "A12345678"])

        assert result.exit_code == 1
        assert str(error) in result.stderr


def test_filing_download_prints_json_provenance(monkeypatch, tmp_path) -> None:
    output = tmp_path / "report.zip"
    cache_dir = tmp_path / "cache"
    expected = {
        "final_url": "https://www.cnmv.es/final.zip",
        "sha256": "abc",
        "byte_count": 3,
        "content_type": "application/zip",
        "output_path": str(output),
    }
    seen: list[tuple[str, Path, CacheMode, Path | None]] = []

    def fake_download(
        url: str,
        destination: Path,
        *,
        cache_mode: CacheMode = CacheMode.off,
        cache_dir: Path | None = None,
    ):
        seen.append((url, destination, cache_mode, cache_dir))
        return expected

    monkeypatch.setattr(cli, "download_document", fake_download)
    result = runner.invoke(
        cli.app,
        [
            "filing",
            "download",
            "--url",
            "https://www.cnmv.es/report.zip",
            "--output",
            str(output),
            "--cache",
            "only",
            "--cache-dir",
            str(cache_dir),
        ],
    )

    assert result.exit_code == 0
    assert seen == [
        ("https://www.cnmv.es/report.zip", output, CacheMode.only, cache_dir)
    ]
    assert json.loads(result.stdout) == expected


def test_filing_download_reports_invalid_url_without_network(tmp_path) -> None:
    result = runner.invoke(
        cli.app,
        [
            "filing",
            "download",
            "--url",
            "http://example.com/report.zip",
            "--output",
            str(tmp_path / "report.zip"),
        ],
    )

    assert result.exit_code == 1
    assert "must use HTTPS on cnmv.es" in result.stderr


def test_filing_compare_prints_json(monkeypatch, tmp_path) -> None:
    cache_dir = tmp_path / "cache"
    expected = {
        "older": {
            "url": "https://www.cnmv.es/old.xhtml",
            "sha256": "a",
            "byte_count": 1,
        },
        "newer": {
            "url": "https://www.cnmv.es/new.xhtml",
            "sha256": "b",
            "byte_count": 2,
        },
        "changes": [],
    }
    seen = []

    def fake_compare(
        older_url: str,
        newer_url: str,
        database: Path,
        *,
        cache_mode: CacheMode = CacheMode.off,
        cache_dir: Path | None = None,
    ):
        seen.append((older_url, newer_url, database, cache_mode, cache_dir))
        return expected

    monkeypatch.setattr(cli, "compare_filings", fake_compare)
    result = runner.invoke(
        cli.app,
        [
            "filing",
            "compare",
            "--older-url",
            "https://www.cnmv.es/old.xhtml",
            "--newer-url",
            "https://www.cnmv.es/new.xhtml",
            "--database",
            str(tmp_path / "db"),
            "--cache-dir",
            str(cache_dir),
        ],
    )

    assert result.exit_code == 0
    assert seen == [
        (
            "https://www.cnmv.es/old.xhtml",
            "https://www.cnmv.es/new.xhtml",
            tmp_path / "db",
            CacheMode.auto,
            cache_dir,
        )
    ]
    assert json.loads(result.stdout) == expected


@pytest.mark.parametrize(
    "error",
    [
        DeltaStoreError("stored document does not match the downloaded document"),
        sqlite3.OperationalError("database is locked"),
        sqlite3.DatabaseError("file is not a database"),
    ],
)
def test_filing_compare_handles_store_and_sqlite_errors_cleanly(
    monkeypatch, tmp_path, error: Exception
) -> None:
    monkeypatch.setattr(
        cli,
        "compare_filings",
        lambda *args, **kwargs: (_ for _ in ()).throw(error),
    )
    result = runner.invoke(
        cli.app,
        [
            "filing",
            "compare",
            "--older-url",
            "https://www.cnmv.es/old.xhtml",
            "--newer-url",
            "https://www.cnmv.es/new.xhtml",
            "--database",
            str(tmp_path / "db"),
        ],
    )
    assert result.exit_code == 1
    assert str(error) in result.stderr


def test_warning_search_cli_jsonl_and_json_modes(monkeypatch, tmp_path) -> None:
    sample = [
        {"source": "cnmv", "date": "21/12/2026", "entity": "CRYPTO CLONE"},
        {"source": "foreign", "date": "18/12/2026", "entity": "HUNTER CRYPTO"},
    ]
    seen: list[tuple[object, ...]] = []

    def fake_search(
        query,
        *,
        source,
        latest,
        max_pages,
        cache_mode,
        cache_dir,
    ):
        seen.append((query, source, latest, max_pages, cache_mode, cache_dir))
        return sample

    monkeypatch.setattr(cli, "search_warnings", fake_search)

    res_jsonl = runner.invoke(
        cli.app,
        [
            "warning",
            "search",
            "crypto",
            "--source",
            "cnmv",
            "--latest",
            "2",
            "--max-pages",
            "3",
            "--cache",
            "auto",
            "--cache-dir",
            str(tmp_path),
        ],
    )
    assert res_jsonl.exit_code == 0
    assert [json.loads(line) for line in res_jsonl.stdout.splitlines()] == sample
    assert seen == [("crypto", WarningSource.cnmv, 2, 3, CacheMode.auto, tmp_path)]

    res_json = runner.invoke(cli.app, ["warning", "search", "--json"])
    assert res_json.exit_code == 0
    assert json.loads(res_json.stdout) == sample

    monkeypatch.setattr(cli, "search_warnings", lambda *args, **kwargs: [])
    empty_jsonl = runner.invoke(cli.app, ["warning", "search"])
    assert empty_jsonl.exit_code == 0
    assert empty_jsonl.stdout == ""
    empty_json = runner.invoke(cli.app, ["warning", "search", "--json"])
    assert empty_json.exit_code == 0
    assert json.loads(empty_json.stdout) == []


def test_compliance_cli_cache_only_miss_exits_nonzero(tmp_path) -> None:
    res = runner.invoke(
        cli.app,
        [
            "warning",
            "search",
            "crypto",
            "--source",
            "cnmv",
            "--cache",
            "only",
            "--cache-dir",
            str(tmp_path),
        ],
    )
    assert res.exit_code == 1
    assert "cache miss" in res.stderr


def test_sanction_list_cli_filters_and_errors(monkeypatch) -> None:
    sample = [{"date": "03/11/2026", "resolution": "Sanción test"}]
    seen: list[tuple[object, ...]] = []

    def fake_sanctions(*, entity, since, latest, max_pages, cache_mode, cache_dir):
        seen.append((entity, since, latest, max_pages, cache_mode, cache_dir))
        return sample

    monkeypatch.setattr(cli, "fetch_sanctions", fake_sanctions)
    res = runner.invoke(
        cli.app,
        [
            "sanction",
            "list",
            "--entity",
            "Banco",
            "--since",
            "2026-01-01",
            "--latest",
            "5",
            "--max-pages",
            "10",
            "--json",
        ],
    )
    assert res.exit_code == 0
    assert json.loads(res.stdout) == sample
    assert seen[0][0] == "Banco"
    assert str(seen[0][1]) == "2026-01-01"
    assert seen[0][2:5] == (5, 10, CacheMode.off)

    bad_date = runner.invoke(cli.app, ["sanction", "list", "--since", "2026/01/01"])
    assert bad_date.exit_code == 1
    assert "YYYY-MM-DD" in bad_date.stderr

    monkeypatch.setattr(
        cli,
        "fetch_sanctions",
        lambda **kwargs: (_ for _ in ()).throw(UpstreamError("CNMV request failed: 503")),
    )
    err = runner.invoke(cli.app, ["sanction", "list"])
    assert err.exit_code == 1
    assert "503" in err.stderr


def test_entity_list_cli_options_and_errors(monkeypatch) -> None:
    sample = [{"registry": "crowdfunding", "name": "BOLSA SOCIAL, S.L."}]
    seen: list[tuple[object, ...]] = []

    def fake_entities(registry, *, search, latest, max_pages, cache_mode, cache_dir):
        seen.append((registry, search, latest, max_pages, cache_mode, cache_dir))
        return sample

    monkeypatch.setattr(cli, "fetch_entities", fake_entities)
    res = runner.invoke(
        cli.app,
        [
            "entity",
            "list",
            "--registry",
            "crowdfunding",
            "--search",
            "bolsa",
            "--latest",
            "3",
            "--json",
        ],
    )
    assert res.exit_code == 0
    assert json.loads(res.stdout) == sample
    assert seen == [(EntityRegistry.crowdfunding, "bolsa", 3, 5, CacheMode.off, None)]

    invalid = runner.invoke(cli.app, ["entity", "list", "--registry", "invalid"])
    assert invalid.exit_code != 0

    monkeypatch.setattr(
        cli,
        "fetch_entities",
        lambda *args, **kwargs: (_ for _ in ()).throw(MalformedPageError("missing list")),
    )
    err = runner.invoke(cli.app, ["entity", "list", "--registry", "roft"])
    assert err.exit_code == 1
    assert "missing list" in err.stderr
