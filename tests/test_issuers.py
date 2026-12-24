import urllib.parse

import httpx
import pytest

from cnmv_cli import _html, _http
from cnmv_cli._http import InvalidDocumentUrl, UpstreamError
from cnmv_cli.issuers import (
    MalformedPageError,
    fetch_issuer_distribution,
    fetch_issuer_info,
    fetch_issuers,
    parse_issuer_distribution,
    parse_issuer_info,
    search_issuers,
)

INFO_URL = "https://www.cnmv.es/portal/Consultas/ee/datosgenerales?nif=A08001851"

INFO_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="ctl00_ContentPrincipal_gridDatos">
    <tbody>
      <tr>
        <td data-th="NIF"> A08001851 </td>
        <td data-th="LEI"> 54930002KP75TLLLNO21 </td>
        <td data-th="Denominación abreviada"> ACCIONA </td>
        <td data-th="Sector"> CONSTRUCCIÓN </td>
        <td data-th="Capital social vigente"> 54.856.653,00 € </td>
      </tr>
    </tbody>
  </table>
</body></html>
""".encode()

DIRECTORY_FORM_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <form id="aspnetForm">
    <input type="hidden" name="__VIEWSTATE" value="vs-dir" />
    <input type="HIDDEN" name="__EVENTVALIDATION" value="ev-dir" />
    <select id="ctl00_ContentPrincipal_wTipoEntidad_lstTipoentidad">
      <option value="">Todos</option>
      <option value="81">CONSTRUCCIÓN</option>
      <option value="71">FINANCIACIÓN Y SEGUROS/BANCOS</option>
      <option value="21">ENERGÍA Y AGUA/AGUA Y GAS</option>
      <option value="22">ENERGÍA Y AGUA/ENERGÍA ELÉCTRICA</option>
    </select>
    <input id="ctl00_ContentPrincipal_wNombreEntidad_txtDenominacion" type="text" />
  </form>
</body></html>
""".encode()

DIRECTORY_RESULT_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <select id="ctl00_ContentPrincipal_wbusqueda_lstSeleccion">
    <option value="A08001851">ACCIONA, S.A.</option>
    <option value="A08001851">ACCIONA, S.A. (DUPLICADO)</option>
    <option value="A08000143">BANCO DE SABADELL, S.A.</option>
    <option value="A28015865">TELEFONICA, S.A.</option>
    <option value="A-15075062">INDUSTRIA DE DISEÑO TEXTIL, S.A.</option>
  </select>
</body></html>
""".encode()

DIRECTORY_CONSTRUCTION_HTML = b"""
<html><head><meta charset="UTF-8"></head><body>
  <select id="ctl00_ContentPrincipal_wbusqueda_lstSeleccion">
    <option value="A08001851">ACCIONA, S.A.</option>
  </select>
</body></html>
"""

DIRECTORY_BANKS_HTML = b"""
<html><head><meta charset="UTF-8"></head><body>
  <select id="ctl00_ContentPrincipal_wbusqueda_lstSeleccion">
    <option value="A08000143">BANCO DE SABADELL, S.A.</option>
  </select>
</body></html>
"""

NO_RESULTS_HTML = b"""
<html><head><meta charset="UTF-8"></head><body>
  <p class="titcont" role="alert">No se han encontrado resultados</p>
</body></html>
"""

ENTITY_FORM_HTML = b"""
<html><head><meta charset="UTF-8"></head><body>
  <form id="aspnetForm">
    <input type="hidden" name="__VIEWSTATE" value="vs-ent" />
    <input type="hidden" name="__VIEWSTATEGENERATOR" value="gen-ent" />
    <input id="ctl00_ContentPrincipal_txtBusqueda" type="text" />
  </form>
</body></html>
"""

ENTITY_RESULT_HTML = b"""
<html><head><meta charset="UTF-8"></head><body>
  <select id="ctl00_ContentPrincipal_wuc_Entidades_lstSeleccion">
    <option value="A08000143">BANCO DE SABADELL, S.A.</option>
    <option value="19883">BANCO DE SABADELL (CLON)</option>
    <option value="A-58597311">BANCO URQUIJO SABADELL BANCA PRIVADA, S.A.</option>
  </select>
</body></html>
"""

DIST_EXCHANGE_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="ctl00_ContentPrincipal_gridDatos">
    <tr>
      <td data-th="Tipo de Negociación">1. Sólo Renta Variable</td>
      <td data-th="Madrid">125</td>
      <td data-th="Barcelona">127</td>
      <td data-th="Bilbao">127</td>
      <td data-th="Valencia">126</td>
      <td data-th="SIBE">127</td>
      <td data-th="Total mercado">1.234</td>
    </tr>
    <tr><td></td><td></td><td></td><td></td><td></td><td></td><td></td></tr>
  </table>
</body></html>
""".encode()

DIST_SECTOR_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="ctl00_ContentPrincipal_gridDatos">
    <tr>
      <td data-th="Descripción del sector">CONSTRUCCIÓN</td>
      <td data-th="Madrid">8</td>
      <td data-th="Barcelona">8</td>
      <td data-th="Bilbao">8</td>
      <td data-th="Valencia">8</td>
      <td data-th="SIBE">7</td>
      <td data-th="Total mercado">8</td>
    </tr>
  </table>
</body></html>
""".encode()


class _ChunkStream(httpx.SyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    def __iter__(self):
        yield from self._chunks


@pytest.mark.parametrize(
    ("status", "expected_method", "expected_body"),
    [
        (301, "GET", b""),
        (302, "GET", b""),
        (303, "GET", b""),
        (307, "POST", b"k=v"),
        (308, "POST", b"k=v"),
    ],
)
def test_post_page_redirect_method_and_body_handling(
    status: int, expected_method: str, expected_body: bytes
) -> None:
    seen: list[tuple[str, str, bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url), request.read()))
        if len(seen) == 1:
            return httpx.Response(status, headers={"Location": "/portal/done"})
        return httpx.Response(200, content=b"ok")

    body, final_url = _http.post_page(
        "https://www.cnmv.es/portal/form",
        data={"k": "v"},
        transport=httpx.MockTransport(handler),
    )
    assert body == b"ok"
    assert final_url == "https://www.cnmv.es/portal/done"
    assert seen == [
        ("POST", "https://www.cnmv.es/portal/form", b"k=v"),
        (expected_method, "https://www.cnmv.es/portal/done", expected_body),
    ]


def test_post_page_rejects_external_redirect_and_streamed_oversized_body() -> None:
    with pytest.raises(InvalidDocumentUrl, match="final URL"):
        _http.post_page(
            "https://www.cnmv.es/portal/form",
            data={"k": "v"},
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    307, headers={"Location": "https://example.com/steal"}
                )
            ),
        )

    with pytest.raises(UpstreamError, match="maximum size"):
        _http.post_page(
            "https://www.cnmv.es/portal/form",
            data={"k": "v"},
            max_bytes=4,
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, stream=_ChunkStream([b"abc", b"def"]))
            ),
        )


def test_extract_hidden_inputs_handles_case_and_ignores_other_types() -> None:
    doc = _html.parse_html(
        b'<form><input type="hidden" name="a" value="1">'
        b'<input type="HIDDEN" name="b" value="2">'
        b'<input type="text" name="c" value="3">'
        b'<input type="hidden" value="ignored"></form>'
    )
    assert _html.extract_hidden_inputs(doc) == {"a": "1", "b": "2"}


def test_parse_and_fetch_issuer_info_with_nif_fallback_and_identity_check() -> None:
    assert parse_issuer_info(INFO_HTML, INFO_URL) == {
        "nif": "A08001851",
        "lei": "54930002KP75TLLLNO21",
        "short_name": "ACCIONA",
        "sector": "CONSTRUCCIÓN",
        "share_capital": "54.856.653,00 €",
        "source_url": INFO_URL,
    }

    partial = (
        b'<html><head><meta charset="UTF-8"></head><body>'
        b'<table id="ctl00_ContentPrincipal_gridDatos"><tr>'
        b'<td data-th="NIF">A87136271</td>'
        b'<td data-th="LEI">-</td>'
        b'<td data-th="Denominaci\xc3\xb3n abreviada">SICAV</td>'
        b"</tr></table></body></html>"
    )
    assert parse_issuer_info(partial, INFO_URL) == {
        "nif": "A87136271",
        "short_name": "SICAV",
        "source_url": INFO_URL,
    }

    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.params["nif"])
        return httpx.Response(
            200, content=INFO_HTML if len(requested) == 2 else b"<html></html>"
        )

    info = fetch_issuer_info("A-08001851", transport=httpx.MockTransport(handler))
    assert requested == ["A-08001851", "A08001851"]
    assert info["lei"] == "54930002KP75TLLLNO21"

    with pytest.raises(MalformedPageError, match="unexpected NIF 'A08001851'"):
        fetch_issuer_info(
            "A08000143",
            transport=httpx.MockTransport(lambda req: httpx.Response(200, content=INFO_HTML)),
        )

    with pytest.raises(MalformedPageError, match="A08001851, A-08001851"):
        fetch_issuer_info(
            "A08001851",
            transport=httpx.MockTransport(lambda req: httpx.Response(200, content=b"<html/>")),
        )


@pytest.mark.parametrize(
    "bad_html",
    [
        b'<table id="ctl00_ContentPrincipal_gridDatos"></table>',
        (
            b'<table id="ctl00_ContentPrincipal_gridDatos">'
            b'<tr><td data-th="NIF">A1</td></tr><tr><td data-th="NIF">A2</td></tr></table>'
        ),
        (
            b'<table id="ctl00_ContentPrincipal_gridDatos">'
            b'<tr><td data-th="LEI">54930002KP75TLLLNO21</td></tr></table>'
        ),
    ],
)
def test_parse_issuer_info_rejects_malformed_shapes(bad_html: bytes) -> None:
    with pytest.raises(MalformedPageError):
        parse_issuer_info(bad_html, INFO_URL)


def test_fetch_issuers_directory_sector_filtering_and_malformed_handling() -> None:
    posted: list[dict[str, list[str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, content=DIRECTORY_FORM_HTML)
        form = urllib.parse.parse_qs(request.read().decode(), keep_blank_values=True)
        posted.append(form)
        sector_code = form["ctl00$ContentPrincipal$wTipoEntidad$lstTipoentidad"][0]
        if sector_code == "81":
            return httpx.Response(200, content=DIRECTORY_CONSTRUCTION_HTML)
        if sector_code == "71":
            return httpx.Response(200, content=DIRECTORY_BANKS_HTML)
        return httpx.Response(200, content=DIRECTORY_RESULT_HTML)

    transport = httpx.MockTransport(handler)
    issuers = fetch_issuers(transport=transport)
    assert [i["nif"] for i in issuers] == [
        "A08001851",
        "A08000143",
        "A28015865",
        "A-15075062",
    ]
    assert issuers[0] == {
        "nif": "A08001851",
        "name": "ACCIONA, S.A.",
        "detail_url": "https://www.cnmv.es/Portal/Consultas/ee/datosgenerales.aspx?nif=A08001851",
    }
    assert posted[0]["__VIEWSTATE"] == ["vs-dir"]
    assert posted[0]["__EVENTVALIDATION"] == ["ev-dir"]

    by_sector = fetch_issuers(sector="construccion", transport=transport)
    assert [i["nif"] for i in by_sector] == ["A08001851"]
    assert by_sector[0]["sector"] == "CONSTRUCCIÓN"

    by_sub = fetch_issuers(sector="bancos", transport=transport)
    assert [i["nif"] for i in by_sub] == ["A08000143"]
    assert by_sub[0]["sector"] == "FINANCIACIÓN Y SEGUROS/BANCOS"

    with pytest.raises(ValueError, match="unknown CNMV sector"):
        fetch_issuers(sector="no-such-sector", transport=transport)
    with pytest.raises(ValueError, match="ambiguous CNMV sector"):
        fetch_issuers(sector="energia", transport=transport)
    with pytest.raises(ValueError, match="must not be empty"):
        fetch_issuers(sector="   ", transport=transport)

    # POST returning original GET form (unprocessed) must fail, not return [].
    echo_form = httpx.MockTransport(lambda req: httpx.Response(200, content=DIRECTORY_FORM_HTML))
    with pytest.raises(MalformedPageError, match="missing the"):
        fetch_issuers(transport=echo_form)
    with pytest.raises(MalformedPageError, match="missing the"):
        fetch_issuers(sector="construccion", transport=echo_form)

    # Confirmed no-results alert: valid for a sector filter, rejected for unfiltered directory.
    no_results_transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200, content=DIRECTORY_FORM_HTML if req.method == "GET" else NO_RESULTS_HTML
        )
    )
    assert fetch_issuers(sector="construccion", transport=no_results_transport) == []
    with pytest.raises(MalformedPageError, match="missing the"):
        fetch_issuers(transport=no_results_transport)


@pytest.mark.parametrize(
    "bad_select_html",
    [
        b'<select id="ctl00_ContentPrincipal_wbusqueda_lstSeleccion"></select>',
        b'<select id="ctl00_ContentPrincipal_wbusqueda_lstSeleccion"><option value="A08001851"></option></select>',
        b'<select id="ctl00_ContentPrincipal_wbusqueda_lstSeleccion"><option value="">ACCIONA, S.A.</option></select>',
        (
            b'<select id="ctl00_ContentPrincipal_wbusqueda_lstSeleccion">'
            b'<option value=""></option><option value="A08001851">   </option></select>'
        ),
    ],
)
def test_fetch_issuers_rejects_malformed_result_options(bad_select_html: bytes) -> None:
    transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200, content=DIRECTORY_FORM_HTML if req.method == "GET" else bad_select_html
        )
    )
    with pytest.raises(MalformedPageError):
        fetch_issuers(transport=transport)


def test_parse_and_fetch_issuer_distribution() -> None:
    exchange_rows = fetch_issuer_distribution(
        by="exchange",
        transport=httpx.MockTransport(lambda req: httpx.Response(200, content=DIST_EXCHANGE_HTML)),
    )
    assert exchange_rows == [
        {
            "group": "1. Sólo Renta Variable",
            "madrid": 125,
            "barcelona": 127,
            "bilbao": 127,
            "valencia": 126,
            "sibe": 127,
            "total_market": 1234,
        }
    ]
    sector_rows = fetch_issuer_distribution(
        by="sector",
        transport=httpx.MockTransport(lambda req: httpx.Response(200, content=DIST_SECTOR_HTML)),
    )
    assert sector_rows == [
        {
            "group": "CONSTRUCCIÓN",
            "madrid": 8,
            "barcelona": 8,
            "bilbao": 8,
            "valencia": 8,
            "sibe": 7,
            "total_market": 8,
        }
    ]
    for bad_count in (b">N/A<", b">1234.567<"):
        with pytest.raises(MalformedPageError, match="invalid"):
            parse_issuer_distribution(
                DIST_SECTOR_HTML.replace(b">8<", bad_count, 1), by="sector"
            )
    with pytest.raises(MalformedPageError, match="no rows"):
        parse_issuer_distribution(
            b'<table id="ctl00_ContentPrincipal_gridDatos"></table>', by="exchange"
        )


def test_search_issuers_default_and_all_entities_and_error_cases() -> None:
    def dir_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=DIRECTORY_FORM_HTML if request.method == "GET" else DIRECTORY_RESULT_HTML
        )

    dir_transport = httpx.MockTransport(dir_handler)
    assert [i["nif"] for i in search_issuers("Telefónica", transport=dir_transport)] == ["A28015865"]
    assert [i["nif"] for i in search_issuers("A15075062", transport=dir_transport)] == ["A-15075062"]
    assert search_issuers("---", transport=dir_transport) == []

    posted_queries: list[str] = []

    def entity_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, content=ENTITY_FORM_HTML)
        form = urllib.parse.parse_qs(request.read().decode(), keep_blank_values=True)
        q = form["ctl00$ContentPrincipal$txtBusqueda"][0]
        posted_queries.append(q)
        if q == "none":
            return httpx.Response(200, content=NO_RESULTS_HTML)
        if q == "echo":
            return httpx.Response(200, content=ENTITY_FORM_HTML)
        if q == "broken":
            return httpx.Response(200, content=b"<html><body>unexpected</body></html>")
        return httpx.Response(200, content=ENTITY_RESULT_HTML)

    ent_transport = httpx.MockTransport(entity_handler)
    assert search_issuers("Sabadell", all_entities=True, transport=ent_transport) == [
        {"entity_id": "A08000143", "name": "BANCO DE SABADELL, S.A.", "nif": "A08000143"},
        {"entity_id": "19883", "name": "BANCO DE SABADELL (CLON)"},
        {
            "entity_id": "A-58597311",
            "name": "BANCO URQUIJO SABADELL BANCA PRIVADA, S.A.",
            "nif": "A-58597311",
        },
    ]
    assert search_issuers("none", all_entities=True, transport=ent_transport) == []
    assert posted_queries == ["Sabadell", "none"]

    for bad_q in ("echo", "broken"):
        with pytest.raises(MalformedPageError, match="missing the"):
            search_issuers(bad_q, all_entities=True, transport=ent_transport)
    with pytest.raises(MalformedPageError, match="ASP.NET form state"):
        search_issuers(
            "Sabadell",
            all_entities=True,
            transport=httpx.MockTransport(lambda req: httpx.Response(200, content=b"<html/>")),
        )
    with pytest.raises(ValueError, match="must not be empty"):
        search_issuers("   ", transport=dir_transport)
