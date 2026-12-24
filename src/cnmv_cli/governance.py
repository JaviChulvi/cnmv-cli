from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date
from enum import StrEnum
from urllib.parse import parse_qsl, urlsplit

import httpx
from lxml import html

from ._html import (
    MalformedPageError,
    element_text,
    extract_links,
    parse_data_th_table,
    parse_html,
    resolve_href,
    strip_accents,
)
from ._http import (
    InvalidDocumentUrl,
    fetch_page,
    nif_variants,
    validate_cnmv_url,
)

GOBCORP_URL = "https://www.cnmv.es/Portal/Consultas/ee/informaciongobcorp.aspx"
IAGC_TABLE_ID = "ctl00_ContentPrincipal_wGridIAGC_gridDatos"
IARC_TABLE_ID = "ctl00_ContentPrincipal_wGridIRC_gridDatos"
OIRC_BASE_URL = "https://www.cnmv.es/portal/Otra-Informacion-Regulada-Corporativa/"
LOYALTY_REGIME_TABLE_ID = "ctl00_ContentPrincipal_wDerechosVotoLealtad_gridDatos"
LOYALTY_REGISTER_TABLE_ID = "ctl00_ContentPrincipal_wLibroRegistroLealtad_gridDatos"

_GOBCORP_REQUIRED = {
    "nombre del emisor",
    "no registro oficial",
    "fecha registro oficial",
    "ejercicio",
    "documento",
}
_EMPTY_NOTICE_PHRASES = (
    "no se han encontrado datos disponibles",
    "no se han encontrado resultados",
    "no hay datos disponibles",
    "no data available",
    "no results found",
)
_OIRC_REG_RE = re.compile(r"numero\s+de\s+registro\s*:\s*(\S+)", re.IGNORECASE)


class OircType(StrEnum):
    gov_payments = "gov-payments"
    home_state = "home-state"
    share_rights = "share-rights"
    related_party = "related-party"
    agm = "agm"
    loyalty_regime = "loyalty-regime"
    loyalty_register = "loyalty-register"
    parity = "parity"


_OIRC_ROUTES: dict[OircType, tuple[str, str, str | None]] = {
    OircType.gov_payments: ("6", "Resultado-OIRC.aspx", None),
    OircType.home_state: ("7", "Resultado-OIRC.aspx", None),
    OircType.share_rights: ("9", "Resultado-OIRC.aspx", None),
    OircType.related_party: ("10", "Resultado-OIRC.aspx", None),
    OircType.agm: ("11", "Resultado-OIRC.aspx", None),
    OircType.loyalty_regime: ("28", "lealtad-regimen.aspx", LOYALTY_REGIME_TABLE_ID),
    OircType.loyalty_register: (
        "29",
        "lealtad-libro-registro.aspx",
        LOYALTY_REGISTER_TABLE_ID,
    ),
    OircType.parity: ("30", "Resultado-OIRC.aspx", None),
}


def _is_empty_notice(doc: html.HtmlElement) -> bool:
    for div in doc.xpath("//div[@class or @id]"):
        classes = (div.get("class") or "").split()
        div_id = div.get("id") or ""
        if "msgAviso" not in classes and not div_id.endswith("_divAviso"):
            continue
        text = strip_accents(element_text(div)).casefold()
        if any(phrase in text for phrase in _EMPTY_NOTICE_PHRASES):
            return True
    return False


def _has_next_page(doc: html.HtmlElement, current_page: int, page_param: str) -> bool:
    target = page_param.casefold()
    for href in doc.xpath("//a[@href]/@href"):
        for key, value in parse_qsl(urlsplit(href).query):
            if (
                key.casefold() == target
                and value.isascii()
                and value.isdecimal()
                and int(value) > current_page
            ):
                return True
    return False


def _opt_text(cells: dict[str, html.HtmlElement], key: str) -> str | None:
    value = element_text(cells[key]) if key in cells else ""
    return value if value and value != "-" else None


def _parse_cnmv_date(value: object) -> date:
    parts = value.strip().split("/") if isinstance(value, str) else []
    if len(parts) != 3 or not all(p.isascii() and p.isdecimal() for p in parts):
        return date.min
    try:
        return date(int(parts[2]), int(parts[1]), int(parts[0]))
    except ValueError:
        return date.min


def _fetch_paginated(
    nif: str,
    url: str,
    build_params: Callable[[str, int], dict[str, str]],
    parse_page: Callable[[bytes, str, int], tuple[list[dict[str, object]], bool, bool]],
    latest: int | None,
    max_pages: int,
    transport: httpx.BaseTransport | None,
) -> tuple[list[dict[str, object]], str | None]:
    if latest is not None and latest < 1:
        raise ValueError("latest must be >= 1")
    if max_pages < 1:
        raise ValueError("max_pages must be >= 1")
    for candidate in nif_variants(nif):
        results: list[dict[str, object]] = []
        seen: set[tuple[object, object]] = set()
        empty_first_page = False
        for page in range(max_pages):
            content, final_url = fetch_page(
                url, params=build_params(candidate, page), transport=transport
            )
            page_rows, has_next, is_empty = parse_page(content, final_url, page)
            if page == 0 and is_empty:
                empty_first_page = True
                break
            for row in page_rows:
                key = (row.get("registration_number"), row.get("document_url"))
                if key not in seen:
                    seen.add(key)
                    results.append(row)
            if latest is not None and len(results) >= latest:
                return results[:latest], candidate
            if not has_next:
                return results, candidate
        if not empty_first_page:
            return results, candidate
    return [], None


def parse_gobcorp_page(
    content: bytes,
    page_url: str,
    *,
    table_id: str,
    report_kind: str,
    page_param: str = "pageIAGC",
    page: int = 0,
) -> tuple[list[dict[str, object]], bool, bool]:
    doc = parse_html(content)
    if not doc.xpath("//table[@id=$table_id]", table_id=table_id):
        if _is_empty_notice(doc):
            return [], False, True
        raise MalformedPageError(f"CNMV page is missing the {table_id} table")
    rows = parse_data_th_table(doc, table_id)
    records: list[dict[str, object]] = []
    for cells in rows:
        if not _GOBCORP_REQUIRED.issubset(cells):
            raise MalformedPageError("CNMV governance row is missing required cells")
        doc_links = extract_links(cells["documento"], page_url)
        if not doc_links:
            raise MalformedPageError("CNMV governance row is missing document link")
        ext_links = (
            extract_links(cells["ampliacion"], page_url) if "ampliacion" in cells else []
        )
        records.append(
            {
                "issuer_name": element_text(cells["nombre del emisor"]),
                "registration_number": element_text(cells["no registro oficial"]),
                "registration_date": element_text(cells["fecha registro oficial"]),
                "fiscal_year": element_text(cells["ejercicio"]),
                "modification_date": _opt_text(cells, "fecha modificacion"),
                "modified_sections": _opt_text(cells, "apartados modificados"),
                "extension": (
                    validate_cnmv_url(ext_links[0][1])
                    if ext_links
                    else _opt_text(cells, "ampliacion")
                ),
                "document_url": validate_cnmv_url(doc_links[0][1]),
                "report_kind": report_kind,
            }
        )
    has_next = _has_next_page(doc, page, page_param)
    return records, has_next, (not records and not has_next)


def _fetch_gobcorp(
    nif: str,
    table_id: str,
    report_kind: str,
    tipo: str | None,
    page_param: str,
    latest: int | None,
    max_pages: int,
    transport: httpx.BaseTransport | None,
) -> tuple[list[dict[str, object]], str | None]:
    def _params(candidate: str, page: int) -> dict[str, str]:
        params = {"TipoInforme": tipo} if tipo is not None else {}
        params["nif"] = candidate
        if page > 0:
            params[page_param] = str(page)
        return params

    return _fetch_paginated(
        nif,
        GOBCORP_URL,
        _params,
        lambda c, u, p: parse_gobcorp_page(
            c, u, table_id=table_id, report_kind=report_kind, page_param=page_param, page=p
        ),
        latest,
        max_pages,
        transport,
    )


def fetch_iagc(
    nif: str,
    *,
    include_additional: bool = False,
    latest: int | None = None,
    max_pages: int = 10,
    transport: httpx.BaseTransport | None = None,
) -> list[dict[str, object]]:
    if include_additional and latest is not None and latest < 1:
        raise ValueError("latest must be >= 1")
    primary, matched_nif = _fetch_gobcorp(
        nif,
        IAGC_TABLE_ID,
        "iagc",
        None,
        "pageIAGC",
        None if include_additional else latest,
        max_pages,
        transport,
    )
    if not include_additional:
        return primary
    extra, _ = _fetch_gobcorp(
        matched_nif or nif,
        IAGC_TABLE_ID,
        "iagc_additional",
        "1",
        "pageIAGC",
        None,
        max_pages,
        transport,
    )
    seen = {(r["registration_number"], r["document_url"]) for r in primary}
    added = [r for r in extra if (r["registration_number"], r["document_url"]) not in seen]
    merged = primary + added
    if added and latest is not None:
        merged.sort(
            key=lambda r: (
                _parse_cnmv_date(r.get("registration_date")),
                str(r.get("fiscal_year") or ""),
                str(r.get("registration_number") or ""),
            ),
            reverse=True,
        )
    return merged[:latest] if latest is not None else merged


def fetch_iarc(
    nif: str,
    *,
    latest: int | None = None,
    max_pages: int = 10,
    transport: httpx.BaseTransport | None = None,
) -> list[dict[str, object]]:
    rows, _ = _fetch_gobcorp(
        nif, IARC_TABLE_ID, "iarc", "6", "pageIRC", latest, max_pages, transport
    )
    return rows


def _parse_loyalty_table(
    doc: html.HtmlElement,
    page_url: str,
    *,
    oirc_type: str,
    table_id: str,
    page: int,
) -> tuple[list[dict[str, object]], bool, bool]:
    if not doc.xpath("//table[@id=$table_id]", table_id=table_id):
        if _is_empty_notice(doc):
            return [], False, True
        raise MalformedPageError(f"CNMV loyalty page is missing the {table_id} table")
    rows = parse_data_th_table(doc, table_id)
    doc_key = (
        "documento"
        if oirc_type == OircType.loyalty_regime.value
        else "documento (desglose por meses)"
    )
    records: list[dict[str, object]] = []
    for cells in rows:
        if "fecha registro oficial" not in cells or doc_key not in cells:
            raise MalformedPageError("CNMV loyalty row is missing required cells")
        doc_links = extract_links(cells[doc_key], page_url)
        if not doc_links:
            raise MalformedPageError("CNMV loyalty row is missing document link")
        record: dict[str, object] = {
            "oirc_type": oirc_type,
            "registration_number": None,
            "registration_date": element_text(cells["fecha registro oficial"]),
            "document_url": validate_cnmv_url(doc_links[0][1]),
        }
        if oirc_type == OircType.loyalty_regime.value:
            period = _opt_text(cells, "periodo minimo de lealtad")
            record.update(
                {
                    "title": (
                        f"Régimen de acciones de lealtad ({period})"
                        if period
                        else "Régimen de acciones de lealtad"
                    ),
                    "agm_approval_date": _opt_text(
                        cells, "fecha aprobacion en junta voto por lealtad"
                    ),
                    "bylaw_registration_date": _opt_text(
                        cells, "fecha inscripcion modificacion estatutaria"
                    ),
                    "minimum_loyalty_period": period,
                    "ratification_date": _opt_text(cells, "fecha ratificacion en junta"),
                    "cancellation_date": _opt_text(
                        cells, "fecha de cancelacion del regimen"
                    ),
                }
            )
        else:
            month = _opt_text(cells, "mes incorporacion a libro registro")
            record.update(
                {
                    "title": (
                        f"Libro registro acciones de lealtad ({month})"
                        if month
                        else "Libro registro acciones de lealtad"
                    ),
                    "register_month": month,
                    "pending_loyalty_shares": _opt_text(
                        cells, "acciones pendientes de cumplir lealtad"
                    ),
                    "additional_voting_rights": _opt_text(
                        cells, "numero derechos de voto adicionales"
                    ),
                }
            )
        records.append(record)
    has_next = _has_next_page(doc, page, "page")
    return records, has_next, (not records and not has_next)


def parse_oirc_page(
    content: bytes, page_url: str, *, oirc_type: str, page: int = 0
) -> tuple[list[dict[str, object]], bool, bool]:
    doc = parse_html(content)
    try:
        table_id = _OIRC_ROUTES[OircType(oirc_type)][2]
    except ValueError:
        table_id = None
    if table_id is not None:
        return _parse_loyalty_table(
            doc, page_url, oirc_type=oirc_type, table_id=table_id, page=page
        )
    lists = doc.xpath("//ul[@id='listaElementosPrimernivel']")
    if not lists:
        if _is_empty_notice(doc):
            return [], False, True
        raise MalformedPageError("CNMV OIRC page is missing listaElementosPrimernivel")
    if len(lists) != 1:
        raise MalformedPageError("CNMV OIRC page has multiple listaElementosPrimernivel lists")
    has_next = _has_next_page(doc, page, "page")
    all_li = lists[0].xpath("./li")
    if not all_li:
        return [], has_next, not has_next
    items = [li for li in all_li if (li.get("id") or "").endswith("_elementoPrimerNivel")]
    if not items:
        raise MalformedPageError("CNMV OIRC list has unexpected item structure")
    records: list[dict[str, object]] = []
    for item in items:
        date_nodes = [
            el for el in item.xpath(".//li[@id]")
            if (el.get("id") or "").endswith("_liFechaRegistro")
        ]
        link_nodes = [
            el for el in item.xpath(".//a[@href]")
            if (el.get("id") or "").endswith("_subtituloRegistroEnlace")
        ]
        if not date_nodes or not link_nodes:
            raise MalformedPageError("CNMV OIRC item is missing date or document link")
        link = link_nodes[0]
        resolved_href = resolve_href(link.get("href"), page_url)
        if resolved_href is None:
            raise MalformedPageError("CNMV OIRC item has empty document link")
        reg = next(
            (
                match.group(1)
                for li in item.xpath(".//li")
                if (match := _OIRC_REG_RE.search(strip_accents(element_text(li))))
            ),
            None,
        )
        records.append(
            {
                "oirc_type": oirc_type,
                "registration_number": reg,
                "registration_date": element_text(date_nodes[0]),
                "title": element_text(link),
                "document_url": validate_cnmv_url(resolved_href),
            }
        )
    return records, has_next, (not records and not has_next)


def fetch_oirc(
    nif: str,
    *,
    oirc_type: OircType | str,
    latest: int | None = None,
    max_pages: int = 10,
    transport: httpx.BaseTransport | None = None,
) -> list[dict[str, object]]:
    kind = OircType(oirc_type)
    code, page_name, _ = _OIRC_ROUTES[kind]

    def _params(candidate: str, page: int) -> dict[str, str]:
        # CNMV WAF returns HTTP 400 if tipoinf does not precede nif.
        params = {"tipoinf": code, "nif": candidate}
        if page > 0:
            params["page"] = str(page)
        return params

    rows, _ = _fetch_paginated(
        nif,
        f"{OIRC_BASE_URL}{page_name}",
        _params,
        lambda c, u, p: parse_oirc_page(c, u, oirc_type=kind.value, page=p),
        latest,
        max_pages,
        transport,
    )
    return rows


__all__ = [
    "GOBCORP_URL",
    "IAGC_TABLE_ID",
    "IARC_TABLE_ID",
    "LOYALTY_REGIME_TABLE_ID",
    "LOYALTY_REGISTER_TABLE_ID",
    "OIRC_BASE_URL",
    "InvalidDocumentUrl",
    "MalformedPageError",
    "OircType",
    "fetch_iagc",
    "fetch_iarc",
    "fetch_oirc",
    "parse_gobcorp_page",
    "parse_oirc_page",
]
