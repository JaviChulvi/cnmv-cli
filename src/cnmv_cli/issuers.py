from __future__ import annotations

import re
import urllib.parse
from enum import StrEnum

import httpx
from lxml import html

from ._html import (
    MalformedPageError,
    element_text,
    extract_hidden_inputs,
    parse_data_th_table,
    parse_html,
    strip_accents,
)
from ._http import fetch_page, nif_variants, post_page

DATOS_GENERALES_URL = "https://www.cnmv.es/Portal/Consultas/ee/datosgenerales.aspx"
ISSUER_DIRECTORY_URL = "https://www.cnmv.es/Portal/Consultas/Busqueda.aspx"
ENTITY_SEARCH_URL = "https://www.cnmv.es/Portal/Consultas/BusquedaPorEntidad.aspx"
DISTRIBUTION_URLS = {
    "exchange": "https://www.cnmv.es/Portal/Consultas/EE/DistribucionPorBolsas.aspx",
    "sector": "https://www.cnmv.es/Portal/Consultas/EE/DistribucionPorSectores.aspx",
}
INFO_TABLE_ID = "ctl00_ContentPrincipal_gridDatos"
_INFO_FIELDS = {
    "lei": "lei",
    "denominacion abreviada": "short_name",
    "sector": "sector",
    "capital social vigente": "share_capital",
}
_DIST_COLS = ("madrid", "barcelona", "bilbao", "valencia", "sibe", "total mercado")
_COUNT_RE = re.compile(r"(?:[0-9]+|[0-9]{1,3}(?:\.[0-9]{3})+)")


class DistributionBy(StrEnum):
    exchange = "exchange"
    sector = "sector"


def _fold(value: str) -> str:
    return strip_accents(value).strip().casefold()


def _has_no_results_alert(doc: html.HtmlElement) -> bool:
    return any(
        "no se han encontrado resultados" in _fold(element_text(el))
        for el in doc.xpath("//*[@role='alert']")
    )


def _parse_options(
    doc: html.HtmlElement,
    select_id: str,
    *,
    allow_empty_alert: bool = False,
    allow_empty_value: bool = False,
) -> list[tuple[str, str]]:
    selects = doc.xpath("//select[@id=$select_id]", select_id=select_id)
    if not selects:
        if allow_empty_alert and _has_no_results_alert(doc):
            return []
        raise MalformedPageError(f"CNMV page is missing the {select_id} select")
    if len(selects) != 1:
        raise MalformedPageError(f"CNMV page has multiple {select_id} selects")
    seen: set[str] = set()
    options: list[tuple[str, str]] = []
    for opt in selects[0].xpath("./option"):
        val, label = (opt.get("value") or "").strip(), element_text(opt)
        if not val and allow_empty_value and label:
            continue
        if not val or not label:
            raise MalformedPageError(f"CNMV {select_id} option is missing value or label")
        if val not in seen:
            seen.add(val)
            options.append((val, label))
    if not options:
        raise MalformedPageError(f"CNMV {select_id} select has no options")
    return options


def _resolve_sector(doc: html.HtmlElement, sector: str) -> tuple[str, str]:
    needle = _fold(sector)
    if not needle:
        raise ValueError("sector must not be empty")
    options = _parse_options(
        doc, "ctl00_ContentPrincipal_wTipoEntidad_lstTipoentidad", allow_empty_value=True
    )
    for code, label in options:
        if code == sector.strip() or _fold(label) == needle:
            return code, label
    matches = [(c, lbl) for c, lbl in options if needle in _fold(lbl)]
    if len(matches) == 1:
        return matches[0]
    if matches:
        preview = ", ".join(lbl for _, lbl in matches[:5])
        raise ValueError(f"ambiguous CNMV sector {sector!r}; matches: {preview}")
    raise ValueError(f"unknown CNMV sector: {sector}")


def _webforms_post(
    url: str,
    fields: dict[str, str],
    select_id: str,
    *,
    doc: html.HtmlElement,
    allow_empty_alert: bool,
    transport: httpx.BaseTransport | None,
) -> list[tuple[str, str]]:
    hidden = extract_hidden_inputs(doc)
    if "__VIEWSTATE" not in hidden:
        raise MalformedPageError("CNMV search page is missing ASP.NET form state")
    body, _ = post_page(url, data={**hidden, **fields}, transport=transport)
    return _parse_options(parse_html(body), select_id, allow_empty_alert=allow_empty_alert)


def parse_issuer_info(content: bytes, page_url: str) -> dict[str, str]:
    rows = parse_data_th_table(content, INFO_TABLE_ID)
    if len(rows) != 1 or not (nif_value := element_text(rows[0]["nif"]) if "nif" in rows[0] else ""):
        raise MalformedPageError("CNMV issuer info table must have 1 row with NIF")
    info = {"nif": nif_value}
    for label, field in _INFO_FIELDS.items():
        if label in rows[0] and (val := element_text(rows[0][label])) and val != "-":
            info[field] = val
    info["source_url"] = page_url
    return info


def fetch_issuer_info(nif: str, *, transport: httpx.BaseTransport | None = None) -> dict[str, str]:
    candidates = nif_variants(nif)
    expected = {candidate.casefold() for candidate in candidates}
    missing = f"CNMV page is missing the {INFO_TABLE_ID} table"
    for candidate in candidates:
        content, final_url = fetch_page(DATOS_GENERALES_URL, params={"nif": candidate}, transport=transport)
        try:
            info = parse_issuer_info(content, final_url)
        except MalformedPageError as exc:
            if str(exc) != missing:
                raise
            continue
        if info["nif"].casefold() not in expected:
            raise MalformedPageError(
                f"CNMV returned issuer profile for unexpected NIF {info['nif']!r} (requested {nif!r})"
            )
        return info
    raise MalformedPageError(f"{missing} for NIF representations: {', '.join(candidates)}") from None


def fetch_issuers(
    *, sector: str | None = None, transport: httpx.BaseTransport | None = None
) -> list[dict[str, str]]:
    content, final_url = fetch_page(ISSUER_DIRECTORY_URL, params={"id": "1"}, transport=transport)
    doc = parse_html(content)
    code, matched_sector = _resolve_sector(doc, sector) if sector is not None else ("", None)
    fields = {
        "ctl00$ContentPrincipal$wTipoEntidad$lstTipoentidad": code,
        "ctl00$ContentPrincipal$wNombreEntidad$txtDenominacion": "",
        "ctl00$ContentPrincipal$btnOk": "Buscar",
    }
    options = _webforms_post(
        final_url, fields, "ctl00_ContentPrincipal_wbusqueda_lstSeleccion",
        doc=doc, allow_empty_alert=sector is not None, transport=transport,
    )
    return [
        {
            "nif": nif, "name": name,
            "detail_url": f"{DATOS_GENERALES_URL}?{urllib.parse.urlencode({'nif': nif})}",
            **({"sector": matched_sector} if matched_sector is not None else {}),
        }
        for nif, name in options
    ]


def parse_issuer_distribution(
    content: bytes, *, by: DistributionBy | str = DistributionBy.exchange
) -> list[dict[str, object]]:
    mode = DistributionBy(by)
    group_col = "tipo de negociacion" if mode == DistributionBy.exchange else "descripcion del sector"
    rows = parse_data_th_table(content, INFO_TABLE_ID)
    if not rows:
        raise MalformedPageError("CNMV distribution table has no rows")
    results: list[dict[str, object]] = []
    for cells in rows:
        if not {group_col, *_DIST_COLS}.issubset(cells) or not (group := element_text(cells[group_col])):
            raise MalformedPageError("CNMV distribution row is missing required cells")
        entry: dict[str, object] = {"group": group}
        for col in _DIST_COLS:
            raw = element_text(cells[col])
            if not _COUNT_RE.fullmatch(raw):
                raise MalformedPageError(f"CNMV distribution count is invalid: {raw!r}")
            entry["total_market" if col == "total mercado" else col] = int(raw.replace(".", ""))
        results.append(entry)
    return results


def fetch_issuer_distribution(
    *, by: DistributionBy | str = DistributionBy.exchange, transport: httpx.BaseTransport | None = None
) -> list[dict[str, object]]:
    mode = DistributionBy(by)
    content, _ = fetch_page(DISTRIBUTION_URLS[mode.value], transport=transport)
    return parse_issuer_distribution(content, by=mode)


def search_issuers(
    query: str, *, all_entities: bool = False, transport: httpx.BaseTransport | None = None
) -> list[dict[str, str]]:
    cleaned = query.strip()
    if not cleaned:
        raise ValueError("search query must not be empty")
    if all_entities:
        content, final_url = fetch_page(ENTITY_SEARCH_URL, transport=transport)
        fields = {"ctl00$ContentPrincipal$txtBusqueda": cleaned, "ctl00$ContentPrincipal$btnBuscar": "Buscar"}
        options = _webforms_post(
            final_url, fields, "ctl00_ContentPrincipal_wuc_Entidades_lstSeleccion",
            doc=parse_html(content), allow_empty_alert=True, transport=transport,
        )
        return [
            {"entity_id": val, "name": name, **({"nif": val} if not (val.isascii() and val.isdecimal()) else {})}
            for val, name in options
        ]
    needle, compact = _fold(cleaned), _fold(cleaned).replace("-", "")
    return [
        item for item in fetch_issuers(transport=transport)
        if needle in _fold(item["name"]) or needle in _fold(item["nif"])
        or (compact and compact in _fold(item["nif"]).replace("-", ""))
    ]
