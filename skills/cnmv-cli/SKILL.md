---
name: cnmv-cli
description: Retrieve and compare CNMV annual filings safely.
version: 0.1.0
author: Javi Chulvi (JaviChulvi), Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [CNMV, filings, finance, CLI]
    related_skills: []
---

# CNMV CLI Skill

Use this repository's `cnmv` command to discover official annual filings, download an explicitly selected CNMV document, extract Inline XBRL (ESEF) facts, and compare two XHTML/HTML or ESEF ZIP filings. It returns machine-readable source data, iXBRL facts, and text or narrative-block deltas; it does not decide materiality.

## When to Use

- A task needs official CNMV annual-filing metadata, source URLs, or document provenance.
- A task needs deterministic Inline XBRL numeric facts or narrative blocks from an ESEF XHTML/HTML filing or ZIP package.
- A task needs a reproducible visible-text or iXBRL narrative-block delta between two CNMV filings (by URL, local file, or `--nif --years`).
- Do not use it for filings outside CNMV or a claim that a delta is a financial-materiality analysis.

## Prerequisites

- Run commands from the repository root through `terminal`.
- Use `uv sync --all-groups` before the first local command when `.venv` is absent or dependencies changed.
- The CLI accepts an issuer NIF for discovery. Document operations accept only explicit HTTPS URLs on `cnmv.es` or its subdomains.

## Quick Reference

```text
terminal(command="uv run cnmv issuer info --nif A08001851", timeout=120)
terminal(command="uv run cnmv issuer list --sector construccion", timeout=120)
terminal(command="uv run cnmv issuer distribution --by exchange", timeout=120)
terminal(command="uv run cnmv issuer search 'Sabadell'", timeout=120)
terminal(command="uv run cnmv issuer search 'Sabadell' --all-entities", timeout=120)
terminal(command="uv run cnmv filing list --nif A08001851 --latest 2 --role consolidated_xhtml", timeout=120)
terminal(command="uv run cnmv filing interim --nif A08001851 --latest 3 --include-docs", timeout=120)
terminal(command="uv run cnmv filing download --url 'https://www.cnmv.es/…' --output downloads/filing.xhtml --cache auto", timeout=360)
terminal(command="uv run cnmv filing xbrl --url 'https://www.cnmv.es/…' --numeric-only --cache auto", timeout=360)
terminal(command="uv run cnmv filing compare --older-url 'https://www.cnmv.es/…' --newer-url 'https://www.cnmv.es/…' --database .cnmv-filing-delta", timeout=900)
terminal(command="uv run cnmv filing compare --nif A08001851 --years 2024 2025 --mode blocks --cache auto", timeout=900)
terminal(command="uv run cnmv governance iagc --nif A08001851 --latest 3", timeout=120)
terminal(command="uv run cnmv governance iarc --nif A08001851 --latest 3", timeout=120)
terminal(command="uv run cnmv governance oirc --nif A08001851 --type agm --latest 3", timeout=120)
terminal(command="uv run cnmv prospectus list --nif A08001851 --kind all", timeout=120)
terminal(command="uv run cnmv prospectus list --nif A08001851 --kind admission --latest 2", timeout=120)
terminal(command="uv run cnmv ownership shareholders --nif A08001851 --latest 5", timeout=120)
terminal(command="uv run cnmv ownership treasury --nif A08001851", timeout=120)
terminal(command="uv run cnmv ownership holdings --nif A08001851", timeout=120)
terminal(command="uv run cnmv ownership pacts --nif A08001851 --latest 5", timeout=120)
terminal(command="uv run cnmv warning search 'crypto' --source all --latest 10", timeout=120)
terminal(command="uv run cnmv sanction list --latest 5", timeout=120)
terminal(command="uv run cnmv entity list --registry esi --latest 10", timeout=120)
```

## Procedure

0. Discover issuers or resolve a NIF/LEI when needed.
   - `uv run cnmv issuer search "<query>"` searches CNMV's Datos Generales issuer directory (`Busqueda.aspx?id=1`) accent/case-insensitively by name or NIF; add `--all-entities` to query across all CNMV registers (`BusquedaPorEntidad.aspx`).
   - `uv run cnmv issuer list [--sector <code-or-name>]` lists registered CNMV issuers as JSON Lines; `uv run cnmv issuer distribution --by exchange|sector` returns official aggregate listed-issuer count tables from `DistribucionPorBolsas.aspx` / `DistribucionPorSectores.aspx`.
   - `uv run cnmv issuer info --nif <NIF>` returns one JSON object (`nif` and `source_url`, plus `lei`, `short_name`, `sector`, and `share_capital` when available) from `datosgenerales.aspx`.

1. Discover filings with `terminal(command="uv run cnmv filing list --nif <NIF>", timeout=120)`.
   - Treat stdout as JSON Lines: parse one JSON object per line, not one JSON array.
   - If stdout has no filing objects, stop and report that CNMV returned no filings for the supplied NIF. Do not construct a document URL.
   - Confirm each usable annual `filing list` record has `registration_number`, `period_end`, `publication_date`, `auditor`, `audit_flags`, and `documents`.
   - Use `--year`, `--since YYYY-MM-DD`, `--latest N`, `--role <role>`, or `--only-qualified` to narrow `filing list` results without losing full-history `audit_flags.auditor_changed`.
   - For interim financial reports (IFI), run `uv run cnmv filing interim --nif <NIF> [--since YYYY-MM-DD] [--latest N] [--include-docs]`. Each default record has `registration_number`, `publication_date`, `report_type`, and `detail_url`; adding `--include-docs` (applied after `--since`/`--latest`) adds period metadata (`period_start`, `period_end`, `fiscal_year`, `semester`/`quarter`) and `documents` (`pdf` / `xbrl_xml` URLs compatible with `filing download`).

2. Select source documents deliberately.
   - For a consolidated annual-report delta, choose one `documents` entry whose `role` is `consolidated_xhtml` from each of two filings.
   - Interpret CNMV `period_end` values as `DD/MM/YYYY` dates; do not sort their raw strings lexicographically. Order `--older-url` and `--newer-url` chronologically, not by website listing order.
   - Use `individual_xhtml` only when the task explicitly concerns issuer-only accounts. Both `consolidated_xhtml` and `consolidated_zip` (ESEF packages with `.xhtml` or `.html` reports) are supported by `filing xbrl` and `filing compare`.
   - If either selected period has no document with the requested role, stop and report that no comparable official XHTML pair is available. Before comparison, retain each selected filing's `registration_number`, `period_end`, and document role alongside its URL.

3. Download when a stable local copy or independently verifiable provenance is needed.
   - Run `terminal(command="uv run cnmv filing download --url '<CNMV XHTML URL>' --output downloads/<issuer>-<period>.xhtml", timeout=360)`.
   - Use `--cache auto|only|refresh|off` (default `auto`) and `--cache-dir` (or `CNMV_CACHE_DIR`) to control the local SHA-256-verified cache.
   - Use a new task-specific output path. If the requested output already exists, do not replace it unless the task explicitly authorizes overwrite.
   - Parse its one JSON object and retain `final_url`, `sha256`, `byte_count`, `content_type`, and `output_path` with any downstream result.

4. Extract Inline XBRL facts when structured figures or tagged narrative blocks are needed.
   - Run `terminal(command="uv run cnmv filing xbrl --url '<CNMV URL>' --numeric-only", timeout=360)` or pass `--file <local-path>` (accepts `.xhtml`, `.html`, or `.zip`).
   - Filter with `--concept <substring>` and `--numeric-only` or `--blocks-only`. Output is JSON Lines with `kind` (`numeric` | `block`), `concept`, `context_id`, `period`, `dimensions`, and `document_sha256`.

5. Compare two selected filings.
   - Run `terminal(command="uv run cnmv filing compare --older-url '<OLDER_URL>' --newer-url '<NEWER_URL>' --database .cnmv-filing-delta", timeout=900)`, or use `--older-file`/`--newer-file` for local files, or `--nif <NIF> --years <OLDER> <NEWER>` (`OLDER < NEWER`) to auto-resolve consolidated filings.
   - Pass `--mode text` (default, SQLite-persisted visible-text chunks) or `--mode blocks` (aligns `ix:nonNumeric` blocks by namespace-resolved `(concept, dimensions)` with `YYYY-MM-DD` taxonomy-date normalization, joining duplicate keys in document order, and reports `concept`, `dimensions`, `new_text`, `older_text`, `distance`).
   - Parse stdout as one JSON object containing `older`, `newer`, `change_count`, and `changes` (plus `"mode":"blocks"` in blocks mode).

6. Interpret and verify results before reporting them.
   - In `--mode text`, `change_count` counts newer visible-text chunks not present verbatim in the older filing, and `changes` returns at most 100 entries with `new_text`, `closest_old_text`, and cosine `distance`.
   - In `--mode blocks`, `change_count` counts changed or added `(concept, dimensions)` narrative groups, and `changes` returns at most 100 entries with `concept`, `dimensions`, `new_text`, `older_text` (`null` if added), and cosine `distance`.
   - Do not infer that a distance proves equality, financial importance, a numerical calculation, or an accounting restatement. Review the cited source text for any material conclusion.
   - Confirm both `older` and `newer` include a non-empty `url` (URL or `--nif --years` inputs) or `path` (`--older-file`/`--newer-file` inputs), a 64-character `sha256`, and positive `byte_count` values. Confirm `change_count >= len(changes)` and `len(changes) <= 100`.
   - Report the selected filing periods, registration numbers, document role, and the two SHA-256 values with any external comparison result.

7. Query corporate governance, remuneration, and OIRC filings when needed.
   - `governance iagc --nif <NIF> [--include-additional] [--latest N]` lists Annual Corporate Governance Reports (with optional `TipoInforme=1` additional rows), amendment metadata, `extension` (validated `https://*.cnmv.es` URL, plain text, or `null`), and required `document_url`.
   - `governance iarc --nif <NIF> [--latest N]` lists Director Remuneration Reports (`TipoInforme=6`).
   - `governance oirc --nif <NIF> --type <type> [--latest N]` queries OIRC categories (`gov-payments`, `home-state`, `share-rights`, `related-party`, `agm`, `loyalty-regime`, `loyalty-register`, `parity`). Recognized CNMV no-data responses exit `0` with no JSONL lines.
   - Paginated queries follow up to 10 pages by default. Every returned record guarantees a validated `https://*.cnmv.es` `document_url` that can be passed directly to `filing download`.

8. Discover capital markets prospectuses (excluding OPAs) with `terminal(command="uv run cnmv prospectus list --nif <NIF> --kind all", timeout=120)`.
   - `--kind` accepts `admission`, `issuance`, `book-entry`, or `all` (default); `--latest N` returns the N most recent matching records.
   - Treat stdout as JSON Lines. Valid empty CNMV responses produce zero lines (exit 0). All emitted document and detail URLs are validated HTTPS `cnmv.es` URLs; pass downloadable `documents[*].url` values to `cnmv filing download` when a local PDF copy is needed.
   - Pagination follows CNMV GET `?page=` links up to 10 pages per kind.

9. Query ownership structure when needed (`shareholders`, `treasury`, `holdings`, `pacts`).
   - Run `terminal(command="uv run cnmv ownership <subcommand> --nif <NIF> [--latest N]", timeout=120)`.
   - Treat stdout as JSON Lines; an empty response with exit code `0` means CNMV reports no records for that sub-register.
   - Any returned `document_url` is validated against `https://*.cnmv.es` and can be downloaded via `cnmv filing download`.

10. Query compliance registers when checking unauthorized entities, sanctions, or authorized firms.
    - `cnmv warning search [QUERY] --source cnmv|foreign|all --latest N --max-pages N [--json] [--cache ...]` queries CNMV unauthorized-entity warnings (`tipo=1`) and foreign-regulator warnings (`tipo=6`). Omit `QUERY` to list latest warnings.
    - `cnmv sanction list [--entity SUBSTRING] [--since YYYY-MM-DD] [--latest N] [--max-pages N] [--json] [--cache ...]` lists entries from the CNMV public sanctions register (`verRegSanciones.aspx`). Increase `--max-pages` (e.g. `20`) when searching older sanctions by `--entity`.
    - `cnmv entity list --registry <slug> [--search SUBSTRING] [--latest N] [--max-pages N] [--json] [--cache ...]` lists authorized entities for `esi`, `esi-foreign`, `eafi`, `crowdfunding`, `roft`, `ecr`, or `sgeic`.
    - All three commands emit JSON Lines by default (or a JSON array with `--json`) and validate all emitted CNMV URLs (`https://*.cnmv.es`).

## Error Handling

- Exit code `1` with an error containing `must use HTTPS on cnmv.es` means the source URL or a redirect is outside the allowed official origin. Obtain a URL from `filing list`; do not bypass the guard.
- `unsupported content type` means the response is not HTML/XHTML. Select a `consolidated_xhtml` or `individual_xhtml` URL instead of a ZIP/PDF endpoint.
- `HTML/XHTML document has no body` or `has no visible text` means the response cannot be compared safely. Preserve the failing URL and content type; do not present a partial delta.
- `CNMV request failed: [retryable]` identifies a timeout, connection/transport failure, or temporary HTTP status (408, 429, 500, 502, 503, 504). Retry once after 60 seconds, then report the failure; do not substitute another source. Request errors include the exception type and URL. Errors without this marker, including permanent HTTP errors, certificate failures, and malformed pages, should not be retried.

## Development Verification

After changing this CLI or this skill, run:

```text
terminal(command="uv sync --all-groups && uv run pytest -q && uv run ruff check . && uv run python -m compileall -q src tests && uv lock --check && git diff --check", timeout=600)
```

For a live end-to-end check, first call `filing list`, retain the selected metadata, then compare two real `consolidated_xhtml` URLs with a disposable database directory. Remove generated database directories before staging.

`CNMV_LIVE_TESTS=1 uv run pytest -v -s tests/test_live.py` runs the live smoke plus offline tests of its retry/deadline handling. The live smoke retries each command up to twice on `[retryable]` failures, waiting 60 seconds before the second attempt and 180 seconds before the third, subject to the shared deadline. The smoke shares a 16-minute budget across list, download, compare, and retry delays; the Actions test step is capped at 17 minutes within the 20-minute job. Each attempt logs its limit, duration, and exit status. In GitHub Actions, the live test also writes a job summary with each command's attempts, durations, process results, and recoveries after retry. The summary confirms full validation only after all live assertions pass; offline retry tests do not write to it. A subprocess timeout fails immediately with captured output; it does not start another attempt.

## Pitfalls

- CNMV's listing page can expose the same issuer under hyphenated and compact `A`-prefixed NIF forms; `filing list` tries the alternate representation for this pattern. Do not normalize other NIF forms yourself.
- Treat output fields as current CNMV source data, not a normalized securities master.
- The comparison is a visible-text delta, not a line diff: document layout/chunk boundaries can cause a substantially rewritten section to produce many entries.
- SQLite persistence (`delta.sqlite3`) and the local SHA-256 cache are local state, not a shared service. Do not commit database or cache directories or present them as durable evidence without source URLs, selected-filing metadata, and hashes.
