from __future__ import annotations

import re
import tempfile
from collections.abc import Iterator
from datetime import date
from enum import StrEnum
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

import httpx
from lxml import html

from ._html import (
    MalformedPageError,
    element_text,
    extract_links,
    normalize_label,
    parse_data_th_table,
    parse_html,
    strip_accents,
)
from ._http import (
    MAX_PAGE_BYTES,
    CacheMode,
    download_to_path,
    fetch_page,
    validate_cnmv_url,
)

WARNINGS_URL = "https://www.cnmv.es/portal/ResultadoBusqueda"
WARNINGS_TABLE_ID = "ctl00_ContentPrincipal_wucListado_gridAdvertencias"
SANCTIONS_URL = (
    "https://www.cnmv.es/Portal/Consultas/RegistroSanciones/verRegSanciones.aspx"
)
SANCTIONS_TABLE_ID = "ctl00_ContentPrincipal_grdRegSanciones"
LISTADO_ENTIDAD_URL = "https://www.cnmv.es/Portal/Consultas/listadoentidad.aspx"
MOSTRAR_LISTADOS_URL = "https://www.cnmv.es/Portal/Consultas/mostrarlistados.aspx"
CROWDFUNDING_URL = (
    "https://www.cnmv.es/Portal/Consultas/"
    "Servicios-Financiacion-Participativa/Listado-Proveedores.aspx"
)
CROWDFUNDING_TABLE_ID = "ctl00_ContentPrincipal_grdListado"
ROFT_URL = "https://www.cnmv.es/Portal/Consultas/FTA/Listado_ROFT.aspx"

DEFAULT_MAX_PAGES = 5

_REG_SUBTITLE_RE = re.compile(r":\s*([^-]+?)\s*-\s*(\d{2}/\d{2}/\d{4})\s*$")
_COUNTRY_RE = re.compile(r"\(([^()]+)\)\s*$")
_HIDDEN_STYLE_RE = re.compile(
    r"\b(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.IGNORECASE
)
_HIDDEN_CLASSES = {"d-none", "hidden", "oculto"}
_EMPTY_MARKERS = ("no hay datos", "no se han encontrado datos", "no existen datos", "sin resultados")
_REPEATER_LABELS = {"direccion": "address", "pais": "country", "gestora": "manager"}


class WarningSource(StrEnum):
    cnmv = "cnmv"
    foreign = "foreign"
    all = "all"


class EntityRegistry(StrEnum):
    esi = "esi"
    esi_foreign = "esi-foreign"
    eafi = "eafi"
    crowdfunding = "crowdfunding"
    roft = "roft"
    ecr = "ecr"
    sgeic = "sgeic"


_REPEATER_SOURCES: dict[
    EntityRegistry, tuple[tuple[str, str, dict[str, str], bool], ...]
] = {
    EntityRegistry.esi: (
        ("SAV", LISTADO_ENTIDAD_URL, {"id": "1", "tipoent": "0"}, False),
        ("SGC", LISTADO_ENTIDAD_URL, {"id": "1", "tipoent": "1"}, False),
    ),
    EntityRegistry.esi_foreign: (
        ("EEE Sucursal", LISTADO_ENTIDAD_URL, {"id": "1", "tipoent": "3"}, False),
        ("EEE Libre Prestación", LISTADO_ENTIDAD_URL, {"id": "1", "tipoent": "4"}, False),
        ("No-EEE Sucursal", LISTADO_ENTIDAD_URL, {"id": "1", "tipoent": "5"}, False),
        ("No-EEE Libre Prestación", LISTADO_ENTIDAD_URL, {"id": "1", "tipoent": "6"}, False),
    ),
    EntityRegistry.eafi: (
        ("EAF", LISTADO_ENTIDAD_URL, {"id": "1", "tipoent": "2"}, False),
        ("EAFN", LISTADO_ENTIDAD_URL, {"id": "1", "tipoent": "13"}, False),
    ),
    EntityRegistry.ecr: (
        ("SCR", MOSTRAR_LISTADOS_URL, {"id": "0"}, True),
        ("FCR", MOSTRAR_LISTADOS_URL, {"id": "1"}, True),
    ),
    EntityRegistry.sgeic: (
        ("SGEIC", LISTADO_ENTIDAD_URL, {"id": "4", "tipoent": "0"}, False),
    ),
}


def _fetch_html(
    url: str,
    *,
    params: dict[str, str] | None = None,
    cache_mode: CacheMode | str = CacheMode.off,
    cache_dir: Path | None = None,
    transport: httpx.BaseTransport | None = None,
) -> tuple[bytes, str]:
    mode = CacheMode(cache_mode)
    if mode == CacheMode.off:
        return fetch_page(url, params=params, transport=transport)
    validated = validate_cnmv_url(url)
    full_url = (
        validate_cnmv_url(str(httpx.URL(validated, params=params)))
        if params
        else validated
    )
    with tempfile.TemporaryDirectory(prefix="cnmv-page-") as tmp:
        target = Path(tmp) / "page.html"
        prov = download_to_path(
            full_url,
            target,
            max_bytes=MAX_PAGE_BYTES,
            cache_mode=mode,
            cache_dir=cache_dir,
            transport=transport,
        )
        return target.read_bytes(), str(prov["final_url"])


def _iter_pages(
    url: str,
    base_params: dict[str, str] | None,
    max_pages: int,
    *,
    cache_mode: CacheMode | str,
    cache_dir: Path | None,
    transport: httpx.BaseTransport | None,
) -> Iterator[tuple[int, bytes, str]]:
    for page in range(max_pages):
        params = dict(base_params) if base_params else {}
        if page > 0:
            params["page"] = str(page)
        content, final_url = _fetch_html(
            url,
            params=params or None,
            cache_mode=cache_mode,
            cache_dir=cache_dir,
            transport=transport,
        )
        yield page, content, final_url


def _parse_cnmv_date(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    parts = value.strip().split("/")
    if (
        len(parts) != 3
        or (len(parts[0]), len(parts[1]), len(parts[2])) != (2, 2, 4)
        or not all(p.isascii() and p.isdecimal() for p in parts)
    ):
        return None
    try:
        return date(int(parts[2]), int(parts[1]), int(parts[0]))
    except ValueError:
        return None


def _reg_sort_key(value: str) -> tuple[int, int, str]:
    stripped = value.strip()
    return (1, int(stripped), stripped) if stripped.isascii() and stripped.isdecimal() else (0, 0, stripped)


def _by_id_suffix(
    node: html.HtmlElement, tag: str, suffix: str, extra: str = ""
) -> list[html.HtmlElement]:
    return node.xpath(
        f".//{tag}[substring(@id, string-length(@id) - string-length($s) + 1) = $s{extra}]",
        s=suffix,
    )


def _is_hidden(node: html.HtmlElement) -> bool:
    cur: html.HtmlElement | None = node
    while cur is not None:
        if cur.get("hidden") is not None:
            return True
        if _HIDDEN_STYLE_RE.search(cur.get("style") or ""):
            return True
        if _HIDDEN_CLASSES.intersection((cur.get("class") or "").casefold().split()):
            return True
        cur = cur.getparent()
    return False


def _is_empty_state(document: html.HtmlElement) -> bool:
    for node in _by_id_suffix(document, "*", "_wucSinDatos_divAviso"):
        if _is_hidden(node):
            continue
        text = strip_accents(element_text(node)).casefold()
        if any(marker in text for marker in _EMPTY_MARKERS):
            return True
    return False


def _path_stem(url: str) -> str:
    return urlparse(url).path.casefold().removesuffix(".aspx").rstrip("/")


def _has_next_page(document: html.HtmlElement, current_page: int, page_url: str) -> bool:
    expected_host = urlparse(page_url).netloc.casefold()
    expected_stem = _path_stem(page_url)
    expected_qs = {
        k.casefold(): v[0]
        for k, v in parse_qs(urlparse(page_url).query).items()
        if k.casefold() in {"tipo", "id"} and v
    }
    for href in document.xpath("//ul[contains(@class, 'pagination')]//a[@href]/@href"):
        resolved = urljoin(page_url, href)
        parsed = urlparse(resolved)
        if parsed.netloc.casefold() != expected_host or _path_stem(resolved) != expected_stem:
            continue
        qs = {k.casefold(): v for k, v in parse_qs(parsed.query).items()}
        if any(qs.get(k, [""])[0] != val for k, val in expected_qs.items()):
            continue
        if any(
            raw.isascii() and raw.isdecimal() and int(raw) > current_page
            for raw in qs.get("page", ())
        ):
            return True
    return False


def _query_param(url: str, key: str) -> str | None:
    folded = key.casefold()
    for param, values in parse_qs(urlparse(url).query).items():
        if param.casefold() == folded and values and values[0].strip():
            return values[0].strip()
    return None


def _validated_href(cell: html.HtmlElement | None, page_url: str) -> str | None:
    if cell is None:
        return None
    for link, (_, resolved) in zip(
        cell.xpath(".//a[@href]"), extract_links(cell, page_url), strict=False
    ):
        if (link.get("href") or "").strip():
            return validate_cnmv_url(resolved)
    return None


def _validate_bounds(max_pages: int, latest: int | None) -> None:
    if max_pages < 1:
        raise ValueError("max_pages must be >= 1")
    if latest is not None and latest < 1:
        raise ValueError("latest must be >= 1")


def _parse_table_or_empty(
    content: bytes, table_id: str
) -> tuple[html.HtmlElement, list[dict[str, html.HtmlElement]]]:
    document = parse_html(content)
    if not document.xpath("//table[@id=$tid]", tid=table_id):
        if _is_empty_state(document):
            return document, []
        raise MalformedPageError(f"CNMV page is missing the {table_id} table")
    return document, parse_data_th_table(content, table_id)


def parse_warnings_page(
    content: bytes, page_url: str, source: str, current_page: int = 0
) -> tuple[list[dict[str, object]], bool]:
    document, rows = _parse_table_or_empty(content, WARNINGS_TABLE_ID)
    if not rows:
        return [], False
    records: list[dict[str, object]] = []
    for cells in rows:
        if not {"fecha", "companias sobre las que se advierte"}.issubset(cells):
            raise MalformedPageError("CNMV warning row is missing required cells")
        date_text = element_text(cells["fecha"])
        if _parse_cnmv_date(date_text) is None:
            raise MalformedPageError(f"CNMV warning row has invalid date: {date_text!r}")
        is_cnmv = source == WarningSource.cnmv.value
        regulator = (
            "CNMV (ESPAÑA)"
            if is_cnmv
            else (element_text(cells["regulador"]) if "regulador" in cells else "")
        )
        warning_type = (
            element_text(cells["tipo"])
            if "tipo" in cells
            else ("No autorizadas" if is_cnmv else "")
        )
        url_es = _validated_href(cells.get("documento"), page_url)
        url_en = _validated_href(cells.get("documento (en ingles)"), page_url)
        record: dict[str, object] = {
            "source": source,
            "date": date_text,
            "entity": element_text(cells["companias sobre las que se advierte"]),
        }
        if regulator:
            record["regulator"] = regulator
            if match := _COUNTRY_RE.search(regulator):
                record["country"] = match.group(1).strip()
        if warning_type:
            record["warning_type"] = warning_type
        if "observaciones" in cells and (notes := element_text(cells["observaciones"])):
            record["notes"] = notes
        if primary_url := (url_es or url_en):
            record["url"] = primary_url
        if url_es and url_en and url_en != url_es:
            record["url_en"] = url_en
        records.append(record)
    return records, _has_next_page(document, current_page, page_url)


def search_warnings(
    query: str | None = None,
    *,
    source: WarningSource | str = WarningSource.all,
    latest: int | None = None,
    max_pages: int = DEFAULT_MAX_PAGES,
    cache_mode: CacheMode | str = CacheMode.off,
    cache_dir: Path | None = None,
    transport: httpx.BaseTransport | None = None,
) -> list[dict[str, object]]:
    _validate_bounds(max_pages, latest)
    selected = WarningSource(source)
    sources = (
        (WarningSource.cnmv, WarningSource.foreign)
        if selected == WarningSource.all
        else (selected,)
    )
    cleaned_query = query.strip() if query else ""
    results: list[dict[str, object]] = []
    for src in sources:
        base_params = {"tipo": "1" if src == WarningSource.cnmv else "6"}
        if cleaned_query:
            base_params["nombre"] = cleaned_query
        src_items: list[dict[str, object]] = []
        for page, content, final_url in _iter_pages(
            WARNINGS_URL,
            base_params,
            max_pages,
            cache_mode=cache_mode,
            cache_dir=cache_dir,
            transport=transport,
        ):
            page_items, has_next = parse_warnings_page(content, final_url, src.value, page)
            src_items.extend(page_items)
            if not has_next or (latest is not None and len(src_items) >= latest):
                break
        results.extend(src_items)
    if selected == WarningSource.all:
        results.sort(key=lambda item: _parse_cnmv_date(item.get("date")) or date.min, reverse=True)
    return results[:latest] if latest is not None else results


def parse_sanctions_page(
    content: bytes, page_url: str, current_page: int = 0
) -> tuple[list[dict[str, object]], bool]:
    document, rows = _parse_table_or_empty(content, SANCTIONS_TABLE_ID)
    if not rows:
        return [], False
    records: list[dict[str, object]] = []
    for cells in rows:
        if not {"fecha de incorporacion al registro", "resolucion"}.issubset(cells):
            raise MalformedPageError("CNMV sanction row is missing required cells")
        date_cell = cells["fecha de incorporacion al registro"]
        date_text = element_text(date_cell)
        if _parse_cnmv_date(date_text) is None:
            raise MalformedPageError(f"CNMV sanction row has invalid date: {date_text!r}")
        url = _validated_href(date_cell, page_url) or next(
            (href for cell in cells.values() if (href := _validated_href(cell, page_url))), None
        )
        record: dict[str, object] = {
            "date": date_text,
            "resolution": element_text(cells["resolucion"]),
        }
        if url:
            record["url"] = url
        records.append(record)
    return records, _has_next_page(document, current_page, page_url)


def fetch_sanctions(
    *,
    entity: str | None = None,
    since: date | None = None,
    latest: int | None = None,
    max_pages: int = DEFAULT_MAX_PAGES,
    cache_mode: CacheMode | str = CacheMode.off,
    cache_dir: Path | None = None,
    transport: httpx.BaseTransport | None = None,
) -> list[dict[str, object]]:
    _validate_bounds(max_pages, latest)
    needle = strip_accents(entity).strip().casefold() if entity else ""
    matched: list[dict[str, object]] = []
    for page, content, final_url in _iter_pages(
        SANCTIONS_URL,
        None,
        max_pages,
        cache_mode=cache_mode,
        cache_dir=cache_dir,
        transport=transport,
    ):
        rows, has_next = parse_sanctions_page(content, final_url, page)
        older_count = 0
        for row in rows:
            if since is not None:
                row_date = _parse_cnmv_date(row["date"])
                if row_date is None:
                    raise MalformedPageError(f"CNMV sanction row has invalid date: {row['date']!r}")
                if row_date < since:
                    older_count += 1
                    continue
            if needle and needle not in strip_accents(str(row["resolution"])).casefold():
                continue
            matched.append(row)
        if (
            not has_next
            or (latest is not None and len(matched) >= latest)
            or (since is not None and rows and older_count == len(rows))
        ):
            break
    return matched[:latest] if latest is not None else matched


def _parse_repeater_page(
    content: bytes, page_url: str, registry: str, category: str, current_page: int = 0
) -> tuple[list[dict[str, object]], bool]:
    document = parse_html(content)
    items = _by_id_suffix(document, "li", "_elementoPrimerNivel")
    if not items:
        if _is_empty_state(document):
            return [], False
        raise MalformedPageError("CNMV entity page is missing expected entity listings")
    records: list[dict[str, object]] = []
    for item in items:
        links = _by_id_suffix(item, "a", "_hlTituloCabecera", " and @href")
        raw_href = (links[0].get("href") or "").strip() if links else ""
        if not raw_href:
            raise MalformedPageError("CNMV entity item is missing its heading link")
        url = validate_cnmv_url(urljoin(page_url, raw_href))
        record: dict[str, object] = {
            "registry": registry,
            "category": category,
            "name": element_text(links[0]),
            "url": url,
        }
        if nif := _query_param(url, "nif"):
            record["nif"] = nif
        for sub in item.xpath("./ul/li"):
            sid, text = sub.get("id") or "", element_text(sub)
            if not text or sid.endswith("_liTituloCabecera"):
                continue
            if sid.endswith("_liSubtituloRegistro"):
                if match := _REG_SUBTITLE_RE.search(text):
                    record["registration_number"] = match.group(1).strip()
                    record["registration_date"] = match.group(2)
            elif ":" in text:
                raw_label, raw_value = text.split(":", 1)
                field = _REPEATER_LABELS.get(normalize_label(raw_label))
                if field and (value := raw_value.strip()):
                    record[field] = value
        records.append(record)
    return records, _has_next_page(document, current_page, page_url)


def _parse_crowdfunding_page(content: bytes, page_url: str) -> list[dict[str, object]]:
    _, rows = _parse_table_or_empty(content, CROWDFUNDING_TABLE_ID)
    records: list[dict[str, object]] = []
    for cells in rows:
        if "denominacion social" not in cells:
            raise MalformedPageError("CNMV crowdfunding row is missing entity name")
        name_cell = cells["denominacion social"]
        url = _validated_href(name_cell, page_url)
        if url is None:
            raise MalformedPageError("CNMV crowdfunding row is missing detail link")
        record: dict[str, object] = {
            "registry": EntityRegistry.crowdfunding.value,
            "name": element_text(name_cell),
            "url": url,
        }
        if nif := _query_param(url, "nif"):
            record["nif"] = nif
        for label, field in (
            ("no. registro oficial", "registration_number"),
            ("fecha de registro", "registration_date"),
        ):
            if label in cells and (value := element_text(cells[label])):
                record[field] = value
        records.append(record)
    return records


def _parse_roft_page(content: bytes, page_url: str) -> list[dict[str, object]]:
    document = parse_html(content)
    items = document.xpath("//ul[contains(@class, 'listatextos')]/li")
    if not items:
        if _is_empty_state(document):
            return []
        raise MalformedPageError("CNMV ROFT page is missing the fund list")
    records: list[dict[str, object]] = []
    for item in items:
        links = item.xpath("./a[@href]")
        raw_href = (links[0].get("href") or "").strip() if links else ""
        if not raw_href:
            raise MalformedPageError("CNMV ROFT entry is missing detail link")
        url = validate_cnmv_url(urljoin(page_url, raw_href))
        record: dict[str, object] = {
            "registry": EntityRegistry.roft.value,
            "name": element_text(links[0]),
            "url": url,
        }
        if numreg := _query_param(url, "numreg"):
            record["registration_number"] = numreg
        records.append(record)
    return records


def fetch_entities(
    registry: EntityRegistry | str,
    *,
    search: str | None = None,
    latest: int | None = None,
    max_pages: int = DEFAULT_MAX_PAGES,
    cache_mode: CacheMode | str = CacheMode.off,
    cache_dir: Path | None = None,
    transport: httpx.BaseTransport | None = None,
) -> list[dict[str, object]]:
    _validate_bounds(max_pages, latest)
    reg = EntityRegistry(registry)
    records: list[dict[str, object]] = []
    if reg == EntityRegistry.crowdfunding:
        content, final_url = _fetch_html(
            CROWDFUNDING_URL, cache_mode=cache_mode, cache_dir=cache_dir, transport=transport
        )
        records = _parse_crowdfunding_page(content, final_url)
    elif reg == EntityRegistry.roft:
        content, final_url = _fetch_html(
            ROFT_URL, cache_mode=cache_mode, cache_dir=cache_dir, transport=transport
        )
        records = _parse_roft_page(content, final_url)
    else:
        for category, url, base_params, paginated in _REPEATER_SOURCES[reg]:
            for page, content, final_url in _iter_pages(
                url,
                base_params,
                max_pages if paginated else 1,
                cache_mode=cache_mode,
                cache_dir=cache_dir,
                transport=transport,
            ):
                page_items, has_next = _parse_repeater_page(
                    content, final_url, reg.value, category, page
                )
                records.extend(page_items)
                if not paginated or not has_next:
                    break
    if search and (needle := strip_accents(search).strip().casefold()):
        records = [
            item
            for item in records
            if needle
            in strip_accents(
                " ".join(
                    str(item.get(k, ""))
                    for k in ("name", "nif", "registration_number", "country", "manager")
                )
            ).casefold()
        ]
    if latest is not None:
        records.sort(
            key=lambda item: (
                _parse_cnmv_date(item.get("registration_date")) or date.min,
                _reg_sort_key(str(item.get("registration_number", ""))),
            ),
            reverse=True,
        )
        records = records[:latest]
    return records
