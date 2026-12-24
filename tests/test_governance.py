import httpx
import pytest

from cnmv_cli.governance import (
    IAGC_TABLE_ID,
    IARC_TABLE_ID,
    InvalidDocumentUrl,
    MalformedPageError,
    OircType,
    fetch_iagc,
    fetch_iarc,
    fetch_oirc,
    parse_gobcorp_page,
    parse_oirc_page,
)

IAGC_URL = "https://www.cnmv.es/Portal/Consultas/ee/informaciongobcorp.aspx?nif=A08001851"
IARC_URL = (
    "https://www.cnmv.es/Portal/Consultas/ee/informaciongobcorp.aspx"
    "?TipoInforme=6&nif=A08001851"
)
OIRC_URL = (
    "https://www.cnmv.es/portal/Otra-Informacion-Regulada-Corporativa/"
    "Resultado-OIRC.aspx?tipoinf=11&nif=A08001851"
)

EMPTY_NOTICE_HTML = b"""
<html><head><meta charset="UTF-8"></head><body>
  <div id="ctl00_ContentPrincipal_wucSinDatos_divAviso" class="msgAviso">
    <p>No se han encontrado datos disponibles</p>
  </div>
</body></html>
"""

IAGC_PAGE0_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="ctl00_ContentPrincipal_wGridIAGC_gridDatos">
    <tbody>
      <tr>
        <td data-th="Nombre del emisor"><a href="datosgenerales.aspx?nif=A08001851">ACCIONA, S.A.</a></td>
        <td data-th="Nº  registro oficial">2026030463</td>
        <td data-th="Fecha registro oficial">26/02/2026</td>
        <td data-th="Ejercicio">2025</td>
        <td data-th="Fecha modificación"></td>
        <td data-th="Apartados modificados"></td>
        <td data-th="Ampliación (1)"></td>
        <td data-th="Documento"><a href="https://www.cnmv.es/webservices/verdocumento/ver?e=iagc2025"><img/></a></td>
      </tr>
      <tr>
        <td data-th="Nombre del emisor">ACCIONA, S.A.</td>
        <td data-th="Nº  registro oficial">2018025571</td>
        <td data-th="Fecha registro oficial">27/02/2018</td>
        <td data-th="Ejercicio">2017</td>
        <td data-th="Fecha modificación">27/02/2018</td>
        <td data-th="Apartados modificados">Se adjunta informe auditor SCIIF</td>
        <td data-th="Ampliación (1)"><a href="ampliacioniagc.aspx?numReg=2018025571&amp;nif=A08001851&amp;tipo=1"><img/></a></td>
        <td data-th="Documento"><a href="/webservices/verdocumento/ver?e=iagc2017"><img/></a></td>
      </tr>
    </tbody>
  </table>
  <ul class="pagination">
    <li><a href="https://www.cnmv.es/portal/consultas/ee/informaciongobcorp.aspx?nif=A08001851&amp;pageIAGC=0">1</a></li>
    <li><a href="https://www.cnmv.es/portal/consultas/ee/informaciongobcorp.aspx?nif=A08001851&amp;pageIAGC=1">2</a></li>
  </ul>
</body></html>
""".encode()

IAGC_PAGE1_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="ctl00_ContentPrincipal_wGridIAGC_gridDatos">
    <tbody>
      <tr>
        <td data-th="Nombre del emisor">ACCIONA, S.A.</td>
        <td data-th="Nº  registro oficial">2011028594</td>
        <td data-th="Fecha registro oficial">28/02/2011</td>
        <td data-th="Ejercicio">2010</td>
        <td data-th="Fecha modificación">-</td>
        <td data-th="Apartados modificados">-</td>
        <td data-th="Ampliación (1)"></td>
        <td data-th="Documento"><a href="https://www.cnmv.es/webservices/verdocumento/ver?e=iagc2010"><img/></a></td>
      </tr>
    </tbody>
  </table>
  <ul class="pagination">
    <li><a href="https://www.cnmv.es/portal/consultas/ee/informaciongobcorp.aspx?nif=A08001851&amp;pageIAGC=0">1</a></li>
    <li><a href="https://www.cnmv.es/portal/consultas/ee/informaciongobcorp.aspx?nif=A08001851&amp;pageIAGC=1">»</a></li>
  </ul>
</body></html>
""".encode()

IAGC_ADDITIONAL_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="ctl00_ContentPrincipal_wGridIAGC_gridDatos">
    <tbody>
      <tr>
        <td data-th="Nombre del emisor">ACCIONA, S.A.</td>
        <td data-th="Nº  registro oficial">2026030463</td>
        <td data-th="Fecha registro oficial">26/02/2026</td>
        <td data-th="Ejercicio">2025</td>
        <td data-th="Fecha modificación"></td>
        <td data-th="Apartados modificados"></td>
        <td data-th="Ampliación (1)"></td>
        <td data-th="Documento"><a href="https://www.cnmv.es/webservices/verdocumento/ver?e=iagc2025"><img/></a></td>
      </tr>
      <tr>
        <td data-th="Nombre del emisor">ACCIONA, S.A.</td>
        <td data-th="Nº  registro oficial">2026030999</td>
        <td data-th="Fecha registro oficial">01/03/2026</td>
        <td data-th="Ejercicio">2025</td>
        <td data-th="Fecha modificación"></td>
        <td data-th="Apartados modificados"></td>
        <td data-th="Ampliación (1)">Anexo adicional</td>
        <td data-th="Documento"><a href="https://www.cnmv.es/webservices/verdocumento/ver?e=iagc2025add"><img/></a></td>
      </tr>
    </tbody>
  </table>
</body></html>
""".encode()

IARC_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="ctl00_ContentPrincipal_wGridIRC_gridDatos">
    <tbody>
      <tr>
        <td data-th="Nombre del emisor">ACCIONA, S.A.</td>
        <td data-th="Nº  registro oficial">2026030464</td>
        <td data-th="Fecha registro oficial">26/02/2026</td>
        <td data-th="Ejercicio">2025</td>
        <td data-th="Fecha modificación"></td>
        <td data-th="Apartados modificados"></td>
        <td data-th="Ampliación (1)"></td>
        <td data-th="Documento"><a href="https://www.cnmv.es/webservices/verdocumento/ver?e=iarc2025"><img/></a></td>
      </tr>
    </tbody>
  </table>
</body></html>
""".encode()

OIRC_PAGE0_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <ul id="listaElementosPrimernivel">
    <li id="ctl00_ContentPrincipal_rep_ctl01_elementoPrimerNivel">
      <ul>
        <li id="ctl00_ContentPrincipal_rep_ctl01_liFechaRegistro">25/06/2026</li>
        <li id="ctl00_ContentPrincipal_rep_ctl01_liSubtituloRegistro" class="padding-r resumen">
          <a id="ctl00_ContentPrincipal_rep_ctl01_subtituloRegistroEnlace"
             href="https://www.cnmv.es/webservices/verdocumento/ver?t=doc1">
            <span>Acuerdos Junta General Ordinaria</span>
          </a>
        </li>
        <li class="padding-r resumen">Número de registro: 41564</li>
      </ul>
    </li>
    <li id="ctl00_ContentPrincipal_rep_ctl02_elementoPrimerNivel">
      <ul>
        <li id="ctl00_ContentPrincipal_rep_ctl02_liFechaRegistro">13/05/2026</li>
        <li id="ctl00_ContentPrincipal_rep_ctl02_liSubtituloRegistro" class="padding-r resumen">
          <a id="ctl00_ContentPrincipal_rep_ctl02_subtituloRegistroEnlace"
             href="/webservices/verdocumento/ver?t=doc2">Convocatoria Junta</a>
        </li>
        <li class="padding-r resumen">Número de registro: 40877</li>
      </ul>
    </li>
  </ul>
  <ul class="pagination">
    <li><a href="https://www.cnmv.es/portal/otra-informacion-regulada-corporativa/resultado-oirc.aspx?tipoinf=11&amp;nif=A08001851&amp;page=0">1</a></li>
    <li><a href="https://www.cnmv.es/portal/otra-informacion-regulada-corporativa/resultado-oirc.aspx?tipoinf=11&amp;nif=A08001851&amp;page=1">2</a></li>
  </ul>
</body></html>
""".encode()

OIRC_PAGE1_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <ul id="listaElementosPrimernivel">
    <li id="ctl00_ContentPrincipal_rep_ctl01_elementoPrimerNivel">
      <ul>
        <li id="ctl00_ContentPrincipal_rep_ctl01_liFechaRegistro">19/05/2022</li>
        <li id="ctl00_ContentPrincipal_rep_ctl01_liSubtituloRegistro" class="padding-r resumen">
          <a id="ctl00_ContentPrincipal_rep_ctl01_subtituloRegistroEnlace"
             href="https://www.cnmv.es/webservices/verdocumento/ver?t=doc3">Convocatoria modificada</a>
          <a href="https://www.cnmv.es/webservices/verdocumento/ver?t=older">Notificación modificada</a>
        </li>
        <li class="padding-r resumen">Número de registro: 16359</li>
      </ul>
    </li>
    <li id="ctl00_ContentPrincipal_rep_ctl02_elementoPrimerNivel">
      <ul>
        <li id="ctl00_ContentPrincipal_rep_ctl02_liFechaRegistro">25/06/2026</li>
        <li id="ctl00_ContentPrincipal_rep_ctl02_liSubtituloRegistro" class="padding-r resumen">
          <a id="ctl00_ContentPrincipal_rep_ctl02_subtituloRegistroEnlace"
             href="https://www.cnmv.es/webservices/verdocumento/ver?t=doc1">Duplicate item</a>
        </li>
        <li class="padding-r resumen">Número de registro: 41564</li>
      </ul>
    </li>
  </ul>
  <ul class="pagination">
    <li><a href="https://www.cnmv.es/portal/otra-informacion-regulada-corporativa/resultado-oirc.aspx?tipoinf=11&amp;nif=A08001851&amp;page=0">1</a></li>
    <li><a href="https://www.cnmv.es/portal/otra-informacion-regulada-corporativa/resultado-oirc.aspx?tipoinf=11&amp;nif=A08001851&amp;page=1">»</a></li>
  </ul>
</body></html>
""".encode()


def test_parse_iagc_extracts_amendments_and_extension_url() -> None:
    rows, has_next, is_empty = parse_gobcorp_page(
        IAGC_PAGE0_HTML, IAGC_URL, table_id=IAGC_TABLE_ID, report_kind="iagc"
    )
    assert not is_empty
    assert has_next is True
    assert rows == [
        {
            "issuer_name": "ACCIONA, S.A.",
            "registration_number": "2026030463",
            "registration_date": "26/02/2026",
            "fiscal_year": "2025",
            "modification_date": None,
            "modified_sections": None,
            "extension": None,
            "document_url": "https://www.cnmv.es/webservices/verdocumento/ver?e=iagc2025",
            "report_kind": "iagc",
        },
        {
            "issuer_name": "ACCIONA, S.A.",
            "registration_number": "2018025571",
            "registration_date": "27/02/2018",
            "fiscal_year": "2017",
            "modification_date": "27/02/2018",
            "modified_sections": "Se adjunta informe auditor SCIIF",
            "extension": (
                "https://www.cnmv.es/Portal/Consultas/ee/"
                "ampliacioniagc.aspx?numReg=2018025571&nif=A08001851&tipo=1"
            ),
            "document_url": "https://www.cnmv.es/webservices/verdocumento/ver?e=iagc2017",
            "report_kind": "iagc",
        },
    ]


def test_fetch_iagc_paginates_and_merges_additional_without_duplicates() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.params.get("TipoInforme") == "1":
            return httpx.Response(200, content=IAGC_ADDITIONAL_HTML)
        if request.url.params.get("pageIAGC") == "1":
            return httpx.Response(200, content=IAGC_PAGE1_HTML)
        return httpx.Response(200, content=IAGC_PAGE0_HTML)

    rows = fetch_iagc(
        "A08001851", include_additional=True, transport=httpx.MockTransport(handler)
    )
    assert [
        (r["registration_number"], r["report_kind"]) for r in rows
    ] == [
        ("2026030463", "iagc"),
        ("2018025571", "iagc"),
        ("2011028594", "iagc"),
        ("2026030999", "iagc_additional"),
    ]
    assert rows[3]["extension"] == "Anexo adicional"
    assert len(seen_urls) == 3

    latest_rows = fetch_iagc(
        "A08001851",
        include_additional=True,
        latest=2,
        transport=httpx.MockTransport(handler),
    )
    assert [r["registration_number"] for r in latest_rows] == [
        "2026030999",
        "2026030463",
    ]


def test_fetch_iagc_stops_early_on_latest_and_retries_nif_variant() -> None:
    requested_nifs: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_nifs.append(request.url.params["nif"])
        if request.url.params["nif"] == "A48010615":
            return httpx.Response(200, content=EMPTY_NOTICE_HTML)
        return httpx.Response(200, content=IAGC_PAGE0_HTML)

    rows = fetch_iagc(
        "A48010615", latest=2, transport=httpx.MockTransport(handler)
    )
    assert len(rows) == 2
    assert requested_nifs == ["A48010615", "A-48010615"]


def test_fetch_iarc_uses_tipo_informe_6_and_shared_row_parser() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(200, content=IARC_HTML)

    rows = fetch_iarc("A08001851", transport=httpx.MockTransport(handler))
    assert seen_urls == [IARC_URL]
    assert rows == [
        {
            "issuer_name": "ACCIONA, S.A.",
            "registration_number": "2026030464",
            "registration_date": "26/02/2026",
            "fiscal_year": "2025",
            "modification_date": None,
            "modified_sections": None,
            "extension": None,
            "document_url": "https://www.cnmv.es/webservices/verdocumento/ver?e=iarc2025",
            "report_kind": "iarc",
        }
    ]


def test_fetch_oirc_paginates_dedupes_and_enforces_tipoinf_before_nif() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.params.get("page") == "1":
            return httpx.Response(200, content=OIRC_PAGE1_HTML)
        return httpx.Response(200, content=OIRC_PAGE0_HTML)

    rows = fetch_oirc(
        "A08001851", oirc_type=OircType.agm, transport=httpx.MockTransport(handler)
    )
    assert seen_urls == [
        OIRC_URL,
        f"{OIRC_URL}&page=1",
    ]
    for url in seen_urls:
        assert url.index("tipoinf=") < url.index("nif=")

    assert rows == [
        {
            "oirc_type": "agm",
            "registration_number": "41564",
            "registration_date": "25/06/2026",
            "title": "Acuerdos Junta General Ordinaria",
            "document_url": "https://www.cnmv.es/webservices/verdocumento/ver?t=doc1",
        },
        {
            "oirc_type": "agm",
            "registration_number": "40877",
            "registration_date": "13/05/2026",
            "title": "Convocatoria Junta",
            "document_url": "https://www.cnmv.es/webservices/verdocumento/ver?t=doc2",
        },
        {
            "oirc_type": "agm",
            "registration_number": "16359",
            "registration_date": "19/05/2022",
            "title": "Convocatoria modificada",
            "document_url": "https://www.cnmv.es/webservices/verdocumento/ver?t=doc3",
        },
    ]

    seen_urls.clear()
    early = fetch_oirc(
        "A08001851",
        oirc_type="agm",
        latest=2,
        transport=httpx.MockTransport(handler),
    )
    assert len(early) == 2
    assert len(seen_urls) == 1

    seen_urls.clear()
    capped = fetch_oirc(
        "A08001851",
        oirc_type="agm",
        max_pages=1,
        transport=httpx.MockTransport(handler),
    )
    assert len(capped) == 2
    assert len(seen_urls) == 1


@pytest.mark.parametrize(
    ("oirc_type", "expected_path", "expected_code"),
    [
        (OircType.gov_payments, "Resultado-OIRC.aspx", "6"),
        (OircType.home_state, "Resultado-OIRC.aspx", "7"),
        (OircType.share_rights, "Resultado-OIRC.aspx", "9"),
        (OircType.related_party, "Resultado-OIRC.aspx", "10"),
        (OircType.agm, "Resultado-OIRC.aspx", "11"),
        (OircType.loyalty_regime, "lealtad-regimen.aspx", "28"),
        (OircType.loyalty_register, "lealtad-libro-registro.aspx", "29"),
        (OircType.parity, "Resultado-OIRC.aspx", "30"),
    ],
)
def test_fetch_oirc_empty_state_and_endpoint_routing(
    oirc_type: OircType, expected_path: str, expected_code: str
) -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(200, content=EMPTY_NOTICE_HTML)

    rows = fetch_oirc(
        "B12345678", oirc_type=oirc_type, transport=httpx.MockTransport(handler)
    )
    assert rows == []
    assert seen_urls == [
        (
            "https://www.cnmv.es/portal/Otra-Informacion-Regulada-Corporativa/"
            f"{expected_path}?tipoinf={expected_code}&nif=B12345678"
        )
    ]
    assert seen_urls[0].index("tipoinf=") < seen_urls[0].index("nif=")


@pytest.mark.parametrize(
    "bad_html",
    [
        b"<html><body><p>Unexpected maintenance page</p></body></html>",
        (
            f'<table id="{IAGC_TABLE_ID}"><tr>'
            '<td data-th="Nombre del emisor">ACCIONA</td></tr></table>'
        ).encode(),
    ],
)
def test_parse_gobcorp_rejects_malformed_html(bad_html: bytes) -> None:
    with pytest.raises(MalformedPageError):
        parse_gobcorp_page(
            bad_html, IAGC_URL, table_id=IAGC_TABLE_ID, report_kind="iagc"
        )


@pytest.mark.parametrize(
    "bad_html",
    [
        b"<html><body><p>Unexpected maintenance page</p></body></html>",
        b'<ul id="listaElementosPrimernivel"><li>wrong</li></ul>',
        (
            b'<ul id="listaElementosPrimernivel">'
            b'<li id="ctl01_elementoPrimerNivel"><ul><li>no date or link</li></ul></li>'
            b"</ul>"
        ),
    ],
)
def test_parse_oirc_rejects_malformed_html(bad_html: bytes) -> None:
    with pytest.raises(MalformedPageError):
        parse_oirc_page(bad_html, OIRC_URL, oirc_type="agm")


def test_off_origin_document_and_extension_urls_are_rejected() -> None:
    bad_iagc_doc = IAGC_PAGE0_HTML.replace(
        b"https://www.cnmv.es/webservices/verdocumento/ver?e=iagc2025",
        b"https://evil.example/doc.pdf",
    )
    with pytest.raises(InvalidDocumentUrl):
        parse_gobcorp_page(
            bad_iagc_doc, IAGC_URL, table_id=IAGC_TABLE_ID, report_kind="iagc"
        )

    bad_iagc_ext = IAGC_PAGE0_HTML.replace(
        b"ampliacioniagc.aspx?numReg=2018025571&amp;nif=A08001851&amp;tipo=1",
        b"http://www.cnmv.es/insecure.pdf",
    )
    with pytest.raises(InvalidDocumentUrl):
        parse_gobcorp_page(
            bad_iagc_ext, IAGC_URL, table_id=IAGC_TABLE_ID, report_kind="iagc"
        )

    bad_oirc = OIRC_PAGE0_HTML.replace(
        b"https://www.cnmv.es/webservices/verdocumento/ver?t=doc1",
        b"https://evil.example/oirc.pdf",
    )
    with pytest.raises(InvalidDocumentUrl):
        parse_oirc_page(bad_oirc, OIRC_URL, oirc_type="agm")


def test_invalid_bounds_and_table_id_constant() -> None:
    assert IARC_TABLE_ID == "ctl00_ContentPrincipal_wGridIRC_gridDatos"
    with pytest.raises(ValueError, match="latest must be >= 1"):
        fetch_iagc("A08001851", latest=0)
    with pytest.raises(ValueError, match="latest must be >= 1"):
        fetch_iagc("A08001851", include_additional=True, latest=0)
    with pytest.raises(ValueError, match="max_pages must be >= 1"):
        fetch_oirc("A08001851", oirc_type="agm", max_pages=0)
    with pytest.raises(ValueError):
        fetch_oirc("A08001851", oirc_type="unknown-type")


def test_unrelated_notice_is_rejected_as_malformed() -> None:
    maintenance = b"""
    <html><head><meta charset="UTF-8"></head><body>
      <div id="ctl00_ContentPrincipal_wError_divAviso" class="msgAviso">
        <p>Servicio temporalmente en mantenimiento</p>
      </div>
    </body></html>
    """
    with pytest.raises(MalformedPageError):
        parse_gobcorp_page(
            maintenance, IAGC_URL, table_id=IAGC_TABLE_ID, report_kind="iagc"
        )
    with pytest.raises(MalformedPageError):
        parse_oirc_page(maintenance, OIRC_URL, oirc_type="agm")


def test_empty_oirc_container_triggers_nif_variant_retry() -> None:
    empty_ul = b'<html><body><ul id="listaElementosPrimernivel"></ul></body></html>'
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.params["nif"])
        if request.url.params["nif"] == "A48010615":
            return httpx.Response(200, content=empty_ul)
        return httpx.Response(200, content=OIRC_PAGE0_HTML)

    rows = fetch_oirc(
        "A48010615", oirc_type="agm", latest=1, transport=httpx.MockTransport(handler)
    )
    assert requested == ["A48010615", "A-48010615"]
    assert [r["registration_number"] for r in rows] == ["41564"]


def test_competing_pagination_params_are_ignored() -> None:
    iagc_competing = IAGC_PAGE0_HTML.replace(
        b"pageIAGC=1", b"pageIAGC=0"
    ).replace(
        b"</ul>",
        b'<li><a href="https://www.cnmv.es/portal/consultas/ee/informaciongobcorp.aspx?nif=A08001851&amp;pageIRC=5">6</a></li></ul>',
    )
    _, has_next_iagc, _ = parse_gobcorp_page(
        iagc_competing,
        IAGC_URL,
        table_id=IAGC_TABLE_ID,
        report_kind="iagc",
        page_param="pageIAGC",
        page=0,
    )
    assert has_next_iagc is False

    oirc_competing = OIRC_PAGE0_HTML.replace(
        b"page=1", b"page=0"
    ).replace(
        b"</ul>",
        b'<li><a href="https://www.cnmv.es/portal/otra-informacion-regulada-corporativa/resultado-oirc.aspx?tipoinf=11&amp;nif=A08001851&amp;pageOther=5">6</a></li></ul>',
    )
    _, has_next_oirc, _ = parse_oirc_page(oirc_competing, OIRC_URL, oirc_type="agm", page=0)
    assert has_next_oirc is False


def test_duplicate_intermediate_page_continues_to_next_page() -> None:
    page0 = OIRC_PAGE0_HTML.replace(
        b"</ul>",
        b'<li><a href="https://www.cnmv.es/portal/otra-informacion-regulada-corporativa/resultado-oirc.aspx?tipoinf=11&amp;nif=A08001851&amp;page=2">3</a></li></ul>',
    )
    page1_dup = page0
    page2 = OIRC_PAGE1_HTML.replace(b"page=1", b"page=2")
    pages_seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.params.get("page", "0")
        pages_seen.append(p)
        if p == "0":
            return httpx.Response(200, content=page0)
        if p == "1":
            return httpx.Response(200, content=page1_dup)
        return httpx.Response(200, content=page2)

    rows = fetch_oirc(
        "A08001851", oirc_type="agm", transport=httpx.MockTransport(handler)
    )
    assert pages_seen == ["0", "1", "2"]
    assert [r["registration_number"] for r in rows] == ["41564", "40877", "16359"]


def test_missing_gobcorp_doc_link_and_unrelated_oirc_link_are_rejected() -> None:
    no_doc_iagc = IAGC_PAGE0_HTML.replace(
        b'<a href="https://www.cnmv.es/webservices/verdocumento/ver?e=iagc2025"><img/></a>',
        b"",
    )
    with pytest.raises(MalformedPageError, match="missing document link"):
        parse_gobcorp_page(
            no_doc_iagc, IAGC_URL, table_id=IAGC_TABLE_ID, report_kind="iagc"
        )

    unrelated_oirc_link = b"""
    <html><body>
      <ul id="listaElementosPrimernivel">
        <li id="ctl01_elementoPrimerNivel">
          <ul>
            <li id="ctl01_liFechaRegistro">25/06/2026</li>
            <li><a href="https://www.cnmv.es/portal/home.aspx">Unrelated nav</a></li>
          </ul>
        </li>
      </ul>
    </body></html>
    """
    with pytest.raises(MalformedPageError, match="missing date or document link"):
        parse_oirc_page(unrelated_oirc_link, OIRC_URL, oirc_type="agm")


def test_additional_iagc_reuses_matched_nif_after_fallback() -> None:
    requested: list[tuple[str | None, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        tipo = request.url.params.get("TipoInforme")
        nif = request.url.params["nif"]
        requested.append((tipo, nif))
        if nif == "A48010615":
            return httpx.Response(200, content=EMPTY_NOTICE_HTML)
        if tipo == "1":
            return httpx.Response(200, content=IAGC_ADDITIONAL_HTML)
        return httpx.Response(200, content=IAGC_PAGE0_HTML.replace(b"pageIAGC=1", b"pageIAGC=0"))

    rows = fetch_iagc(
        "A48010615", include_additional=True, transport=httpx.MockTransport(handler)
    )
    assert requested == [
        (None, "A48010615"),
        (None, "A-48010615"),
        ("1", "A-48010615"),
    ]
    assert [r["report_kind"] for r in rows] == ["iagc", "iagc", "iagc_additional"]


@pytest.mark.parametrize("bad_href", ["", "   ", "#top"])
def test_blank_and_fragment_document_hrefs_are_rejected(bad_href: str) -> None:
    bad_iagc = IAGC_PAGE0_HTML.replace(
        b'href="https://www.cnmv.es/webservices/verdocumento/ver?e=iagc2025"',
        f'href="{bad_href}"'.encode(),
    )
    with pytest.raises(MalformedPageError, match="missing document link"):
        parse_gobcorp_page(
            bad_iagc, IAGC_URL, table_id=IAGC_TABLE_ID, report_kind="iagc"
        )

    bad_oirc = OIRC_PAGE0_HTML.replace(
        b'href="https://www.cnmv.es/webservices/verdocumento/ver?t=doc1"',
        f'href="{bad_href}"'.encode(),
    )
    with pytest.raises(MalformedPageError, match="empty document link"):
        parse_oirc_page(bad_oirc, OIRC_URL, oirc_type="agm")


def test_empty_intermediate_oirc_page_continues_when_next_page_exists() -> None:
    page0 = OIRC_PAGE0_HTML.replace(
        b"</ul>",
        b'<li><a href="https://www.cnmv.es/portal/otra-informacion-regulada-corporativa/resultado-oirc.aspx?tipoinf=11&amp;nif=A08001851&amp;page=2">3</a></li></ul>',
    )
    page1_empty = b"""
    <html><body>
      <ul id="listaElementosPrimernivel"></ul>
      <ul class="pagination">
        <li><a href="https://www.cnmv.es/portal/otra-informacion-regulada-corporativa/resultado-oirc.aspx?tipoinf=11&amp;nif=A08001851&amp;page=2">3</a></li>
      </ul>
    </body></html>
    """
    page2 = OIRC_PAGE1_HTML.replace(b"page=1", b"page=2")
    pages_seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.params.get("page", "0")
        pages_seen.append(p)
        if p == "0":
            return httpx.Response(200, content=page0)
        if p == "1":
            return httpx.Response(200, content=page1_empty)
        return httpx.Response(200, content=page2)

    rows = fetch_oirc(
        "A08001851", oirc_type="agm", transport=httpx.MockTransport(handler)
    )
    assert pages_seen == ["0", "1", "2"]
    assert [r["registration_number"] for r in rows] == ["41564", "40877", "16359"]


LOYALTY_REGIME_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="ctl00_ContentPrincipal_wDerechosVotoLealtad_gridDatos">
    <tbody>
      <tr>
        <td data-th="Fecha registro oficial">14/07/2026</td>
        <td data-th="Fecha aprobación en junta voto por lealtad">30/06/2021</td>
        <td data-th="Fecha inscripción modificación estatutaria">29/09/2021</td>
        <td data-th="Periodo mínimo de lealtad">2 años</td>
        <td data-th="Fecha ratificación en junta">30/06/2026</td>
        <td data-th="Fecha de cancelación del régimen"></td>
        <td data-th="Documento"><a href="https://www.cnmv.es/webservices/verdocumento/ver?t=reg1"><img/></a></td>
      </tr>
    </tbody>
  </table>
</body></html>
""".encode()

LOYALTY_REGISTER_PAGE0_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="ctl00_ContentPrincipal_wLibroRegistroLealtad_gridDatos">
    <tbody>
      <tr>
        <td data-th="Fecha registro oficial">23/05/2025</td>
        <td data-th="Mes incorporación a libro registro">05/2025</td>
        <td data-th="Acciones pendientes de cumplir lealtad">30.246.871</td>
        <td data-th="Número derechos de voto adicionales">30.246.871</td>
        <td data-th="Documento (desglose por meses)"><a href="https://www.cnmv.es/webservices/verdocumento/ver?t=lib1"><img/></a></td>
      </tr>
    </tbody>
  </table>
  <ul class="pagination">
    <li><a href="https://www.cnmv.es/portal/otra-informacion-regulada-corporativa/lealtad-libro-registro.aspx?tipoinf=29&amp;nif=A62338827&amp;page=0">1</a></li>
    <li><a href="https://www.cnmv.es/portal/otra-informacion-regulada-corporativa/lealtad-libro-registro.aspx?tipoinf=29&amp;nif=A62338827&amp;page=1">2</a></li>
  </ul>
</body></html>
""".encode()

LOYALTY_REGISTER_PAGE1_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="ctl00_ContentPrincipal_wLibroRegistroLealtad_gridDatos">
    <tbody>
      <tr>
        <td data-th="Fecha registro oficial">10/04/2025</td>
        <td data-th="Mes incorporación a libro registro">04/2025</td>
        <td data-th="Acciones pendientes de cumplir lealtad">10.000</td>
        <td data-th="Número derechos de voto adicionales">10.000</td>
        <td data-th="Documento (desglose por meses)"><a href="https://www.cnmv.es/webservices/verdocumento/ver?t=lib2"><img/></a></td>
      </tr>
    </tbody>
  </table>
</body></html>
""".encode()


def test_populated_loyalty_regime_and_register_tables_parse_cleanly() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if "lealtad-regimen.aspx" in str(request.url):
            return httpx.Response(200, content=LOYALTY_REGIME_HTML)
        if request.url.params.get("page") == "1":
            return httpx.Response(200, content=LOYALTY_REGISTER_PAGE1_HTML)
        return httpx.Response(200, content=LOYALTY_REGISTER_PAGE0_HTML)

    regime = fetch_oirc(
        "A28249977", oirc_type=OircType.loyalty_regime, transport=httpx.MockTransport(handler)
    )
    assert regime == [
        {
            "oirc_type": "loyalty-regime",
            "registration_number": None,
            "registration_date": "14/07/2026",
            "document_url": "https://www.cnmv.es/webservices/verdocumento/ver?t=reg1",
            "title": "Régimen de acciones de lealtad (2 años)",
            "agm_approval_date": "30/06/2021",
            "bylaw_registration_date": "29/09/2021",
            "minimum_loyalty_period": "2 años",
            "ratification_date": "30/06/2026",
            "cancellation_date": None,
        }
    ]

    register = fetch_oirc(
        "A62338827", oirc_type=OircType.loyalty_register, transport=httpx.MockTransport(handler)
    )
    assert register == [
        {
            "oirc_type": "loyalty-register",
            "registration_number": None,
            "registration_date": "23/05/2025",
            "document_url": "https://www.cnmv.es/webservices/verdocumento/ver?t=lib1",
            "title": "Libro registro acciones de lealtad (05/2025)",
            "register_month": "05/2025",
            "pending_loyalty_shares": "30.246.871",
            "additional_voting_rights": "30.246.871",
        },
        {
            "oirc_type": "loyalty-register",
            "registration_number": None,
            "registration_date": "10/04/2025",
            "document_url": "https://www.cnmv.es/webservices/verdocumento/ver?t=lib2",
            "title": "Libro registro acciones de lealtad (04/2025)",
            "register_month": "04/2025",
            "pending_loyalty_shares": "10.000",
            "additional_voting_rights": "10.000",
        },
    ]
    assert seen_urls == [
        (
            "https://www.cnmv.es/portal/Otra-Informacion-Regulada-Corporativa/"
            "lealtad-regimen.aspx?tipoinf=28&nif=A28249977"
        ),
        (
            "https://www.cnmv.es/portal/Otra-Informacion-Regulada-Corporativa/"
            "lealtad-libro-registro.aspx?tipoinf=29&nif=A62338827"
        ),
        (
            "https://www.cnmv.es/portal/Otra-Informacion-Regulada-Corporativa/"
            "lealtad-libro-registro.aspx?tipoinf=29&nif=A62338827&page=1"
        ),
    ]
    for url in seen_urls:
        assert url.index("tipoinf=") < url.index("nif=")
