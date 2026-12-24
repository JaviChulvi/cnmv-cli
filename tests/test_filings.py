import ssl
from datetime import date

import httpx
import pytest

from cnmv_cli.filings import (
    MalformedPageError,
    UpstreamError,
    fetch_filings,
    filter_filings,
    parse_filings,
)

PAGE_URL = (
    "https://www.cnmv.es/portal/consultas/ifa/listadoifa?id=0&lang=es&nif=A-12345678"
)

HTML = """
<html><head><meta charset="UTF-8"></head><body>
  <table id="ctl00_ContentPrincipal_gridInformes">
    <thead><tr><th>headings are deliberately ignored</th></tr></thead>
    <tbody>
      <tr>
        <td data-th="Nº Registro Oficial"> 20915 </td>
        <td data-th="Fecha Estados Financieros"> 31/12/2025 </td>
        <td data-th="Fecha de publicación (1)"> 26/02/2026 </td>
        <td data-th="Nombre del auditor"> KPMG AUDITORES, S.L. </td>
        <td data-th="Tipo">
          <a href="/docs/individual.xhtml">Individual</a> /<br/>
          <a href="https://www.cnmv.es/docs/consolidated.xhtml">Consolidada</a>
        </td>
        <td data-th="Fichero ZIP/Xbri (2)"><a href="/docs/report.zip"><img/></a></td>
        <td data-th="Opinión del auditor (5)">Favorable /<br/> Favorable</td>
        <td data-th="Párrafo de énfasis (5)"> - /<br/> Incertidumbre material </td>
        <td data-th="Observaciones"> Presentación sustitutiva </td>
      </tr>
      <tr class="FilasAlternas">
        <td data-th="Nº Registro Oficial"> 20496 </td>
        <td data-th="Fecha Estados Financieros"> 31/12/2024 </td>
        <td data-th="Fecha de publicación (1)"> 28/02/2025 </td>
        <td data-th="Nombre del auditor"> Otro auditor </td>
        <td data-th="Tipo"><a href="/docs/only.xhtml">Individual</a></td>
        <td data-th="Fichero ZIP/Xbri (2)"></td>
        <td data-th="Opinión del auditor (5)"> - </td>
        <td data-th="Párrafo de énfasis (5)"></td>
        <td data-th="Observaciones"></td>
      </tr>
    </tbody>
  </table>
</body></html>
""".encode()


def test_parse_filings_extracts_metadata_and_document_roles() -> None:
    filings = parse_filings(HTML, PAGE_URL)

    assert filings == [
        {
            "registration_number": "20915",
            "period_end": "31/12/2025",
            "publication_date": "26/02/2026",
            "auditor": "KPMG AUDITORES, S.L.",
            "audit_opinion": "Favorable / Favorable",
            "emphasis": "- / Incertidumbre material",
            "observations": "Presentación sustitutiva",
            "documents": [
                {
                    "role": "individual_xhtml",
                    "url": "https://www.cnmv.es/docs/individual.xhtml",
                },
                {
                    "role": "consolidated_xhtml",
                    "url": "https://www.cnmv.es/docs/consolidated.xhtml",
                },
                {
                    "role": "consolidated_zip",
                    "url": "https://www.cnmv.es/docs/report.zip",
                },
            ],
            "audit_flags": {
                "has_salvedades": False,
                "has_emphasis": True,
                "auditor_changed": True,
            },
        },
        {
            "registration_number": "20496",
            "period_end": "31/12/2024",
            "publication_date": "28/02/2025",
            "auditor": "Otro auditor",
            "documents": [
                {
                    "role": "individual_xhtml",
                    "url": "https://www.cnmv.es/docs/only.xhtml",
                }
            ],
            "audit_flags": {
                "has_salvedades": False,
                "has_emphasis": False,
                "auditor_changed": None,
            },
        },
    ]


def test_parse_filings_audit_flags_real_cnmv_values_and_edge_cases() -> None:
    # Unsorted rows, blank auditor period, same-day tie-break by registration_number,
    # and negative emphasis placeholders ("N/A", "No aplica", "Sin énfasis", "--").
    sample = """
    <html><head><meta charset="UTF-8"></head><body><table id="ctl00_ContentPrincipal_gridInformes">
      <tr>
        <td data-th="Nº Registro Oficial">10</td>
        <td data-th="Fecha Estados Financieros">31/12/2025</td>
        <td data-th="Fecha de publicación (1)">26/02/2026</td>
        <td data-th="Nombre del auditor">KPMG AUDITORES,S.L.</td>
        <td data-th="Opinión del auditor (5)">Favorable / Favorable</td>
        <td data-th="Párrafo de énfasis (5)">N/A</td>
      </tr>
      <tr>
        <td data-th="Nº Registro Oficial">8</td>
        <td data-th="Fecha Estados Financieros">31/12/2024</td>
        <td data-th="Fecha de publicación (1)">28/02/2025</td>
        <td data-th="Nombre del auditor"></td>
        <td data-th="Opinión del auditor (5)">Sin salvedades</td>
        <td data-th="Párrafo de énfasis (5)">No aplica</td>
      </tr>
      <tr>
        <td data-th="Nº Registro Oficial">5</td>
        <td data-th="Fecha Estados Financieros">31/12/2023</td>
        <td data-th="Fecha de publicación (1)">01/03/2024</td>
        <td data-th="Nombre del auditor">DELOITTE AUDITORES, S.L.</td>
        <td data-th="Opinión del auditor (5)">Limpia / Salvedades</td>
        <td data-th="Párrafo de énfasis (5)">Sin énfasis / --</td>
      </tr>
      <tr>
        <td data-th="Nº Registro Oficial">6</td>
        <td data-th="Fecha Estados Financieros">31/12/2023</td>
        <td data-th="Fecha de publicación (1)">01/03/2024</td>
        <td data-th="Nombre del auditor">KPMG AUDITORES, S.L.</td>
        <td data-th="Opinión del auditor (5)">Limpia / Excepción por uniformidad</td>
        <td data-th="Párrafo de énfasis (5)">Sí / -</td>
      </tr>
      <tr>
        <td data-th="Nº Registro Oficial">1</td>
        <td data-th="Fecha Estados Financieros">31/12/2022</td>
        <td data-th="Fecha de publicación (1)">01/03/2023</td>
        <td data-th="Nombre del auditor">DELOITTE AUDITORES, S.L.</td>
        <td data-th="Opinión del auditor (5)">/</td>
        <td data-th="Párrafo de énfasis (5)">- / -</td>
      </tr>
    </table></body></html>
    """.encode()

    filings = parse_filings(sample, PAGE_URL)
    by_reg = {f["registration_number"]: f["audit_flags"] for f in filings}
    # 2022 is oldest -> None.
    assert by_reg["1"] == {
        "has_salvedades": False,
        "has_emphasis": False,
        "auditor_changed": None,
    }
    # 2023 reg 5 (DELOITTE) vs 2022 (DELOITTE) -> False; reg 6 (KPMG, higher reg wins 2023) -> True.
    assert by_reg["5"] == {
        "has_salvedades": True,
        "has_emphasis": False,
        "auditor_changed": False,
    }
    assert by_reg["6"] == {
        "has_salvedades": True,
        "has_emphasis": True,
        "auditor_changed": True,
    }
    # 2024 has blank auditor -> None (and skipped as prior period auditor).
    assert by_reg["8"] == {
        "has_salvedades": False,
        "has_emphasis": False,
        "auditor_changed": None,
    }
    # 2025 (KPMG) compares against 2023's winning filing (reg 6, KPMG) -> False.
    assert by_reg["10"] == {
        "has_salvedades": False,
        "has_emphasis": False,
        "auditor_changed": False,
    }


def test_filter_filings_applies_year_since_role_qualified_and_latest() -> None:
    filings = [
        {
            "registration_number": "1",
            "period_end": "31/12/2023",
            "publication_date": "01/03/2024",
            "auditor": "A",
            "documents": [{"role": "consolidated_xhtml", "url": "https://www.cnmv.es/1"}],
            "audit_flags": {"has_salvedades": True, "has_emphasis": False, "auditor_changed": None},
        },
        {
            "registration_number": "3",
            "period_end": "31/12/2025",
            "publication_date": "26/02/2026",
            "auditor": "A",
            "documents": [{"role": "consolidated_xhtml", "url": "https://www.cnmv.es/3"}],
            "audit_flags": {"has_salvedades": False, "has_emphasis": False, "auditor_changed": False},
        },
        {
            "registration_number": "2",
            "period_end": "31/12/2024",
            "publication_date": "28/02/2025",
            "auditor": "A",
            "documents": [{"role": "individual_xhtml", "url": "https://www.cnmv.es/2"}],
            "audit_flags": {"has_salvedades": True, "has_emphasis": False, "auditor_changed": False},
        },
    ]

    assert [f["registration_number"] for f in filter_filings(filings, year=2024)] == ["2"]
    assert [
        f["registration_number"] for f in filter_filings(filings, since=date(2024, 1, 1))
    ] == ["3", "2"]
    assert [
        f["registration_number"]
        for f in filter_filings(filings, role="consolidated_xhtml")
    ] == ["1", "3"]
    assert [
        f["registration_number"] for f in filter_filings(filings, only_qualified=True)
    ] == ["1", "2"]
    assert [
        f["registration_number"]
        for f in filter_filings(filings, role="consolidated_xhtml", latest=1)
    ] == ["3"]
    assert [
        f["registration_number"] for f in filter_filings(filings, latest=2)
    ] == ["3", "2"]

    for bad_latest in (0, -1):
        with pytest.raises(ValueError, match="latest must be >= 1"):
            filter_filings(filings, latest=bad_latest)


@pytest.mark.parametrize(
    ("emphasis", "expected"),
    [
        ("Sin énfasis / Sí", True),
        ("Sí / Sin énfasis", True),
        ("N/A / No", False),
        ("No / N/A", False),
        ("N/A / Sí", True),
        ("Sí / N/A", True),
        ("N/A / -", False),
        ("No aplica / Sin párrafo de énfasis", False),
    ],
)
def test_has_emphasis_mixed_values(emphasis: str, expected: bool) -> None:
    from cnmv_cli.filings import _has_emphasis

    assert _has_emphasis(emphasis) is expected


@pytest.mark.parametrize(
    "html",
    [
        b"<html><body><p>maintenance</p></body></html>",
        (
            b'<table id="ctl00_ContentPrincipal_gridInformes"><tr>'
            b'<td data-th="N\xc2\xba Registro Oficial">1</td></tr></table>'
        ),
    ],
)
def test_parse_filings_rejects_missing_table_or_required_cells(html: bytes) -> None:
    with pytest.raises(MalformedPageError):
        parse_filings(html, PAGE_URL)


def test_parse_filings_ignores_non_filing_table_rows() -> None:
    html_with_pagination = HTML.replace(
        b"</table>",
        b'<tr><td colspan="11"><span class="pagination">2</span></td></tr></table>',
    )

    filings = parse_filings(html_with_pagination, PAGE_URL)

    assert len(filings) == 2


def test_fetch_filings_literal_success_makes_one_request() -> None:
    requested_nifs: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_nifs.append(request.url.params["nif"])
        return httpx.Response(200, content=HTML)

    filings = fetch_filings("a12345678", transport=httpx.MockTransport(handler))

    assert len(filings) == 2
    assert requested_nifs == ["a12345678"]


@pytest.mark.parametrize(
    ("nif", "expected_requests"),
    [
        ("A12345678", ["A12345678", "A-12345678"]),
        ("A-12345678", ["A-12345678", "A12345678"]),
        ("a12345678", ["a12345678", "A-12345678"]),
        ("a-12345678", ["a-12345678", "A12345678"]),
    ],
)
def test_fetch_filings_retries_alternate_a_format_when_table_is_missing(
    nif: str, expected_requests: list[str]
) -> None:
    requested_nifs: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_nifs.append(request.url.params["nif"])
        content = HTML if len(requested_nifs) == 2 else b"<html><body></body></html>"
        return httpx.Response(200, content=content)

    filings = fetch_filings(nif, transport=httpx.MockTransport(handler))

    assert len(filings) == 2
    assert requested_nifs == expected_requests


def test_fetch_filings_leaves_non_a_prefixes_unchanged() -> None:
    requested_urls: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(request.url)
        return httpx.Response(200, content=HTML)

    fetch_filings("B12345678", transport=httpx.MockTransport(handler))

    assert requested_urls == [
        httpx.URL(
            "https://www.cnmv.es/portal/consultas/ifa/listadoifa?id=0&lang=es&nif=B12345678"
        )
    ]


@pytest.mark.parametrize("failure", ["status", "connection", "timeout"])
def test_fetch_filings_does_not_retry_upstream_failures(failure: str) -> None:
    requested_nifs: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_nifs.append(request.url.params["nif"])
        if failure == "connection":
            raise httpx.ConnectError("offline", request=request)
        if failure == "timeout":
            raise httpx.ReadTimeout("", request=request)
        return httpx.Response(503, request=request)

    with pytest.raises(
        UpstreamError, match="CNMV request failed: \\[retryable\\]"
    ) as error:
        fetch_filings("A12345678", transport=httpx.MockTransport(handler))

    assert requested_nifs == ["A12345678"]
    assert (
        "https://www.cnmv.es/portal/consultas/ifa/listadoifa?id=0&lang=es&nif=A12345678"
        in str(error.value)
    )
    if failure == "timeout":
        assert "ReadTimeout" in str(error.value)


@pytest.mark.parametrize(
    "status", [400, 401, 403, 404, 408, 429, 500, 501, 502, 503, 504]
)
def test_request_error_classifies_http_status(status: int) -> None:
    response = httpx.Response(status, request=httpx.Request("GET", PAGE_URL))
    error = httpx.HTTPStatusError(
        "HTTP failure", request=response.request, response=response
    )
    message = str(UpstreamError.from_request(error, PAGE_URL))
    assert ("[retryable]" in message) == (status in {408, 429, 500, 502, 503, 504})
    assert "HTTPStatusError" in message
    assert PAGE_URL in message


def test_request_error_does_not_retry_certificate_failures() -> None:
    certificate_error = ssl.SSLCertVerificationError("certificate verify failed")
    httpx_error = httpx.ConnectError("certificate verify failed")
    httpx_error.__cause__ = certificate_error
    assert "[retryable]" not in str(UpstreamError.from_request(httpx_error, PAGE_URL))


def test_fetch_filings_does_not_retry_other_malformed_pages() -> None:
    requested_nifs: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_nifs.append(request.url.params["nif"])
        return httpx.Response(
            200,
            content=(
                b'<table id="ctl00_ContentPrincipal_gridInformes">'
                b'<tr><td data-th="unexpected">value</td></tr></table>'
            ),
        )

    with pytest.raises(
        MalformedPageError, match="filing row is missing required cells"
    ):
        fetch_filings("A12345678", transport=httpx.MockTransport(handler))

    assert requested_nifs == ["A12345678"]


def test_fetch_filings_reports_both_a_formats_missing_table() -> None:
    requested_nifs: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_nifs.append(request.url.params["nif"])
        return httpx.Response(200, content=b"<html><body></body></html>")

    with pytest.raises(
        MalformedPageError,
        match=(
            r"CNMV page is missing the ctl00_ContentPrincipal_gridInformes table "
            r"for NIF representations: A12345678, A-12345678"
        ),
    ):
        fetch_filings("A12345678", transport=httpx.MockTransport(handler))

    assert requested_nifs == ["A12345678", "A-12345678"]
