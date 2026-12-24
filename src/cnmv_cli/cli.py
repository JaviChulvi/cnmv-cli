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
from .filing_delta import (
    CompareMode,
    DeltaStoreError,
    compare_filings,
    resolve_year_urls,
)
from .filings import (
    FilingRole,
    MalformedPageError,
    UpstreamError,
    fetch_filings,
    filter_filings,
)
from .governance import OircType, fetch_iagc, fetch_iarc, fetch_oirc
from .interim import fetch_interim_filings
from .issuers import (
    DistributionBy,
    fetch_issuer_distribution,
    fetch_issuer_info,
    fetch_issuers,
    search_issuers,
)
from .ownership import fetch_ownership
from .prospectuses import ProspectusKind, fetch_prospectuses
from .xbrl import XbrlError, extract_facts, extract_facts_from_url

app = typer.Typer(
    help="Query and download official CNMV filings and compliance registers.",
    no_args_is_help=True,
)
filing_app = typer.Typer(
    help="Work with annual and interim filings.", no_args_is_help=True
)
issuer_app = typer.Typer(
    help="Inspect and discover CNMV issuers.", no_args_is_help=True
)
governance_app = typer.Typer(
    help="Query corporate governance (IAGC), remuneration (IARC), and OIRC filings.",
    no_args_is_help=True,
)
prospectus_app = typer.Typer(
    help="List capital markets prospectuses and book-entry registrations.",
    no_args_is_help=True,
)
ownership_app = typer.Typer(
    help="Query ownership, treasury shares, cross-holdings, and shareholder pacts.",
    no_args_is_help=True,
)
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
app.add_typer(issuer_app, name="issuer")
app.add_typer(governance_app, name="governance")
app.add_typer(prospectus_app, name="prospectus")
app.add_typer(ownership_app, name="ownership")
app.add_typer(warning_app, name="warning")
app.add_typer(sanction_app, name="sanction")
app.add_typer(entity_app, name="entity")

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


def _emit_jsonl(records: list[dict[str, object]]) -> None:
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
    _emit_jsonl(filtered)


@filing_app.command("interim")
def filing_interim(
    nif: str = typer.Option(..., "--nif", help="Issuer tax identification number."),
    since: str | None = typer.Option(
        None, "--since", help="Include only filings with publication_date >= YYYY-MM-DD."
    ),
    latest: int | None = typer.Option(
        None,
        "--latest",
        min=1,
        help="Return only the N most recent matching filings.",
    ),
    include_docs: bool = typer.Option(
        False,
        "--include-docs/--no-include-docs",
        help="Fetch detail pages to include period metadata and document URLs.",
    ),
) -> None:
    """List interim financial reports (IFI) as JSON Lines."""
    since_date = _parse_iso_date(since)
    try:
        filings = fetch_interim_filings(
            nif, include_docs=include_docs, latest=latest, since=since_date
        )
    except (InvalidDocumentUrl, UpstreamError, MalformedPageError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc

    for filing in filings:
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


def _fail(message: str) -> None:
    typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(1)


@filing_app.command("xbrl")
def filing_xbrl(
    url: str | None = typer.Option(None, "--url", help="Explicit HTTPS CNMV XHTML or ZIP URL."),
    file: Path | None = typer.Option(None, "--file", help="Local XHTML, HTML, or ESEF ZIP path."),
    concept: str | None = typer.Option(None, "--concept", help="Filter facts whose concept contains this substring."),
    numeric_only: bool = typer.Option(False, "--numeric-only", help="Emit only ix:nonFraction numeric facts."),
    blocks_only: bool = typer.Option(False, "--blocks-only", help="Emit only ix:nonNumeric narrative blocks."),
    cache: CacheOption = CacheMode.auto,
    cache_dir: CacheDirOption = None,
) -> None:
    """Extract Inline XBRL (ESEF) facts as JSON Lines."""
    if (url is None) == (file is None):
        _fail("specify exactly one of --url or --file")
    if numeric_only and blocks_only:
        _fail("--numeric-only and --blocks-only are mutually exclusive")
    kind = "numeric" if numeric_only else "block" if blocks_only else None
    try:
        facts = (
            extract_facts_from_url(url, concept=concept, kind=kind, cache_mode=cache, cache_dir=cache_dir)
            if url is not None
            else extract_facts(file, concept=concept, kind=kind)  # type: ignore[arg-type]
        )
    except (InvalidDocumentUrl, UpstreamError, XbrlError, OSError) as exc:
        _fail(str(exc))
    for fact in facts:
        typer.echo(json.dumps(fact, ensure_ascii=False, separators=(",", ":")))


@filing_app.command("compare")
def filing_compare(
    older_url: str | None = typer.Option(None, "--older-url", help="Older CNMV XHTML or ZIP URL."),
    newer_url: str | None = typer.Option(None, "--newer-url", help="Newer CNMV XHTML or ZIP URL."),
    older_file: Path | None = typer.Option(None, "--older-file", help="Older local XHTML, HTML, or ESEF ZIP file."),
    newer_file: Path | None = typer.Option(None, "--newer-file", help="Newer local XHTML, HTML, or ESEF ZIP file."),
    nif: str | None = typer.Option(None, "--nif", help="Issuer NIF shortcut (use with --years)."),
    years: tuple[int, int] | None = typer.Option(None, "--years", help="Older and newer filing years (use with --nif)."),
    mode: CompareMode = typer.Option(CompareMode.text, "--mode", help="Comparison mode: text or blocks."),
    database: Path = typer.Option(
        Path(".cnmv-filing-delta"),
        "--database",
        help="Persistent local SQLite database directory (text mode).",
    ),
    cache: CacheOption = CacheMode.auto,
    cache_dir: CacheDirOption = None,
) -> None:
    """Compare two CNMV XHTML/HTML or ESEF ZIP filings."""
    has_urls = older_url is not None or newer_url is not None
    has_files = older_file is not None or newer_file is not None
    has_nif_years = nif is not None or years is not None
    if sum((has_urls, has_files, has_nif_years)) != 1:
        _fail("specify exactly one input pair: --older-url/--newer-url, --older-file/--newer-file, or --nif/--years")
    if has_urls and (older_url is None or newer_url is None):
        _fail("--older-url and --newer-url must be provided together")
    if has_files and (older_file is None or newer_file is None):
        _fail("--older-file and --newer-file must be provided together")
    if has_nif_years and (nif is None or years is None):
        _fail("--nif and --years must be provided together")
    try:
        if has_nif_years:
            assert nif is not None and years is not None
            older_url, newer_url = resolve_year_urls(nif, years[0], years[1])
        result = compare_filings(
            older_url, newer_url, database,
            older_file=older_file, newer_file=newer_file,
            mode=mode, cache_mode=cache, cache_dir=cache_dir,
        )
    except (ValueError, DeltaStoreError, UpstreamError, sqlite3.Error, OSError) as exc:
        _fail(str(exc))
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


@governance_app.command("iagc")
def governance_iagc(
    nif: str = typer.Option(..., "--nif", help="Issuer tax identification number."),
    include_additional: bool = typer.Option(
        False,
        "--include-additional",
        help="Also query additional IAGC information (TipoInforme=1).",
    ),
    latest: int | None = typer.Option(
        None,
        "--latest",
        min=1,
        help="Return only the N most recent records.",
    ),
) -> None:
    """List Corporate Governance Reports (IAGC) as JSON Lines."""
    try:
        records = fetch_iagc(
            nif, include_additional=include_additional, latest=latest
        )
    except (InvalidDocumentUrl, UpstreamError, MalformedPageError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    _emit_jsonl(records)


@governance_app.command("iarc")
def governance_iarc(
    nif: str = typer.Option(..., "--nif", help="Issuer tax identification number."),
    latest: int | None = typer.Option(
        None,
        "--latest",
        min=1,
        help="Return only the N most recent records.",
    ),
) -> None:
    """List Director Remuneration Reports (IARC) as JSON Lines."""
    try:
        records = fetch_iarc(nif, latest=latest)
    except (InvalidDocumentUrl, UpstreamError, MalformedPageError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    _emit_jsonl(records)


@governance_app.command("oirc")
def governance_oirc(
    nif: str = typer.Option(..., "--nif", help="Issuer tax identification number."),
    oirc_type: OircType = typer.Option(
        ..., "--type", help="Other Regulated & Corporate Information (OIRC) category."
    ),
    latest: int | None = typer.Option(
        None,
        "--latest",
        min=1,
        help="Return only the N most recent records.",
    ),
) -> None:
    """List Other Regulated & Corporate Information (OIRC) filings as JSON Lines."""
    try:
        records = fetch_oirc(nif, oirc_type=oirc_type, latest=latest)
    except (InvalidDocumentUrl, UpstreamError, MalformedPageError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    _emit_jsonl(records)


@prospectus_app.command("list")
def prospectus_list(
    nif: str = typer.Option(..., "--nif", help="Issuer tax identification number."),
    kind: ProspectusKind = typer.Option(
        ProspectusKind.all,
        "--kind",
        help="Prospectus kind: admission, issuance, book-entry, or all.",
    ),
    latest: int | None = typer.Option(
        None,
        "--latest",
        min=1,
        help="Return only the N most recent matching records.",
    ),
) -> None:
    """List capital markets prospectuses (excluding OPAs) as JSON Lines."""
    try:
        records = fetch_prospectuses(nif, kind=kind, latest=latest)
    except (InvalidDocumentUrl, UpstreamError, MalformedPageError, ValueError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    _emit_jsonl(records)


def _emit_ownership(kind: str, nif: str, latest: int | None) -> None:
    try:
        records = fetch_ownership(kind, nif, latest=latest)
    except (InvalidDocumentUrl, UpstreamError, MalformedPageError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    _emit_jsonl(records)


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
