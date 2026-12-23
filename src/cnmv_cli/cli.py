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
from .ownership import fetch_ownership

app = typer.Typer(
    help="Query and download official CNMV filings.", no_args_is_help=True
)
filing_app = typer.Typer(help="Work with annual filings.", no_args_is_help=True)
ownership_app = typer.Typer(
    help="Query ownership, treasury shares, cross-holdings, and shareholder pacts.",
    no_args_is_help=True,
)
app.add_typer(filing_app, name="filing")
app.add_typer(ownership_app, name="ownership")

NifOption = Annotated[
    str,
    typer.Option("--nif", help="Issuer tax identification number."),
]
LatestOption = Annotated[
    int | None,
    typer.Option(
        "--latest",
        min=1,
        help="Return only the N most recent matching records.",
    ),
]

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


def _emit_ownership(kind: str, nif: str, latest: int | None) -> None:
    try:
        records = fetch_ownership(kind, nif, latest=latest)
    except (InvalidDocumentUrl, UpstreamError, MalformedPageError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc

    for record in records:
        typer.echo(json.dumps(record, ensure_ascii=False, separators=(",", ":")))


@ownership_app.command("shareholders")
def ownership_shareholders(nif: NifOption, latest: LatestOption = None) -> None:
    """List significant shareholder notifications as JSON Lines."""
    _emit_ownership("shareholders", nif, latest)


@ownership_app.command("treasury")
def ownership_treasury(nif: NifOption, latest: LatestOption = None) -> None:
    """List treasury share (autocartera) notifications as JSON Lines."""
    _emit_ownership("treasury", nif, latest)


@ownership_app.command("holdings")
def ownership_holdings(nif: NifOption, latest: LatestOption = None) -> None:
    """List listed companies in which the issuer holds a stake as JSON Lines."""
    _emit_ownership("holdings", nif, latest)


@ownership_app.command("pacts")
def ownership_pacts(nif: NifOption, latest: LatestOption = None) -> None:
    """List shareholder pact communications as JSON Lines."""
    _emit_ownership("pacts", nif, latest)
