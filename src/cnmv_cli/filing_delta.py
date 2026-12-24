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
from enum import StrEnum
from itertools import zip_longest
from pathlib import Path

import httpx
from lxml import etree, html

from ._http import CacheMode
from .download import download_document
from .filings import FilingRole, fetch_filings, filter_filings
from .xbrl import (
    HTML_MEDIA_TYPES,
    ZIP_MEDIA_TYPES,
    extract_facts,
    extract_report_from_zip,
    is_zip_bytes,
    read_capped_bytes,
)

_DIMENSIONS = 128
_MAX_CHUNK_CHARS = 600
_MAX_REPORTED_CHANGES = 100
_DB_FILENAME = "delta.sqlite3"
_VEC_STRUCT = struct.Struct(f"<{_DIMENSIONS}d")
_ALLOWED_TYPES = HTML_MEDIA_TYPES | ZIP_MEDIA_TYPES
_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


class CompareMode(StrEnum):
    text = "text"
    blocks = "blocks"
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
    if "final_url" in provenance:
        return {
            "url": provenance["final_url"],
            "sha256": provenance["sha256"],
            "byte_count": provenance["byte_count"],
        }
    return {
        "path": provenance["path"],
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
            (
                document_hash,
                str(provenance.get("final_url") or provenance["path"]),
                byte_count,
                len(chunks),
            ),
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


def resolve_year_urls(
    nif: str,
    older_year: int,
    newer_year: int,
    *,
    transport: httpx.BaseTransport | None = None,
) -> tuple[str, str]:
    if not (1 <= older_year <= 9999 and 1 <= newer_year <= 9999):
        raise ValueError("years must be between 1 and 9999")
    if older_year >= newer_year:
        raise ValueError("older year must be less than newer year")
    filings = fetch_filings(nif, transport=transport)

    def pick(year: int) -> str:
        for role in (FilingRole.consolidated_xhtml, FilingRole.consolidated_zip):
            matches = filter_filings(filings, year=year, role=role, latest=1)
            if matches:
                docs = matches[0].get("documents")
                if isinstance(docs, list):
                    for doc in docs:
                        if isinstance(doc, dict) and doc.get("role") == role.value:
                            return str(doc["url"])
        raise UnsupportedDocumentError(
            f"no consolidated_xhtml or consolidated_zip filing found for {nif} in {year}"
        )

    return pick(older_year), pick(newer_year)


def _load_source(
    url: str | None,
    file_path: Path | None,
    directory: Path,
    stem: str,
    *,
    cache_mode: CacheMode | str,
    cache_dir: Path | None,
    transport: httpx.BaseTransport | None,
) -> tuple[dict[str, object], bytes]:
    if url is not None:
        dest = directory / stem
        provenance = download_document(
            url,
            dest,
            cache_mode=cache_mode,
            cache_dir=cache_dir,
            transport=transport,
        )
        media_type = str(provenance.get("content_type") or "").split(";", 1)[0].strip()
        if media_type.casefold() not in _ALLOWED_TYPES:
            raise UnsupportedDocumentError(
                f"unsupported content type: {provenance.get('content_type') or 'missing'}"
            )
        raw = dest.read_bytes()
        report_bytes = (
            extract_report_from_zip(raw)
            if media_type.casefold() in ZIP_MEDIA_TYPES
            else raw
        )
        return provenance, report_bytes

    assert file_path is not None
    raw, sha256 = read_capped_bytes(file_path)
    report_bytes = (
        extract_report_from_zip(raw) if is_zip_bytes(raw, path=file_path) else raw
    )
    return (
        {"path": str(file_path), "sha256": sha256, "byte_count": len(raw)},
        report_bytes,
    )


_BlockKey = tuple[str, tuple[tuple[str, str], ...]]


def _block_map(
    report_bytes: bytes, sha256: str, label: str
) -> dict[_BlockKey, tuple[str, dict[str, str], str]]:
    grouped: dict[_BlockKey, tuple[str, dict[str, str], list[str]]] = {}
    for fact in extract_facts(
        report_bytes,
        document_sha256=sha256,
        kind="block",
        is_zip=False,
        include_identity=True,
    ):
        text = str(fact["text"])
        if not text:
            continue
        identity: _BlockKey = fact["_identity"]  # type: ignore[assignment]
        entry = grouped.get(identity)
        if entry is None:
            grouped[identity] = (
                str(fact["concept"]),
                dict(fact["dimensions"]),  # type: ignore[arg-type]
                [text],
            )
        else:
            entry[2].append(text)
    if not grouped:
        raise UnsupportedDocumentError(
            f"{label} document has no inline XBRL narrative blocks"
        )
    return {
        key: (concept, dims, "\n".join(dict.fromkeys(parts)))
        for key, (concept, dims, parts) in grouped.items()
    }


def _compare_blocks(
    older_provenance: dict[str, object],
    older_bytes: bytes,
    newer_provenance: dict[str, object],
    newer_bytes: bytes,
) -> dict[str, object]:
    older_blocks = _block_map(older_bytes, str(older_provenance["sha256"]), "older")
    newer_blocks = _block_map(newer_bytes, str(newer_provenance["sha256"]), "newer")
    changes: list[dict[str, object]] = []
    change_count = 0
    for key, (concept, dimensions, new_text) in newer_blocks.items():
        older_entry = older_blocks.get(key)
        older_text = older_entry[2] if older_entry is not None else None
        if older_text == new_text:
            continue
        change_count += 1
        if len(changes) < _MAX_REPORTED_CHANGES:
            distance = (
                1.0
                if older_text is None
                else round(
                    max(0.0, 1.0 - _dot(_embedding(new_text), _embedding(older_text))),
                    6,
                )
            )
            changes.append(
                {
                    "concept": concept,
                    "dimensions": dimensions,
                    "new_text": new_text,
                    "older_text": older_text,
                    "distance": distance,
                }
            )
    return {
        "mode": CompareMode.blocks.value,
        "older": _document_details(older_provenance),
        "newer": _document_details(newer_provenance),
        "change_count": change_count,
        "changes": changes,
    }


def compare_filings(
    older_url: str | None = None,
    newer_url: str | None = None,
    database: Path = Path(".cnmv-filing-delta"),
    *,
    older_file: Path | None = None,
    newer_file: Path | None = None,
    mode: CompareMode | str = CompareMode.text,
    cache_mode: CacheMode | str = CacheMode.off,
    cache_dir: Path | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, object]:
    """Compare two CNMV XHTML/HTML or ESEF ZIP filings in text or blocks mode."""
    compare_mode = CompareMode(mode)
    has_urls = older_url is not None or newer_url is not None
    has_files = older_file is not None or newer_file is not None
    if (
        has_urls == has_files
        or (has_urls and (older_url is None or newer_url is None))
        or (has_files and (older_file is None or newer_file is None))
    ):
        raise ValueError(
            "provide either older_url/newer_url or older_file/newer_file"
        )

    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        older_provenance, older_bytes = _load_source(
            older_url,
            older_file,
            directory,
            "older",
            cache_mode=cache_mode,
            cache_dir=cache_dir,
            transport=transport,
        )
        newer_provenance, newer_bytes = _load_source(
            newer_url,
            newer_file,
            directory,
            "newer",
            cache_mode=cache_mode,
            cache_dir=cache_dir,
            transport=transport,
        )

    if compare_mode == CompareMode.blocks:
        return _compare_blocks(
            older_provenance, older_bytes, newer_provenance, newer_bytes
        )

    database.mkdir(parents=True, exist_ok=True)
    older_chunks = _visible_chunks(older_bytes)
    newer_chunks = _visible_chunks(newer_bytes)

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
