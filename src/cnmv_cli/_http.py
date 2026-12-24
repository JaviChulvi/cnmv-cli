from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import math
import os
import re
import socket
import ssl
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Iterator
from enum import StrEnum
from pathlib import Path
from typing import BinaryIO

import httpx

USER_AGENT = "cnmv-cli/0.1"
REQUEST_TIMEOUT = 30.0
MAX_DOWNLOAD_BYTES = 256 * 1024 * 1024
MAX_PAGE_BYTES = 32 * 1024 * 1024
DEFAULT_MIN_INTERVAL = 0.25
_CHUNK_SIZE = 64 * 1024
_MAX_REDIRECTS = 10
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_SHA256_RE = re.compile(r"[0-9a-f]{64}")

_PACE_LOCK = threading.Lock()
_last_request_at: float | None = None


class CacheMode(StrEnum):
    auto = "auto"
    only = "only"
    refresh = "refresh"
    off = "off"


class InvalidDocumentUrl(ValueError):
    """A document URL is outside the allowed CNMV HTTPS origin."""


class _CacheMiss(Exception):
    """Internal signal to abort an atomic cache read without committing output."""


class UpstreamError(RuntimeError):
    """CNMV could not be reached successfully."""

    @classmethod
    def from_request(cls, exc: Exception, url: str) -> UpstreamError:
        retryable = (
            isinstance(
                exc,
                (
                    httpx.TimeoutException,
                    httpx.NetworkError,
                    httpx.RemoteProtocolError,
                    TimeoutError,
                    ConnectionError,
                ),
            )
            or (
                isinstance(exc, OSError)
                and exc.errno in {errno.ENETUNREACH, errno.EHOSTUNREACH}
            )
            or (isinstance(exc, socket.gaierror) and exc.errno == socket.EAI_AGAIN)
        )
        if isinstance(exc, httpx.HTTPStatusError):
            retryable = exc.response.status_code in {408, 429, 500, 502, 503, 504}
        # Certificate failures are permanent, even when wrapped as connection errors.
        cause: BaseException | None = exc
        while cause is not None:
            if isinstance(cause, ssl.SSLError):
                retryable = False
            cause = cause.__cause__ or cause.__context__
        marker = "[retryable] " if retryable else ""
        return cls(f"CNMV request failed: {marker}{type(exc).__name__} at {url}: {exc}")


def validate_cnmv_url(value: str, *, final: bool = False) -> str:
    try:
        parsed = httpx.URL(value)
    except (httpx.InvalidURL, ValueError) as exc:
        raise InvalidDocumentUrl(
            f"invalid {'final ' if final else ''}URL: {value}"
        ) from exc

    host = parsed.host
    if parsed.scheme != "https" or not (
        host == "cnmv.es" or (host.endswith(".cnmv.es") and not host.startswith("."))
    ):
        raise InvalidDocumentUrl(
            f"{'final URL' if final else 'URL'} must use HTTPS on cnmv.es: {value}"
        )
    return value


def nif_variants(nif: str) -> list[str]:
    candidates = [nif]
    match = re.fullmatch(r"[Aa](-?)(\d{8})", nif)
    if match:
        candidates.append(f"A{'' if match[1] else '-'}{match[2]}")
    return candidates


def resolve_cache_dir(cache_dir: Path | None = None) -> Path:
    if cache_dir is not None:
        return cache_dir
    env_dir = os.environ.get("CNMV_CACHE_DIR")
    return Path(env_dir) if env_dir else Path.home() / ".cache" / "cnmv-cli"


def _pace(
    min_interval: float | None, transport: httpx.BaseTransport | None
) -> None:
    if min_interval is None:
        if transport is not None:
            return
        env_interval = os.environ.get("CNMV_MIN_INTERVAL")
        try:
            interval = (
                float(env_interval)
                if env_interval is not None
                else DEFAULT_MIN_INTERVAL
            )
        except ValueError:
            interval = DEFAULT_MIN_INTERVAL
    else:
        interval = min_interval
    if not math.isfinite(interval):
        interval = DEFAULT_MIN_INTERVAL
    if interval <= 0:
        return

    global _last_request_at
    with _PACE_LOCK:
        now = time.monotonic()
        if _last_request_at is not None:
            wait = interval - (now - _last_request_at)
            if wait > 0:
                time.sleep(wait)
                now = time.monotonic()
        _last_request_at = now


@contextlib.contextmanager
def _atomic_output(path: Path) -> Iterator[BinaryIO]:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=f".{path.name}.", suffix=".part", delete=False
        ) as temporary:
            temporary_path = Path(temporary.name)
            yield temporary
        os.replace(temporary_path, path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _url_key(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def _read_cache(
    url: str, output: Path, cache_root: Path, max_bytes: int
) -> dict[str, object] | None:
    meta_path = cache_root / "urls" / f"{_url_key(url)}.json"
    if not meta_path.is_file():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            return None
        meta_url = validate_cnmv_url(str(meta["url"]))
        final_url = validate_cnmv_url(str(meta["final_url"]), final=True)
        expected_sha = str(meta["sha256"])
        expected_bytes = meta["byte_count"]
        content_type = meta.get("content_type")
        if (
            url not in {meta_url, final_url}
            or not _SHA256_RE.fullmatch(expected_sha)
            or not isinstance(expected_bytes, int)
            or isinstance(expected_bytes, bool)
            or not (0 <= expected_bytes <= max_bytes)
            or (content_type is not None and not isinstance(content_type, str))
        ):
            return None
    except (OSError, ValueError, KeyError):
        return None

    blob_path = cache_root / "blobs" / expected_sha
    try:
        source = blob_path.open("rb")
    except OSError:
        return None

    digest = hashlib.sha256()
    byte_count = 0
    try:
        with source, _atomic_output(output) as temporary:
            while True:
                try:
                    chunk = source.read(_CHUNK_SIZE)
                except OSError as exc:
                    raise _CacheMiss from exc
                if not chunk:
                    break
                byte_count += len(chunk)
                if byte_count > max_bytes:
                    raise _CacheMiss
                digest.update(chunk)
                temporary.write(chunk)
            if byte_count != expected_bytes or digest.hexdigest() != expected_sha:
                raise _CacheMiss
    except _CacheMiss:
        return None

    return {
        "final_url": final_url,
        "sha256": expected_sha,
        "byte_count": byte_count,
        "content_type": content_type,
        "output_path": str(output),
    }


def _store_cache(
    cache_root: Path, url: str, provenance: dict[str, object], source_path: Path
) -> None:
    sha256 = str(provenance["sha256"])
    with source_path.open("rb") as source, _atomic_output(
        cache_root / "blobs" / sha256
    ) as temporary:
        while chunk := source.read(_CHUNK_SIZE):
            temporary.write(chunk)

    final_url = str(provenance["final_url"])
    meta_bytes = json.dumps(
        {
            "url": url,
            "final_url": final_url,
            "sha256": sha256,
            "byte_count": provenance["byte_count"],
            "content_type": provenance["content_type"],
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    for key_url in {url, final_url}:
        with _atomic_output(cache_root / "urls" / f"{_url_key(key_url)}.json") as out:
            out.write(meta_bytes)


def _request_error(exc: Exception, fallback_url: str) -> UpstreamError:
    err_url = (
        str(exc.request.url)
        if isinstance(exc, httpx.HTTPError) and exc.request is not None
        else fallback_url
    )
    return UpstreamError.from_request(exc, err_url)


@contextlib.contextmanager
def _open_response(
    url: str,
    *,
    method: str = "GET",
    params: dict[str, str] | None = None,
    data: dict[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    min_interval: float | None = None,
) -> Iterator[tuple[httpx.Response, str]]:
    current_url = validate_cnmv_url(url)
    if params:
        current_url = validate_cnmv_url(str(httpx.URL(current_url, params=params)))
    req_method, req_data = method, data

    with httpx.Client(
        transport=transport,
        follow_redirects=False,
        timeout=REQUEST_TIMEOUT,
        headers={"User-Agent": USER_AGENT},
    ) as client:
        for _ in range(_MAX_REDIRECTS):
            _pace(min_interval, transport)
            try:
                stream_cm = client.stream(req_method, current_url, data=req_data)
                response = stream_cm.__enter__()
            except (httpx.HTTPError, OSError) as exc:
                raise _request_error(exc, current_url) from exc

            if response.status_code in _REDIRECT_STATUSES:
                location = response.headers.get("Location")
                stream_cm.__exit__(None, None, None)
                if not location:
                    raise UpstreamError(
                        "CNMV request failed: redirect has no Location"
                    )
                if req_method == "POST" and response.status_code in {301, 302, 303}:
                    req_method, req_data = "GET", None
                current_url = validate_cnmv_url(
                    urllib.parse.urljoin(current_url, location), final=True
                )
                continue

            try:
                try:
                    response.raise_for_status()
                except httpx.HTTPError as exc:
                    raise _request_error(exc, current_url) from exc
                final_url = validate_cnmv_url(str(response.url), final=True)
                yield response, final_url
                return
            finally:
                stream_cm.__exit__(None, None, None)

    raise UpstreamError("CNMV request failed: too many redirects")


def _iter_response_bytes(response: httpx.Response, url: str) -> Iterator[bytes]:
    try:
        yield from response.iter_bytes(_CHUNK_SIZE)
    except (httpx.HTTPError, OSError) as exc:
        raise _request_error(exc, url) from exc


def _parse_content_length(headers: httpx.Headers, max_bytes: int) -> int | None:
    content_length = headers.get("Content-Length")
    if content_length is None:
        return None
    normalized = content_length.strip()
    if normalized.isascii() and normalized.isdecimal():
        expected = int(normalized)
        if expected > max_bytes:
            raise UpstreamError("CNMV document exceeds the maximum size")
        return expected
    return None


def _check_content_length(
    response: httpx.Response, expected_length: int | None, byte_count: int, url: str
) -> None:
    if expected_length is None:
        return
    actual_length = (
        response.num_bytes_downloaded
        if response.headers.get("Content-Encoding")
        else byte_count
    )
    if actual_length != expected_length:
        raise UpstreamError.from_request(
            ConnectionError(
                f"Content-Length was {expected_length}, received {actual_length} bytes"
            ),
            url,
        )


def _read_bounded_body(
    response: httpx.Response, final_url: str, max_bytes: int
) -> bytes:
    expected_length = _parse_content_length(response.headers, max_bytes)
    body = bytearray()
    for chunk in _iter_response_bytes(response, final_url):
        body.extend(chunk)
        if len(body) > max_bytes:
            raise UpstreamError("CNMV document exceeds the maximum size")
    _check_content_length(response, expected_length, len(body), final_url)
    return bytes(body)


def fetch_page(
    url: str,
    *,
    params: dict[str, str] | None = None,
    max_bytes: int = MAX_PAGE_BYTES,
    transport: httpx.BaseTransport | None = None,
    min_interval: float | None = None,
) -> tuple[bytes, str]:
    with _open_response(
        url, params=params, transport=transport, min_interval=min_interval
    ) as (response, final_url):
        return _read_bounded_body(response, final_url, max_bytes), final_url


def post_page(
    url: str,
    *,
    data: dict[str, str],
    max_bytes: int = MAX_PAGE_BYTES,
    transport: httpx.BaseTransport | None = None,
    min_interval: float | None = None,
) -> tuple[bytes, str]:
    with _open_response(
        url, method="POST", data=data, transport=transport, min_interval=min_interval
    ) as (response, final_url):
        return _read_bounded_body(response, final_url, max_bytes), final_url


def download_to_path(
    url: str,
    output: Path,
    *,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    cache_mode: CacheMode | str = CacheMode.off,
    cache_dir: Path | None = None,
    transport: httpx.BaseTransport | None = None,
    min_interval: float | None = None,
) -> dict[str, object]:
    mode = CacheMode(cache_mode)
    current_url = validate_cnmv_url(url)
    cache_root = resolve_cache_dir(cache_dir) if mode != CacheMode.off else None

    if cache_root is not None and mode in {CacheMode.auto, CacheMode.only}:
        cached = _read_cache(current_url, output, cache_root, max_bytes)
        if cached is not None:
            return cached
        if mode == CacheMode.only:
            raise UpstreamError(f"CNMV cache miss for {current_url}")

    with _open_response(
        current_url, transport=transport, min_interval=min_interval
    ) as (response, final_url):
        expected_length = _parse_content_length(response.headers, max_bytes)
        digest = hashlib.sha256()
        byte_count = 0
        with _atomic_output(output) as temporary:
            for chunk in _iter_response_bytes(response, final_url):
                byte_count += len(chunk)
                if byte_count > max_bytes:
                    raise UpstreamError("CNMV document exceeds the maximum size")
                digest.update(chunk)
                temporary.write(chunk)
            _check_content_length(response, expected_length, byte_count, final_url)
            temporary.flush()
            provenance: dict[str, object] = {
                "final_url": final_url,
                "sha256": digest.hexdigest(),
                "byte_count": byte_count,
                "content_type": response.headers.get("Content-Type"),
                "output_path": str(output),
            }
            if cache_root is not None:
                if mode == CacheMode.refresh:
                    _store_cache(cache_root, url, provenance, Path(temporary.name))
                else:
                    with contextlib.suppress(OSError):
                        _store_cache(cache_root, url, provenance, Path(temporary.name))
        return provenance
