from __future__ import annotations

import decimal
import hashlib
import io
import zipfile
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from cnmv_cli import xbrl

SAMPLE_IXBRL = """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"
      xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
      xmlns:ixt="http://www.xbrl.org/inlineXBRL/transformation/2022-02-16"
      xmlns:xbrli="http://www.xbrl.org/2003/instance"
      xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
      xmlns:iso4217="http://www.xbrl.org/2003/iso4217"
      xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
      xmlns:ifrs-full="https://xbrl.ifrs.org/taxonomy/2024-03-27/ifrs-full">
  <head><title>Sample ESEF</title></head>
  <body>
    <ix:header>
      <ix:resources>
        <xbrli:context id="c_dur">
          <xbrli:entity>
            <xbrli:identifier scheme="http://standards.iso.org/iso/17442">54930002KP75TLLLNO21</xbrli:identifier>
          </xbrli:entity>
          <xbrli:period>
            <xbrli:startDate>2025-01-01</xbrli:startDate>
            <xbrli:endDate>2025-12-31</xbrli:endDate>
          </xbrli:period>
        </xbrli:context>
        <xbrli:context id="c_inst_dim">
          <xbrli:entity>
            <xbrli:identifier scheme="http://standards.iso.org/iso/17442">54930002KP75TLLLNO21</xbrli:identifier>
            <xbrli:segment>
              <xbrldi:explicitMember dimension="ifrs-full:SegmentsAxis">ifrs-full:EnergyMember</xbrldi:explicitMember>
            </xbrli:segment>
          </xbrli:entity>
          <xbrli:period>
            <xbrli:instant>2025-12-31</xbrli:instant>
          </xbrli:period>
          <xbrli:scenario>
            <xbrldi:explicitMember dimension="ifrs-full:ComponentsOfEquityAxis">ifrs-full:IssuedCapitalMember</xbrldi:explicitMember>
          </xbrli:scenario>
        </xbrli:context>
        <xbrli:unit id="u_eur">
          <xbrli:measure>iso4217:EUR</xbrli:measure>
        </xbrli:unit>
        <xbrli:unit id="u_eps">
          <xbrli:divide>
            <xbrli:unitNumerator><xbrli:measure>iso4217:EUR</xbrli:measure></xbrli:unitNumerator>
            <xbrli:unitDenominator><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unitDenominator>
          </xbrli:divide>
        </xbrli:unit>
      </ix:resources>
    </ix:header>
    <div>
      <ix:nonFraction id="f_rev" name="ifrs-full:Revenue" contextRef="c_dur" unitRef="u_eur"
                      format="ixt:num-comma-decimal" scale="3" decimals="-3">12.403.296</ix:nonFraction>
      <ix:nonFraction id="f_loss" name="ifrs-full:ProfitLoss" contextRef="c_dur" unitRef="u_eur"
                      format="ixt:num-comma-decimal" scale="6" decimals="-6" sign="-">1.234,50</ix:nonFraction>
      <ix:nonFraction id="f_zero" name="ifrs-full:OtherExpense" contextRef="c_dur" unitRef="u_eur"
                      format="ixt:fixed-zero" scale="3" sign="-">—</ix:nonFraction>
      <ix:nonFraction id="f_eps" name="ifrs-full:BasicEarningsLossPerShare" contextRef="c_dur" unitRef="u_eps"
                      format="ixt:num-dot-decimal" decimals="2">1,234.50</ix:nonFraction>
      <ix:nonFraction id="f_plain" name="ifrs-full:Equity" contextRef="c_inst_dim" unitRef="u_eur"
                      scale="-2" decimals="2">5</ix:nonFraction>
      <ix:nonFraction id="f_nil" name="ifrs-full:Goodwill" contextRef="c_inst_dim" unitRef="u_eur"
                      xsi:nil="true">-</ix:nonFraction>
      <ix:nonNumeric id="b_note" name="ifrs-full:DisclosureOfRevenueExplanatory" contextRef="c_dur" continuedAt="cont1">
        <p>First part<ix:exclude>Page 1</ix:exclude></p>
      </ix:nonNumeric>
      <ix:continuation id="cont1" continuedAt="cont2"><p>Second part</p></ix:continuation>
      <ix:continuation id="cont2"><span>Third part</span></ix:continuation>
      <ix:nonNumeric id="b_cycle" name="ifrs-full:DisclosureOfRiskExplanatory" contextRef="c_dur" continuedAt="cyc1">
        Start
      </ix:nonNumeric>
      <ix:continuation id="cyc1" continuedAt="cyc2">Middle </ix:continuation>
      <ix:continuation id="cyc2" continuedAt="cyc1">LoopEnd</ix:continuation>
    </div>
  </body>
</html>
""".encode()


def _make_zip(entries: dict[str, bytes], *, symlink_names: set[str] | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            info = zipfile.ZipInfo(name)
            if symlink_names and name in symlink_names:
                info.external_attr = 0o120777 << 16
            zf.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


def test_extract_facts_numeric_formats_dimensions_units_and_continuations() -> None:
    facts = xbrl.extract_facts(SAMPLE_IXBRL)
    expected_sha = hashlib.sha256(SAMPLE_IXBRL).hexdigest()
    by_id = {f["element_id"]: f for f in facts}

    assert by_id["f_rev"] == {
        "kind": "numeric",
        "concept": "ifrs-full:Revenue",
        "context_id": "c_dur",
        "period": {"start_date": "2025-01-01", "end_date": "2025-12-31"},
        "dimensions": {},
        "element_id": "f_rev",
        "document_sha256": expected_sha,
        "unit": "iso4217:EUR",
        "raw_text": "12.403.296",
        "value": "12403296000",
        "decimals": "-3",
        "scale": 3,
    }
    assert by_id["f_loss"]["value"] == "-1234500000"
    assert by_id["f_zero"]["value"] == "0"
    assert by_id["f_eps"]["unit"] == "iso4217:EUR/xbrli:shares"
    assert by_id["f_eps"]["value"] == "1234.5"
    assert by_id["f_plain"]["value"] == "0.05"
    assert by_id["f_plain"]["period"] == {"instant": "2025-12-31"}
    assert by_id["f_plain"]["dimensions"] == {
        "ifrs-full:ComponentsOfEquityAxis": "ifrs-full:IssuedCapitalMember",
        "ifrs-full:SegmentsAxis": "ifrs-full:EnergyMember",
    }
    assert by_id["f_nil"]["value"] is None
    assert by_id["b_note"]["kind"] == "block"
    assert by_id["b_note"]["text"] == "First part Second part Third part"
    assert by_id["b_cycle"]["text"] == "Start Middle LoopEnd"
    for f in facts:
        if f["kind"] == "numeric" and f["value"] is not None:
            assert Decimal(str(f["value"])).is_finite()


def test_parse_decimal_exact_precision_independent_of_context() -> None:
    doc = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<html xmlns="http://www.w3.org/1999/xhtml" '
        b'xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" '
        b'xmlns:xbrli="http://www.xbrl.org/2003/instance">'
        b'<body><ix:header><ix:resources>'
        b'<xbrli:context id="c1"><xbrli:period><xbrli:forever/></xbrli:period></xbrli:context>'
        b'<xbrli:unit id="u1"><xbrli:measure>iso4217:EUR</xbrli:measure></xbrli:unit>'
        b'</ix:resources></ix:header>'
        b'<ix:nonFraction id="big" name="ext:Big" contextRef="c1" unitRef="u1">12345678901234567890123456789</ix:nonFraction>'
        b'<ix:nonFraction id="big_pos" name="ext:BigPos" contextRef="c1" unitRef="u1" scale="3" sign="-">12345678901234567890123456789</ix:nonFraction>'
        b'<ix:nonFraction id="big_neg" name="ext:BigNeg" contextRef="c1" unitRef="u1" scale="-4" sign="-">12345678901234567890123456789</ix:nonFraction>'
        b'</body></html>'
    )
    with decimal.localcontext() as ctx:
        ctx.prec = 3
        by_id = {f["element_id"]: f for f in xbrl.extract_facts(doc)}
    assert by_id["big"]["period"] == {"forever": True}
    assert by_id["big"]["value"] == "12345678901234567890123456789"
    assert by_id["big_pos"]["value"] == "-12345678901234567890123456789000"
    assert by_id["big_neg"]["value"] == "-1234567890123456789012345.6789"


def test_typed_dimensions_and_continuation_whitespace() -> None:
    doc = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<html xmlns="http://www.w3.org/1999/xhtml" '
        b'xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" '
        b'xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        b'xmlns:xbrldi="http://xbrl.org/2006/xbrldi" '
        b'xmlns:ext="https://example.com/ns">'
        b'<body><ix:header><ix:resources>'
        b'<xbrli:context id="t1"><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period>'
        b'<xbrli:scenario><xbrldi:typedMember dimension="ext:DomAxis"><ext:A k="1">1</ext:A><ext:B>2</ext:B></xbrldi:typedMember></xbrli:scenario></xbrli:context>'
        b'<xbrli:context id="t2"><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period>'
        b'<xbrli:scenario><xbrldi:typedMember dimension="ext:DomAxis"><ext:A k="2">12</ext:A></xbrldi:typedMember></xbrli:scenario></xbrli:context>'
        b'<xbrli:context id="t_lit"><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period>'
        b'<xbrli:scenario><xbrldi:typedMember dimension="ext:DomAxis"><ext:Code>&lt;{https://example.com/ns}B&gt;x&lt;/{https://example.com/ns}B&gt;</ext:Code></xbrldi:typedMember></xbrli:scenario></xbrli:context>'
        b'<xbrli:context id="t_child"><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period>'
        b'<xbrli:scenario><xbrldi:typedMember dimension="ext:DomAxis"><ext:Code><ext:B>x</ext:B></ext:Code></xbrldi:typedMember></xbrli:scenario></xbrli:context>'
        b'<xbrli:context id="t_cmt"><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period>'
        b'<xbrli:scenario><xbrldi:typedMember dimension="ext:DomAxis"><ext:Code>A<!-- note -->B</ext:Code></xbrldi:typedMember></xbrli:scenario></xbrli:context>'
        b'<xbrli:context id="t_ab"><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period>'
        b'<xbrli:scenario><xbrldi:typedMember dimension="ext:DomAxis"><ext:Code>AB</ext:Code></xbrldi:typedMember></xbrli:scenario></xbrli:context>'
        b'<xbrli:context id="t_a"><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period>'
        b'<xbrli:scenario><xbrldi:typedMember dimension="ext:DomAxis"><ext:Code>A</ext:Code></xbrldi:typedMember></xbrli:scenario></xbrli:context>'
        b'</ix:resources></ix:header>'
        b'<ix:nonNumeric id="w1" name="ext:Word" contextRef="t1" continuedAt="w1c">consoli</ix:nonNumeric>'
        b'<ix:continuation id="w1c">dated</ix:continuation>'
        b'<ix:nonNumeric id="w2" name="ext:Space" contextRef="t2" continuedAt="w2c">First </ix:nonNumeric>'
        b'<ix:continuation id="w2c">second</ix:continuation>'
        b'<ix:nonNumeric id="w3" name="ext:Para" contextRef="t2" continuedAt="w3c"><p>Alpha</p></ix:nonNumeric>'
        b'<ix:continuation id="w3c"><p>Beta</p></ix:continuation>'
        b'<ix:nonNumeric id="lit" name="ext:T" contextRef="t_lit">1</ix:nonNumeric>'
        b'<ix:nonNumeric id="child" name="ext:T" contextRef="t_child">2</ix:nonNumeric>'
        b'<ix:nonNumeric id="cmt" name="ext:T" contextRef="t_cmt">3</ix:nonNumeric>'
        b'<ix:nonNumeric id="ab" name="ext:T" contextRef="t_ab">4</ix:nonNumeric>'
        b'<ix:nonNumeric id="a" name="ext:T" contextRef="t_a">5</ix:nonNumeric>'
        b'</body></html>'
    )
    by_id = {f["element_id"]: f for f in xbrl.extract_facts(doc)}
    assert by_id["w1"]["dimensions"]["ext:DomAxis"] != by_id["w2"]["dimensions"]["ext:DomAxis"]
    assert by_id["lit"]["dimensions"]["ext:DomAxis"] != by_id["child"]["dimensions"]["ext:DomAxis"]
    assert by_id["cmt"]["dimensions"]["ext:DomAxis"] == by_id["ab"]["dimensions"]["ext:DomAxis"]
    assert by_id["cmt"]["dimensions"]["ext:DomAxis"] != by_id["a"]["dimensions"]["ext:DomAxis"]
    assert by_id["w1"]["text"] == "consolidated"
    assert by_id["w2"]["text"] == "First second"
    assert by_id["w3"]["text"] == "Alpha Beta"


def test_extract_facts_filters_kind_and_concept() -> None:
    only_rev = xbrl.extract_facts(SAMPLE_IXBRL, concept="revenue", kind="numeric")
    assert [f["element_id"] for f in only_rev] == ["f_rev"]
    only_blocks = xbrl.extract_facts(SAMPLE_IXBRL, kind="block")
    assert [f["element_id"] for f in only_blocks] == ["b_note", "b_cycle"]


@pytest.mark.parametrize("report_name", ["pkg/reports/54930002KP75TLLLNO21-2025-12-31-es.html", "pkg/reports/report.xhtml"])
def test_load_report_from_zip_supports_html_and_xhtml(tmp_path: Path, report_name: str) -> None:
    archive = _make_zip(
        {
            "META-INF/reportPackage.json": b"{}",
            "__MACOSX/._ignore.xhtml": b"not xml",
            "pkg/other.html": b"<html/>",
            report_name: SAMPLE_IXBRL,
        }
    )
    zip_path = tmp_path / "esef.zip"
    zip_path.write_bytes(archive)
    facts = xbrl.extract_facts(zip_path, kind="numeric")
    assert len(facts) == 6
    assert facts[0]["document_sha256"] == hashlib.sha256(archive).hexdigest()


@pytest.mark.parametrize(
    ("entries", "symlinks", "match"),
    [
        ({"../evil.xhtml": SAMPLE_IXBRL}, None, "unsafe ZIP member path"),
        ({"/abs/report.xhtml": SAMPLE_IXBRL}, None, "unsafe ZIP member path"),
        ({"C:\\evil.xhtml": SAMPLE_IXBRL}, None, "unsafe ZIP member path"),
        ({"reports\\..\\evil.xhtml": SAMPLE_IXBRL}, None, "unsafe ZIP member path"),
        ({"reports/link.xhtml": b"/etc/passwd"}, {"reports/link.xhtml"}, "symlink"),
        ({"META-INF/catalog.xml": b"<catalog/>"}, None, "no .xhtml or .html"),
    ],
)
def test_extract_report_from_zip_rejects_unsafe_or_missing_reports(
    entries: dict[str, bytes], symlinks: set[str] | None, match: str
) -> None:
    archive = _make_zip(entries, symlink_names=symlinks)
    with pytest.raises(xbrl.XbrlError, match=match):
        xbrl.extract_report_from_zip(archive)


def test_extract_report_from_zip_enforces_member_and_decompressed_byte_caps() -> None:
    many = _make_zip({f"f{i}.xml": b"x" for i in range(6)})
    with pytest.raises(xbrl.XbrlError, match="member count"):
        xbrl.extract_report_from_zip(many, max_members=5)

    # Highly compressible payload exercises streaming decompressed cap even if small compressed.
    bomb = _make_zip({"reports/big.xhtml": b"A" * 10_000})
    assert len(bomb) < 500
    with pytest.raises(xbrl.XbrlError, match="maximum decompressed size"):
        xbrl.extract_report_from_zip(bomb, max_bytes=1024)


def test_extract_facts_disables_xxe_entity_expansion() -> None:
    xxe_doc = b"""<?xml version="1.0" encoding="UTF-8"?>
    <!DOCTYPE html [<!ENTITY secret SYSTEM "file:///etc/passwd">]>
    <html xmlns="http://www.w3.org/1999/xhtml" xmlns:ix="http://www.xbrl.org/2013/inlineXBRL">
      <body><ix:nonNumeric name="ifrs-full:Note" contextRef="c1">&secret;</ix:nonNumeric></body>
    </html>"""
    facts = xbrl.extract_facts(xxe_doc)
    assert len(facts) == 1
    assert "root:" not in str(facts[0]["text"])


def test_extract_facts_from_url_supports_zip_and_rejects_pdf() -> None:
    archive = _make_zip({"pkg/reports/filing.html": SAMPLE_IXBRL})

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(".pdf"):
            return httpx.Response(200, headers={"Content-Type": "application/pdf"}, content=b"%PDF-1.7")
        return httpx.Response(200, headers={"Content-Type": "application/zip"}, content=archive)

    transport = httpx.MockTransport(handler)
    facts = xbrl.extract_facts_from_url(
        "https://www.cnmv.es/filing.zip", kind="numeric", transport=transport
    )
    assert len(facts) == 6
    assert facts[0]["document_sha256"] == hashlib.sha256(archive).hexdigest()

    with pytest.raises(xbrl.XbrlError, match="unsupported content type"):
        xbrl.extract_facts_from_url("https://www.cnmv.es/report.pdf", transport=transport)
