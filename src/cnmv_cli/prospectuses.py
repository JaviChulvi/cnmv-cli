from __future__ import annotations

import re
from datetime import UTC, date, datetime
from enum import StrEnum
from urllib.parse import urljoin

import httpx
from lxml import html

from . import _html, _http
from ._html import MalformedPageError

ADMISSION_URL = "https://www.cnmv.es/Portal/Consultas/folletos/folletosadmision.aspx"
ISSUANCE_URL = "https://www.cnmv.es/Portal/Consultas/folletos/folletosemisionopv.aspx"
BOOK_ENTRY_URL = "https://www.cnmv.es/Portal/Consultas/folletos/anotacionescuenta.aspx"
MAX_PAGES = 10

_EMPTY_MARKERS = (
    "no se han encontrado datos",
    "no existen datos",
    "no hay datos",
    "sin datos disponibles",
    "no data available",
)
_FOLLETO_SPEC = (
    "ctl00_ContentPrincipal_wGridFolletos_gridFolletos",
    "ctl00_ContentPrincipal_wGridFolletos_paginador_pnlPaginador",
    {
        "fecha registro oficial": "registration_date",
        "no registro oficial": "registration_number",
    },
    "denominacion folleto",
    {
        "denominacion folleto": "title",
        "importe nominal": "nominal_amount",
        "isin": "isin",
        "admision en mercados": "markets",
    },
    "no registro oficial",
    (
        ("folleto", "prospectus", "prospectus_url"),
        ("triptico", "summary", "summary_url"),
    ),
)
_BOOK_SPEC = (
    "ctl00_ContentPrincipal_gridAnotaciones",
    "ctl00_ContentPrincipal_paginador_pnlPaginador",
    {
        "fecha registro": "registration_date",
        "num.registro oficial": "registration_number",
    },
    "entidad llevanza",
    {
        "entidad llevanza": "registrar",
        "observaciones": "observations",
    },
    "observaciones",
    (("documento", "document", "document_url"),),
)


class ProspectusKind(StrEnum):
    admission = "admission"
    issuance = "issuance"
    book_entry = "book-entry"
    all = "all"


_ENDPOINTS = {
    ProspectusKind.admission: (ADMISSION_URL, {}, _FOLLETO_SPEC),
    ProspectusKind.issuance: (ISSUANCE_URL, {}, _FOLLETO_SPEC),
    ProspectusKind.book_entry: (BOOK_ENTRY_URL, {"id": "0"}, _BOOK_SPEC),
}


def _parse_date(value: str) -> date:
    try:
        return datetime.strptime(value, "%d/%m/%Y").replace(tzinfo=UTC).date()
    except ValueError as exc:
        raise MalformedPageError(f"CNMV invalid registration date: {value!r}") from exc


def _sort_key(
    record: dict[str, object],
) -> tuple[date, tuple[tuple[int, int, str], ...]]:
    parts = re.findall(r"\d+|\D+", str(record["registration_number"]).strip())
    reg_key = tuple(
        (1, int(p), p) if p.isascii() and p.isdecimal() else (0, 0, p) for p in parts
    )
    return (_parse_date(str(record["registration_date"])), reg_key)


def _is_empty(doc: html.HtmlElement) -> bool:
    for el in doc.xpath("//*[@id='ctl00_ContentPrincipal_wAviso_divAviso']"):
        text = _html.strip_accents(_html.element_text(el)).casefold()
        if any(m in text for m in _EMPTY_MARKERS):
            return True
    return False


def _validated_links(cell: html.HtmlElement | None, page_url: str) -> list[str]:
    if cell is None:
        return []
    urls: list[str] = []
    for link in cell.xpath(".//a[@href]"):
        raw = (link.get("href") or "").strip()
        if not raw or raw.startswith("#"):
            continue
        urls.append(_http.validate_cnmv_url(urljoin(page_url, raw)))
    return urls


def _next_page_url(
    doc: html.HtmlElement, page_url: str, kind: ProspectusKind, nif: str, page: int
) -> str | None:
    endpoint_url, base_params, (_, pager_id, *_) = _ENDPOINTS[kind]
    want_path = httpx.URL(endpoint_url).path.casefold()
    want_nif, want_page = nif.casefold(), str(page)
    for link in doc.xpath("//*[@id=$pid]//a[@href]", pid=pager_id):
        url = _http.validate_cnmv_url(urljoin(page_url, link.get("href")))
        parsed = httpx.URL(url)
        params = {k.lower(): v for k, v in parsed.params.multi_items()}
        if (
            parsed.path.casefold() == want_path
            and params.get("nif", "").casefold() == want_nif
            and params.get("page") == want_page
            and all(params.get(k.lower()) == v for k, v in base_params.items())
        ):
            return url
    return None


def _parse_doc(
    content: bytes, doc: html.HtmlElement, page_url: str, kind: ProspectusKind
) -> list[dict[str, object]]:
    _, _, (table_id, _, required, schema_col, optional, detail_cell, doc_cells) = (
        _ENDPOINTS[kind]
    )
    tables = doc.xpath("//table[@id=$tid]", tid=table_id)
    raw_rows = _html.parse_data_th_table(content, table_id) if tables else []
    if not raw_rows:
        if _is_empty(doc):
            return []
        raise MalformedPageError(f"CNMV page is missing valid {table_id} rows")
    data_rows = tables[0].xpath(".//tr[td and not(count(td)=1 and td[@colspan])]")
    if len(raw_rows) != len(data_rows):
        raise MalformedPageError(f"CNMV {table_id} table contains unrecognized rows")

    records: list[dict[str, object]] = []
    for raw_cells in raw_rows:
        cells = {" ".join(k.split()): v for k, v in raw_cells.items()}
        if not (required.keys() | {schema_col}) <= cells.keys():
            raise MalformedPageError(f"CNMV {kind.value} row is missing required cells")
        record: dict[str, object] = {"kind": kind.value}
        for label, field in required.items():
            if not (val := _html.element_text(cells[label])):
                raise MalformedPageError(f"CNMV {kind.value} row has empty {field}")
            record[field] = val
        _parse_date(str(record["registration_date"]))
        for label, field in optional.items():
            if (
                label in cells
                and (val := _html.element_text(cells[label]))
                and val != "-"
            ):
                record[field] = val
        if detail_urls := _validated_links(cells.get(detail_cell), page_url):
            record["detail_url"] = detail_urls[0]
        docs: list[dict[str, str]] = []
        for label, role, field in doc_cells:
            if urls := _validated_links(cells.get(label), page_url):
                record[field] = urls[0]
                docs.extend({"role": role, "url": u} for u in urls)
        record["documents"] = docs
        records.append(record)
    return records


def parse_prospectuses(
    content: bytes, page_url: str, kind: ProspectusKind | str
) -> list[dict[str, object]]:
    resolved = ProspectusKind(kind)
    if resolved == ProspectusKind.all:
        raise ValueError("parse_prospectuses requires a concrete prospectus kind")
    return _parse_doc(content, _html.parse_html(content), page_url, resolved)


def fetch_prospectuses(
    nif: str,
    *,
    kind: ProspectusKind | str = ProspectusKind.all,
    latest: int | None = None,
    max_pages: int = MAX_PAGES,
    transport: httpx.BaseTransport | None = None,
) -> list[dict[str, object]]:
    resolved = ProspectusKind(kind)
    if latest is not None and latest < 1:
        raise ValueError("latest must be >= 1")
    if max_pages < 1:
        raise ValueError("max_pages must be >= 1")
    kinds = tuple(_ENDPOINTS) if resolved == ProspectusKind.all else (resolved,)
    all_records: list[dict[str, object]] = []
    for k in kinds:
        url, base_params, _ = _ENDPOINTS[k]
        for cand in _http.nif_variants(nif):
            content, final_url = _http.fetch_page(
                url, params={**base_params, "nif": cand}, transport=transport
            )
            doc = _html.parse_html(content)
            if not (recs := _parse_doc(content, doc, final_url, k)):
                continue
            for page in range(1, max_pages):
                next_url = _next_page_url(doc, final_url, k, cand, page)
                if next_url is None:
                    break
                content, final_url = _http.fetch_page(next_url, transport=transport)
                doc = _html.parse_html(content)
                if not (page_recs := _parse_doc(content, doc, final_url, k)):
                    break
                recs.extend(page_recs)
            all_records.extend(recs)
            break
    if latest is not None:
        all_records.sort(key=_sort_key, reverse=True)
        return all_records[:latest]
    return all_records
