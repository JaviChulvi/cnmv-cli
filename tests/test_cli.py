import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from cnmv_cli import cli
from cnmv_cli._http import CacheMode, InvalidDocumentUrl
from cnmv_cli.compliance import EntityRegistry, WarningSource
from cnmv_cli.filing_delta import CompareMode, DeltaStoreError
from cnmv_cli.filings import MalformedPageError, UpstreamError
from cnmv_cli.governance import OircType
from cnmv_cli.prospectuses import ProspectusKind

runner = CliRunner()


def test_help_lists_filing_and_issuer_and_governance_commands() -> None:
    result = runner.invoke(cli.app, ["--help"])

    assert result.exit_code == 0
    for group in (
        "filing",
        "issuer",
        "governance",
        "prospectus",
        "ownership",
        "warning",
        "sanction",
        "entity",
    ):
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


def test_filing_interim_emits_jsonl_and_forwards_options(monkeypatch) -> None:
    expected = [
        {
            "registration_number": "2026108797",
            "publication_date": "30/07/2026",
            "report_type": "I semestre de 2026 individual y consolidado",
            "detail_url": "https://www.cnmv.es/portal/aldia/detalleifialdia.aspx?nreg=2026108797",
            "documents": [
                {
                    "role": "pdf",
                    "description": "Informe semestral",
                    "url": "https://www.cnmv.es/webservices/verdocumento/ver?e=PDF1",
                }
            ],
        }
    ]
    seen: list[tuple[str, bool, int | None, object]] = []

    def fake_fetch(nif: str, *, include_docs: bool = False, latest=None, since=None):
        seen.append((nif, include_docs, latest, since))
        return expected

    monkeypatch.setattr(cli, "fetch_interim_filings", fake_fetch)

    result = runner.invoke(
        cli.app,
        [
            "filing",
            "interim",
            "--nif",
            "A08001851",
            "--since",
            "2026-01-01",
            "--latest",
            "2",
            "--include-docs",
        ],
    )
    assert result.exit_code == 0
    assert [json.loads(line) for line in result.stdout.splitlines()] == expected

    default_res = runner.invoke(
        cli.app, ["filing", "interim", "--nif", "A08001851", "--no-include-docs"]
    )
    assert default_res.exit_code == 0
    assert seen == [
        ("A08001851", True, 2, cli.date(2026, 1, 1)),
        ("A08001851", False, None, None),
    ]


def test_filing_interim_validates_args_and_handles_errors(monkeypatch) -> None:
    bad_date = runner.invoke(
        cli.app, ["filing", "interim", "--nif", "A08001851", "--since", "30/07/2026"]
    )
    assert bad_date.exit_code == 1
    assert "YYYY-MM-DD" in bad_date.stderr

    bad_latest = runner.invoke(
        cli.app, ["filing", "interim", "--nif", "A08001851", "--latest", "0"]
    )
    assert bad_latest.exit_code != 0

    for error in (
        InvalidDocumentUrl("URL must use HTTPS on cnmv.es"),
        UpstreamError("CNMV request failed: 503"),
        MalformedPageError("missing table"),
    ):
        monkeypatch.setattr(
            cli,
            "fetch_interim_filings",
            lambda *args, error=error, **kwargs: (_ for _ in ()).throw(error),
        )
        result = runner.invoke(cli.app, ["filing", "interim", "--nif", "A08001851"])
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
        older_url: str | None,
        newer_url: str | None,
        database: Path,
        *,
        older_file: Path | None = None,
        newer_file: Path | None = None,
        mode: CompareMode = CompareMode.text,
        cache_mode: CacheMode = CacheMode.off,
        cache_dir: Path | None = None,
    ):
        seen.append(
            (older_url, newer_url, database, older_file, newer_file, mode, cache_mode, cache_dir)
        )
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
            None,
            None,
            CompareMode.text,
            CacheMode.auto,
            cache_dir,
        )
    ]
    assert json.loads(result.stdout) == expected


def test_filing_xbrl_cli_file_url_and_validation(monkeypatch, tmp_path: Path) -> None:
    sample = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<html xmlns="http://www.w3.org/1999/xhtml" '
        b'xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" '
        b'xmlns:xbrli="http://www.xbrl.org/2003/instance">'
        b'<body><ix:header><ix:resources>'
        b'<xbrli:context id="c1"><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period></xbrli:context>'
        b'<xbrli:unit id="u1"><xbrli:measure>iso4217:EUR</xbrli:measure></xbrli:unit>'
        b'</ix:resources></ix:header>'
        b'<ix:nonFraction name="ifrs-full:Revenue" contextRef="c1" unitRef="u1">100</ix:nonFraction>'
        b'<ix:nonNumeric name="ifrs-full:Note" contextRef="c1">Hello</ix:nonNumeric>'
        b'</body></html>'
    )
    xhtml_file = tmp_path / "filing.xhtml"
    xhtml_file.write_bytes(sample)

    res = runner.invoke(
        cli.app, ["filing", "xbrl", "--file", str(xhtml_file), "--numeric-only", "--concept", "revenue"]
    )
    assert res.exit_code == 0
    lines = [json.loads(line) for line in res.stdout.splitlines()]
    assert len(lines) == 1
    assert lines[0]["kind"] == "numeric"
    assert lines[0]["value"] == "100"

    seen_url: list[tuple[str, str | None, str | None, CacheMode]] = []

    def fake_from_url(url, *, concept=None, kind=None, cache_mode=CacheMode.off, cache_dir=None):
        seen_url.append((url, concept, kind, cache_mode))
        return [{"kind": "block", "concept": "ifrs-full:Note", "text": "Hi", "document_sha256": "0" * 64}]

    monkeypatch.setattr(cli, "extract_facts_from_url", fake_from_url)
    url_res = runner.invoke(
        cli.app, ["filing", "xbrl", "--url", "https://www.cnmv.es/a.xhtml", "--blocks-only", "--cache", "only"]
    )
    assert url_res.exit_code == 0
    assert seen_url == [("https://www.cnmv.es/a.xhtml", None, "block", CacheMode.only)]

    for bad in (
        ["filing", "xbrl"],
        ["filing", "xbrl", "--url", "https://www.cnmv.es/a.xhtml", "--file", str(xhtml_file)],
        ["filing", "xbrl", "--file", str(xhtml_file), "--numeric-only", "--blocks-only"],
    ):
        assert runner.invoke(cli.app, bad).exit_code == 1


def test_filing_compare_cli_files_nif_years_and_validation(monkeypatch, tmp_path: Path) -> None:
    seen = []

    def fake_resolve(nif: str, older_year: int, newer_year: int):
        if older_year >= newer_year:
            raise ValueError("older year must be less than newer year")
        return (f"https://www.cnmv.es/{nif}/{older_year}.xhtml", f"https://www.cnmv.es/{nif}/{newer_year}.xhtml")

    def fake_compare(older_url, newer_url, database, **kwargs):
        seen.append((older_url, newer_url, kwargs))
        return {"mode": str(kwargs["mode"]), "change_count": 0, "changes": []}

    monkeypatch.setattr(cli, "resolve_year_urls", fake_resolve)
    monkeypatch.setattr(cli, "compare_filings", fake_compare)

    res = runner.invoke(
        cli.app, ["filing", "compare", "--nif", "A08001851", "--years", "2024", "2025", "--mode", "blocks"]
    )
    assert res.exit_code == 0
    assert seen[-1][0] == "https://www.cnmv.es/A08001851/2024.xhtml"
    assert seen[-1][1] == "https://www.cnmv.es/A08001851/2025.xhtml"
    assert seen[-1][2]["mode"] == CompareMode.blocks

    f1, f2 = tmp_path / "old.xhtml", tmp_path / "new.xhtml"
    res2 = runner.invoke(
        cli.app, ["filing", "compare", "--older-file", str(f1), "--newer-file", str(f2), "--mode", "blocks"]
    )
    assert res2.exit_code == 0
    assert seen[-1][2]["older_file"] == f1
    assert seen[-1][2]["newer_file"] == f2

    # Exercise real centralized year validation through CLI without network.
    monkeypatch.undo()
    from cnmv_cli import filing_delta

    monkeypatch.setattr(
        filing_delta,
        "fetch_filings",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("should not fetch")),
    )
    for bad in (
        ["filing", "compare"],
        ["filing", "compare", "--older-url", "https://www.cnmv.es/a"],
        ["filing", "compare", "--older-file", str(f1)],
        ["filing", "compare", "--nif", "A08001851"],
        ["filing", "compare", "--nif", "A08001851", "--years", "2025", "2025"],
        ["filing", "compare", "--nif", "A08001851", "--years", "2025", "2024"],
        ["filing", "compare", "--nif", "A08001851", "--years", "0", "2025"],
        ["filing", "compare", "--older-url", "https://www.cnmv.es/a", "--newer-file", str(f2)],
    ):
        assert runner.invoke(cli.app, bad).exit_code == 1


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


def test_issuer_commands_emit_json_and_handle_errors(monkeypatch) -> None:
    info = {
        "nif": "A08001851",
        "lei": "54930002KP75TLLLNO21",
        "short_name": "ACCIONA",
        "sector": "CONSTRUCCIÓN",
        "share_capital": "54.856.653,00 €",
        "source_url": "https://www.cnmv.es/portal/Consultas/ee/datosgenerales?nif=A08001851",
    }
    monkeypatch.setattr(cli, "fetch_issuer_info", lambda nif: info)
    res_info = runner.invoke(cli.app, ["issuer", "info", "--nif", "A08001851"])
    assert res_info.exit_code == 0
    assert json.loads(res_info.stdout) == info

    issuers = [{"nif": "A08001851", "name": "ACCIONA, S.A.", "detail_url": "https://www.cnmv.es/x"}]
    seen_sectors: list[str | None] = []
    monkeypatch.setattr(
        cli, "fetch_issuers", lambda *, sector=None: (seen_sectors.append(sector), issuers)[1]
    )
    res_list = runner.invoke(cli.app, ["issuer", "list", "--sector", "construccion"])
    assert res_list.exit_code == 0
    assert seen_sectors == ["construccion"]
    assert [json.loads(line) for line in res_list.stdout.splitlines()] == issuers

    dist = [{"group": "CONSTRUCCIÓN", "madrid": 8, "barcelona": 8, "bilbao": 8, "valencia": 8, "sibe": 7, "total_market": 8}]
    monkeypatch.setattr(cli, "fetch_issuer_distribution", lambda *, by: dist)
    res_dist = runner.invoke(cli.app, ["issuer", "distribution", "--by", "sector"])
    assert res_dist.exit_code == 0
    assert [json.loads(line) for line in res_dist.stdout.splitlines()] == dist

    seen_search: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        cli,
        "search_issuers",
        lambda query, *, all_entities=False: (
            seen_search.append((query, all_entities)),
            [{"entity_id": "A08000143", "name": "BANCO DE SABADELL, S.A.", "nif": "A08000143"}],
        )[1],
    )
    res_search = runner.invoke(cli.app, ["issuer", "search", "Sabadell", "--all-entities"])
    assert res_search.exit_code == 0
    assert seen_search == [("Sabadell", True)]
    assert json.loads(res_search.stdout)["nif"] == "A08000143"

    monkeypatch.setattr(
        cli, "fetch_issuers", lambda *, sector=None: (_ for _ in ()).throw(ValueError("unknown CNMV sector: foo"))
    )
    res_err = runner.invoke(cli.app, ["issuer", "list", "--sector", "foo"])
    assert res_err.exit_code == 1
    assert "unknown CNMV sector: foo" in res_err.stderr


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


def test_prospectus_list_emits_jsonl_and_forwards_options(monkeypatch) -> None:
    records = [
        {
            "kind": "admission",
            "registration_date": "02/03/2023",
            "registration_number": "138966",
            "title": "CÉDULAS HIPOTECARIAS",
            "documents": [],
        }
    ]
    seen: list[tuple[str, ProspectusKind, int | None]] = []

    def fake_fetch(nif: str, *, kind: ProspectusKind, latest: int | None):
        seen.append((nif, kind, latest))
        return records

    monkeypatch.setattr(cli, "fetch_prospectuses", fake_fetch)
    result = runner.invoke(
        cli.app,
        ["prospectus", "list", "--nif", "A08001851", "--kind", "admission", "--latest", "2"],
    )

    assert result.exit_code == 0
    assert seen == [("A08001851", ProspectusKind.admission, 2)]
    assert [json.loads(line) for line in result.stdout.splitlines()] == records

    seen.clear()
    default_result = runner.invoke(cli.app, ["prospectus", "list", "--nif", "A08001851"])
    assert default_result.exit_code == 0
    assert seen == [("A08001851", ProspectusKind.all, None)]

    monkeypatch.setattr(cli, "fetch_prospectuses", lambda *args, **kwargs: [])
    empty_result = runner.invoke(cli.app, ["prospectus", "list", "--nif", "Z99999999"])
    assert empty_result.exit_code == 0
    assert empty_result.stdout == ""


@pytest.mark.parametrize(
    "bad_args",
    [
        ["--kind", "opa"],
        ["--latest", "0"],
        ["--latest", "-2"],
    ],
)
def test_prospectus_list_rejects_invalid_kind_and_latest(
    monkeypatch, bad_args: list[str]
) -> None:
    called = False

    def fail_if_called(*args, **kwargs):
        nonlocal called
        called = True
        return []

    monkeypatch.setattr(cli, "fetch_prospectuses", fail_if_called)
    result = runner.invoke(cli.app, ["prospectus", "list", "--nif", "A08001851", *bad_args])
    assert result.exit_code == 2
    assert not called


@pytest.mark.parametrize(
    "error",
    [
        UpstreamError("CNMV request failed: 503"),
        MalformedPageError("missing table"),
        InvalidDocumentUrl("URL must use HTTPS on cnmv.es"),
    ],
)
def test_prospectus_list_returns_nonzero_on_errors(monkeypatch, error: Exception) -> None:
    monkeypatch.setattr(
        cli,
        "fetch_prospectuses",
        lambda *args, **kwargs: (_ for _ in ()).throw(error),
    )
    result = runner.invoke(cli.app, ["prospectus", "list", "--nif", "A08001851"])
    assert result.exit_code == 1
    assert str(error) in result.stderr


@pytest.mark.parametrize("subcommand", ["shareholders", "treasury", "holdings", "pacts"])
def test_ownership_subcommands_emit_jsonl_and_pass_latest(
    monkeypatch, subcommand: str
) -> None:
    records = [{"kind": subcommand, "filing_date": "10/08/2026"}]
    seen: list[tuple[str, str, int | None]] = []

    def fake_fetch(kind: str, nif: str, *, latest: int | None = None):
        seen.append((kind, nif, latest))
        return records

    monkeypatch.setattr(cli, "fetch_ownership", fake_fetch)
    result = runner.invoke(
        cli.app, ["ownership", subcommand, "--nif", "A08001851", "--latest", "2"]
    )
    assert result.exit_code == 0
    assert seen == [(subcommand, "A08001851", 2)]
    assert [json.loads(line) for line in result.stdout.splitlines()] == records


def test_ownership_empty_and_error_handling(monkeypatch) -> None:
    monkeypatch.setattr(cli, "fetch_ownership", lambda *a, **kw: [])
    empty = runner.invoke(cli.app, ["ownership", "holdings", "--nif", "A28015865"])
    assert empty.exit_code == 0
    assert empty.stdout == ""

    bad_latest = runner.invoke(
        cli.app, ["ownership", "pacts", "--nif", "A08001851", "--latest", "0"]
    )
    assert bad_latest.exit_code != 0

    for error in (
        UpstreamError("CNMV request failed: 503"),
        MalformedPageError("missing list"),
        cli.InvalidDocumentUrl("URL must use HTTPS on cnmv.es"),
    ):
        monkeypatch.setattr(
            cli,
            "fetch_ownership",
            lambda *a, error=error, **kw: (_ for _ in ()).throw(error),
        )
        res = runner.invoke(cli.app, ["ownership", "treasury", "--nif", "A08001851"])
        assert res.exit_code == 1
        assert str(error) in res.stderr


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
