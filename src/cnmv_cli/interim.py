from __future__ import annotations

from datetime import date
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx

from . import _html, _http
from .filings import _parse_cnmv_date, _reg_sort_key

IFI_URL = "https://www.cnmv.es/Portal/Consultas/ifi/listaifi.aspx"
IFI_TABLE_ID = "ctl00_ContentPrincipal_gridEntidades"
IFI_EMPTY_NOTICE_ID = "ctl00_ContentPrincipal_wAviso_divAviso"
DETAIL_TABLE_ID = "GridInformacionFinancieraIntermedia"

_REQUIRED_CELLS = {"fecha de publicacion", "tipo de informacion"}
_EMPTY_MARKERS = ("no se han encontrado", "no existen datos", "no data")
_DETAIL_META = {
    "inicio periodo": "period_start",
    "fin periodo": "period_end",
    "semestre": "semester",
    "trimestre": "quarter",
    "ejercicio": "fiscal_year",
    "cif": "nif",
}
_XBRL_XPATH = (
    '//a[@href and (contains(@id, "hlDescargaInforme") or contains(translate(@href, '
    '"ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"), "descargaxbrlipp.ashx"))]'
)


def _query_param(url: str, name: str) -> str:
    for key, values in parse_qs(urlsplit(url).query).items():
        if key.casefold() == name and values and values[0].strip():
            return values[0].strip()
    return ""


def _classify_document_url(url: str) -> str | None:
    path = urlsplit(url).path.casefold()
    if path.endswith("/verdocumento/ver") and _query_param(url, "e"):
        return "pdf"
    if path.endswith("/descargaxbrlipp.ashx") and _query_param(url, "t"):
        return "xbrl_xml"
    return None


def _normalize_filters(since: date | str | None, latest: int | None) -> date | None:
    if latest is not None and latest < 1:
        raise ValueError("latest must be >= 1")
    return date.fromisoformat(since) if isinstance(since, str) else since


def parse_interim_filings(content: bytes, page_url: str) -> list[dict[str, object]]:
    doc = _html.parse_html(content)
    tables = doc.xpath("//table[@id=$table_id]", table_id=IFI_TABLE_ID)
    if not tables:
        if any(
            any(m in _html.strip_accents(_html.element_text(n)).casefold() for m in _EMPTY_MARKERS)
            for n in doc.xpath("//*[@id=$id]", id=IFI_EMPTY_NOTICE_ID)
        ):
            return []
        raise _html.MalformedPageError(f"CNMV page is missing the {IFI_TABLE_ID} table")

    rows = _html.parse_data_th_table(content, IFI_TABLE_ID)
    if len(rows) != len(tables[0].xpath(".//tr[td]")):
        raise _html.MalformedPageError("CNMV interim filing table contains malformed rows")

    filings: list[dict[str, object]] = []
    for cells in rows:
        if not _REQUIRED_CELLS.issubset(cells):
            raise _html.MalformedPageError("CNMV interim filing row is missing required cells")
        links = _html.extract_links(cells["fecha de publicacion"], page_url)
        if not links:
            raise _html.MalformedPageError("CNMV interim filing row is missing detail link")
        detail_url = _http.validate_cnmv_url(links[0][1])
        pub_date = _html.element_text(cells["fecha de publicacion"])
        report_type = _html.element_text(cells["tipo de informacion"])
        nreg = _query_param(detail_url, "nreg")
        if not nreg or not report_type or _parse_cnmv_date(pub_date) is None:
            raise _html.MalformedPageError("CNMV interim filing row has invalid nreg, date, or type")
        filings.append({
            "registration_number": nreg,
            "publication_date": pub_date,
            "report_type": report_type,
            "detail_url": detail_url,
        })
    return filings


def parse_interim_detail(content: bytes, page_url: str) -> dict[str, object]:
    doc = _html.parse_html(content)
    tables = doc.xpath("//table[@id=$table_id]", table_id=DETAIL_TABLE_ID)
    if len(tables) != 1:
        raise _html.MalformedPageError(f"CNMV detail page requires one {DETAIL_TABLE_ID} table")
    header_rows, data_rows = tables[0].xpath(".//tr[th]"), tables[0].xpath(".//tr[td]")
    if not header_rows or not data_rows:
        raise _html.MalformedPageError("CNMV detail metadata table is missing header or data row")

    headers = [_html.normalize_label(_html.element_text(th)) for th in header_rows[0].xpath("./th")]
    values = [_html.element_text(td) for td in data_rows[0].xpath("./td")]
    if len(headers) != len(values):
        raise _html.MalformedPageError("CNMV detail metadata row does not match header count")
    result: dict[str, object] = {
        field: value for label, value in zip(headers, values, strict=True)
        if (field := _DETAIL_META.get(label)) and value
    }
    if not result:
        raise _html.MalformedPageError("CNMV detail metadata table has no recognized fields")

    documents: list[dict[str, str]] = []
    seen: set[str] = set()

    def _add_doc(href: str, desc: str) -> None:
        url = _http.validate_cnmv_url(href)
        role = _classify_document_url(url)
        if role is None or url in seen:
            return
        seen.add(url)
        if role == "xbrl_xml":
            desc = desc or "Informe completo en formato XBRL"
            if desc.casefold().endswith("en formato"):
                desc = f"{desc} XBRL"
        documents.append({"role": role, "description": desc, "url": url})

    for table in doc.xpath("//table[.//th]"):
        th_rows = table.xpath("./tr[th] | ./thead/tr[th] | ./tbody/tr[th]")
        cols = {_html.normalize_label(_html.element_text(th)): i for i, th in enumerate(th_rows[0].xpath("./th"))} if th_rows else {}
        if not {"descripcion", "documento"}.issubset(cols):
            continue
        d_i, doc_i = cols["descripcion"], cols["documento"]
        for row in table.xpath("./tr[td] | ./tbody/tr[td]"):
            tds = row.xpath("./td")
            if max(d_i, doc_i) < len(tds):
                desc = _html.element_text(tds[d_i])
                for link_text, href in _html.extract_links(tds[doc_i], page_url):
                    _add_doc(href, desc or link_text)

    for link in doc.xpath(_XBRL_XPATH):
        if raw_href := (link.get("href") or "").strip():
            _add_doc(urljoin(page_url, raw_href), _html.element_text(link))

    result["documents"] = documents
    return result


def filter_interim_filings(
    filings: list[dict[str, object]],
    *,
    since: date | str | None = None,
    latest: int | None = None,
) -> list[dict[str, object]]:
    since_date = _normalize_filters(since, latest)
    result = [
        f for f in filings
        if since_date is None or ((pub := _parse_cnmv_date(f.get("publication_date"))) is not None and pub >= since_date)
    ]
    if latest is not None:
        result.sort(
            key=lambda f: (_parse_cnmv_date(f.get("publication_date")) or date.min, _reg_sort_key(str(f.get("registration_number", "")))),
            reverse=True,
        )
        result = result[:latest]
    return result


def fetch_interim_filings(
    nif: str,
    *,
    include_docs: bool = False,
    latest: int | None = None,
    since: date | str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> list[dict[str, object]]:
    since_date = _normalize_filters(since, latest)
    filings: list[dict[str, object]] = []
    for candidate in _http.nif_variants(nif):
        content, final_url = _http.fetch_page(IFI_URL, params={"nif": candidate}, transport=transport)
        if filings := parse_interim_filings(content, final_url):
            break

    selected = filter_interim_filings(filings, since=since_date, latest=latest)
    if include_docs:
        for filing in selected:
            detail_bytes, detail_url = _http.fetch_page(str(filing["detail_url"]), transport=transport)
            filing.update(parse_interim_detail(detail_bytes, detail_url))
    return selected
