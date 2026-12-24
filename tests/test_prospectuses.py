import httpx
import pytest

from cnmv_cli._html import MalformedPageError
from cnmv_cli._http import InvalidDocumentUrl, UpstreamError
from cnmv_cli.prospectuses import (
    ADMISSION_URL,
    BOOK_ENTRY_URL,
    ISSUANCE_URL,
    fetch_prospectuses,
    parse_prospectuses,
)

ADMISSION_PAGE = f"{ADMISSION_URL}?nif=A08000143"
ISSUANCE_PAGE = f"{ISSUANCE_URL}?nif=A08000143"
BOOK_ENTRY_PAGE = f"{BOOK_ENTRY_URL}?id=0&nif=A08000143"

ADMISSION_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="ctl00_ContentPrincipal_wGridFolletos_gridFolletos">
    <thead><tr><th>Fecha registro oficial</th></tr></thead>
    <tbody>
      <tr>
        <td data-th="Fecha registro oficial">02/03/2023</td>
        <td data-th="Nº  registro oficial"><a href="folletosadmision.aspx?NUMFOL=138966">138966</a></td>
        <td data-th="Folleto"><a href="https://www.cnmv.es/webservices/verdocumento/ver?e=abc"></a></td>
        <td data-th="Tríptico"><a href="https://www.cnmv.es/webservices/verdocumento/ver?e=sum"></a></td>
        <td data-th="Denominación folleto">CÉDULAS HIPOTECARIAS</td>
        <td data-th="Importe nominal">1.000.000.000</td>
        <td data-th="ISIN"><a href="../../ancv/isin.aspx?isin=ES0413860836">ES0413860836</a></td>
        <td data-th="Admisión en mercados">AIAF</td>
      </tr>
      <tr>
        <td data-th="Fecha registro oficial">17/07/1997</td>
        <td data-th="Nº  registro oficial"><a href="folletosadmision.aspx?NUMFOL=1705">1705</a></td>
        <td data-th="Folleto"></td>
        <td data-th="Tríptico"></td>
        <td data-th="Denominación folleto">ACCIONES ORDINARIAS</td>
        <td data-th="Importe nominal">-</td>
        <td data-th="ISIN"></td>
        <td data-th="Admisión en mercados">Ma Ba</td>
      </tr>
    </tbody>
  </table>
</body></html>
""".encode()

ISSUANCE_PAGE_0_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <div id="ctl00_ContentPrincipal_wGridFolletos_paginador_pnlPaginador" class="paginador">
    <ul class="pagination">
      <li><a href="https://www.cnmv.es/portal/consultas/folletos/folletosemisionopv.aspx?nif=A08000143&amp;page=0">«</a></li>
      <li><span class="active">1</span></li>
      <li><a href="https://www.cnmv.es/portal/consultas/folletos/folletosemisionopv.aspx?nif=A08000143&amp;page=1">2</a></li>
      <li><a href="https://www.cnmv.es/portal/consultas/folletos/folletosemisionopv.aspx?nif=A08000143&amp;page=2">3</a></li>
    </ul>
  </div>
  <table id="ctl00_ContentPrincipal_wGridFolletos_gridFolletos">
    <tr>
      <td data-th="Fecha registro oficial">09/07/2026</td>
      <td data-th="Nº  registro oficial"><a href="folletosemisionopv.aspx?NUMFOL=11431">11431</a></td>
      <td data-th="Folleto"><a href="https://www.cnmv.es/webservices/verdocumento/ver?e=emi1"></a></td>
      <td data-th="Tríptico"></td>
      <td data-th="Denominación folleto">PROGRAMA RENTA FIJA</td>
      <td data-th="Importe nominal">10.000.000.000</td>
      <td data-th="ISIN"></td>
      <td data-th="Admisión en mercados"></td>
    </tr>
  </table>
</body></html>
""".encode()

ISSUANCE_PAGE_1_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <div id="ctl00_ContentPrincipal_wGridFolletos_paginador_pnlPaginador" class="paginador">
    <ul class="pagination">
      <li><a href="https://www.cnmv.es/portal/consultas/folletos/folletosemisionopv.aspx?nif=A08000143&amp;page=0">1</a></li>
      <li><span class="active">2</span></li>
    </ul>
  </div>
  <table id="ctl00_ContentPrincipal_wGridFolletos_gridFolletos">
    <tr>
      <td data-th="Fecha registro oficial">18/10/2022</td>
      <td data-th="Nº  registro oficial"><a href="folletosemisionopv.aspx?NUMFOL=11232">11232-1</a></td>
      <td data-th="Folleto"></td>
      <td data-th="Tríptico"></td>
      <td data-th="Denominación folleto">MODIFICACIÓN</td>
      <td data-th="Importe nominal"></td>
      <td data-th="ISIN"></td>
      <td data-th="Admisión en mercados"></td>
    </tr>
  </table>
</body></html>
""".encode()

BOOK_ENTRY_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="ctl00_ContentPrincipal_gridAnotaciones">
    <tr>
      <td data-th="Fecha Registro">29/03/2021</td>
      <td data-th="Núm.Registro Oficial">16855</td>
      <td data-th="Entidad Llevanza">IBERCLEAR (SOCIEDAD DE SISTEMAS)</td>
      <td data-th="Documento"><a href="https://www.cnmv.es/webservices/verdocumento/ver?e=doc1"></a></td>
      <td data-th="Observaciones"><a href="folletosadmision.aspx?NUMFOL=125461">*Folleto de Admisión</a></td>
    </tr>
    <tr>
      <td data-th="Fecha Registro">09/04/2019</td>
      <td data-th="Núm.Registro Oficial">16102</td>
      <td data-th="Entidad Llevanza">IBERCLEAR (SOCIEDAD DE SISTEMAS)</td>
      <td data-th="Documento"></td>
      <td data-th="Observaciones">Escritura de reducción de capital.</td>
    </tr>
  </table>
</body></html>
""".encode()

EMPTY_HTML = b"""
<html><head><meta charset="UTF-8"></head><body>
  <div id="ctl00_ContentPrincipal_wAviso_divAviso" class="msgAviso">
    No se han encontrado datos disponibles
  </div>
</body></html>
"""


def test_parse_admission_extracts_fields_and_urls() -> None:
    records = parse_prospectuses(ADMISSION_HTML, ADMISSION_PAGE, "admission")

    assert records == [
        {
            "kind": "admission",
            "registration_date": "02/03/2023",
            "registration_number": "138966",
            "title": "CÉDULAS HIPOTECARIAS",
            "nominal_amount": "1.000.000.000",
            "isin": "ES0413860836",
            "markets": "AIAF",
            "detail_url": "https://www.cnmv.es/Portal/Consultas/folletos/folletosadmision.aspx?NUMFOL=138966",
            "prospectus_url": "https://www.cnmv.es/webservices/verdocumento/ver?e=abc",
            "summary_url": "https://www.cnmv.es/webservices/verdocumento/ver?e=sum",
            "documents": [
                {
                    "role": "prospectus",
                    "url": "https://www.cnmv.es/webservices/verdocumento/ver?e=abc",
                },
                {
                    "role": "summary",
                    "url": "https://www.cnmv.es/webservices/verdocumento/ver?e=sum",
                },
            ],
        },
        {
            "kind": "admission",
            "registration_date": "17/07/1997",
            "registration_number": "1705",
            "title": "ACCIONES ORDINARIAS",
            "markets": "Ma Ba",
            "detail_url": "https://www.cnmv.es/Portal/Consultas/folletos/folletosadmision.aspx?NUMFOL=1705",
            "documents": [],
        },
    ]


def test_parse_preserves_multiple_document_links_in_single_cell() -> None:
    multi_doc = ADMISSION_HTML.replace(
        b'<a href="https://www.cnmv.es/webservices/verdocumento/ver?e=abc"></a>',
        (
            b'<a href="https://www.cnmv.es/webservices/verdocumento/ver?e=abc1"></a>'
            b'<a href="https://www.cnmv.es/webservices/verdocumento/ver?e=abc2"></a>'
        ),
    )
    records = parse_prospectuses(multi_doc, ADMISSION_PAGE, "admission")

    assert (
        records[0]["prospectus_url"]
        == "https://www.cnmv.es/webservices/verdocumento/ver?e=abc1"
    )
    assert records[0]["documents"] == [
        {
            "role": "prospectus",
            "url": "https://www.cnmv.es/webservices/verdocumento/ver?e=abc1",
        },
        {
            "role": "prospectus",
            "url": "https://www.cnmv.es/webservices/verdocumento/ver?e=abc2",
        },
        {
            "role": "summary",
            "url": "https://www.cnmv.es/webservices/verdocumento/ver?e=sum",
        },
    ]


def test_parse_book_entry_extracts_fields_and_urls() -> None:
    records = parse_prospectuses(BOOK_ENTRY_HTML, BOOK_ENTRY_PAGE, "book-entry")

    assert records == [
        {
            "kind": "book-entry",
            "registration_date": "29/03/2021",
            "registration_number": "16855",
            "registrar": "IBERCLEAR (SOCIEDAD DE SISTEMAS)",
            "observations": "*Folleto de Admisión",
            "detail_url": "https://www.cnmv.es/Portal/Consultas/folletos/folletosadmision.aspx?NUMFOL=125461",
            "document_url": "https://www.cnmv.es/webservices/verdocumento/ver?e=doc1",
            "documents": [
                {
                    "role": "document",
                    "url": "https://www.cnmv.es/webservices/verdocumento/ver?e=doc1",
                },
            ],
        },
        {
            "kind": "book-entry",
            "registration_date": "09/04/2019",
            "registration_number": "16102",
            "registrar": "IBERCLEAR (SOCIEDAD DE SISTEMAS)",
            "observations": "Escritura de reducción de capital.",
            "documents": [],
        },
    ]


def test_parse_allows_blank_title_or_registrar_and_skips_fragment_links() -> None:
    blank_title = ADMISSION_HTML.replace(
        b"C\xc3\x89DULAS HIPOTECARIAS", b"&nbsp;"
    ).replace(
        b'<a href="https://www.cnmv.es/webservices/verdocumento/ver?e=sum"></a>',
        b'<a href=""></a><a href="   "></a><a href="#top"></a>',
    )
    adm_records = parse_prospectuses(blank_title, ADMISSION_PAGE, "admission")
    assert "title" not in adm_records[0]
    assert "summary_url" not in adm_records[0]
    assert adm_records[0]["registration_number"] == "138966"
    assert adm_records[0]["documents"] == [
        {
            "role": "prospectus",
            "url": "https://www.cnmv.es/webservices/verdocumento/ver?e=abc",
        }
    ]

    blank_registrar = BOOK_ENTRY_HTML.replace(
        b"IBERCLEAR (SOCIEDAD DE SISTEMAS)", b"&nbsp;", 1
    )
    book_records = parse_prospectuses(blank_registrar, BOOK_ENTRY_PAGE, "book-entry")
    assert "registrar" not in book_records[0]
    assert book_records[0]["registration_number"] == "16855"
    assert book_records[1]["registrar"] == "IBERCLEAR (SOCIEDAD DE SISTEMAS)"


@pytest.mark.parametrize("kind", ["admission", "issuance", "book-entry"])
def test_parse_valid_empty_page_returns_empty_list(kind: str) -> None:
    assert parse_prospectuses(EMPTY_HTML, ADMISSION_PAGE, kind) == []


@pytest.mark.parametrize(
    "notice",
    [
        "No se han encontrado datos disponibles",
        "No hay datos",
        "No existen datos",
    ],
)
def test_parse_accepts_recognized_empty_notices(notice: str) -> None:
    html = (f'<div id="ctl00_ContentPrincipal_wAviso_divAviso">{notice}</div>').encode()
    assert parse_prospectuses(html, ADMISSION_PAGE, "admission") == []


@pytest.mark.parametrize(
    ("html", "kind"),
    [
        (b"<html><body><p>maintenance</p></body></html>", "admission"),
        (
            b'<div id="ctl00_ContentPrincipal_wAviso_divAviso">Error interno del servidor</div>',
            "issuance",
        ),
        (
            b'<div id="ctl00_ContentPrincipal_wAviso_divAviso">No existen permisos para realizar esta consulta</div>',
            "issuance",
        ),
        (
            ADMISSION_HTML.replace(
                b'<td data-th="Fecha registro oficial">17/07/1997</td>',
                b"<td>17/07/1997</td>",
            )
            .replace(
                b'<td data-th="N\xc2\xba  registro oficial"><a href="folletosadmision.aspx?NUMFOL=1705">1705</a></td>',
                b'<td><a href="folletosadmision.aspx?NUMFOL=1705">1705</a></td>',
            )
            .replace(
                b'<td data-th="Denominaci\xc3\xb3n folleto">ACCIONES ORDINARIAS</td>',
                b"<td>ACCIONES ORDINARIAS</td>",
            )
            .replace(b'<td data-th="Folleto"></td>', b"<td></td>")
            .replace(b'<td data-th="Tr\xc3\xadptico"></td>', b"<td></td>")
            .replace(b'<td data-th="Importe nominal">-</td>', b"<td>-</td>")
            .replace(b'<td data-th="ISIN"></td>', b"<td></td>")
            .replace(
                b'<td data-th="Admisi\xc3\xb3n en mercados">Ma Ba</td>',
                b"<td>Ma Ba</td>",
            ),
            "admission",
        ),
        (
            (
                b'<table id="ctl00_ContentPrincipal_wGridFolletos_gridFolletos">'
                b"<tr><td>Internal server error</td></tr></table>"
            ),
            "admission",
        ),
        (
            (
                b'<table id="ctl00_ContentPrincipal_wGridFolletos_gridFolletos">'
                b"<thead><tr><th>Fecha registro oficial</th></tr></thead></table>"
            ),
            "admission",
        ),
        (
            (
                b'<table id="ctl00_ContentPrincipal_wGridFolletos_gridFolletos">'
                b'<tr><td data-th="Fecha registro oficial">02/03/2023</td></tr></table>'
            ),
            "admission",
        ),
        (
            (
                b'<table id="ctl00_ContentPrincipal_gridAnotaciones">'
                b'<tr><td data-th="Fecha Registro">29/03/2021</td></tr></table>'
            ),
            "book-entry",
        ),
        (
            ADMISSION_HTML.replace(b">138966<", b">   <"),
            "admission",
        ),
        (
            ADMISSION_HTML.replace(
                b'<td data-th="Denominaci\xc3\xb3n folleto">C\xc3\x89DULAS HIPOTECARIAS</td>',
                b"",
            ),
            "admission",
        ),
        (ADMISSION_HTML.replace(b"02/03/2023", b"31/02/2025"), "admission"),
        (ADMISSION_HTML.replace(b"02/03/2023", b"2023-03-02"), "admission"),
        (ADMISSION_HTML.replace(b"02/03/2023", b""), "admission"),
    ],
)
def test_parse_rejects_malformed_html_and_invalid_dates(html: bytes, kind: str) -> None:
    with pytest.raises(MalformedPageError):
        parse_prospectuses(html, ADMISSION_PAGE, kind)


def test_parse_rejects_all_kind() -> None:
    with pytest.raises(ValueError, match="concrete prospectus kind"):
        parse_prospectuses(ADMISSION_HTML, ADMISSION_PAGE, "all")


@pytest.mark.parametrize(
    ("html", "kind"),
    [
        (
            ADMISSION_HTML.replace(
                b"https://www.cnmv.es/webservices/verdocumento/ver?e=abc",
                b"https://evil.example/doc.pdf",
            ),
            "admission",
        ),
        (
            ADMISSION_HTML.replace(
                b"folletosadmision.aspx?NUMFOL=138966",
                b"http://www.cnmv.es/folleto.pdf",
            ),
            "admission",
        ),
        (
            ADMISSION_HTML.replace(
                b'<a href="folletosadmision.aspx?NUMFOL=138966">138966</a>',
                b'<a href="folletosadmision.aspx?NUMFOL=138966">138966</a>'
                b'<a href="https://evil.example/secondary">extra</a>',
            ),
            "admission",
        ),
        (
            BOOK_ENTRY_HTML.replace(
                b"https://www.cnmv.es/webservices/verdocumento/ver?e=doc1",
                b"https://evil.example/book.pdf",
            ),
            "book-entry",
        ),
    ],
)
def test_parse_rejects_off_origin_or_non_https_links(html: bytes, kind: str) -> None:
    with pytest.raises(InvalidDocumentUrl, match="must use HTTPS on cnmv.es"):
        parse_prospectuses(html, ADMISSION_PAGE, kind)


def test_fetch_prospectuses_all_kinds_pagination_and_latest() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        path = request.url.path.lower()
        if path.endswith("folletosadmision.aspx"):
            return httpx.Response(200, content=ADMISSION_HTML)
        if path.endswith("folletosemisionopv.aspx"):
            page = request.url.params.get("page")
            return httpx.Response(
                200,
                content=ISSUANCE_PAGE_1_HTML if page == "1" else ISSUANCE_PAGE_0_HTML,
            )
        if path.endswith("anotacionescuenta.aspx"):
            return httpx.Response(200, content=BOOK_ENTRY_HTML)
        raise AssertionError(f"Unexpected request: {request.url}")

    all_records = fetch_prospectuses(
        "A08000143", kind="all", transport=httpx.MockTransport(handler)
    )
    assert [r["kind"] for r in all_records] == [
        "admission",
        "admission",
        "issuance",
        "issuance",
        "book-entry",
        "book-entry",
    ]
    assert [r["registration_number"] for r in all_records] == [
        "138966",
        "1705",
        "11431",
        "11232-1",
        "16855",
        "16102",
    ]
    assert any("page=1" in url for url in seen_urls)

    # With latest=2, bounded pages are fetched and top 2 records across kinds are returned.
    seen_urls.clear()
    latest_two = fetch_prospectuses(
        "A08000143", kind="all", latest=2, transport=httpx.MockTransport(handler)
    )
    assert [(r["kind"], r["registration_number"]) for r in latest_two] == [
        ("issuance", "11431"),
        ("admission", "138966"),
    ]
    assert any("page=1" in url for url in seen_urls)


def test_fetch_latest_sorts_across_pages_years_and_numeric_ties() -> None:
    older_page0 = ISSUANCE_PAGE_0_HTML.replace(b"09/07/2026", b"02/03/2023")
    newer_page1 = ISSUANCE_PAGE_1_HTML.replace(b"18/10/2022", b"09/07/2026")

    def cross_year_handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page")
        return httpx.Response(200, content=newer_page1 if page == "1" else older_page0)

    newest = fetch_prospectuses(
        "A08000143",
        kind="issuance",
        latest=1,
        transport=httpx.MockTransport(cross_year_handler),
    )
    assert [(r["registration_date"], r["registration_number"]) for r in newest] == [
        ("09/07/2026", "11232-1")
    ]

    page0 = ISSUANCE_PAGE_0_HTML.replace(b"09/07/2026", b"02/03/2023").replace(
        b"11431", b"9"
    )
    page1 = ISSUANCE_PAGE_1_HTML.replace(b"18/10/2022", b"02/03/2023").replace(
        b"11232-1", b"10"
    )

    def tie_handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page")
        return httpx.Response(200, content=page1 if page == "1" else page0)

    latest_one = fetch_prospectuses(
        "A08000143",
        kind="issuance",
        latest=1,
        transport=httpx.MockTransport(tie_handler),
    )
    assert [r["registration_number"] for r in latest_one] == ["10"]

    both = fetch_prospectuses(
        "A08000143",
        kind="issuance",
        latest=2,
        transport=httpx.MockTransport(tie_handler),
    )
    assert [r["registration_number"] for r in both] == ["10", "9"]


def test_pagination_respects_max_pages_and_handles_empty_second_page() -> None:
    seen_pages: list[str | None] = []

    def multi_page_handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page")
        seen_pages.append(page)
        next_page = int(page or "0") + 1
        body = ISSUANCE_PAGE_0_HTML.replace(
            b"page=1", f"page={next_page}".encode()
        ).replace(b"11431", f"100{next_page}".encode())
        return httpx.Response(200, content=body)

    one_page = fetch_prospectuses(
        "A08000143",
        kind="issuance",
        max_pages=1,
        transport=httpx.MockTransport(multi_page_handler),
    )
    assert len(one_page) == 1
    assert seen_pages == [None]

    seen_pages.clear()
    capped = fetch_prospectuses(
        "A08000143",
        kind="issuance",
        max_pages=2,
        transport=httpx.MockTransport(multi_page_handler),
    )
    assert len(capped) == 2
    assert seen_pages == [None, "1"]

    def empty_second_page(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=EMPTY_HTML
            if request.url.params.get("page") == "1"
            else ISSUANCE_PAGE_0_HTML,
        )

    preserved = fetch_prospectuses(
        "A08000143", kind="issuance", transport=httpx.MockTransport(empty_second_page)
    )
    assert [r["registration_number"] for r in preserved] == ["11431"]


def test_pagination_ignores_unrelated_controls_wrong_nif_and_wrong_endpoint() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        html_with_decoys = ADMISSION_HTML.replace(
            b"</body>",
            (
                b'<ul class="pagination">'
                b'<li><a href="https://www.cnmv.es/portal/consultas/folletos/folletosadmision.aspx?nif=A08000143&amp;page=1">2</a></li>'
                b"</ul>"
                b'<div id="ctl00_ContentPrincipal_wGridFolletos_paginador_pnlPaginador">'
                b'<a href="https://www.cnmv.es/portal/consultas/folletos/folletosadmision.aspx?nif=B99999999&amp;page=1">2</a>'
                b'<a href="https://www.cnmv.es/portal/consultas/folletos/folletosemisionopv.aspx?nif=A08000143&amp;page=1">2</a>'
                b"</div></body>"
            ),
        )
        return httpx.Response(200, content=html_with_decoys)

    records = fetch_prospectuses(
        "A08000143", kind="admission", transport=httpx.MockTransport(handler)
    )
    assert len(records) == 2
    assert len(requested) == 1

    book_requested: list[str] = []

    def book_handler(request: httpx.Request) -> httpx.Response:
        book_requested.append(str(request.url))
        html_wrong_id = BOOK_ENTRY_HTML.replace(
            b"</body>",
            (
                b'<div id="ctl00_ContentPrincipal_paginador_pnlPaginador">'
                b'<a href="https://www.cnmv.es/portal/consultas/folletos/anotacionescuenta.aspx?id=99&amp;nif=A08000143&amp;page=1">2</a>'
                b"</div></body>"
            ),
        )
        return httpx.Response(200, content=html_wrong_id)

    book_records = fetch_prospectuses(
        "A08000143", kind="book-entry", transport=httpx.MockTransport(book_handler)
    )
    assert len(book_records) == 2
    assert len(book_requested) == 1


def test_fetch_prospectuses_falls_back_on_nif_variants_and_handles_empty() -> None:
    requested: list[str] = []

    def fallback_handler(request: httpx.Request) -> httpx.Response:
        nif = request.url.params["nif"]
        requested.append(nif)
        return httpx.Response(
            200, content=ADMISSION_HTML if nif == "A08000143" else EMPTY_HTML
        )

    records = fetch_prospectuses(
        "A-08000143", kind="admission", transport=httpx.MockTransport(fallback_handler)
    )
    assert len(records) == 2
    assert requested == ["A-08000143", "A08000143"]

    requested.clear()

    def always_empty(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.params["nif"])
        return httpx.Response(200, content=EMPTY_HTML)

    assert (
        fetch_prospectuses(
            "A99999999", kind="admission", transport=httpx.MockTransport(always_empty)
        )
        == []
    )
    assert requested == ["A99999999", "A-99999999"]


def test_fetch_prospectuses_malformed_first_page_does_not_fallback() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.params["nif"])
        return httpx.Response(
            200, content=b"<html><body><p>maintenance</p></body></html>"
        )

    with pytest.raises(MalformedPageError):
        fetch_prospectuses(
            "A08000143", kind="admission", transport=httpx.MockTransport(handler)
        )
    assert requested == ["A08000143"]


def test_fetch_prospectuses_rejects_off_origin_pagination_link() -> None:
    bad_pager = ISSUANCE_PAGE_0_HTML.replace(
        b"https://www.cnmv.es/portal/consultas/folletos/folletosemisionopv.aspx?nif=A08000143&amp;page=1",
        b"https://evil.example/folletosemisionopv.aspx?nif=A08000143&amp;page=1",
    )
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=bad_pager))

    with pytest.raises(InvalidDocumentUrl, match="must use HTTPS on cnmv.es"):
        fetch_prospectuses("A08000143", kind="issuance", transport=transport)


def test_fetch_prospectuses_validates_inputs_before_network() -> None:
    called = False

    def fail_if_called(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(500, request=request)

    transport = httpx.MockTransport(fail_if_called)

    with pytest.raises(ValueError):
        fetch_prospectuses("A08001851", kind="opa", transport=transport)
    with pytest.raises(ValueError, match="latest must be >= 1"):
        fetch_prospectuses("A08001851", latest=0, transport=transport)
    with pytest.raises(ValueError, match="max_pages must be >= 1"):
        fetch_prospectuses("A08001851", max_pages=0, transport=transport)
    assert not called


def test_fetch_prospectuses_surfaces_upstream_error_without_fallback() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.params["nif"])
        return httpx.Response(503, request=request)

    with pytest.raises(UpstreamError, match=r"\[retryable\]"):
        fetch_prospectuses(
            "A08001851", kind="admission", transport=httpx.MockTransport(handler)
        )
    assert requested == ["A08001851"]
