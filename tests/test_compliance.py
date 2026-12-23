from datetime import date

import httpx
import pytest

from cnmv_cli._http import CacheMode, InvalidDocumentUrl
from cnmv_cli.compliance import (
    CROWDFUNDING_TABLE_ID,
    SANCTIONS_TABLE_ID,
    WARNINGS_TABLE_ID,
    EntityRegistry,
    MalformedPageError,
    WarningSource,
    fetch_entities,
    fetch_sanctions,
    parse_sanctions_page,
    parse_warnings_page,
    search_warnings,
)

EMPTY_HTML = b"""
<html><head><meta charset="UTF-8"></head><body>
  <div id="ctl00_ContentPrincipal_wucListado_wucSinDatos_divAviso">
    No hay datos disponibles.
  </div>
</body></html>
"""

BROKEN_HTML = b"<html><body><p>Unexpected maintenance notice</p></body></html>"

CNMV_WARNING_P0 = f"""
<html><head><meta charset="UTF-8"></head><body>
  <table id="{WARNINGS_TABLE_ID}">
    <tr>
      <td data-th="Fecha">21/12/2026</td>
      <td data-th="Compañías sobre las que se advierte">CRYPTO CLONE LTD</td>
      <td data-th="Documento"><a href="/webservices/verdocumento/ver?e=es1"></a></td>
      <td data-th="Documento (en inglés)"><a href="/webservices/verdocumento/ver?e=en1"></a></td>
      <td data-th="Observaciones">No guarda relación con entidad registrada.</td>
    </tr>
  </table>
  <ul class="pagination">
    <li><span class="active">1</span></li>
    <li><a href="https://www.cnmv.es/portal/resultadobusqueda.aspx?tipo=1&amp;page=1">2</a></li>
  </ul>
</body></html>
""".encode()

CNMV_WARNING_P1 = f"""
<html><head><meta charset="UTF-8"></head><body>
  <table id="{WARNINGS_TABLE_ID}">
    <tr>
      <td data-th="Fecha">10/12/2026</td>
      <td data-th="Compañías sobre las que se advierte">OLD CRYPTO FX</td>
      <td data-th="Documento"><a href="/webservices/verdocumento/ver?e=es2"></a></td>
      <td data-th="Documento (en inglés)"></td>
      <td data-th="Observaciones"></td>
    </tr>
  </table>
  <ul class="pagination">
    <li><a href="https://www.cnmv.es/portal/resultadobusqueda.aspx?tipo=1&amp;page=0">1</a></li>
    <li><span class="active">2</span></li>
  </ul>
</body></html>
""".encode()

FOREIGN_WARNING_P0 = f"""
<html><head><meta charset="UTF-8"></head><body>
  <table id="{WARNINGS_TABLE_ID}">
    <tr>
      <td data-th="Fecha">18/12/2026</td>
      <td data-th="Tipo">No autorizadas</td>
      <td data-th="Compañías sobre las que se advierte">HUNTER CRYPTO</td>
      <td data-th="Documento (en inglés)"><a href="https://www.cnmv.es/webservices/verdocumento/ver?e=f1"></a></td>
      <td data-th="Regulador">FSMA (BELGICA)</td>
      <td data-th="Observaciones"></td>
    </tr>
  </table>
  <ul class="pagination">
    <li><a href="https://www.cnmv.es/portal/unrelated.aspx?page=9">10</a></li>
    <li><a href="https://www.cnmv.es/portal/resultadobusqueda.aspx?tipo=1&amp;page=9">10</a></li>
  </ul>
</body></html>
""".encode()

SANCTIONS_P0 = f"""
<html><head><meta charset="UTF-8"></head><body>
  <table id="{SANCTIONS_TABLE_ID}">
    <tr>
      <td data-th="Fecha de incorporación al registro">
        <a href="https://www.cnmv.es/webservices/verdocumento/ver?e=s1">03/11/2026</a>
      </td>
      <td data-th="Resolución">Resolución sobre Banco Ábaco, S.A. por infracción grave.</td>
      <td data-th=""></td>
    </tr>
    <tr>
      <td data-th="Fecha de incorporación al registro">15/06/2026</td>
      <td data-th="Resolución">Resolución sobre Otra Entidad, S.L.</td>
      <td data-th=""><a href="/webservices/verdocumento/ver?e=s2">PDF</a></td>
    </tr>
  </table>
  <ul class="pagination">
    <li><span class="active">1</span></li>
    <li><a href="https://www.cnmv.es/portal/consultas/registrosanciones/verregsanciones.aspx?page=1">2</a></li>
    <li><a href="https://www.cnmv.es/portal/consultas/registrosanciones/verregsanciones.aspx?page=2">3</a></li>
  </ul>
</body></html>
""".encode()

SANCTIONS_P1_WITH_NEXT = f"""
<html><head><meta charset="UTF-8"></head><body>
  <table id="{SANCTIONS_TABLE_ID}">
    <tr>
      <td data-th="Fecha de incorporación al registro">
        <a href="/webservices/verdocumento/ver?e=s3">10/05/2022</a>
      </td>
      <td data-th="Resolución">Resolución antigua sobre Banco Antiguo, S.A.</td>
      <td data-th=""></td>
    </tr>
  </table>
  <ul class="pagination">
    <li><a href="https://www.cnmv.es/portal/consultas/registrosanciones/verregsanciones.aspx?page=0">1</a></li>
    <li><span class="active">2</span></li>
    <li><a href="https://www.cnmv.es/portal/consultas/registrosanciones/verregsanciones.aspx?page=2">3</a></li>
  </ul>
</body></html>
""".encode()

SANCTIONS_P2_LAST = f"""
<html><head><meta charset="UTF-8"></head><body>
  <table id="{SANCTIONS_TABLE_ID}">
    <tr>
      <td data-th="Fecha de incorporación al registro">
        <a href="/webservices/verdocumento/ver?e=s4">01/01/2020</a>
      </td>
      <td data-th="Resolución">Resolución final antigua.</td>
      <td data-th=""></td>
    </tr>
  </table>
  <ul class="pagination">
    <li><a href="https://www.cnmv.es/portal/consultas/registrosanciones/verregsanciones.aspx?page=1">2</a></li>
    <li><span class="active">3</span></li>
  </ul>
</body></html>
""".encode()

REPEATER_SAV = """
<html><head><meta charset="UTF-8"></head><body>
  <ul>
    <li id="ctl00_rep_ctl01_elementoPrimerNivel">
      <ul>
        <li id="ctl00_rep_ctl01_liTituloCabecera">
          <a id="ctl00_rep_ctl01_hlTituloCabecera" href="esi/esis.aspx?nif=B22526768">ALPHA AV, S.L.</a>
        </li>
        <li id="ctl00_rep_ctl01_liSubtituloRegistro">Número y fecha de registro oficial: 329 - 24/07/2025</li>
        <li class="resumen">Dirección: C/ MAYOR 1 - MADRID</li>
      </ul>
    </li>
    <li id="ctl00_rep_ctl02_elementoPrimerNivel">
      <ul>
        <li id="ctl00_rep_ctl02_liTituloCabecera">
          <a id="ctl00_rep_ctl02_hlTituloCabecera" href="esi/esis.aspx?nif=A11111111">BETA SV, S.A.</a>
        </li>
        <li id="ctl00_rep_ctl02_liSubtituloRegistro">Número y fecha de registro oficial: 100 - 01/01/2020</li>
      </ul>
    </li>
  </ul>
</body></html>
""".encode()

REPEATER_FOREIGN = """
<html><head><meta charset="UTF-8"></head><body>
  <ul>
    <li id="ctl00_rep_ctl01_elementoPrimerNivel">
      <ul>
        <li id="ctl00_rep_ctl01_liTituloCabecera">
          <a id="ctl00_rep_ctl01_hlTituloCabecera" href="esi/esisextranjerassuc.aspx?tipo=CSU&amp;numero=118">NORDIC CAPITAL SUCURSAL</a>
        </li>
        <li id="ctl00_rep_ctl01_liSubtituloRegistro">Número y fecha de registro oficial: 118 - 22/03/2019</li>
        <li class="resumen">Dirección: C/ SERRANO 26</li>
        <li class="resumen">País: IRLANDA</li>
      </ul>
    </li>
  </ul>
</body></html>
""".encode()


def _ecr_page(item_id: str, name: str, nif: str, reg: str, has_next: bool) -> bytes:
    pager = (
        f'<ul class="pagination"><li><a href="https://www.cnmv.es/portal/consultas/mostrarlistados.aspx?id={item_id}&amp;page=1">2</a></li></ul>'
        if has_next
        else f'<ul class="pagination"><li><a href="https://www.cnmv.es/portal/consultas/mostrarlistados.aspx?id={item_id}&amp;page=0">1</a></li><li><span class="active">2</span></li></ul>'
    )
    return f"""
<html><head><meta charset="UTF-8"></head><body>
  <ul>
    <li id="ctl00_rep_ctl01_elementoPrimerNivel">
      <ul>
        <li id="ctl00_rep_ctl01_liTituloCabecera">
          <a id="ctl00_rep_ctl01_hlTituloCabecera" href="ecr/fondo.aspx?nif={nif}">{name}</a>
        </li>
        <li id="ctl00_rep_ctl01_liSubtituloRegistro">Número y fecha de registro oficial: {reg}</li>
        <li class="resumen">Gestora: GESTORA TEST SGEIC, S.A.</li>
      </ul>
    </li>
  </ul>
  {pager}
</body></html>
""".encode()


CROWDFUNDING_HTML = f"""
<html><head><meta charset="UTF-8"></head><body>
  <table id="{CROWDFUNDING_TABLE_ID}">
    <tr>
      <td data-th="Denominación Social">
        <a href="Proveedor.aspx?nreg=6&amp;nif=B87134227">BOLSA SOCIAL, S.L.</a>
      </td>
      <td data-th="No. Registro Oficial">6</td>
      <td data-th="Fecha de Registro">24/03/2023</td>
      <td data-th="Página Web">www.bolsasocial.com</td>
    </tr>
  </table>
</body></html>
""".encode()

ROFT_HTML = b"""
<html><head><meta charset="UTF-8"></head><body>
  <ul class="listatextos">
    <li><a href="detalle_roft.aspx?numreg=298">DUERO, FONDO DE TITULIZACION</a></li>
    <li><a href="detalle_roft.aspx?numreg=99">ANTIGUO, FONDO DE TITULIZACION</a></li>
  </ul>
</body></html>
"""


def test_search_warnings_merges_paginates_ignores_unrelated_pager_and_sorts() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        tipo = request.url.params.get("tipo")
        page = request.url.params.get("page", "0")
        if tipo == "1" and page == "0":
            return httpx.Response(200, content=CNMV_WARNING_P0)
        if tipo == "1" and page == "1":
            return httpx.Response(200, content=CNMV_WARNING_P1)
        if tipo == "6" and page == "0":
            return httpx.Response(200, content=FOREIGN_WARNING_P0)
        raise AssertionError(f"Unexpected request: {request.url}")

    results = search_warnings(
        "  crypto  ",
        source=WarningSource.all,
        max_pages=5,
        transport=httpx.MockTransport(handler),
    )

    assert [r["entity"] for r in results] == [
        "CRYPTO CLONE LTD",
        "HUNTER CRYPTO",
        "OLD CRYPTO FX",
    ]
    assert results[0] == {
        "source": "cnmv",
        "date": "21/12/2026",
        "entity": "CRYPTO CLONE LTD",
        "regulator": "CNMV (ESPAÑA)",
        "country": "ESPAÑA",
        "warning_type": "No autorizadas",
        "notes": "No guarda relación con entidad registrada.",
        "url": "https://www.cnmv.es/webservices/verdocumento/ver?e=es1",
        "url_en": "https://www.cnmv.es/webservices/verdocumento/ver?e=en1",
    }
    assert results[1] == {
        "source": "foreign",
        "date": "18/12/2026",
        "entity": "HUNTER CRYPTO",
        "regulator": "FSMA (BELGICA)",
        "country": "BELGICA",
        "warning_type": "No autorizadas",
        "url": "https://www.cnmv.es/webservices/verdocumento/ver?e=f1",
    }
    # FOREIGN_WARNING_P0 has unrelated & wrong-tipo pager links; neither triggers page=1.
    assert seen_urls == [
        "https://www.cnmv.es/portal/ResultadoBusqueda?tipo=1&nombre=crypto",
        "https://www.cnmv.es/portal/ResultadoBusqueda?tipo=1&nombre=crypto&page=1",
        "https://www.cnmv.es/portal/ResultadoBusqueda?tipo=6&nombre=crypto",
    ]


def test_search_warnings_early_stops_on_latest_and_handles_empty_query() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert "nombre" not in request.url.params
        return httpx.Response(200, content=CNMV_WARNING_P0)

    results = search_warnings(
        "   ",
        source=WarningSource.cnmv,
        latest=1,
        max_pages=5,
        transport=httpx.MockTransport(handler),
    )
    assert len(results) == 1
    assert calls == 1


@pytest.mark.parametrize(
    "bad_empty_html",
    [
        b'<html><body><div id="x_wucSinDatos_divAviso" style="display:none">No hay datos disponibles.</div></body></html>',
        b'<html><body><div class="d-none"><div id="x_wucSinDatos_divAviso">No hay datos disponibles.</div></div></body></html>',
        b'<html><body><div id="x_wucSinDatos_divAviso" hidden>No hay datos disponibles.</div></body></html>',
        b'<html><body><div id="x_wucSinDatos_divAviso">   </div></body></html>',
        b'<html><body><div id="x_wucSinDatos_divAviso">Servicio temporalmente no disponible.</div></body></html>',
        BROKEN_HTML,
    ],
)
def test_hidden_empty_or_unrelated_notice_raises_malformed(bad_empty_html: bytes) -> None:
    with pytest.raises(MalformedPageError, match=WARNINGS_TABLE_ID):
        parse_warnings_page(
            bad_empty_html, "https://www.cnmv.es/portal/ResultadoBusqueda?tipo=1", "cnmv"
        )


def test_warnings_empty_state_malformed_and_invalid_url() -> None:
    rows, has_next = parse_warnings_page(
        EMPTY_HTML, "https://www.cnmv.es/portal/ResultadoBusqueda?tipo=1", "cnmv"
    )
    assert rows == []
    assert has_next is False

    bad_link = f"""
    <html><head><meta charset="UTF-8"></head><body><table id="{WARNINGS_TABLE_ID}"><tr>
      <td data-th="Fecha">21/12/2026</td>
      <td data-th="Compañías sobre las que se advierte">BAD</td>
      <td data-th="Documento"><a href="https://evil.example/a.pdf">PDF</a></td>
    </tr></table></body></html>
    """.encode()
    with pytest.raises(InvalidDocumentUrl, match="must use HTTPS on cnmv.es"):
        parse_warnings_page(
            bad_link, "https://www.cnmv.es/portal/ResultadoBusqueda?tipo=1", "cnmv"
        )

    missing_cell = f"""
    <html><head><meta charset="UTF-8"></head><body><table id="{WARNINGS_TABLE_ID}"><tr>
      <td data-th="Fecha">21/12/2026</td>
    </tr></table></body></html>
    """.encode()
    with pytest.raises(MalformedPageError, match="missing required cells"):
        parse_warnings_page(
            missing_cell, "https://www.cnmv.es/portal/ResultadoBusqueda?tipo=1", "cnmv"
        )

    blank_href = f"""
    <html><head><meta charset="UTF-8"></head><body><table id="{WARNINGS_TABLE_ID}"><tr>
      <td data-th="Fecha">21/12/2026</td>
      <td data-th="Compañías sobre las que se advierte">BLANK LINK CO</td>
      <td data-th="Documento"><a href="   ">PDF</a></td>
    </tr></table></body></html>
    """.encode()
    parsed, _ = parse_warnings_page(
        blank_href, "https://www.cnmv.es/portal/ResultadoBusqueda?tipo=1", "cnmv"
    )
    assert parsed == [
        {
            "source": "cnmv",
            "date": "21/12/2026",
            "entity": "BLANK LINK CO",
            "regulator": "CNMV (ESPAÑA)",
            "country": "ESPAÑA",
            "warning_type": "No autorizadas",
        }
    ]

    for bad_date in ("31/02/2026", "03/11/26", "03/11/202", "not-a-date"):
        invalid_warning = f"""
        <html><head><meta charset="UTF-8"></head><body><table id="{WARNINGS_TABLE_ID}"><tr>
          <td data-th="Fecha">{bad_date}</td>
          <td data-th="Compañías sobre las que se advierte">BAD DATE CO</td>
        </tr></table></body></html>
        """.encode()
        with pytest.raises(MalformedPageError, match="invalid date"):
            search_warnings(
                source=WarningSource.cnmv,
                latest=1,
                transport=httpx.MockTransport(
                    lambda req, body=invalid_warning: httpx.Response(200, content=body)
                ),
            )


def test_fetch_sanctions_filters_paginates_inclusive_since_and_early_stops() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        page = request.url.params.get("page", "0")
        if page == "0":
            return httpx.Response(200, content=SANCTIONS_P0)
        if page == "1":
            return httpx.Response(200, content=SANCTIONS_P1_WITH_NEXT)
        if page == "2":
            return httpx.Response(200, content=SANCTIONS_P2_LAST)
        raise AssertionError(f"Unexpected page: {page}")

    # Full pagination with accent-insensitive entity match across all 3 pages.
    matched = fetch_sanctions(
        entity="abaco", max_pages=5, transport=httpx.MockTransport(handler)
    )
    assert len(matched) == 1
    assert matched[0]["date"] == "03/11/2026"
    assert len(calls) == 3

    # Inclusive --since boundary (15/06/2026 included) AND stops after page 1
    # even though page 1 advertises page=2 (never requests page 2).
    calls.clear()
    recent = fetch_sanctions(
        since=date(2026, 6, 15), max_pages=5, transport=httpx.MockTransport(handler)
    )
    assert [r["url"] for r in recent] == [
        "https://www.cnmv.es/webservices/verdocumento/ver?e=s1",
        "https://www.cnmv.es/webservices/verdocumento/ver?e=s2",
    ]
    assert len(calls) == 2

    # Latest stops on page 0 without requesting page 1.
    calls.clear()
    top = fetch_sanctions(latest=1, max_pages=5, transport=httpx.MockTransport(handler))
    assert len(top) == 1
    assert len(calls) == 1


def test_parse_sanctions_empty_malformed_and_invalid_date() -> None:
    url = "https://www.cnmv.es/Portal/Consultas/RegistroSanciones/verRegSanciones.aspx"
    rows, has_next = parse_sanctions_page(EMPTY_HTML, url)
    assert rows == []
    assert has_next is False

    with pytest.raises(MalformedPageError, match=SANCTIONS_TABLE_ID):
        parse_sanctions_page(BROKEN_HTML, url)

    for raw_date in ("not-a-date", "31/02/2026", "03/11/26", "03/11/202"):
        bad_date = f"""
        <html><head><meta charset="UTF-8"></head><body><table id="{SANCTIONS_TABLE_ID}"><tr>
          <td data-th="Fecha de incorporación al registro">{raw_date}</td>
          <td data-th="Resolución">Resolución sin fecha válida</td>
        </tr></table></body></html>
        """.encode()
        with pytest.raises(MalformedPageError, match="invalid date"):
            parse_sanctions_page(bad_date, url)


def test_fetch_entities_all_parser_modes_pagination_search_and_latest() -> None:
    ecr_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.lower()
        params = request.url.params
        if "listadoentidad" in path:
            if params.get("id") == "1" and params.get("tipoent") == "0":
                return httpx.Response(200, content=REPEATER_SAV)
            if params.get("id") == "1" and params.get("tipoent") == "3":
                return httpx.Response(200, content=REPEATER_FOREIGN)
            return httpx.Response(200, content=EMPTY_HTML)
        if "mostrarlistados" in path:
            ecr_calls.append(str(request.url))
            item_id = params.get("id", "0")
            if params.get("page") == "1":
                return httpx.Response(
                    200,
                    content=_ecr_page(
                        item_id, f"SECOND PAGE {item_id}", "V22222222", "600 - 01/08/2026", False
                    ),
                )
            return httpx.Response(
                200,
                content=_ecr_page(
                    item_id, f"FIRST PAGE {item_id}", "V11111111", "596 - 03/07/2026", True
                ),
            )
        if "listado-proveedores" in path:
            return httpx.Response(200, content=CROWDFUNDING_HTML)
        if "listado_roft" in path:
            return httpx.Response(200, content=ROFT_HTML)
        raise AssertionError(f"Unexpected URL: {request.url}")

    transport = httpx.MockTransport(handler)

    # ESI combines SAV + empty SGC gracefully and sorts by registration_date desc on --latest.
    esi = fetch_entities(EntityRegistry.esi, latest=1, transport=transport)
    assert esi == [
        {
            "registry": "esi",
            "category": "SAV",
            "name": "ALPHA AV, S.L.",
            "url": "https://www.cnmv.es/Portal/Consultas/esi/esis.aspx?nif=B22526768",
            "nif": "B22526768",
            "registration_number": "329",
            "registration_date": "24/07/2025",
            "address": "C/ MAYOR 1 - MADRID",
        }
    ]

    # Foreign ESI extracts country and filters by country via --search.
    foreign = fetch_entities(
        EntityRegistry.esi_foreign, search="irlanda", transport=transport
    )
    assert len(foreign) == 1
    assert foreign[0]["country"] == "IRLANDA"

    # ECR traverses page 0 AND advertised page 1, then stops cleanly at last page.
    ecr = fetch_entities(
        EntityRegistry.ecr, max_pages=5, search="gestora test", transport=transport
    )
    assert len(ecr) == 4  # 2 pages SCR + 2 pages FCR
    assert ecr_calls == [
        "https://www.cnmv.es/Portal/Consultas/mostrarlistados.aspx?id=0",
        "https://www.cnmv.es/Portal/Consultas/mostrarlistados.aspx?id=0&page=1",
        "https://www.cnmv.es/Portal/Consultas/mostrarlistados.aspx?id=1",
        "https://www.cnmv.es/Portal/Consultas/mostrarlistados.aspx?id=1&page=1",
    ]
    assert ecr[0]["manager"] == "GESTORA TEST SGEIC, S.A."
    assert ecr[0]["nif"] == "V11111111"

    # Crowdfunding table extracts validated CNMV detail URL and NIF (no external website URL).
    cf = fetch_entities(EntityRegistry.crowdfunding, transport=transport)
    assert cf == [
        {
            "registry": "crowdfunding",
            "name": "BOLSA SOCIAL, S.L.",
            "url": "https://www.cnmv.es/Portal/Consultas/Servicios-Financiacion-Participativa/Proveedor.aspx?nreg=6&nif=B87134227",
            "nif": "B87134227",
            "registration_number": "6",
            "registration_date": "24/03/2023",
        }
    ]

    # ROFT extracts numreg and sorts numerically for --latest.
    roft = fetch_entities(EntityRegistry.roft, latest=1, transport=transport)
    assert roft == [
        {
            "registry": "roft",
            "name": "DUERO, FONDO DE TITULIZACION",
            "url": "https://www.cnmv.es/Portal/Consultas/FTA/detalle_roft.aspx?numreg=298",
            "registration_number": "298",
        }
    ]


def test_entity_parsers_reject_malformed_entries_and_invalid_urls() -> None:
    # Mixed valid + malformed ROFT entry must fail instead of silently dropping entries.
    mixed_roft = b"""
    <html><body><ul class="listatextos">
      <li><a href="detalle_roft.aspx?numreg=298">FUND A</a></li>
      <li><a>FUND B WITHOUT HREF</a></li>
    </ul></body></html>
    """
    with pytest.raises(MalformedPageError, match="missing detail link"):
        fetch_entities(
            EntityRegistry.roft,
            transport=httpx.MockTransport(lambda req: httpx.Response(200, content=mixed_roft)),
        )

    # Off-origin URLs rejected across repeater, crowdfunding, and ROFT parsers.
    bad_repeater = b"""
    <html><body><ul><li id="x_elementoPrimerNivel"><ul>
      <li id="x_liTituloCabecera"><a id="x_hlTituloCabecera" href="https://evil.example/e">BAD</a></li>
    </ul></li></ul></body></html>
    """
    with pytest.raises(InvalidDocumentUrl, match="must use HTTPS on cnmv.es"):
        fetch_entities(
            EntityRegistry.sgeic,
            transport=httpx.MockTransport(lambda req: httpx.Response(200, content=bad_repeater)),
        )

    bad_cf = f"""
    <html><head><meta charset="UTF-8"></head><body><table id="{CROWDFUNDING_TABLE_ID}"><tr>
      <td data-th="Denominación Social"><a href="https://evil.example/cf">BAD CF</a></td>
    </tr></table></body></html>
    """.encode()
    with pytest.raises(InvalidDocumentUrl, match="must use HTTPS on cnmv.es"):
        fetch_entities(
            EntityRegistry.crowdfunding,
            transport=httpx.MockTransport(lambda req: httpx.Response(200, content=bad_cf)),
        )

    bad_roft = b"""
    <html><body><ul class="listatextos">
      <li><a href="http://evil.example/roft">BAD ROFT</a></li>
    </ul></body></html>
    """
    with pytest.raises(InvalidDocumentUrl, match="must use HTTPS on cnmv.es"):
        fetch_entities(
            EntityRegistry.roft,
            transport=httpx.MockTransport(lambda req: httpx.Response(200, content=bad_roft)),
        )


def test_compliance_cache_roundtrip_and_bounds(tmp_path) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, content=FOREIGN_WARNING_P0)

    first = search_warnings(
        "crypto",
        source=WarningSource.foreign,
        cache_mode=CacheMode.auto,
        cache_dir=tmp_path,
        transport=httpx.MockTransport(handler),
    )
    assert calls == 1

    # Cache-only succeeds without calling network handler.
    def fail_handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("network must not be called in cache=only mode")

    second = search_warnings(
        "crypto",
        source=WarningSource.foreign,
        cache_mode=CacheMode.only,
        cache_dir=tmp_path,
        transport=httpx.MockTransport(fail_handler),
    )
    assert second == first

    with pytest.raises(ValueError, match="max_pages"):
        search_warnings(max_pages=0)
    with pytest.raises(ValueError, match="latest"):
        fetch_sanctions(latest=0)
    with pytest.raises(ValueError, match="max_pages"):
        fetch_entities(EntityRegistry.esi, max_pages=0)
