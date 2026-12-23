from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path
from typing import Annotated

import typer

from ._http import CacheMode
from .download import InvalidDocumentUrl, download_document
from .filing_delta import DeltaStoreError, UnsupportedDocumentError, compare_filings
from .filings import (
    FilingRole,
    MalformedPageError,
    UpstreamError,
    fetch_filings,
    filter_filings,
)
from .issuers import (
    DistributionBy,
    fetch_issuer_distribution,
    fetch_issuer_info,
    fetch_issuers,
    search_issuers,
)

app = typer.Typer(
    help="Query and download official CNMV filings.", no_args_is_help=True
)
filing_app = typer.Typer(help="Work with annual filings.", no_args_is_help=True)
issuer_app = typer.Typer(
    help="Inspect and discover CNMV issuers.", no_args_is_help=True
)
app.add_typer(filing_app, name="filing")
app.add_typer(issuer_app, name="issuer")

CacheOption = Annotated[
    CacheMode,
    typer.Option(
        "--cache",
        help="Local SHA-256 cache policy: auto, only, refresh, or off.",
    ),
]
CacheDirOption = Annotated[
    Path | None,
    typer.Option(
        "--cache-dir",
        help="Cache directory (defaults to CNMV_CACHE_DIR or ~/.cache/cnmv-cli).",
    ),
]


def _parse_iso_date(value: str | None) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        typer.echo(
            f"Error: invalid --since date (expected YYYY-MM-DD): {value}", err=True
        )
        raise typer.Exit(1) from exc


@filing_app.command("list")
def filing_list(
    nif: str = typer.Option(..., "--nif", help="Issuer tax identification number."),
    year: int | None = typer.Option(
        None,
        "--year",
        min=1,
        max=9999,
        help="Include only filings with period_end in this year.",
    ),
    since: str | None = typer.Option(
        None, "--since", help="Include only filings with period_end >= YYYY-MM-DD."
    ),
    latest: int | None = typer.Option(
        None,
        "--latest",
        min=1,
        help="Return only the N most recent matching filings.",
    ),
    role: FilingRole | None = typer.Option(
        None, "--role", help="Include only filings offering this document role."
    ),
    only_qualified: bool = typer.Option(
        False,
        "--only-qualified",
        help="Include only filings with a qualified or modified audit opinion.",
    ),
) -> None:
    """List annual filings as JSON Lines."""
    since_date = _parse_iso_date(since)
    try:
        filings = fetch_filings(nif)
    except (InvalidDocumentUrl, UpstreamError, MalformedPageError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc

    filtered = filter_filings(
        filings,
        year=year,
        since=since_date,
        role=role,
        only_qualified=only_qualified,
        latest=latest,
    )
    for filing in filtered:
        typer.echo(json.dumps(filing, ensure_ascii=False, separators=(",", ":")))


@filing_app.command("download")
def filing_download(
    url: str = typer.Option(..., "--url", help="Explicit HTTPS CNMV document URL."),
    output: Path = typer.Option(..., "--output", help="Destination file path."),
    cache: CacheOption = CacheMode.auto,
    cache_dir: CacheDirOption = None,
) -> None:
    """Download one CNMV document and print JSON provenance."""
    try:
        provenance = download_document(
            url, output, cache_mode=cache, cache_dir=cache_dir
        )
    except (InvalidDocumentUrl, UpstreamError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc

    typer.echo(json.dumps(provenance, ensure_ascii=False, separators=(",", ":")))


@filing_app.command("compare")
def filing_compare(
    older_url: str = typer.Option(..., "--older-url", help="Older CNMV XHTML URL."),
    newer_url: str = typer.Option(..., "--newer-url", help="Newer CNMV XHTML URL."),
    database: Path = typer.Option(
        Path(".cnmv-filing-delta"),
        "--database",
        help="Persistent local SQLite database directory.",
    ),
    cache: CacheOption = CacheMode.auto,
    cache_dir: CacheDirOption = None,
) -> None:
    """Compare visible text in two explicitly selected XHTML filings."""
    try:
        result = compare_filings(
            older_url, newer_url, database, cache_mode=cache, cache_dir=cache_dir
        )
    except (
        InvalidDocumentUrl,
        UnsupportedDocumentError,
        DeltaStoreError,
        UpstreamError,
        sqlite3.Error,
        OSError,
    ) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc

    typer.echo(json.dumps(result, ensure_ascii=False, separators=(",", ":")))


def _emit_json(value: object) -> None:
    typer.echo(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


@issuer_app.command("info")
def issuer_info(
    nif: str = typer.Option(..., "--nif", help="Issuer tax identification number."),
) -> None:
    """Show official CNMV general profile and LEI for one issuer."""
    try:
        _emit_json(fetch_issuer_info(nif))
    except (InvalidDocumentUrl, UpstreamError, MalformedPageError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc


@issuer_app.command("list")
def issuer_list(
    sector: str | None = typer.Option(
        None, "--sector", help="Filter by CNMV sector code or name."
    ),
) -> None:
    """List registered CNMV issuers as JSON Lines."""
    try:
        for issuer in fetch_issuers(sector=sector):
            _emit_json(issuer)
    except (InvalidDocumentUrl, UpstreamError, MalformedPageError, ValueError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc


@issuer_app.command("distribution")
def issuer_distribution(
    by: DistributionBy = typer.Option(
        DistributionBy.exchange,
        "--by",
        help="Aggregate distribution table: exchange or sector.",
    ),
) -> None:
    """Show official CNMV listed-issuer count distribution by exchange or sector."""
    try:
        for row in fetch_issuer_distribution(by=by):
            _emit_json(row)
    except (InvalidDocumentUrl, UpstreamError, MalformedPageError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc


@issuer_app.command("search")
def issuer_search(
    query: str = typer.Argument(..., help="Issuer name or NIF search text."),
    all_entities: bool = typer.Option(
        False, "--all-entities", help="Search across all CNMV registers."
    ),
) -> None:
    """Search CNMV issuers (or all CNMV entities with --all-entities) as JSON Lines."""
    try:
        for item in search_issuers(query, all_entities=all_entities):
            _emit_json(item)
    except (InvalidDocumentUrl, UpstreamError, MalformedPageError, ValueError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
