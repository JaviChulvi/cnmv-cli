from __future__ import annotations

import contextlib
import functools
import hashlib
import math
import operator
import re
import sqlite3
import struct
import tempfile
import time
from collections.abc import Sequence
from itertools import zip_longest
from pathlib import Path

import httpx
from lxml import etree, html

from ._http import CacheMode
from .download import download_document

_DIMENSIONS = 128
_MAX_CHUNK_CHARS = 600
_MAX_REPORTED_CHANGES = 100
_DB_FILENAME = "delta.sqlite3"
_VEC_STRUCT = struct.Struct(f"<{_DIMENSIONS}d")
_HTML_TYPES = {"application/xhtml+xml", "text/html"}
_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
_BLOCK_NAMES = {
    "article",
    "div",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "li",
    "p",
    "pre",
    "section",
    "td",
    "th",
}
_dot = getattr(math, "sumprod", lambda a, b: sum(map(operator.mul, a, b)))


class UnsupportedDocumentError(ValueError):
    """A downloaded document is not usable HTML/XHTML."""


class DeltaStoreError(RuntimeError):
    """Persisted SQLite filing data failed integrity verification."""


@functools.lru_cache(maxsize=65_536)
def _token_slot(token: str) -> tuple[int, float]:
    digest = hashlib.sha256(token.encode()).digest()
    return (
        int.from_bytes(digest[:4], "big") % _DIMENSIONS,
        1.0 if digest[4] & 1 else -1.0,
    )


def _embedding(text: str) -> list[float]:
    vector = [0.0] * _DIMENSIONS
    for token in _TOKEN_RE.findall(text.casefold()):
        index, sign = _token_slot(token)
        vector[index] += sign
    length = math.sqrt(_dot(vector, vector))
    return [value / length for value in vector] if length else vector


def _split_chunk(text: str) -> list[str]:
    pieces: list[str] = []
    while len(text) > _MAX_CHUNK_CHARS:
        boundary = text.rfind(" ", 0, _MAX_CHUNK_CHARS + 1)
        boundary = boundary if boundary > 0 else _MAX_CHUNK_CHARS
        pieces.append(text[:boundary])
        text = text[boundary:].lstrip()
    if text:
        pieces.append(text)
    return pieces


def _local_name(element: etree._Element) -> str:
    return element.tag.rsplit("}", 1)[-1].rsplit(":", 1)[-1].casefold()


def _is_hidden_element(element: etree._Element) -> bool:
    local_name = _local_name(element)
    if local_name in {"script", "style"}:
        return True
    if local_name not in {"header", "hidden"}:
        return False
    tag = element.tag
    return (
        tag.startswith("{http://www.xbrl.org/")
        and tag.endswith("/inlineXBRL}" + local_name)
    ) or tag.startswith("ix:")


def _visible_chunks(content: bytes) -> list[str]:
    try:
        document = etree.fromstring(
            content,
            etree.XMLParser(huge_tree=True, no_network=True, resolve_entities=False),
        )
    except etree.XMLSyntaxError:
        try:
            document = html.document_fromstring(
                content, parser=html.HTMLParser(no_network=True, huge_tree=True)
            )
        except (etree.ParserError, ValueError) as exc:
            raise UnsupportedDocumentError("document is not valid HTML/XHTML") from exc

    bodies = document.xpath("//*[local-name()='body']")
    if not bodies:
        if _local_name(document) == "xbrl":
            return _split_chunk(" ".join(" ".join(document.itertext()).split()))
        raise UnsupportedDocumentError("HTML/XHTML document has no body")
    chunks: list[str] = []
    text_parts: list[str] = []

    def flush() -> None:
        normalized = " ".join(" ".join(text_parts).split())
        chunks.extend(_split_chunk(normalized))
        text_parts.clear()

    def visit(element: etree._Element) -> None:
        if element.text:
            text_parts.append(element.text)
        for child in element:
            if isinstance(child.tag, str) and not _is_hidden_element(child):
                is_block = _local_name(child) in _BLOCK_NAMES
                if is_block:
                    flush()
                visit(child)
                if is_block:
                    flush()
            if child.tail:
                text_parts.append(child.tail)

    visit(bodies[0])
    flush()
    return chunks


def _document_details(provenance: dict[str, object]) -> dict[str, object]:
    return {
        "url": provenance["final_url"],
        "sha256": provenance["sha256"],
        "byte_count": provenance["byte_count"],
    }


def _open_db(database: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(
        database / _DB_FILENAME, timeout=30.0, isolation_level=None
    )
    try:
        conn.execute("PRAGMA busy_timeout=30000;")
        for attempt in range(10):
            try:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS documents (
                        document_sha256 TEXT PRIMARY KEY,
                        document_url TEXT NOT NULL,
                        byte_count INTEGER NOT NULL,
                        chunk_count INTEGER NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS chunks (
                        document_sha256 TEXT NOT NULL,
                        chunk_index INTEGER NOT NULL,
                        text TEXT NOT NULL,
                        embedding BLOB NOT NULL,
                        PRIMARY KEY (document_sha256, chunk_index)
                    )
                    """
                )
                break
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                if ("locked" not in msg and "busy" not in msg) or attempt == 9:
                    raise
                time.sleep(0.05 * (attempt + 1))
    except BaseException:
        conn.close()
        raise
    return conn


def _store_document(
    conn: sqlite3.Connection,
    provenance: dict[str, object],
    chunks: Sequence[str],
    embeddings: dict[str, tuple[float, ...]],
) -> None:
    document_hash = str(provenance["sha256"])
    byte_count = int(provenance["byte_count"])  # type: ignore[arg-type]
    packed = {text: _VEC_STRUCT.pack(*vec) for text, vec in embeddings.items()}
    expected_rows = [
        (index, text, packed[text]) for index, text in enumerate(chunks)
    ]

    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT byte_count, chunk_count FROM documents WHERE document_sha256 = ?",
            (document_hash,),
        ).fetchone()
        if row is not None:
            stored_bytes, stored_chunks = row
            if stored_bytes != byte_count or stored_chunks != len(chunks):
                raise DeltaStoreError(
                    "stored document does not match the downloaded document"
                )
            cursor = conn.execute(
                "SELECT chunk_index, text, embedding FROM chunks "
                "WHERE document_sha256 = ? ORDER BY chunk_index",
                (document_hash,),
            )
            if any(
                stored != expected
                for stored, expected in zip_longest(cursor, expected_rows)
            ):
                raise DeltaStoreError(
                    "stored document does not match the downloaded document"
                )
            conn.execute("COMMIT")
            return

        conn.execute(
            "INSERT INTO documents (document_sha256, document_url, byte_count, chunk_count) "
            "VALUES (?, ?, ?, ?)",
            (document_hash, str(provenance["final_url"]), byte_count, len(chunks)),
        )
        conn.executemany(
            "INSERT INTO chunks (document_sha256, chunk_index, text, embedding) "
            "VALUES (?, ?, ?, ?)",
            ((document_hash, index, text, blob) for index, text, blob in expected_rows),
        )
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _closest_chunk(
    query_vec: tuple[float, ...],
    older_vectors: Sequence[tuple[str, tuple[float, ...]]],
) -> tuple[str, float]:
    best_text = older_vectors[0][0]
    best_dot = -2.0
    for text, vec in older_vectors:
        score = _dot(query_vec, vec)
        if score > best_dot:
            best_dot = score
            best_text = text
    return best_text, round(max(0.0, 1.0 - best_dot), 6)


def compare_filings(
    older_url: str,
    newer_url: str,
    database: Path,
    *,
    cache_mode: CacheMode | str = CacheMode.off,
    cache_dir: Path | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, object]:
    """Download, persist in SQLite, and compare two explicitly selected HTML filings."""
    database.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        older_provenance = download_document(
            older_url,
            directory / "older.xhtml",
            cache_mode=cache_mode,
            cache_dir=cache_dir,
            transport=transport,
        )
        newer_provenance = download_document(
            newer_url,
            directory / "newer.xhtml",
            cache_mode=cache_mode,
            cache_dir=cache_dir,
            transport=transport,
        )
        for provenance in (older_provenance, newer_provenance):
            media_type = str(provenance.get("content_type") or "").split(";", 1)[0]
            if media_type.casefold() not in _HTML_TYPES:
                raise UnsupportedDocumentError(
                    f"unsupported content type: {provenance.get('content_type') or 'missing'}"
                )
        older_chunks = _visible_chunks((directory / "older.xhtml").read_bytes())
        newer_chunks = _visible_chunks((directory / "newer.xhtml").read_bytes())

    for label, chunks in (("older", older_chunks), ("newer", newer_chunks)):
        if not chunks:
            raise UnsupportedDocumentError(
                f"{label} HTML/XHTML document has no visible text"
            )

    older_embeddings = {
        text: tuple(_embedding(text)) for text in dict.fromkeys(older_chunks)
    }
    newer_embeddings = {
        text: older_embeddings.get(text) or tuple(_embedding(text))
        for text in dict.fromkeys(newer_chunks)
    }

    with contextlib.closing(_open_db(database)) as conn:
        _store_document(conn, older_provenance, older_chunks, older_embeddings)
        _store_document(conn, newer_provenance, newer_chunks, newer_embeddings)

    older_vectors = list(older_embeddings.items())
    nearest_cache: dict[str, tuple[str, float]] = {}
    changes: list[dict[str, object]] = []
    change_count = 0
    for chunk in newer_chunks:
        if chunk not in older_embeddings:
            change_count += 1
            if len(changes) < _MAX_REPORTED_CHANGES:
                match = nearest_cache.get(chunk)
                if match is None:
                    match = _closest_chunk(newer_embeddings[chunk], older_vectors)
                    nearest_cache[chunk] = match
                changes.append(
                    {
                        "new_text": chunk,
                        "closest_old_text": match[0],
                        "distance": match[1],
                    }
                )

    return {
        "older": _document_details(older_provenance),
        "newer": _document_details(newer_provenance),
        "change_count": change_count,
        "changes": changes,
    }
