import concurrent.futures
import contextlib
import hashlib
import io
import sqlite3
import zipfile
from pathlib import Path

import pytest

from cnmv_cli import filing_delta


def test_compare_filings_persists_documents_and_reports_changed_chunks(
    monkeypatch, tmp_path
) -> None:
    older = b"<html><body><p>Revenue was 4 million euros.</p><p>Staff: 20.</p></body></html>"
    newer = b"<html><body><p>Revenue was 20 million euros.</p><p>Staff: 20.</p></body></html>"
    documents = {
        "https://www.cnmv.es/older.xhtml": older,
        "https://www.cnmv.es/newer.xhtml": newer,
    }

    def fake_download(url: str, output: Path, **_kwargs) -> dict[str, object]:
        content = documents[url]
        output.write_bytes(content)
        return {
            "final_url": url,
            "sha256": hashlib.sha256(content).hexdigest(),
            "byte_count": len(content),
            "content_type": "application/xhtml+xml",
            "output_path": str(output),
        }

    monkeypatch.setattr(filing_delta, "download_document", fake_download)

    db_dir = tmp_path / "delta-db"
    result = filing_delta.compare_filings(
        "https://www.cnmv.es/older.xhtml",
        "https://www.cnmv.es/newer.xhtml",
        db_dir,
    )

    assert result["older"] == {
        "url": "https://www.cnmv.es/older.xhtml",
        "sha256": hashlib.sha256(older).hexdigest(),
        "byte_count": len(older),
    }
    assert result["newer"]["url"] == "https://www.cnmv.es/newer.xhtml"
    assert result["newer"]["sha256"] == hashlib.sha256(newer).hexdigest()
    assert result["newer"]["byte_count"] == len(newer)
    assert result["change_count"] == 1
    assert result["changes"] == [
        {
            "new_text": "Revenue was 20 million euros.",
            "closest_old_text": "Revenue was 4 million euros.",
            "distance": result["changes"][0]["distance"],
        }
    ]
    assert 0 <= result["changes"][0]["distance"] <= 1
    assert (db_dir / "delta.sqlite3").is_file()

    # Re-running against the same SQLite DB verifies stored rows cleanly.
    repeat = filing_delta.compare_filings(
        "https://www.cnmv.es/older.xhtml",
        "https://www.cnmv.es/newer.xhtml",
        db_dir,
    )
    assert repeat == result


def test_compare_filings_same_document_and_punctuation_chunks(
    monkeypatch, tmp_path
) -> None:
    same = b"<html><body><p>---</p><p>Revenue 10</p></body></html>"
    punct_changed = b"<html><body><p>***</p><p>Revenue 10</p></body></html>"
    documents = {
        "https://www.cnmv.es/same.xhtml": same,
        "https://www.cnmv.es/punct.xhtml": punct_changed,
    }

    def fake_download(url: str, output: Path, **_kwargs) -> dict[str, object]:
        content = documents[url]
        output.write_bytes(content)
        return {
            "final_url": url,
            "sha256": hashlib.sha256(content).hexdigest(),
            "byte_count": len(content),
            "content_type": "application/xhtml+xml",
            "output_path": str(output),
        }

    monkeypatch.setattr(filing_delta, "download_document", fake_download)

    identical = filing_delta.compare_filings(
        "https://www.cnmv.es/same.xhtml",
        "https://www.cnmv.es/same.xhtml",
        tmp_path / "same-db",
    )
    assert identical["change_count"] == 0
    assert identical["changes"] == []

    punct_delta = filing_delta.compare_filings(
        "https://www.cnmv.es/same.xhtml",
        "https://www.cnmv.es/punct.xhtml",
        tmp_path / "punct-db",
    )
    assert punct_delta["change_count"] == 1
    assert punct_delta["changes"][0]["distance"] == 1.0


@pytest.mark.parametrize(
    "corrupt_sql",
    [
        "UPDATE documents SET byte_count = 999 WHERE document_sha256 = ?",
        "UPDATE chunks SET text = 'Tampered' WHERE document_sha256 = ? AND chunk_index = 0",
        "UPDATE chunks SET embedding = zeroblob(1024) WHERE document_sha256 = ? AND chunk_index = 0",
    ],
)
def test_compare_filings_detects_corrupted_sqlite_rows(
    monkeypatch, tmp_path, corrupt_sql: str
) -> None:
    older = b"<html><body><p>Alpha text</p></body></html>"
    newer = b"<html><body><p>Beta text</p></body></html>"
    documents = {
        "https://www.cnmv.es/older.xhtml": older,
        "https://www.cnmv.es/newer.xhtml": newer,
    }

    def fake_download(url: str, output: Path, **_kwargs) -> dict[str, object]:
        content = documents[url]
        output.write_bytes(content)
        return {
            "final_url": url,
            "sha256": hashlib.sha256(content).hexdigest(),
            "byte_count": len(content),
            "content_type": "application/xhtml+xml",
            "output_path": str(output),
        }

    monkeypatch.setattr(filing_delta, "download_document", fake_download)

    db_dir = tmp_path / "delta-db"
    filing_delta.compare_filings(
        "https://www.cnmv.es/older.xhtml",
        "https://www.cnmv.es/newer.xhtml",
        db_dir,
    )

    with sqlite3.connect(db_dir / "delta.sqlite3") as conn:
        conn.execute(corrupt_sql, (hashlib.sha256(older).hexdigest(),))

    with pytest.raises(filing_delta.DeltaStoreError, match="does not match"):
        filing_delta.compare_filings(
            "https://www.cnmv.es/older.xhtml",
            "https://www.cnmv.es/newer.xhtml",
            db_dir,
        )


def test_store_document_handles_concurrent_inserts(tmp_path) -> None:
    db_dir = tmp_path / "concurrent-db"
    db_dir.mkdir()
    chunks = [f"Chunk number {i}" for i in range(50)]
    embeddings = {text: tuple(filing_delta._embedding(text)) for text in chunks}
    provenance = {
        "final_url": "https://www.cnmv.es/doc.xhtml",
        "sha256": hashlib.sha256(b"concurrent").hexdigest(),
        "byte_count": 10,
    }

    def worker() -> None:
        with contextlib.closing(filing_delta._open_db(db_dir)) as conn:
            filing_delta._store_document(conn, provenance, chunks, embeddings)

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(worker) for _ in range(4)]
        for future in futures:
            future.result()


def test_compare_filings_rejects_non_html_content(monkeypatch, tmp_path) -> None:
    def fake_download(url: str, output: Path, **_kwargs) -> dict[str, object]:
        output.write_bytes(b"%PDF-1.7")
        return {
            "final_url": url,
            "sha256": hashlib.sha256(b"%PDF-1.7").hexdigest(),
            "byte_count": 8,
            "content_type": "application/pdf",
            "output_path": str(output),
        }

    monkeypatch.setattr(filing_delta, "download_document", fake_download)

    with pytest.raises(
        filing_delta.UnsupportedDocumentError, match="unsupported content type"
    ):
        filing_delta.compare_filings(
            "https://www.cnmv.es/older.pdf",
            "https://www.cnmv.es/newer.pdf",
            tmp_path / "delta-db",
        )


def test_visible_chunks_rejects_html_without_body() -> None:
    with pytest.raises(filing_delta.UnsupportedDocumentError, match="has no body"):
        filing_delta._visible_chunks(b"<html><head><title>Filing</title></head></html>")


def test_visible_chunks_extracts_text_from_raw_xbrl() -> None:
    content = (
        b'<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance">'
        b"<xbrli:context>2025</xbrli:context><Revenue>140</Revenue></xbrli:xbrl>"
    )

    assert filing_delta._visible_chunks(content) == ["2025 140"]


def test_visible_chunks_uses_xml_parser_for_xhtml(monkeypatch) -> None:
    content = (
        b'<html xmlns="http://www.w3.org/1999/xhtml"><body><p>Revenue 140</p>'
        b"</body></html>"
    )

    monkeypatch.setattr(
        filing_delta.html,
        "document_fromstring",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("HTML parser should not run")
        ),
    )

    assert filing_delta._visible_chunks(content) == ["Revenue 140"]


def test_visible_chunks_extracts_leaf_div_text() -> None:
    content = b"<html><body><div><span>Inline XBRL value: 42</span></div></body></html>"

    assert filing_delta._visible_chunks(content) == ["Inline XBRL value: 42"]


def test_visible_chunks_accepts_inline_xbrl_prefixed_tags() -> None:
    content = (
        b"<html><body><ix:header><div>metadata</div></ix:header>"
        b"<div><p>Revenue was 140 million euros.</p></div></body></html>"
    )

    assert filing_delta._visible_chunks(content) == ["Revenue was 140 million euros."]


def test_visible_chunks_excludes_inline_xbrl_metadata_with_any_prefix() -> None:
    content = (
        b'<html xmlns="http://www.w3.org/1999/xhtml" '
        b'xmlns:i="http://www.xbrl.org/2013/inlineXBRL"><body>'
        b"<i:header><p>metadata</p></i:header><i:hidden><p>secret</p></i:hidden>"
        b"<p>Revenue 140</p></body></html>"
    )

    assert filing_delta._visible_chunks(content) == ["Revenue 140"]


def test_visible_chunks_ignores_html_comments() -> None:
    assert filing_delta._visible_chunks(
        b"<html><body><!-- metadata --><p>Revenue 140</p></body></html>"
    ) == ["Revenue 140"]


def test_compare_preserves_visible_container_text_in_document_order(
    monkeypatch, tmp_path
) -> None:
    older = (
        b'<html xmlns="http://www.w3.org/1999/xhtml"><body>Intro'
        b"<div>Revenue 4<p>Staff 20</p>After <b>tax</b>"
        b"<script>ignored</script> tail</div>End</body></html>"
    )
    newer = older.replace(b"Revenue 4", b"Revenue 20")

    def fake_download(url, output, **_kwargs):
        content = older if url == "older" else newer
        output.write_bytes(content)
        return {
            "final_url": url,
            "sha256": hashlib.sha256(content).hexdigest(),
            "byte_count": len(content),
            "content_type": "application/xhtml+xml",
        }

    monkeypatch.setattr(filing_delta, "download_document", fake_download)

    assert filing_delta._visible_chunks(newer) == [
        "Intro",
        "Revenue 20",
        "Staff 20",
        "After tax tail",
        "End",
    ]
    result = filing_delta.compare_filings("older", "newer", tmp_path / "delta-db")
    assert result["change_count"] == 1
    assert [change["new_text"] for change in result["changes"]] == ["Revenue 20"]
    assert result["changes"][0]["closest_old_text"] == "Revenue 4"


def _ixbrl_doc(notes: list[tuple[str, str, str, str]]) -> bytes:
    """Build a minimal iXBRL XHTML document from (concept, context_id, dim_member, text) tuples."""
    ctxs = []
    tags = []
    for idx, (concept, ctx_id, dim, text) in enumerate(notes):
        scen = (
            f'<xbrli:scenario><xbrldi:explicitMember dimension="ifrs-full:Axis">{dim}</xbrldi:explicitMember></xbrli:scenario>'
            if dim
            else ""
        )
        ctxs.append(f'<xbrli:context id="{ctx_id}"><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period>{scen}</xbrli:context>')
        tags.append(f'<p><ix:nonNumeric id="n{idx}" name="{concept}" contextRef="{ctx_id}">{text}</ix:nonNumeric></p>')
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" '
        'xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        'xmlns:xbrldi="http://xbrl.org/2006/xbrldi">'
        f"<body><ix:header><ix:resources>{''.join(ctxs)}</ix:resources></ix:header>"
        f"<div>{''.join(tags)}</div></body></html>"
    ).encode()


def _zip_bytes(name: str, content: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(name, content)
    return buf.getvalue()


def test_compare_filings_local_files_zip_and_blocks_mode(tmp_path: Path) -> None:
    older_doc = _ixbrl_doc(
        [
            ("ifrs-full:NoteA", "c1", "", "Unchanged accounting policy."),
            ("ifrs-full:NoteB", "c2", "ifrs-full:SegA", "Revenue grew 5 percent in Europe."),
        ]
    )
    newer_doc = _ixbrl_doc(
        [
            ("ifrs-full:NoteA", "c1", "", "Unchanged accounting policy."),
            ("ifrs-full:NoteB", "c2", "ifrs-full:SegA", "Revenue grew 15 percent in Europe."),
            ("ifrs-full:NoteC", "c3", "", "New risk factor added."),
        ]
    )
    older_zip = tmp_path / "older.zip"
    newer_xhtml = tmp_path / "newer.xhtml"
    older_zip.write_bytes(_zip_bytes("pkg/reports/acciona.html", older_doc))
    newer_xhtml.write_bytes(newer_doc)

    db_dir = tmp_path / "db"
    text_result = filing_delta.compare_filings(
        older_file=older_zip, newer_file=newer_xhtml, database=db_dir, mode="text"
    )
    assert text_result["older"]["path"] == str(older_zip)
    assert text_result["older"]["sha256"] == hashlib.sha256(older_zip.read_bytes()).hexdigest()
    assert text_result["change_count"] == 2

    # Running blocks mode against the same db_dir does not collide with text mode's SQLite rows.
    blocks_result = filing_delta.compare_filings(
        older_file=older_zip, newer_file=newer_xhtml, database=db_dir, mode="blocks"
    )
    assert blocks_result["mode"] == "blocks"
    assert blocks_result["change_count"] == 2
    assert blocks_result["changes"][0]["concept"] == "ifrs-full:NoteB"
    assert blocks_result["changes"][0]["dimensions"] == {"ifrs-full:Axis": "ifrs-full:SegA"}
    assert blocks_result["changes"][0]["older_text"] == "Revenue grew 5 percent in Europe."
    assert blocks_result["changes"][0]["new_text"] == "Revenue grew 15 percent in Europe."
    assert 0 <= blocks_result["changes"][0]["distance"] < 1
    assert blocks_result["changes"][1] == {
        "concept": "ifrs-full:NoteC",
        "dimensions": {},
        "new_text": "New risk factor added.",
        "older_text": None,
        "distance": 1.0,
    }


def test_compare_filings_accepts_zip_urls(monkeypatch, tmp_path: Path) -> None:
    older_zip = _zip_bytes("reports/old.html", b"<html><body><p>Old text</p></body></html>")
    newer_zip = _zip_bytes("reports/new.xhtml", b"<html><body><p>New text</p></body></html>")

    def fake_download(url: str, output: Path, **_kwargs) -> dict[str, object]:
        data = older_zip if "old" in url else newer_zip
        output.write_bytes(data)
        return {
            "final_url": url,
            "sha256": hashlib.sha256(data).hexdigest(),
            "byte_count": len(data),
            "content_type": "application/zip",
            "output_path": str(output),
        }

    monkeypatch.setattr(filing_delta, "download_document", fake_download)
    result = filing_delta.compare_filings(
        "https://www.cnmv.es/old.zip", "https://www.cnmv.es/new.zip", tmp_path / "db"
    )
    assert result["change_count"] == 1
    assert result["changes"][0]["new_text"] == "New text"


def test_resolve_year_urls_prefers_xhtml_and_falls_back_to_zip(monkeypatch) -> None:
    filings = [
        {
            "registration_number": "2",
            "period_end": "31/12/2025",
            "publication_date": "01/03/2026",
            "documents": [
                {"role": "consolidated_xhtml", "url": "https://www.cnmv.es/2025.xhtml"},
                {"role": "consolidated_zip", "url": "https://www.cnmv.es/2025.zip"},
            ],
        },
        {
            "registration_number": "1",
            "period_end": "31/12/2024",
            "publication_date": "01/03/2025",
            "documents": [{"role": "consolidated_zip", "url": "https://www.cnmv.es/2024.zip"}],
        },
    ]
    monkeypatch.setattr(filing_delta, "fetch_filings", lambda nif, transport=None: filings)
    assert filing_delta.resolve_year_urls("A08001851", 2024, 2025) == (
        "https://www.cnmv.es/2024.zip",
        "https://www.cnmv.es/2025.xhtml",
    )
    with pytest.raises(filing_delta.UnsupportedDocumentError, match="2023"):
        filing_delta.resolve_year_urls("A08001851", 2023, 2025)

    # Chronological and range checks run before contacting CNMV.
    monkeypatch.setattr(
        filing_delta,
        "fetch_filings",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("should not fetch")),
    )
    for older_y, newer_y in ((2025, 2025), (2025, 2024), (0, 2025), (2024, 10000)):
        with pytest.raises(ValueError):
            filing_delta.resolve_year_urls("A08001851", older_y, newer_y)


def test_compare_blocks_namespace_identity_typed_dims_and_duplicate_keys(tmp_path: Path) -> None:
    older = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<html xmlns="http://www.w3.org/1999/xhtml" '
        b'xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" '
        b'xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        b'xmlns:xbrldi="http://xbrl.org/2006/xbrldi" '
        b'xmlns:ifrs="https://xbrl.ifrs.org/taxonomy/2023-03-23/ifrs-full" '
        b'xmlns:ext="https://example.com/ns-old">'
        b'<body><ix:header><ix:resources>'
        b'<xbrli:context id="c1"><xbrli:period><xbrli:instant>2024-12-31</xbrli:instant></xbrli:period></xbrli:context>'
        b'<xbrli:context id="t1"><xbrli:period><xbrli:instant>2024-12-31</xbrli:instant></xbrli:period>'
        b'<xbrli:scenario><xbrldi:typedMember dimension="ifrs:Axis"><ifrs:A>1</ifrs:A><ifrs:B>2</ifrs:B></xbrldi:typedMember></xbrli:scenario></xbrli:context>'
        b'<xbrli:context id="t_eq"><xbrli:period><xbrli:instant>2024-12-31</xbrli:instant></xbrli:period>'
        b'<xbrli:scenario><xbrldi:typedMember dimension="ifrs:Axis"><ifrs:Code>A<!-- old -->B</ifrs:Code></xbrldi:typedMember></xbrli:scenario></xbrli:context>'
        b'</ix:resources></ix:header>'
        b'<ix:nonNumeric name="ifrs:SameNote" contextRef="c1">Policy v1</ix:nonNumeric>'
        b'<ix:nonNumeric name="ifrs:DupNote" contextRef="c1">Part A</ix:nonNumeric>'
        b'<ix:nonNumeric name="ifrs:DupNote" contextRef="c1">Part B</ix:nonNumeric>'
        b'<ix:nonNumeric name="ext:Custom" contextRef="c1">Old ns text</ix:nonNumeric>'
        b'<ix:nonNumeric name="ifrs:TypedNote" contextRef="t1">Typed old</ix:nonNumeric>'
        b'<ix:nonNumeric name="ifrs:TypedEq" contextRef="t_eq">Typed v1</ix:nonNumeric>'
        b'</body></html>'
    )
    newer = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<html xmlns="http://www.w3.org/1999/xhtml" '
        b'xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" '
        b'xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        b'xmlns:xbrldi="http://xbrl.org/2006/xbrldi" '
        b'xmlns:ifrs-full="https://xbrl.ifrs.org/taxonomy/2024-03-27/ifrs-full" '
        b'xmlns:ext="https://example.com/ns-new">'
        b'<body><ix:header><ix:resources>'
        b'<xbrli:context id="c1"><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period></xbrli:context>'
        b'<xbrli:context id="t1"><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period>'
        b'<xbrli:scenario><xbrldi:typedMember dimension="ifrs-full:Axis"><ifrs-full:A>12</ifrs-full:A></xbrldi:typedMember></xbrli:scenario></xbrli:context>'
        b'<xbrli:context id="t_eq"><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period>'
        b'<xbrli:scenario><xbrldi:typedMember dimension="ifrs-full:Axis"><ifrs-full:Code>AB</ifrs-full:Code></xbrldi:typedMember></xbrli:scenario></xbrli:context>'
        b'</ix:resources></ix:header>'
        b'<ix:nonNumeric name="ifrs-full:SameNote" contextRef="c1">Policy v2</ix:nonNumeric>'
        b'<ix:nonNumeric name="ifrs-full:DupNote" contextRef="c1">Part A</ix:nonNumeric>'
        b'<ix:nonNumeric name="ifrs-full:DupNote" contextRef="c1">Part C</ix:nonNumeric>'
        b'<ix:nonNumeric name="ext:Custom" contextRef="c1">Old ns text</ix:nonNumeric>'
        b'<ix:nonNumeric name="ifrs-full:TypedNote" contextRef="t1">Typed old</ix:nonNumeric>'
        b'<ix:nonNumeric name="ifrs-full:TypedEq" contextRef="t_eq">Typed v2</ix:nonNumeric>'
        b'</body></html>'
    )
    old_f, new_f = tmp_path / "old.xhtml", tmp_path / "new.xhtml"
    old_f.write_bytes(older)
    new_f.write_bytes(newer)

    res = filing_delta.compare_filings(older_file=old_f, newer_file=new_f, mode="blocks")
    by_concept = {c["concept"]: c for c in res["changes"]}
    # Different prefix + taxonomy date aligned; duplicate keys aggregated in document order.
    assert by_concept["ifrs-full:SameNote"]["older_text"] == "Policy v1"
    assert by_concept["ifrs-full:SameNote"]["new_text"] == "Policy v2"
    assert by_concept["ifrs-full:DupNote"]["older_text"] == "Part A\nPart B"
    assert by_concept["ifrs-full:DupNote"]["new_text"] == "Part A\nPart C"
    # Equivalent typed values across prefixes/comments retain identical comparison identity.
    assert by_concept["ifrs-full:TypedEq"]["older_text"] == "Typed v1"
    assert by_concept["ifrs-full:TypedEq"]["new_text"] == "Typed v2"
    # Same prefix `ext:` but different namespace URI -> treated as new block (older_text None).
    assert by_concept["ext:Custom"]["older_text"] is None
    # Structurally different typedMember (<A>1</A><B>2</B> vs <A>12</A>) -> kept distinct.
    assert by_concept["ifrs-full:TypedNote"]["older_text"] is None
