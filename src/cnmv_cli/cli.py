from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path
from typing import Annotated

import typer

from ._http import CacheMode
from .compliance import (
    DEFAULT_MAX_PAGES,
    EntityRegistry,
    WarningSource,
    fetch_entities,
    fetch_sanctions,
    search_warnings,
)
from .download import InvalidDocumentUrl, download_document
from .filing_delta import DeltaStoreError, UnsupportedDocumentError, compare_filings
from .filings import (
    FilingRole,
    MalformedPageError,
    UpstreamError,
    fetch_filings,
    filter_filings,
)

app = typer.Typer(
    help="Query and download official CNMV filings and compliance registers.",
    no_args_is_help=True,
)
filing_app = typer.Typer(help="Work with annual filings.", no_args_is_help=True)
warning_app = typer.Typer(
    help="Search CNMV and foreign regulator fraud warnings.", no_args_is_help=True
)
sanction_app = typer.Typer(
    help="List CNMV public sanctions register entries.", no_args_is_help=True
)
entity_app = typer.Typer(
    help="List authorized entities from CNMV public registers.", no_args_is_help=True
)
app.add_typer(filing_app, name="filing")
app.add_typer(warning_app, name="warning")
app.add_typer(sanction_app, name="sanction")
app.add_typer(entity_app, name="entity")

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
MaxPagesOption = Annotated[
    int,
    typer.Option("--max-pages", min=1, help="Maximum pages to fetch per listing."),
]
JsonOption = Annotated[
    bool,
    typer.Option("--json", help="Emit one JSON array instead of JSON Lines."),
]


def _emit_records(records: list[dict[str, object]], *, as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps(records, ensure_ascii=False, separators=(",", ":")))
        return
    for record in records:
        typer.echo(json.dumps(record, ensure_ascii=False, separators=(",", ":")))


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


@warning_app.command("search")
def warning_search(
    query: str | None = typer.Argument(
        None, help="Optional entity or domain substring to search."
    ),
    source: WarningSource = typer.Option(
        WarningSource.all, "--source", help="Warning source: cnmv, foreign, or all."
    ),
    latest: int | None = typer.Option(
        None, "--latest", min=1, help="Return only the N most recent warnings."
    ),
    max_pages: MaxPagesOption = DEFAULT_MAX_PAGES,
    as_json: JsonOption = False,
    cache: CacheOption = CacheMode.off,
    cache_dir: CacheDirOption = None,
) -> None:
    """Search or list CNMV and foreign regulator fraud warnings."""
    try:
        records = search_warnings(
            query,
            source=source,
            latest=latest,
            max_pages=max_pages,
            cache_mode=cache,
            cache_dir=cache_dir,
        )
    except (InvalidDocumentUrl, UpstreamError, MalformedPageError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    _emit_records(records, as_json=as_json)


@sanction_app.command("list")
def sanction_list(
    entity: str | None = typer.Option(
        None, "--entity", help="Case-insensitive substring to match in resolutions."
    ),
    since: str | None = typer.Option(
        None, "--since", help="Include only sanctions recorded on or after YYYY-MM-DD."
    ),
    latest: int | None = typer.Option(
        None, "--latest", min=1, help="Return only the N most recent matching sanctions."
    ),
    max_pages: MaxPagesOption = DEFAULT_MAX_PAGES,
    as_json: JsonOption = False,
    cache: CacheOption = CacheMode.off,
    cache_dir: CacheDirOption = None,
) -> None:
    """List entries from the CNMV public sanctions register."""
    since_date = _parse_iso_date(since)
    try:
        records = fetch_sanctions(
            entity=entity,
            since=since_date,
            latest=latest,
            max_pages=max_pages,
            cache_mode=cache,
            cache_dir=cache_dir,
        )
    except (InvalidDocumentUrl, UpstreamError, MalformedPageError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    _emit_records(records, as_json=as_json)


@entity_app.command("list")
def entity_list(
    registry: EntityRegistry = typer.Option(
        ...,
        "--registry",
        help="Register: esi, esi-foreign, eafi, crowdfunding, roft, ecr, or sgeic.",
    ),
    search: str | None = typer.Option(
        None, "--search", help="Case-insensitive substring filter."
    ),
    latest: int | None = typer.Option(
        None, "--latest", min=1, help="Return only the N most recently registered entities."
    ),
    max_pages: MaxPagesOption = DEFAULT_MAX_PAGES,
    as_json: JsonOption = False,
    cache: CacheOption = CacheMode.off,
    cache_dir: CacheDirOption = None,
) -> None:
    """List authorized entities from a CNMV public register."""
    try:
        records = fetch_entities(
            registry,
            search=search,
            latest=latest,
            max_pages=max_pages,
            cache_mode=cache,
            cache_dir=cache_dir,
        )
    except (InvalidDocumentUrl, UpstreamError, MalformedPageError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    _emit_records(records, as_json=as_json)
