# cnmv-cli

A small Python CLI for listing, downloading, and comparing explicitly selected
CNMV annual filings, plus querying corporate governance (IAGC), remuneration
(IARC), and Other Regulated & Corporate Information (OIRC) filings. It reads
the official CNMV website directly.

## Setup

Python 3.11 or newer and [`uv`](https://docs.astral.sh/uv/) are required.

```console
uv sync
uv run cnmv --help
```

## Inspect and discover issuers

```console
uv run cnmv issuer info --nif A08001851
uv run cnmv issuer list
uv run cnmv issuer list --sector construccion
uv run cnmv issuer distribution --by exchange
uv run cnmv issuer search "Sabadell"
uv run cnmv issuer search "Sabadell" --all-entities
```

- `issuer info --nif <NIF>` prints one compact JSON object from CNMV's general
  issuer profile (`datosgenerales.aspx`) with `nif` and `source_url`, plus
  `lei`, `short_name`, `sector`, and `share_capital` when available on CNMV
  (trying both compact and hyphenated `A`-prefixed NIF forms).
- `issuer list [--sector <sector>]` emits JSON Lines of registered CNMV issuers
  (`nif`, `name`, `detail_url`, and `sector` when filtered) from CNMV's Datos
  Generales directory (`Busqueda.aspx?id=1`).
- `issuer distribution --by exchange|sector` emits JSON Lines of official CNMV
  aggregate listed-issuer counts from `DistribucionPorBolsas.aspx` or
  `DistribucionPorSectores.aspx`.
- `issuer search <query> [--all-entities]` emits JSON Lines matching accent- and
  case-insensitively on issuer name or NIF (or searches all CNMV registers via
  `BusquedaPorEntidad.aspx` when `--all-entities` is passed).

## List annual filings

```console
uv run cnmv filing list --nif A08001851
uv run cnmv filing list --nif A08001851 --latest 2 --role consolidated_xhtml
```

The default and only output format is JSON Lines: one filing object per line.
Each object includes its registration number, period end, publication date,
auditor, available audit details, derived `audit_flags` (`has_salvedades`,
`has_emphasis`, `auditor_changed`), and available source document URLs
classified as `individual_xhtml`, `consolidated_xhtml`, or `consolidated_zip`.
Optional filters: `--year <YYYY>`, `--since <YYYY-MM-DD>`, `--latest <N>`,
`--role <role>`, and `--only-qualified`.

## List interim financial reports (IFI)

```console
uv run cnmv filing interim --nif A08001851 --latest 3
uv run cnmv filing interim --nif A08001851 --latest 3 --include-docs
```

Emits JSON Lines with `registration_number`, `publication_date`, `report_type`,
and a validated CNMV `detail_url`. Optional filters `--since <YYYY-MM-DD>` (by
`publication_date`) and `--latest <N>` run before `--include-docs` fetches each
detail page for period metadata (`period_start`, `period_end`, `fiscal_year`,
`semester`/`quarter`) and `documents` classified as `pdf` or `xbrl_xml` (each
`url` works directly with `filing download`). Empty issuer results return no
lines and exit `0`.

## List capital markets prospectuses

```console
uv run cnmv prospectus list --nif A08001851 --kind all
uv run cnmv prospectus list --nif A08001851 --kind admission --latest 2
```

Lists official CNMV admission prospectuses (`admission`), issuance/OPV
prospectuses (`issuance`), and book-entry registrations (`book-entry`) as JSON
Lines, excluding OPAs. Each record includes `kind`, `registration_date`, `registration_number`, and a
`documents` array. Detail and document URLs (`detail_url`, `prospectus_url`,
`summary_url`, `document_url`) are included when available, alongside
kind-specific fields (`title`, `nominal_amount`, `isin`, `markets`, or
`registrar`, `observations`). GET pagination is followed automatically up to 10
pages per kind.

## Download a document

Pass an explicit HTTPS URL found in the list output:

```console
uv run cnmv filing download \
  --url 'https://www.cnmv.es/webservices/verdocumento/ver?e=…' \
  --output downloads/filing.xhtml
```

The command creates missing parent directories, streams up to 256 MiB into a
temporary file, and atomically replaces the output after a successful download.
It prints one JSON provenance object containing the final URL, SHA-256 digest,
byte count, content type, and output path. Only HTTPS URLs on `cnmv.es` or its
subdomains are accepted, including at every redirect.

Both `filing download` and `filing compare` support a content-addressed SHA-256
local cache via `--cache auto|only|refresh|off` (default `auto`) and
`--cache-dir` (default `CNMV_CACHE_DIR` or `~/.cache/cnmv-cli`). Cached bytes
and URL metadata are verified against their recorded SHA-256 digest, byte
count, and `cnmv.es` HTTPS origin on every read so corrupted or mismatched
entries are never served.

## Extract Inline XBRL (ESEF) facts

Extract deterministic numeric (`ix:nonFraction`) and narrative (`ix:nonNumeric`)
facts from an official CNMV XHTML/HTML filing or ESEF ZIP package:

```console
uv run cnmv filing xbrl --url 'https://www.cnmv.es/webservices/verdocumento/ver?e=…' --numeric-only
uv run cnmv filing xbrl --file downloads/filing.zip --concept Revenue
uv run cnmv filing xbrl --file downloads/filing.xhtml --blocks-only
```

Output is JSON Lines: one fact object per line with `kind` (`numeric` or
`block`), `concept`, `context_id`, `period`, `dimensions`, `element_id`, and
source `document_sha256`. Numeric facts include `unit`, `raw_text`, exact
decimal `value` (`null` when `xsi:nil="true"`), `decimals`, and `scale`
(handling `ixt:fixed-zero`, `num-comma-decimal`, `num-dot-decimal`, omitted
formats, `scale`, and `sign="-"`). Narrative blocks resolve `continuedAt`
chains across `<ix:continuation>` elements safely.

## Compare two filings

Compare by explicit CNMV URLs, local files (`.xhtml`/`.html`/`.zip`), or
issuer NIF + years shortcut:

```console
uv run cnmv filing compare \
  --older-url 'https://www.cnmv.es/path/older.xhtml' \
  --newer-url 'https://www.cnmv.es/path/newer.xhtml' \
  --database .cnmv-filing-delta
uv run cnmv filing compare --older-file older.zip --newer-file newer.xhtml --mode blocks
uv run cnmv filing compare --nif A08001851 --years 2024 2025 --mode blocks
```

`--mode text` (default) compares visible block text and persists 128-dimensional
embeddings in a local SQLite database (`delta.sqlite3`) keyed by each document's
SHA-256 hash. Its `changes` entries have `new_text`, `closest_old_text`, and
`distance`.

`--mode blocks` aligns `ix:nonNumeric` narrative blocks by namespace-resolved
`(concept, dimensions)` (normalizing `YYYY-MM-DD` taxonomy-version path segments
across annual releases, preserving typed-member XML structure, and joining
duplicate keys in document order) and reports changed or added blocks with
`concept`, `dimensions`, `new_text`, `older_text` (`null` if added), and cosine
`distance`. `--years <OLDER> <NEWER>` requires chronological order
(`OLDER < NEWER`).

Both `filing download`, `filing xbrl`, and `filing compare` support HTML/XHTML
and ESEF ZIP packages (enforcing zip-slip, symlink, member-count, and
decompressed-size caps) as well as the SHA-256 local cache (`--cache`,
`--cache-dir`).

## Corporate governance, remuneration & OIRC

```console
uv run cnmv governance iagc --nif A08001851 --latest 3
uv run cnmv governance iagc --nif A08001851 --include-additional --latest 3
uv run cnmv governance iarc --nif A08001851 --latest 3
uv run cnmv governance oirc --nif A08001851 --type agm --latest 3
```

Each command emits JSON Lines; every returned record includes a required,
CNMV-validated `https://*.cnmv.es` `document_url` that passes directly into
`cnmv filing download`. Paginated queries follow up to 10 pages by default.
- `governance iagc` lists Annual Corporate Governance Reports (and optional
  `TipoInforme=1` additional rows via `--include-additional`), including
  `modification_date`, `modified_sections`, and `extension` (either a
  validated `https://*.cnmv.es` link, plain text, or `null`).
- `governance iarc` lists Annual Director Remuneration Reports (`TipoInforme=6`).
- `governance oirc` lists Other Regulated & Corporate Information by `--type`:
  `gov-payments`, `home-state`, `share-rights`, `related-party`, `agm`,
  `loyalty-regime`, `loyalty-register`, or `parity` (recognized CNMV empty
  responses exit `0` with no lines).

## Ownership structure

Query significant shareholders, treasury shares (`autocartera`), listed
cross-holdings, and shareholder pacts (`pactos parasociales`) as JSON Lines:

```console
uv run cnmv ownership shareholders --nif A08001851
uv run cnmv ownership treasury --nif A08001851
uv run cnmv ownership holdings --nif A08001851
uv run cnmv ownership pacts --nif A08001851 --latest 5
```

Each command resolves the issuer's session-scoped register link from CNMV's
`ps_ac_ini.aspx` page (trying compact and hyphenated `A`-prefixed NIF forms),
validates all `https://*.cnmv.es` document and history URLs, and returns empty
output with exit `0` when an issuer has no records in that sub-register. Any
returned `document_url` can be downloaded directly with `cnmv filing download`.

## Compliance: warnings, sanctions & entity registers

Search fraud warnings (CNMV unauthorized entities and foreign regulators):

```console
uv run cnmv warning search "crypto" --source all --latest 10
uv run cnmv warning search --source cnmv --latest 5 --json
```

List entries from the CNMV public sanctions register:

```console
uv run cnmv sanction list --latest 5
uv run cnmv sanction list --entity "Banco" --since 2024-01-01 --max-pages 18
```

List authorized entities from CNMV public registers (`esi`, `esi-foreign`,
`eafi`, `crowdfunding`, `roft`, `ecr`, `sgeic`):

```console
uv run cnmv entity list --registry esi --latest 10
uv run cnmv entity list --registry crowdfunding --search "Bolsa" --json
uv run cnmv entity list --registry ecr --max-pages 2 --latest 10
```

All three compliance commands emit JSON Lines by default (or a single JSON array
with `--json`), validate returned CNMV URLs (`https://*.cnmv.es`), bound
pagination with `--max-pages` (default `5`), and support `--cache
auto|only|refresh|off` (default `off` for live listings) and `--cache-dir`.

## Development

```console
uv sync
uv run pytest
uv run python -m compileall -q src tests
```

The default test suite uses local fixtures and mocked HTTP responses; it does
not access the network.

### Automated CLI checks

The [CLI checks workflow](https://github.com/JaviChulvi/cnmv-cli/actions/workflows/cli-checks.yml) runs the
regression suite, lint, compilation, and installed-command help checks on Python
3.11 and 3.14 for every pull request, push to `main`, and nightly at **21:00 Madrid
time** (`Europe/Madrid`, automatically adjusting for daylight saving time). It
also supports **Run workflow** in the repository's Actions tab.

Nightly and manual runs include a separate **Live CNMV** job. It lists filings
for `A08001851`, verifies `--latest 2 --role consolidated_xhtml` and `audit_flags`,
downloads one filing through the SHA-256 cache (`--cache auto` and `--cache only`),
then compares the pair using a temporary SQLite database. The job validates JSON output and provenance
and logs the selected periods, registration numbers, URLs, hashes, and change
count. It retries a reported upstream request failure once; persistent failures
fail the job. A live failure can also indicate a CNMV outage or page change.

To run the same live check locally:

```console
CNMV_LIVE_TESTS=1 uv run pytest -v -s tests/test_live.py tests/test_live_xbrl.py tests/test_live_interim.py
```

No API keys or repository secrets are required. Results and failing commands
appear in Actions; enable GitHub Actions notifications in your GitHub account
if you want email alerts. Scheduled runs begin once the workflow is on `main`;
GitHub may delay them and disables schedules in public repositories after 60
days without repository activity.

## See also

- [catalejo](https://github.com/polfananas/catalejo) — Python library and MCP server for CNMV inside/relevant information (IP/OIR), net short positions, Art. 19 MAR insider transactions, and issuer ISINs.

## Packaging & License

`cnmv-cli` uses Hatchling packaging (`uv build`) and is distributed under the
[MIT License](https://github.com/JaviChulvi/cnmv-cli/blob/main/LICENSE). Once published on PyPI, it can be run directly without a
local checkout via `uvx --from cnmv-cli cnmv --help` or installed with
`uv tool install cnmv-cli`.

To run the full live CNMV test matrix locally:

```console
CNMV_LIVE_TESTS=1 uv run pytest -v tests/test_live*.py
```
