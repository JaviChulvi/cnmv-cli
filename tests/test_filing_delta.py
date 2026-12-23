import concurrent.futures
import contextlib
import hashlib
import sqlite3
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
