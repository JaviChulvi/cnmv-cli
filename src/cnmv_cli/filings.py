from __future__ import annotations

import re
from bisect import bisect_left
from datetime import date
from enum import StrEnum

import httpx

from ._html import (
    MalformedPageError,
    element_text,
    extract_links,
    parse_data_th_table,
    strip_accents,
)
from ._http import UpstreamError, fetch_page, nif_variants

TABLE_ID = "ctl00_ContentPrincipal_gridInformes"
IFA_URL = "https://www.cnmv.es/portal/consultas/ifa/listadoifa"

_REQUIRED_CELLS = {
    "no registro oficial",
    "fecha estados financieros",
    "fecha de publicacion",
    "nombre del auditor",
}
_OPTIONAL_FIELDS = {
    "opinion del auditor": "audit_opinion",
    "parrafo de enfasis": "emphasis",
    "observaciones": "observations",
}
_QUALIFIED_MARKERS = (
    "salvedad",
    "desfavorable",
    "denegad",
    "abstencion",
    "excepcion",
    "advers",
)
_EMPTY_EMPHASIS = {"", "-", "--", "no", "ninguno", "ninguna", "n/a", "no aplica"}


class FilingRole(StrEnum):
    individual_xhtml = "individual_xhtml"
    consolidated_xhtml = "consolidated_xhtml"
    consolidated_zip = "consolidated_zip"


def fetch_filings(
    nif: str, *, transport: httpx.BaseTransport | None = None
) -> list[dict[str, object]]:
    candidates = nif_variants(nif)
    missing_table_error = f"CNMV page is missing the {TABLE_ID} table"

    for candidate in candidates:
        content, final_url = fetch_page(
            IFA_URL,
            params={"id": "0", "lang": "es", "nif": candidate},
            transport=transport,
        )
        try:
            return parse_filings(content, final_url)
        except MalformedPageError as exc:
            if str(exc) != missing_table_error:
                raise

    raise MalformedPageError(
        f"{missing_table_error} for NIF representations: {', '.join(candidates)}"
    ) from None


def _parse_cnmv_date(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    parts = value.strip().split("/")
    if len(parts) != 3 or not all(p.isascii() and p.isdecimal() for p in parts):
        return None
    try:
        return date(int(parts[2]), int(parts[1]), int(parts[0]))
    except ValueError:
        return None


def _has_salvedades(opinion: str) -> bool:
    for part in opinion.split("/"):
        normalized = strip_accents(part).strip().casefold()
        if not normalized or normalized == "-" or "sin salvedad" in normalized:
            continue
        if any(marker in normalized for marker in _QUALIFIED_MARKERS):
            return True
    return False


def _has_emphasis(emphasis: str) -> bool:
    normalized = re.sub(r"\bn/a\b", "", strip_accents(emphasis).casefold())
    return any(
        (part := raw.strip()) not in _EMPTY_EMPHASIS and not part.startswith("sin ")
        for raw in normalized.split("/")
    )


def _normalize_auditor(auditor: str) -> str:
    return re.sub(r"[^\w]+", " ", strip_accents(auditor).casefold()).strip()


def _reg_sort_key(value: str) -> tuple[int, int, str]:
    stripped = value.strip()
    if stripped.isascii() and stripped.isdecimal():
        return (1, int(stripped), stripped)
    return (0, 0, stripped)


def _attach_audit_flags(filings: list[dict[str, object]]) -> None:
    # Map each distinct period_end with a non-empty auditor to its latest filing.
    period_auditor: dict[date, tuple[date, tuple[int, int, str], str]] = {}
    for filing in filings:
        period = _parse_cnmv_date(filing.get("period_end"))
        auditor = _normalize_auditor(str(filing.get("auditor", "")))
        if period is None or not auditor:
            continue
        pub = _parse_cnmv_date(filing.get("publication_date")) or date.min
        reg = _reg_sort_key(str(filing.get("registration_number", "")))
        existing = period_auditor.get(period)
        if existing is None or (pub, reg) > (existing[0], existing[1]):
            period_auditor[period] = (pub, reg, auditor)

    known_periods = sorted(period_auditor)
    for filing in filings:
        period = _parse_cnmv_date(filing.get("period_end"))
        curr = _normalize_auditor(str(filing.get("auditor", "")))
        idx = bisect_left(known_periods, period) if period is not None else 0
        prev = period_auditor[known_periods[idx - 1]][2] if idx > 0 else None
        filing["audit_flags"] = {
            "has_salvedades": _has_salvedades(str(filing.get("audit_opinion", ""))),
            "has_emphasis": _has_emphasis(str(filing.get("emphasis", ""))),
            "auditor_changed": (curr != prev) if (prev and curr) else None,
        }


def parse_filings(content: bytes, page_url: str) -> list[dict[str, object]]:
    rows = parse_data_th_table(content, TABLE_ID)
    filings: list[dict[str, object]] = []

    for cells in rows:
        if not _REQUIRED_CELLS.issubset(cells):
            raise MalformedPageError("CNMV filing row is missing required cells")

        filing: dict[str, object] = {
            "registration_number": element_text(cells["no registro oficial"]),
            "period_end": element_text(cells["fecha estados financieros"]),
            "publication_date": element_text(cells["fecha de publicacion"]),
            "auditor": element_text(cells["nombre del auditor"]),
        }

        for cell_label, field_name in _OPTIONAL_FIELDS.items():
            value = element_text(cells[cell_label]) if cell_label in cells else ""
            if value and value != "-":
                filing[field_name] = value

        documents: list[dict[str, str]] = []
        type_cell = cells.get("tipo")
        if type_cell is not None:
            for link_text, href in extract_links(type_cell, page_url):
                folded = link_text.casefold()
                if "individual" in folded:
                    role = FilingRole.individual_xhtml.value
                elif "consolidad" in folded:
                    role = FilingRole.consolidated_xhtml.value
                else:
                    continue
                documents.append({"role": role, "url": href})

        zip_cell = cells.get("fichero zip/xbri")
        if zip_cell is not None:
            zip_links = extract_links(zip_cell, page_url)
            if zip_links:
                documents.append(
                    {
                        "role": FilingRole.consolidated_zip.value,
                        "url": zip_links[0][1],
                    }
                )
        filing["documents"] = documents
        filings.append(filing)

    _attach_audit_flags(filings)
    return filings


def filter_filings(
    filings: list[dict[str, object]],
    *,
    year: int | None = None,
    since: date | None = None,
    role: FilingRole | str | None = None,
    only_qualified: bool = False,
    latest: int | None = None,
) -> list[dict[str, object]]:
    if latest is not None and latest < 1:
        raise ValueError("latest must be >= 1")

    role_value = FilingRole(role).value if role is not None else None
    result: list[dict[str, object]] = []
    for filing in filings:
        period = (
            _parse_cnmv_date(filing.get("period_end"))
            if (year is not None or since is not None)
            else None
        )
        if year is not None and (period is None or period.year != year):
            continue
        if since is not None and (period is None or period < since):
            continue
        if role_value is not None:
            docs = filing.get("documents")
            if not isinstance(docs, list) or not any(
                isinstance(doc, dict) and doc.get("role") == role_value for doc in docs
            ):
                continue
        if only_qualified:
            flags = filing.get("audit_flags")
            if not isinstance(flags, dict) or not flags.get("has_salvedades"):
                continue
        result.append(filing)

    if latest is not None:
        result.sort(
            key=lambda item: (
                _parse_cnmv_date(item.get("period_end")) or date.min,
                _parse_cnmv_date(item.get("publication_date")) or date.min,
                _reg_sort_key(str(item.get("registration_number", ""))),
            ),
            reverse=True,
        )
        result = result[:latest]
    return result


__all__ = [
    "IFA_URL",
    "TABLE_ID",
    "FilingRole",
    "MalformedPageError",
    "UpstreamError",
    "fetch_filings",
    "filter_filings",
    "parse_filings",
]
