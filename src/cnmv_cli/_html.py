from __future__ import annotations

import re
import unicodedata
from urllib.parse import urljoin

from lxml import html
from lxml.etree import ParserError


class MalformedPageError(ValueError):
    """The CNMV response does not have the expected page shape."""


def strip_accents(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value)
    return "".join(char for char in normalized if not unicodedata.combining(char))


def element_text(element: html.HtmlElement) -> str:
    return " ".join(element.text_content().split())


def normalize_label(value: str) -> str:
    collapsed = " ".join(strip_accents(value).split())
    return re.sub(r"\s*\(\d+\)\s*$", "", collapsed).strip().casefold()


def parse_html(content: bytes) -> html.HtmlElement:
    try:
        return html.fromstring(
            content, parser=html.HTMLParser(no_network=True, huge_tree=True)
        )
    except (ParserError, ValueError) as exc:
        raise MalformedPageError("CNMV returned invalid HTML") from exc


def parse_data_th_table(
    content: bytes | html.HtmlElement, table_id: str
) -> list[dict[str, html.HtmlElement]]:
    document = content if isinstance(content, html.HtmlElement) else parse_html(content)
    tables = document.xpath("//table[@id=$table_id]", table_id=table_id)
    if not tables:
        raise MalformedPageError(f"CNMV page is missing the {table_id} table")
    if len(tables) != 1:
        raise MalformedPageError(f"CNMV page has multiple {table_id} tables")

    rows: list[dict[str, html.HtmlElement]] = []
    for row in tables[0].xpath(".//tr[td]"):
        cells = {
            normalize_label(cell.get("data-th", "")): cell
            for cell in row.xpath("./td[@data-th]")
        }
        if cells:
            rows.append(cells)
    return rows


def resolve_href(href: str | None, page_url: str) -> str | None:
    cleaned = (href or "").strip()
    if not cleaned or cleaned.startswith("#"):
        return None
    return urljoin(page_url, cleaned)


def extract_links(cell: html.HtmlElement, page_url: str) -> list[tuple[str, str]]:
    links: list[tuple[str, str]] = []
    for link in cell.xpath(".//a[@href]"):
        resolved = resolve_href(link.get("href"), page_url)
        if resolved is not None:
            links.append((element_text(link), resolved))
    return links


def extract_hidden_inputs(document: html.HtmlElement) -> dict[str, str]:
    return {
        name: inp.get("value", "")
        for inp in document.xpath("//input[@name]")
        if (inp.get("type") or "").strip().casefold() == "hidden"
        and (name := inp.get("name"))
    }
