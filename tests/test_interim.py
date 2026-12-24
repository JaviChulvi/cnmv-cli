from datetime import date

import httpx
import pytest

from cnmv_cli._html import MalformedPageError
from cnmv_cli._http import InvalidDocumentUrl, UpstreamError
from cnmv_cli.interim import (
    fetch_interim_filings,
    filter_interim_filings,
    parse_interim_detail,
    parse_interim_filings,
)

LIST_URL = "https://www.cnmv.es/portal/Consultas/ifi/listaifi?nif=A08001851"
DETAIL_URL = "https://www.cnmv.es/portal/aldia/detalleifialdia?nreg=2026108797"

LIST_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="ctl00_ContentPrincipal_gridEntidades" class="mediana">
    <tr>
      <th scope="col">Fecha de publicación</th>
      <th scope="col">Tipo de información</th>
    </tr>
    <tr>
      <td data-th="Fecha de publicación">
        <a href="../../aldia/detalleifialdia.aspx?nreg=2026108797">30/07/2026</a>
      </td>
      <td class="Izquierda" data-th="Tipo de información">
        I    semestre  de 2026  individual y consolidado
      </td>
    </tr>
    <tr class="FilasAlternas">
      <td data-th="Fecha de publicación">
        <a href="../../aldia/detalleifialdia.aspx?nreg=2026030461">26/02/2026</a>
      </td>
      <td class="Izquierda" data-th="Tipo de información">
        II   semestre  de 2025  individual y consolidado
      </td>
    </tr>
    <tr>
      <td data-th="Fecha de publicación">
        <a href="../../aldia/detalleifialdia.aspx?nreg=2024101001">29/07/2024</a>
      </td>
      <td class="Izquierda" data-th="Tipo de información">
        I semestre de 2024 individual y consolidado
      </td>
    </tr>
  </table>
</body></html>
""".encode()

EMPTY_NOTICE_HTML = b"""
<html><head><meta charset="UTF-8"></head><body>
  <div id="ctl00_ContentPrincipal_wAviso_divAviso" class="msgAviso">
    <p>No se han encontrado datos disponibles</p>
  </div>
</body></html>
"""

DETAIL_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="GridInformacionFinancieraIntermedia" class="tabla-scroll">
    <tr>
      <th><span>Inicio periodo</span></th>
      <th><span>Fin periodo</span></th>
      <th><span>Semestre</span></th>
      <th><span>Ejercicio</span></th>
      <th><span>CIF</span></th>
      <th><span>Publicación</span></th>
    </tr>
    <tr>
      <td data-th=""><span>01/01/2026</span></td>
      <td data-th=""><span>30/06/2026</span></td>
      <td data-th=""><span>1</span></td>
      <td data-th=""><span>2026</span></td>
      <td data-th=""><span>A08001851 </span></td>
      <td data-th=""><span>30/07/2026</span></td>
    </tr>
  </table>
  <table class="DosColumnas2">
    <tr>
      <th><span>Descripción</span></th>
      <th><span>Documento</span></th>
    </tr>
    <tr>
      <td><span>Informe semestral</span></td>
      <td>
        <a href="https://www.cnmv.es/webservices/verdocumento/ver?e=PDF1"><img src="../images/PDFpeq.gif"></a>
      </td>
    </tr>
    <tr>
      <td>Anexo del informe financiero semestral</td>
      <td>
        <a href="https://www.cnmv.es/webservices/verdocumento/ver?e=PDF2"><img src="../images/PDFpeq.gif"></a>
      </td>
    </tr>
  </table>
  <p>
    <a id="ctl00_ContentPrincipal_ctl11_hlDescargaInforme"
       href="../consultas/wuc/descargaxbrlipp.ashx?t={0c982b9d-a8e6-4fb7-859e-9d835ba9ee03}">
      <span>Informe completo en formato</span><img src="../Images/XBRL.gif">
    </a>
  </p>
</body></html>
""".encode()

QUARTERLY_DETAIL_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="GridInformacionFinancieraIntermedia">
    <tr>
      <th>Inicio periodo</th><th>Fin periodo</th><th>Trimestre</th><th>Ejercicio</th><th>CIF</th>
    </tr>
    <tr>
      <td>01/01/2020</td><td>30/09/2020</td><td>3</td><td>2020</td><td>A08001851</td>
    </tr>
  </table>
  <table class="DosColumnas2">
    <tbody>
      <tr><th>Descripción</th><th>Documento</th></tr>
      <tr>
        <td>Informe trimestral</td>
        <td><a href="/webservices/verdocumento/ver?e=Q3PDF"><img src="../images/PDFpeq.gif"></a></td>
      </tr>
    </tbody>
  </table>
</body></html>
""".encode()


def test_parse_interim_filings_extracts_rows() -> None:
    filings = parse_interim_filings(LIST_HTML, LIST_URL)

    assert filings == [
        {
            "registration_number": "2026108797",
            "publication_date": "30/07/2026",
            "report_type": "I semestre de 2026 individual y consolidado",
            "detail_url": "https://www.cnmv.es/portal/aldia/detalleifialdia.aspx?nreg=2026108797",
        },
        {
            "registration_number": "2026030461",
            "publication_date": "26/02/2026",
            "report_type": "II semestre de 2025 individual y consolidado",
            "detail_url": "https://www.cnmv.es/portal/aldia/detalleifialdia.aspx?nreg=2026030461",
        },
        {
            "registration_number": "2024101001",
            "publication_date": "29/07/2024",
            "report_type": "I semestre de 2024 individual y consolidado",
            "detail_url": "https://www.cnmv.es/portal/aldia/detalleifialdia.aspx?nreg=2024101001",
        },
    ]


def test_parse_interim_filings_handles_valid_empty_states() -> None:
    assert parse_interim_filings(EMPTY_NOTICE_HTML, LIST_URL) == []
    empty_table = (
        b'<table id="ctl00_ContentPrincipal_gridEntidades">'
        b"<tr><th>Fecha de publicaci\xc3\xb3n</th><th>Tipo de informaci\xc3\xb3n</th></tr>"
        b"</table>"
    )
    assert parse_interim_filings(empty_table, LIST_URL) == []


@pytest.mark.parametrize(
    ("html", "pattern"),
    [
        (b"<html><body><p>maintenance</p></body></html>", "missing the"),
        (
            b'<div id="ctl00_ContentPrincipal_wAviso_divAviso"><p>Error interno</p></div>',
            "missing the",
        ),
        (
            (
                b'<html><head><meta charset="UTF-8"></head><body>'
                b'<table id="ctl00_ContentPrincipal_gridEntidades"><tr>'
                b'<td data-th="Fecha de publicaci\xc3\xb3n">30/07/2026</td></tr></table></body></html>'
            ),
            "missing required cells",
        ),
        (
            (
                b'<html><head><meta charset="UTF-8"></head><body>'
                b'<table id="ctl00_ContentPrincipal_gridEntidades"><tr>'
                b'<td data-th="Fecha de publicaci\xc3\xb3n">30/07/2026</td>'
                b'<td data-th="Tipo de informaci\xc3\xb3n">I semestre</td></tr></table></body></html>'
            ),
            "missing detail link",
        ),
        (
            LIST_HTML.replace(b"?nreg=2026108797", b""),
            "invalid nreg, date, or type",
        ),
        (
            b'<table id="ctl00_ContentPrincipal_gridEntidades"><tr><td>Service temporarily unavailable</td></tr></table>',
            "malformed rows",
        ),
        (
            LIST_HTML.replace(
                b"</table>",
                b"<tr><td>26/02/2026</td><td>Row missing data-th</td></tr></table>",
            ),
            "malformed rows",
        ),
        (
            LIST_HTML.replace(b">30/07/2026<", b">2026-07-30<"),
            "invalid nreg, date, or type",
        ),
    ],
)
def test_parse_interim_filings_rejects_malformed_html(
    html: bytes, pattern: str
) -> None:
    with pytest.raises(MalformedPageError, match=pattern):
        parse_interim_filings(html, LIST_URL)


def test_parse_interim_filings_rejects_off_origin_detail_link() -> None:
    off_origin = LIST_HTML.replace(
        b"../../aldia/detalleifialdia.aspx?nreg=2026108797",
        b"https://evil.example/detalleifialdia.aspx?nreg=2026108797",
    )
    with pytest.raises(InvalidDocumentUrl, match="must use HTTPS on cnmv.es"):
        parse_interim_filings(off_origin, LIST_URL)


def test_parse_interim_detail_extracts_metadata_pdf_and_xbrl_links() -> None:
    detail = parse_interim_detail(DETAIL_HTML, DETAIL_URL)

    assert detail == {
        "period_start": "01/01/2026",
        "period_end": "30/06/2026",
        "semester": "1",
        "fiscal_year": "2026",
        "nif": "A08001851",
        "documents": [
            {
                "role": "pdf",
                "description": "Informe semestral",
                "url": "https://www.cnmv.es/webservices/verdocumento/ver?e=PDF1",
            },
            {
                "role": "pdf",
                "description": "Anexo del informe financiero semestral",
                "url": "https://www.cnmv.es/webservices/verdocumento/ver?e=PDF2",
            },
            {
                "role": "xbrl_xml",
                "description": "Informe completo en formato XBRL",
                "url": "https://www.cnmv.es/portal/consultas/wuc/descargaxbrlipp.ashx?t={0c982b9d-a8e6-4fb7-859e-9d835ba9ee03}",
            },
        ],
    }


def test_parse_interim_detail_handles_quarterly_without_xbrl() -> None:
    detail = parse_interim_detail(QUARTERLY_DETAIL_HTML, DETAIL_URL)

    assert detail == {
        "period_start": "01/01/2020",
        "period_end": "30/09/2020",
        "quarter": "3",
        "fiscal_year": "2020",
        "nif": "A08001851",
        "documents": [
            {
                "role": "pdf",
                "description": "Informe trimestral",
                "url": "https://www.cnmv.es/webservices/verdocumento/ver?e=Q3PDF",
            }
        ],
    }


@pytest.mark.parametrize(
    "html",
    [
        b"<html><body><p>no metadata</p></body></html>",
        b'<table id="GridInformacionFinancieraIntermedia"><tr><th>Inicio periodo</th></tr></table>',
        b'<table id="GridInformacionFinancieraIntermedia"><tr><th>Other</th></tr><tr><td>1</td></tr></table>',
        (
            b'<table id="GridInformacionFinancieraIntermedia">'
            b"<tr><th>Inicio periodo</th><th>Fin periodo</th><th>Semestre</th></tr>"
            b"<tr><td>01/01/2026</td><td>30/06/2026</td></tr></table>"
        ),
        (
            b'<table id="GridInformacionFinancieraIntermedia">'
            b"<tr><th>Inicio periodo</th><th>Fin periodo</th></tr>"
            b"<tr><td>01/01/2026</td><td>30/06/2026</td><td>extra</td></tr></table>"
        ),
    ],
)
def test_parse_interim_detail_rejects_malformed_html(html: bytes) -> None:
    with pytest.raises(MalformedPageError):
        parse_interim_detail(html, DETAIL_URL)


def test_parse_interim_detail_ignores_unrelated_and_incomplete_cnmv_links() -> None:
    html = """
    <html><head><meta charset="UTF-8"></head><body>
      <table id="GridInformacionFinancieraIntermedia">
        <tr><th>Inicio periodo</th><th>Fin periodo</th><th>Ejercicio</th></tr>
        <tr><td>01/01/2026</td><td>30/06/2026</td><td>2026</td></tr>
      </table>
      <table class="DosColumnas2">
        <tr><th>Descripción</th><th>Documento</th></tr>
        <tr><td>Help</td><td><a href="/portal/ayuda.aspx">Ayuda</a></td></tr>
        <tr><td>Anchor</td><td><a href="#">Top</a></td></tr>
        <tr><td>Missing e</td><td><a href="https://www.cnmv.es/webservices/verdocumento/ver">PDF</a></td></tr>
        <tr><td>Empty e</td><td><a href="https://www.cnmv.es/webservices/verdocumento/ver?e= ">PDF</a></td></tr>
        <tr><td>Valid PDF</td><td><a href="https://www.cnmv.es/webservices/verdocumento/ver?e=OK1">PDF</a></td></tr>
      </table>
      <a id="ctl00_ContentPrincipal_ctl11_hlDescargaInforme" href="/portal/ayuda.aspx">Misleading ID</a>
      <a href="../consultas/wuc/descargaxbrlipp.ashx?t=">Empty t</a>
      <a href="../consultas/wuc/descargaxbrlipp.ashx?t=GUID1">Informe completo en formato</a>
    </body></html>
    """.encode()

    detail = parse_interim_detail(html, DETAIL_URL)
    assert detail["documents"] == [
        {
            "role": "pdf",
            "description": "Valid PDF",
            "url": "https://www.cnmv.es/webservices/verdocumento/ver?e=OK1",
        },
        {
            "role": "xbrl_xml",
            "description": "Informe completo en formato XBRL",
            "url": "https://www.cnmv.es/portal/consultas/wuc/descargaxbrlipp.ashx?t=GUID1",
        },
    ]


@pytest.mark.parametrize(
    ("target", "replacement"),
    [
        (
            b"https://www.cnmv.es/webservices/verdocumento/ver?e=PDF1",
            b"https://evil.example/ver?e=PDF1",
        ),
        (
            b"../consultas/wuc/descargaxbrlipp.ashx?t={0c982b9d-a8e6-4fb7-859e-9d835ba9ee03}",
            b"http://evil.example/descargaxbrlipp.ashx?t=1",
        ),
    ],
)
def test_parse_interim_detail_rejects_off_origin_document_links(
    target: bytes, replacement: bytes
) -> None:
    with pytest.raises(InvalidDocumentUrl, match="must use HTTPS on cnmv.es"):
        parse_interim_detail(DETAIL_HTML.replace(target, replacement), DETAIL_URL)


def test_filter_interim_filings_supports_since_and_latest() -> None:
    filings = parse_interim_filings(LIST_HTML, LIST_URL)
    reversed_rows = list(reversed(filings))

    assert [
        f["registration_number"]
        for f in filter_interim_filings(reversed_rows, since=date(2026, 1, 1))
    ] == ["2026030461", "2026108797"]
    assert [
        f["registration_number"]
        for f in filter_interim_filings(reversed_rows, since="2026-03-01", latest=1)
    ] == ["2026108797"]
    assert [
        f["registration_number"] for f in filter_interim_filings(reversed_rows, latest=2)
    ] == ["2026108797", "2026030461"]

    for bad_latest in (0, -1):
        with pytest.raises(ValueError, match="latest must be >= 1"):
            filter_interim_filings(filings, latest=bad_latest)


def test_fetch_interim_filings_filters_before_fetching_detail_pages() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if "listaifi.aspx" in str(request.url):
            return httpx.Response(200, content=LIST_HTML)
        return httpx.Response(200, content=DETAIL_HTML)

    filings = fetch_interim_filings(
        "A08001851",
        include_docs=True,
        since="2026-01-01",
        latest=1,
        transport=httpx.MockTransport(handler),
    )

    assert len(filings) == 1
    assert filings[0]["registration_number"] == "2026108797"
    assert filings[0]["period_end"] == "30/06/2026"
    assert [doc["role"] for doc in filings[0]["documents"]] == ["pdf", "pdf", "xbrl_xml"]
    assert requested == [
        "https://www.cnmv.es/Portal/Consultas/ifi/listaifi.aspx?nif=A08001851",
        "https://www.cnmv.es/Portal/aldia/detalleifialdia.aspx?nreg=2026108797",
    ]


def test_fetch_interim_filings_tries_nif_variant_and_returns_empty_when_both_empty() -> None:
    seen_nifs: list[str] = []

    def fallback_handler(request: httpx.Request) -> httpx.Response:
        nif = request.url.params["nif"]
        seen_nifs.append(nif)
        return httpx.Response(200, content=LIST_HTML if nif == "A08001851" else EMPTY_NOTICE_HTML)

    filings = fetch_interim_filings("A-08001851", transport=httpx.MockTransport(fallback_handler))
    assert len(filings) == 3
    assert seen_nifs == ["A-08001851", "A08001851"]

    empty_seen: list[str] = []

    def empty_handler(request: httpx.Request) -> httpx.Response:
        empty_seen.append(request.url.params["nif"])
        return httpx.Response(200, content=EMPTY_NOTICE_HTML)

    assert fetch_interim_filings("A99999999", transport=httpx.MockTransport(empty_handler)) == []
    assert empty_seen == ["A99999999", "A-99999999"]


def test_fetch_interim_filings_validates_args_before_network_and_propagates_upstream() -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(503, request=request)

    with pytest.raises(ValueError, match="latest must be >= 1"):
        fetch_interim_filings("A08001851", latest=0, transport=httpx.MockTransport(handler))
    assert not called

    with pytest.raises(UpstreamError, match=r"\[retryable\]"):
        fetch_interim_filings("A08001851", transport=httpx.MockTransport(handler))
    assert called
