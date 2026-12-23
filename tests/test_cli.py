import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from cnmv_cli import cli
from cnmv_cli._http import CacheMode
from cnmv_cli.filing_delta import DeltaStoreError
from cnmv_cli.filings import MalformedPageError, UpstreamError
from cnmv_cli.governance import InvalidDocumentUrl, OircType

runner = CliRunner()


def test_help_lists_filing_and_governance_commands() -> None:
    result = runner.invoke(cli.app, ["--help"])

    assert result.exit_code == 0
    assert "filing" in result.stdout
    assert "governance" in result.stdout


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


def test_governance_commands_emit_json_lines(monkeypatch) -> None:
    sample_iagc = [
        {
            "issuer_name": "ACCIONA, S.A.",
            "registration_number": "2026030463",
            "registration_date": "26/02/2026",
            "fiscal_year": "2025",
            "modification_date": None,
            "modified_sections": None,
            "extension": None,
            "document_url": "https://www.cnmv.es/webservices/verdocumento/ver?e=iagc",
            "report_kind": "iagc",
        }
    ]
    sample_iarc = [{**sample_iagc[0], "report_kind": "iarc"}]
    sample_oirc = [
        {
            "oirc_type": "agm",
            "registration_number": "41564",
            "registration_date": "25/06/2026",
            "title": "Acuerdos Junta",
            "document_url": "https://www.cnmv.es/webservices/verdocumento/ver?t=1",
        }
    ]
    calls: list[tuple[str, tuple[object, ...]]] = []

    def fake_iagc(nif: str, *, include_additional: bool = False, latest=None):
        calls.append(("iagc", (nif, include_additional, latest)))
        return sample_iagc

    def fake_iarc(nif: str, *, latest=None):
        calls.append(("iarc", (nif, latest)))
        return sample_iarc

    def fake_oirc(nif: str, *, oirc_type: OircType, latest=None):
        calls.append(("oirc", (nif, oirc_type, latest)))
        return sample_oirc if oirc_type == OircType.agm else []

    monkeypatch.setattr(cli, "fetch_iagc", fake_iagc)
    monkeypatch.setattr(cli, "fetch_iarc", fake_iarc)
    monkeypatch.setattr(cli, "fetch_oirc", fake_oirc)

    r_iagc = runner.invoke(
        cli.app,
        ["governance", "iagc", "--nif", "A08001851", "--include-additional", "--latest", "3"],
    )
    assert r_iagc.exit_code == 0
    assert [json.loads(line) for line in r_iagc.stdout.splitlines()] == sample_iagc

    r_iarc = runner.invoke(
        cli.app, ["governance", "iarc", "--nif", "A08001851", "--latest", "2"]
    )
    assert r_iarc.exit_code == 0
    assert [json.loads(line) for line in r_iarc.stdout.splitlines()] == sample_iarc

    r_oirc = runner.invoke(
        cli.app,
        ["governance", "oirc", "--nif", "A08001851", "--type", "agm", "--latest", "1"],
    )
    assert r_oirc.exit_code == 0
    assert [json.loads(line) for line in r_oirc.stdout.splitlines()] == sample_oirc

    r_empty = runner.invoke(
        cli.app, ["governance", "oirc", "--nif", "A08001851", "--type", "parity"]
    )
    assert r_empty.exit_code == 0
    assert r_empty.stdout == ""

    assert calls == [
        ("iagc", ("A08001851", True, 3)),
        ("iarc", ("A08001851", 2)),
        ("oirc", ("A08001851", OircType.agm, 1)),
        ("oirc", ("A08001851", OircType.parity, None)),
    ]


@pytest.mark.parametrize(
    "args",
    [
        ["governance", "iagc", "--nif", "A08001851", "--latest", "0"],
        ["governance", "iarc", "--nif", "A08001851", "--latest", "0"],
        ["governance", "oirc", "--nif", "A08001851", "--type", "agm", "--latest", "0"],
        ["governance", "oirc", "--nif", "A08001851", "--type", "invalid"],
    ],
)
def test_governance_rejects_invalid_options(args: list[str]) -> None:
    assert runner.invoke(cli.app, args).exit_code != 0


@pytest.mark.parametrize(
    ("cmd", "attr"),
    [
        (["governance", "iagc", "--nif", "A08001851"], "fetch_iagc"),
        (["governance", "iarc", "--nif", "A08001851"], "fetch_iarc"),
        (["governance", "oirc", "--nif", "A08001851", "--type", "agm"], "fetch_oirc"),
    ],
)
def test_governance_reports_service_errors(monkeypatch, cmd: list[str], attr: str) -> None:
    for error in (
        UpstreamError("CNMV request failed: 503"),
        MalformedPageError("bad page"),
        InvalidDocumentUrl("URL must use HTTPS on cnmv.es"),
    ):
        monkeypatch.setattr(
            cli, attr, lambda *args, error=error, **kwargs: (_ for _ in ()).throw(error)
        )
        result = runner.invoke(cli.app, cmd)
        assert result.exit_code == 1
        assert str(error) in result.stderr
