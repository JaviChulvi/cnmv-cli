import httpx
import pytest

from cnmv_cli._html import MalformedPageError
from cnmv_cli._http import InvalidDocumentUrl
from cnmv_cli.ownership import _resolve_subpage_url, fetch_ownership

QS = "{8d508a6b-ada8-4e0b-bb0f-fdddbe310fa6}"

INDEX_HTML = f"""
<html><head><meta charset="UTF-8"></head><body>
  <section id="maincontent">
    <ul id="ctl00_ContentPrincipal_listaEnlaces" class="relenlaces">
      <li><a href="Notificaciones-Participaciones.aspx?qS={QS}">Shareholders</a></li>
      <li><a href="SociedadesParticipa.aspx?qS={QS}">Holdings</a></li>
      <li><a href="Autocartera.aspx?qS={QS}">Treasury</a></li>
      <li><a href="../HR/HSPactosParasociales.aspx?qS={QS}">Pacts</a></li>
    </ul>
  </section>
</body></html>
""".encode()

INDEX_NO_PACTS_HTML = f"""
<html><head><meta charset="UTF-8"></head><body>
  <section id="maincontent">
    <ul id="ctl00_ContentPrincipal_listaEnlaces" class="relenlaces">
      <li><a href="Notificaciones-Participaciones.aspx?qS={QS}">Shareholders</a></li>
      <li><a href="Autocartera.aspx?qS={QS}">Treasury</a></li>
    </ul>
  </section>
</body></html>
""".encode()

INDEX_EMPTY_HTML = b"""
<html><head><meta charset="UTF-8"></head><body>
  <section id="maincontent">
    <p id="ctl00_ContentPrincipal_titulo_wuc_p2"></p>
    <p>No hay datos para mostrar</p>
  </section>
</body></html>
"""

SHAREHOLDERS_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="ctl00_ContentPrincipal_gridAccionistasSignificativos">
    <tr><td></td></tr>
    <tr><th>Denominación</th></tr>
    <tr>
      <td data-th="Denominación">BLACKROCK INC.</td>
      <td data-th="% Total (A)">3,152</td>
      <td data-th="% Directo">0,000</td>
      <td data-th="% Indirecto">3,152</td>
      <td data-th="%  (B)">0,707</td>
      <td data-th="(A+B)">3,859</td>
      <td data-th="F.Registro Entrada CNMV">
        <a href="https://www.cnmv.es/webservices/verdocumento/ver?e=sh1">07/08/2026</a>
      </td>
      <td data-th="Información adicional">Nota relevante</td>
      <td data-th="Detalle/anulaciones">
        <a href="NotificacionesAnteriores.aspx?qS={hist1}"></a>
      </td>
    </tr>
    <tr>
      <td data-th="Denominación">TUSSEN DE GRACHTEN BV</td>
      <td data-th="% Total (A)">29,021</td>
      <td data-th="% Directo">29,021</td>
      <td data-th="% Indirecto">0,000</td>
      <td data-th="%  (B)">0,000</td>
      <td data-th="(A+B)">29,021</td>
      <td data-th="F.Registro Entrada CNMV">
        <a href="/webservices/verdocumento/ver?e=sh2">10/04/2019</a>
      </td>
      <td data-th="Información adicional">-</td>
      <td data-th="Detalle/anulaciones"><a href="   "></a></td>
    </tr>
  </table>
</body></html>
""".encode()

TREASURY_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="ctl00_ContentPrincipal_gridConsejerosA">
    <tr>
      <td data-th="% Directo">3,012</td>
      <td data-th="% Indirecto">0,000</td>
      <td data-th="% Total">3,012</td>
      <td data-th="F.Registro Entrada CNMV">
        <a href="https://www.cnmv.es/webservices/verdocumento/ver?e=ac1">10/08/2026</a>
      </td>
      <td data-th="Histórico de notificaciones">
        <a href="NotificacionesAnterioresAC.aspx?qS={ac-hist}"></a>
      </td>
    </tr>
  </table>
</body></html>
""".encode()

HOLDINGS_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="ctl00_ContentPrincipal_gridSociedades">
    <tr>
      <td data-th="Sociedad Participada">CORPORACION ACCIONA ENERGIAS RENOVABLES, S.A.</td>
      <td data-th="% derechos de voto atribuidos a las acciones">91,108</td>
      <td data-th="% derechos de voto a través de instrumentos financieros">0,000</td>
      <td data-th="Total %">91,108</td>
      <td data-th="F. Registro entrada CNMV">06/11/2025</td>
    </tr>
  </table>
</body></html>
""".encode()

HOLDINGS_EMPTY_HTML = b"""
<html><head><meta charset="UTF-8"></head><body>
  <section id="maincontent">
    <div id="ctl00_ContentPrincipal_divAviso" class="msgAviso">
      No tiene participaciones en ninguna sociedad cotizada
    </div>
  </section>
</body></html>
"""

PACTS_PAGE1_HTML = f"""
<html><head><meta charset="UTF-8"></head><body>
  <table id="ctl00_ContentPrincipal_grid">
    <tr>
      <td data-th="Fecha de registro">
        <a href="https://www.cnmv.es/webservices/verdocumento/ver?e=p1">18/10/2007</a>
      </td>
      <td data-th="Número de registro">84957</td>
      <td data-th="Descripción">Pacto antiguo 1</td>
    </tr>
    <tr>
      <td data-th="Fecha de registro">
        <a href="https://www.cnmv.es/webservices/verdocumento/ver?e=p2">10/01/2025</a>
      </td>
      <td data-th="Número de registro">32101</td>
      <td data-th="Descripción">Pacto reciente</td>
    </tr>
  </table>
  <ul class="pagination">
    <li><a href="javascript:void(0)">Siguiente</a></li>
    <li><a href="?qS={QS}&page=2" title="Siguiente">2</a></li>
  </ul>
</body></html>
""".encode()

PACTS_PAGE2_HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="ctl00_ContentPrincipal_grid">
    <tr>
      <td data-th="Fecha de registro">
        <a href="https://www.cnmv.es/webservices/verdocumento/ver?e=p3">18/10/2007</a>
      </td>
      <td data-th="Número de registro">84965</td>
      <td data-th="Descripción">Pacto antiguo 2</td>
    </tr>
  </table>
</body></html>
""".encode()


def _make_router(routes: dict[str, bytes]) -> tuple[httpx.MockTransport, list[str]]:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen.append(url)
        for key, body in routes.items():
            if key in url:
                return httpx.Response(200, content=body)
        return httpx.Response(404, request=request)

    return httpx.MockTransport(handler), seen


def test_fetch_ownership_parses_all_four_registers_and_preserves_qs_token() -> None:
    transport, seen = _make_router(
        {
            "ps_ac_ini": INDEX_HTML,
            "Notificaciones-Participaciones": SHAREHOLDERS_HTML,
            "Autocartera": TREASURY_HTML,
            "SociedadesParticipa": HOLDINGS_HTML,
            "page=2": PACTS_PAGE2_HTML,
            "HSPactosParasociales": PACTS_PAGE1_HTML,
        }
    )

    shareholders = fetch_ownership("shareholders", "A08001851", transport=transport)
    assert shareholders == [
        {
            "holder": "BLACKROCK INC.",
            "voting_rights_shares_pct": "3,152",
            "direct_pct": "0,000",
            "indirect_pct": "3,152",
            "financial_instruments_pct": "0,707",
            "total_pct": "3,859",
            "filing_date": "07/08/2026",
            "additional_info": "Nota relevante",
            "document_url": "https://www.cnmv.es/webservices/verdocumento/ver?e=sh1",
            "history_url": "https://www.cnmv.es/Portal/Consultas/derechosvoto/NotificacionesAnteriores.aspx?qS={hist1}",
        },
        {
            "holder": "TUSSEN DE GRACHTEN BV",
            "voting_rights_shares_pct": "29,021",
            "direct_pct": "29,021",
            "indirect_pct": "0,000",
            "financial_instruments_pct": "0,000",
            "total_pct": "29,021",
            "filing_date": "10/04/2019",
            "document_url": "https://www.cnmv.es/webservices/verdocumento/ver?e=sh2",
        },
    ]

    treasury = fetch_ownership("treasury", "A08001851", transport=transport)
    assert treasury == [
        {
            "direct_pct": "3,012",
            "indirect_pct": "0,000",
            "total_pct": "3,012",
            "filing_date": "10/08/2026",
            "document_url": "https://www.cnmv.es/webservices/verdocumento/ver?e=ac1",
            "history_url": "https://www.cnmv.es/Portal/Consultas/derechosvoto/NotificacionesAnterioresAC.aspx?qS={ac-hist}",
        }
    ]

    holdings = fetch_ownership("holdings", "A08001851", transport=transport)
    assert holdings == [
        {
            "company": "CORPORACION ACCIONA ENERGIAS RENOVABLES, S.A.",
            "voting_rights_shares_pct": "91,108",
            "financial_instruments_pct": "0,000",
            "total_pct": "91,108",
            "filing_date": "06/11/2025",
        }
    ]

    pacts = fetch_ownership("pacts", "A08001851", latest=2, transport=transport)
    assert [p["registration_number"] for p in pacts] == ["32101", "84965"]
    assert pacts[0]["document_url"] == "https://www.cnmv.es/webservices/verdocumento/ver?e=p2"

    subpage_requests = [u for u in seen if "ps_ac_ini" not in u]
    assert len(subpage_requests) == 5
    assert all(httpx.URL(url).params.get("qS") == QS for url in subpage_requests)


def test_resolve_retries_nif_variant_and_handles_missing_subtab_or_empty_pages() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requested.append(url)
        if "nif=A15075062" in url:
            return httpx.Response(200, content=INDEX_EMPTY_HTML)
        if "nif=A-15075062" in url:
            return httpx.Response(200, content=INDEX_NO_PACTS_HTML)
        return httpx.Response(200, content=INDEX_EMPTY_HTML)

    transport = httpx.MockTransport(handler)
    assert fetch_ownership("pacts", "A15075062", transport=transport) == []
    assert [u.split("nif=")[-1] for u in requested] == ["A15075062", "A-15075062"]

    all_empty = httpx.MockTransport(lambda req: httpx.Response(200, content=INDEX_EMPTY_HTML))
    assert fetch_ownership("shareholders", "A12345678", transport=all_empty) == []

    empty_holdings_transport, _ = _make_router(
        {"ps_ac_ini": INDEX_HTML, "SociedadesParticipa": HOLDINGS_EMPTY_HTML}
    )
    assert fetch_ownership("holdings", "A08001851", transport=empty_holdings_transport) == []


def test_pagination_raises_on_max_pages_exceeded_direct_cycle_and_redirect_cycle() -> None:
    normal_transport, _ = _make_router(
        {"ps_ac_ini": INDEX_HTML, "page=2": PACTS_PAGE2_HTML, "HSPactosParasociales": PACTS_PAGE1_HTML}
    )
    with pytest.raises(MalformedPageError, match="exceeded max_pages=1"):
        fetch_ownership("pacts", "A08001851", max_pages=1, transport=normal_transport)

    cycle_page2 = PACTS_PAGE2_HTML.replace(
        b"</table>",
        f'</table><a rel="next" href="HSPactosParasociales.aspx?qS={QS}">Next</a>'.encode(),
    )
    cycle_transport, _ = _make_router(
        {"ps_ac_ini": INDEX_HTML, "page=2": cycle_page2, "HSPactosParasociales": PACTS_PAGE1_HTML}
    )
    with pytest.raises(MalformedPageError, match="pagination cycle"):
        fetch_ownership("pacts", "A08001851", max_pages=5, transport=cycle_transport)

    first_pacts_url: list[str] = []

    def redirect_cycle_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "ps_ac_ini" in url:
            return httpx.Response(200, content=INDEX_HTML)
        if "page=2" in url:
            return httpx.Response(302, headers={"Location": first_pacts_url[0]})
        if not first_pacts_url:
            first_pacts_url.append(url)
            return httpx.Response(200, content=PACTS_PAGE1_HTML)
        return httpx.Response(200, content=b"<html><body>broken</body></html>")

    with pytest.raises(MalformedPageError, match="pagination cycle"):
        fetch_ownership(
            "pacts",
            "A08001851",
            max_pages=5,
            transport=httpx.MockTransport(redirect_cycle_handler),
        )


def test_unsupported_script_pagination_raises_while_disabled_pager_terminates() -> None:
    postback_page = PACTS_PAGE2_HTML.replace(
        b"</table>",
        b'</table><ul class="pagination"><li><a href="javascript:__doPostBack(\'grid\',\'Page$2\')">Siguiente</a></li></ul>',
    )
    postback_transport, _ = _make_router(
        {"ps_ac_ini": INDEX_HTML, "HSPactosParasociales": postback_page}
    )
    with pytest.raises(MalformedPageError, match="unsupported script pagination"):
        fetch_ownership("pacts", "A08001851", transport=postback_transport)

    disabled_page = PACTS_PAGE2_HTML.replace(
        b"</table>",
        b'</table><ul class="pagination"><li class="disabled"><a href="javascript:void(0)">Siguiente</a></li></ul>',
    )
    disabled_transport, _ = _make_router(
        {"ps_ac_ini": INDEX_HTML, "HSPactosParasociales": disabled_page}
    )
    assert len(fetch_ownership("pacts", "A08001851", transport=disabled_transport)) == 1

    inline_disabled_page = PACTS_PAGE2_HTML.replace(
        b"</table>",
        b'<tr><td colspan="3"><a href="#" aria-disabled="true">Siguiente</a></td></tr></table>',
    )
    inline_disabled_transport, _ = _make_router(
        {"ps_ac_ini": INDEX_HTML, "HSPactosParasociales": inline_disabled_page}
    )
    assert len(fetch_ownership("pacts", "A08001851", transport=inline_disabled_transport)) == 1

    nested_gridview_p1 = PACTS_PAGE2_HTML.replace(
        b"</table>",
        (
            b'<tr class="paginador"><td colspan="3"><table><tr>'
            b'<td><span>1</span></td><td><a href="?qS=' + QS.encode() + b'&page=2"><span>2</span></a></td>'
            b'<td><a href="javascript:void(0)">Siguiente</a></td>'
            b"</tr></table></td></tr></table>"
        ),
    )
    nested_gridview_p2 = PACTS_PAGE2_HTML.replace(b"84965", b"84966").replace(
        b"</table>",
        (
            b'<tr class="paginador"><td colspan="3"><table><tr>'
            b'<td><a href="?qS=' + QS.encode() + b'&page=1">1</a></td><td><span>2</span></td>'
            b"</tr></table></td></tr></table>"
        ),
    )
    nested_pager_transport, _ = _make_router(
        {
            "ps_ac_ini": INDEX_HTML,
            "page=2": nested_gridview_p2,
            "HSPactosParasociales": nested_gridview_p1,
        }
    )
    nested_rows = fetch_ownership("pacts", "A08001851", transport=nested_pager_transport)
    assert [row["registration_number"] for row in nested_rows] == ["84965", "84966"]

    nested_js_pager = PACTS_PAGE2_HTML.replace(
        b"</table>",
        (
            b'<tr class="paginador"><td colspan="3"><table><tr>'
            b"<td><span>1</span></td>"
            b"<td><a href=\"javascript:__doPostBack('grid','Page$2')\">2</a></td>"
            b"</tr></table></td></tr></table>"
        ),
    )
    nested_js_transport, _ = _make_router(
        {"ps_ac_ini": INDEX_HTML, "HSPactosParasociales": nested_js_pager}
    )
    with pytest.raises(MalformedPageError, match="unsupported script pagination"):
        fetch_ownership("pacts", "A08001851", transport=nested_js_transport)


def test_fragment_only_href_is_ignored_in_link_cells() -> None:
    fragment_html = TREASURY_HTML.replace(
        b'https://www.cnmv.es/webservices/verdocumento/ver?e=ac1', b"#"
    ).replace(b"NotificacionesAnterioresAC.aspx?qS={ac-hist}", b"#top")
    transport, _ = _make_router({"ps_ac_ini": INDEX_HTML, "Autocartera": fragment_html})
    rows = fetch_ownership("treasury", "A08001851", transport=transport)
    assert len(rows) == 1
    assert "document_url" not in rows[0]
    assert "history_url" not in rows[0]


@pytest.mark.parametrize(
    "body",
    [
        b"<html><body><p>maintenance</p></body></html>",
        b"<html><body><section id='maincontent'><p>Error inesperado</p></section></body></html>",
        b"<html><body><section id='maincontent'><p>No dispone de permisos para acceder a esta pagina.</p></section></body></html>",
        b"<html><body><section id='maincontent'><p>No existen permisos suficientes.</p></section></body></html>",
        b"<ul id='ctl00_ContentPrincipal_listaEnlaces'></ul>",
        b"<ul id='ctl00_ContentPrincipal_listaEnlaces'><li><a href='/other/page.aspx'>Other</a></li></ul>",
        b"<ul id='ctl00_ContentPrincipal_listaEnlaces'></ul><ul id='ctl00_ContentPrincipal_listaEnlaces'></ul>",
    ],
)
def test_malformed_index_page_raises(body: bytes) -> None:
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=body))
    with pytest.raises(MalformedPageError):
        _resolve_subpage_url("A08001851", "Autocartera.aspx", transport=transport)


@pytest.mark.parametrize(
    "subpage_body",
    [
        b"<html><body><p>maintenance</p></body></html>",
        b"<html><body><section id='maincontent'><p>Error 500</p></section></body></html>",
        b"<html><body><section id='maincontent'><p>No dispone de permisos para acceder a esta pagina.</p></section></body></html>",
        b"<table id='ctl00_ContentPrincipal_gridConsejerosA'><tr><td data-th='% Total'>1</td></tr></table>",
        b"<table id='ctl00_ContentPrincipal_gridConsejerosA'><tr><td>3,012</td><td>0,000</td><td>3,012</td></tr></table>",
        TREASURY_HTML.replace(b"</table>", b"<tr><td>broken</td><td>row</td></tr></table>"),
        TREASURY_HTML + TREASURY_HTML,
    ],
)
def test_malformed_subpage_raises(subpage_body: bytes) -> None:
    transport, _ = _make_router({"ps_ac_ini": INDEX_HTML, "Autocartera": subpage_body})
    with pytest.raises(MalformedPageError):
        fetch_ownership("treasury", "A08001851", transport=transport)


@pytest.mark.parametrize(
    "bad_date", [b"31/02/2026", b"2026-08-10", b"10/08/26", b"1/2/2026", b"0010/08/2026", b""]
)
def test_latest_rejects_malformed_dates(bad_date: bytes) -> None:
    bad_html = TREASURY_HTML.replace(b"10/08/2026", bad_date)
    transport, _ = _make_router({"ps_ac_ini": INDEX_HTML, "Autocartera": bad_html})
    with pytest.raises(MalformedPageError, match="invalid filing_date"):
        fetch_ownership("treasury", "A08001851", latest=1, transport=transport)


@pytest.mark.parametrize(
    ("kind", "routes"),
    [
        (
            "treasury",
            {
                "ps_ac_ini": b'<ul id="ctl00_ContentPrincipal_listaEnlaces"><li><a href="https://evil.example/Autocartera.aspx?qS=1">Evil</a></li></ul>',
            },
        ),
        (
            "treasury",
            {
                "ps_ac_ini": INDEX_HTML,
                "Autocartera": TREASURY_HTML.replace(
                    b"https://www.cnmv.es/webservices", b"https://evil.example/webservices"
                ),
            },
        ),
        (
            "treasury",
            {
                "ps_ac_ini": INDEX_HTML,
                "Autocartera": TREASURY_HTML.replace(
                    b"NotificacionesAnterioresAC.aspx?qS={ac-hist}",
                    b"https://evil.example/history",
                ),
            },
        ),
        (
            "shareholders",
            {
                "ps_ac_ini": INDEX_HTML,
                "Notificaciones-Participaciones": SHAREHOLDERS_HTML.replace(
                    b"NotificacionesAnteriores.aspx?qS={hist1}",
                    b"http://www.cnmv.es/history",
                ),
            },
        ),
        (
            "pacts",
            {
                "ps_ac_ini": INDEX_HTML,
                "HSPactosParasociales": PACTS_PAGE1_HTML.replace(
                    f"?qS={QS}&page=2".encode(), b"http://www.cnmv.es/pacts?page=2"
                ),
            },
        ),
    ],
)
def test_rejects_off_origin_or_non_https_urls(kind: str, routes: dict[str, bytes]) -> None:
    transport, _ = _make_router(routes)
    with pytest.raises(InvalidDocumentUrl):
        fetch_ownership(kind, "A08001851", transport=transport)


def test_invalid_arguments_raise_value_error() -> None:
    with pytest.raises(ValueError, match="unknown ownership register"):
        fetch_ownership("unknown", "A08001851")
    with pytest.raises(ValueError, match=">= 1"):
        fetch_ownership("pacts", "A08001851", latest=0)
    with pytest.raises(ValueError, match=">= 1"):
        fetch_ownership("pacts", "A08001851", max_pages=0)
