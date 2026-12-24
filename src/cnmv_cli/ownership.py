from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from urllib.parse import urljoin, urlsplit

import httpx
from lxml import html

from . import _html, _http

PS_AC_INI_URL = "https://www.cnmv.es/Portal/Consultas/derechosvoto/ps_ac_ini.aspx"
DEFAULT_MAX_PAGES = 20
_LINKS_LIST_ID = "ctl00_ContentPrincipal_listaEnlaces"
_EMPTY_PHRASES = (
    "no hay datos para mostrar", "no tiene participaciones en ninguna sociedad cotizada",
    "no existen datos", "no existen notificaciones", "no existen pactos",
    "no constan participaciones", "no constan notificaciones", "no constan datos",
    "no se han encontrado datos", "no se han encontrado resultados", "no hay notificaciones",
)
_NEXT_LABELS = {"siguiente", "pagina siguiente", "next", ">", "»"}


@dataclass(frozen=True)
class _TableSpec:
    suffix: str
    table_id: str
    required: dict[str, str]
    links: dict[str, str]
    optional: tuple[tuple[str, str], ...] = ()
    date_field: str = "filing_date"
    tiebreak_field: str | None = None


_SPECS: dict[str, _TableSpec] = {
    "shareholders": _TableSpec(
        "Notificaciones-Participaciones.aspx", "ctl00_ContentPrincipal_gridAccionistasSignificativos",
        {"denominacion": "holder", "% total (a)": "voting_rights_shares_pct",
         "% directo": "direct_pct", "% indirecto": "indirect_pct",
         "% (b)": "financial_instruments_pct", "(a+b)": "total_pct",
         "f.registro entrada cnmv": "filing_date"},
        {"f.registro entrada cnmv": "document_url", "detalle/anulaciones": "history_url"},
        optional=(("informacion adicional", "additional_info"),),
    ),
    "treasury": _TableSpec(
        "Autocartera.aspx", "ctl00_ContentPrincipal_gridConsejerosA",
        {"% directo": "direct_pct", "% indirecto": "indirect_pct",
         "% total": "total_pct", "f.registro entrada cnmv": "filing_date"},
        {"f.registro entrada cnmv": "document_url", "historico de notificaciones": "history_url"},
    ),
    "holdings": _TableSpec(
        "SociedadesParticipa.aspx", "ctl00_ContentPrincipal_gridSociedades",
        {"sociedad participada": "company",
         "% derechos de voto atribuidos a las acciones": "voting_rights_shares_pct",
         "% derechos de voto a traves de instrumentos financieros": "financial_instruments_pct",
         "total %": "total_pct", "f. registro entrada cnmv": "filing_date"},
        {"f. registro entrada cnmv": "document_url"},
    ),
    "pacts": _TableSpec(
        "HSPactosParasociales.aspx", "ctl00_ContentPrincipal_grid",
        {"fecha de registro": "registration_date",
         "numero de registro": "registration_number", "descripcion": "description"},
        {"fecha de registro": "document_url"},
        date_field="registration_date", tiebreak_field="registration_number",
    ),
}
_KNOWN_SUFFIXES = tuple(spec.suffix for spec in _SPECS.values())


def _matches_suffix(url: str, suffix: str) -> bool:
    t = suffix.casefold()
    return urlsplit(url).path.rstrip("/").casefold().endswith((f"/{t}", f"/{t.removesuffix('.aspx')}"))


def _is_empty_notice(value: str) -> bool:
    folded = _html.strip_accents(value).casefold()
    return any(phrase in folded for phrase in _EMPTY_PHRASES)


def _is_empty_cnmv_page(document: html.HtmlElement) -> bool:
    notices = document.xpath(
        "//*[@id='ctl00_ContentPrincipal_divAviso' or contains(concat(' ', normalize-space(@class), ' '), ' msgAviso ')]"
        " | //*[@id='maincontent']//p"
    )
    return any(_is_empty_notice(_html.element_text(el)) for el in notices)


def _resolve_subpage_url(
    nif: str, suffix: str, *, transport: httpx.BaseTransport | None = None
) -> str | None:
    for candidate in _http.nif_variants(nif):
        content, final_url = _http.fetch_page(PS_AC_INI_URL, params={"nif": candidate}, transport=transport)
        document = _html.parse_html(content)
        lists = document.xpath("//ul[@id=$list_id]", list_id=_LINKS_LIST_ID)
        if len(lists) > 1:
            raise _html.MalformedPageError(f"CNMV page has multiple {_LINKS_LIST_ID} lists")
        if len(lists) == 1:
            links = _html.extract_links(lists[0], final_url)
            recognized = False
            for _, href in links:
                if _matches_suffix(href, suffix):
                    return _http.validate_cnmv_url(href)
                if any(_matches_suffix(href, known) for known in _KNOWN_SUFFIXES):
                    _http.validate_cnmv_url(href)
                    recognized = True
            if recognized:
                return None
            if not links and _is_empty_cnmv_page(document):
                continue
            raise _html.MalformedPageError(f"CNMV {_LINKS_LIST_ID} list has no recognized ownership links")
        if not _is_empty_cnmv_page(document):
            raise _html.MalformedPageError(f"CNMV page is missing the {_LINKS_LIST_ID} list")
    return None


def _is_next_control(link: html.HtmlElement) -> bool:
    if link.get("rel", "").casefold() == "next":
        return True
    return any(
        _html.strip_accents(v).strip().casefold() in _NEXT_LABELS
        for v in (_html.element_text(link), link.get("title", ""), link.get("aria-label", ""))
        if v
    )


def _is_disabled_link(link: html.HtmlElement) -> bool:
    for el in (link, link.getparent()):
        if el is None:
            continue
        classes = (el.get("class") or "").casefold().split()
        if (
            el.get("disabled") is not None
            or (el.get("aria-disabled") or "").strip().casefold() == "true"
            or "disabled" in classes
        ):
            return True
    return False


def _next_page_url(document: html.HtmlElement, page_url: str, table_id: str) -> str | None:
    pager_xpath = (
        "//*[contains(translate(@class, 'PAGIN', 'pagin'), 'pagin') "
        "or contains(translate(@id, 'PAGIN', 'pagin'), 'pagin')] "
        "| //table[@id=$table_id]/tr[not(td[@data-th])] "
        "| //table[@id=$table_id]/tbody/tr[not(td[@data-th])] "
        "| //table[@id=$table_id]/tfoot/tr[not(td[@data-th])]"
    )
    links = document.xpath(f"//a[@href and @rel='next'] | ({pager_xpath})//a[@href]", table_id=table_id)
    unsupported_next = False
    for link in links:
        if not _is_next_control(link) or _is_disabled_link(link):
            continue
        href = (link.get("href") or "").strip()
        if not href or href.startswith("#") or href.casefold().startswith("javascript:"):
            unsupported_next = True
            continue
        return _http.validate_cnmv_url(urljoin(page_url, href))
    for pager in document.xpath(pager_xpath, table_id=table_id):
        nums = [
            int(t)
            for s in pager.xpath(
                ".//span | .//*[contains(concat(' ', normalize-space(@class), ' '), ' active ')]"
            )
            if not s.xpath(".//a[@href] | ancestor-or-self::a[@href]")
            and (t := _html.element_text(s)).isascii()
            and t.isdecimal()
        ]
        if len(set(nums)) != 1:
            continue
        target = str(nums[0] + 1)
        for link in pager.xpath(".//a[@href]"):
            if _is_disabled_link(link) or _html.element_text(link) != target:
                continue
            href = (link.get("href") or "").strip()
            if not href or href.startswith("#") or href.casefold().startswith("javascript:"):
                unsupported_next = True
                continue
            return _http.validate_cnmv_url(urljoin(page_url, href))
    if unsupported_next:
        raise _html.MalformedPageError("CNMV page uses unsupported script pagination")
    return None


def _parse_subpage(
    content: bytes, page_url: str, spec: _TableSpec
) -> tuple[list[dict[str, object]], html.HtmlElement]:
    document = _html.parse_html(content)
    tables = document.xpath("//table[@id=$table_id]", table_id=spec.table_id)
    if not tables:
        if _is_empty_cnmv_page(document):
            return [], document
        raise _html.MalformedPageError(f"CNMV page is missing the {spec.table_id} table")
    if len(tables) != 1:
        raise _html.MalformedPageError(f"CNMV page has multiple {spec.table_id} tables")
    records: list[dict[str, object]] = []
    for row in tables[0].xpath("./tr[td] | ./tbody/tr[td] | ./tfoot/tr[td]"):
        data_cells = row.xpath("./td[@data-th]")
        if not data_cells:
            row_text = _html.element_text(row)
            is_pager = bool(
                row.xpath("descendant-or-self::*[contains(translate(@class,'PAGIN','pagin'),'pagin')]")
                or any(_is_next_control(a) for a in row.xpath(".//a[@href]"))
            )
            if (row_text or row.xpath(".//a[@href]")) and not is_pager and not _is_empty_notice(row_text):
                raise _html.MalformedPageError(f"CNMV {spec.table_id} row is missing data-th attributes")
            continue
        cells = {" ".join(_html.normalize_label(c.get("data-th", "")).split()): c for c in data_cells}
        if not spec.required.keys() <= cells.keys():
            raise _html.MalformedPageError(f"CNMV {spec.table_id} row is missing required cells")
        record: dict[str, object] = {f: _html.element_text(cells[k]) for k, f in spec.required.items()}
        for k, f in spec.optional:
            if k in cells and (val := _html.element_text(cells[k])) and val != "-":
                record[f] = val
        for k, f in spec.links.items():
            if (cell := cells.get(k)) is not None and (
                href := next(
                    (
                        h
                        for a in cell.xpath(".//a[@href]")
                        if (h := (a.get("href") or "").strip()) and not h.startswith("#")
                    ),
                    None,
                )
            ):
                record[f] = _http.validate_cnmv_url(urljoin(page_url, href))
        records.append(record)
    return records, document


def _sort_key(item: dict[str, object], spec: _TableSpec) -> tuple[date, int, str]:
    raw = item.get(spec.date_field)
    parts = raw.strip().split("/") if isinstance(raw, str) else []
    if tuple(len(p) for p in parts) != (2, 2, 4) or not all(p.isascii() and p.isdecimal() for p in parts):
        raise _html.MalformedPageError(f"CNMV {spec.table_id} row has invalid {spec.date_field}: {raw!r}")
    try:
        parsed = date(int(parts[2]), int(parts[1]), int(parts[0]))
    except ValueError as exc:
        raise _html.MalformedPageError(f"CNMV {spec.table_id} row has invalid {spec.date_field}: {raw!r}") from exc
    tb = str(item.get(spec.tiebreak_field, "")).strip() if spec.tiebreak_field else ""
    return parsed, int(tb) if tb.isascii() and tb.isdecimal() else -1, tb


def fetch_ownership(
    kind: str, nif: str, *, latest: int | None = None,
    max_pages: int = DEFAULT_MAX_PAGES, transport: httpx.BaseTransport | None = None,
) -> list[dict[str, object]]:
    if kind not in _SPECS:
        raise ValueError(f"unknown ownership register: {kind}")
    if (latest is not None and latest < 1) or max_pages < 1:
        raise ValueError("latest and max_pages must be >= 1")
    spec, records, visited = _SPECS[kind], [], set()
    next_url = _resolve_subpage_url(nif, spec.suffix, transport=transport)
    for _ in range(max_pages):
        if next_url is None:
            break
        if next_url in visited:
            raise _html.MalformedPageError(f"CNMV pagination cycle detected at {next_url}")
        visited.add(next_url)
        content, final_url = _http.fetch_page(next_url, transport=transport)
        if final_url != next_url and final_url in visited:
            raise _html.MalformedPageError(f"CNMV pagination cycle detected at {final_url}")
        visited.add(final_url)
        page_records, document = _parse_subpage(content, final_url, spec)
        records.extend(page_records)
        next_url = _next_page_url(document, final_url, spec.table_id)
    else:
        if next_url is not None:
            raise _html.MalformedPageError(f"CNMV {spec.table_id} exceeded max_pages={max_pages}")
    if latest is not None:
        records.sort(key=lambda item: _sort_key(item, spec), reverse=True)
        records = records[:latest]
    return records
