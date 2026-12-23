import errno
import hashlib
import json
import socket
from collections.abc import Iterable

import httpx
import pytest

from cnmv_cli import _http, download
from cnmv_cli.download import InvalidDocumentUrl, download_document

DOCUMENT_URL = "https://www.cnmv.es/webservices/verdocumento/ver?e=abc"
OTHER_DOCUMENT_URL = "https://www.cnmv.es/webservices/verdocumento/ver?e=xyz"


class ChunkStream(httpx.SyncByteStream):
    def __init__(self, chunks: Iterable[bytes]) -> None:
        self._chunks = list(chunks)

    def __iter__(self):
        yield from self._chunks


def make_transport(
    responses: Iterable[httpx.Response],
) -> tuple[httpx.MockTransport, list[str]]:
    iterator = iter(responses)
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        return next(iterator)

    return httpx.MockTransport(handler), requested_urls


def test_download_document_creates_parents_and_returns_provenance(tmp_path) -> None:
    body = b"<html>official filing</html>"
    transport, requested = make_transport(
        [
            httpx.Response(
                200,
                headers={"Content-Type": "application/xhtml+xml; charset=utf-8"},
                stream=ChunkStream([body[:7], body[7:]]),
            )
        ]
    )

    output = tmp_path / "nested" / "filing.xhtml"
    provenance = download_document(DOCUMENT_URL, output, transport=transport)

    assert requested == [DOCUMENT_URL]
    assert output.read_bytes() == body
    assert provenance == {
        "final_url": DOCUMENT_URL,
        "sha256": hashlib.sha256(body).hexdigest(),
        "byte_count": len(body),
        "content_type": "application/xhtml+xml; charset=utf-8",
        "output_path": str(output),
    }
    assert list(output.parent.glob(".*.part")) == []


@pytest.mark.parametrize(
    "url",
    [
        "http://www.cnmv.es/document",
        "https://example.com/document",
        "https://cnmv.es.evil.example/document",
        "https://.cnmv.es/document",
        "https://www.cnmv.es:badport/document",
        "not a url",
    ],
)
def test_download_document_rejects_non_https_or_non_cnmv_urls(
    tmp_path, url: str
) -> None:
    def fail_if_called(request: httpx.Request) -> httpx.Response:
        pytest.fail("invalid URLs must not make network requests")

    output = tmp_path / "not-created" / "document"
    with pytest.raises(InvalidDocumentUrl):
        download_document(url, output, transport=httpx.MockTransport(fail_if_called))

    assert not output.parent.exists()


def test_download_document_rejects_redirect_away_from_cnmv(tmp_path) -> None:
    transport, requested = make_transport(
        [
            httpx.Response(302, headers={"Location": "https://example.com/file"}),
            httpx.Response(200, content=b"untrusted"),
        ]
    )

    output = tmp_path / "document"
    with pytest.raises(InvalidDocumentUrl, match="final URL"):
        download_document(DOCUMENT_URL, output, transport=transport)

    assert requested == [DOCUMENT_URL]
    assert not output.exists()


def test_download_document_follows_relative_cnmv_redirect(tmp_path) -> None:
    redirected_url = "https://www.cnmv.es/files/document.zip"
    transport, requested = make_transport(
        [
            httpx.Response(302, headers={"Location": "/files/document.zip"}),
            httpx.Response(200, content=b"zip"),
        ]
    )

    provenance = download_document(
        DOCUMENT_URL, tmp_path / "document", transport=transport
    )

    assert requested == [DOCUMENT_URL, redirected_url]
    assert provenance["final_url"] == redirected_url


def test_download_document_rejects_valid_oversized_content_length(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(download, "MAX_DOWNLOAD_BYTES", 3)
    transport, _ = make_transport(
        [httpx.Response(200, headers={"Content-Length": "4"}, content=b"four")]
    )

    output = tmp_path / "document"
    with pytest.raises(download.UpstreamError, match="maximum size"):
        download_document(DOCUMENT_URL, output, transport=transport)

    assert not output.exists()
    assert list(tmp_path.glob(".*.part")) == []


def test_download_document_ignores_invalid_content_length_and_streams(tmp_path) -> None:
    transport, _ = make_transport(
        [httpx.Response(200, headers={"Content-Length": "unknown"}, content=b"ok")]
    )
    output = tmp_path / "document"

    provenance = download_document(DOCUMENT_URL, output, transport=transport)

    assert output.read_bytes() == b"ok"
    assert provenance["byte_count"] == 2


def test_download_document_stream_cap_preserves_existing_output_and_cleans_temp(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(download, "MAX_DOWNLOAD_BYTES", 3)
    transport, _ = make_transport(
        [httpx.Response(200, stream=ChunkStream([b"abc", b"d"]))]
    )
    output = tmp_path / "document"
    output.write_bytes(b"existing")

    with pytest.raises(download.UpstreamError, match="maximum size"):
        download_document(DOCUMENT_URL, output, transport=transport)

    assert output.read_bytes() == b"existing"
    assert list(tmp_path.glob(".*.part")) == []


@pytest.mark.parametrize(
    ("error", "retryable", "kind"),
    [
        (httpx.ReadTimeout("timed out"), True, "ReadTimeout"),
        (httpx.ConnectError("offline"), True, "ConnectError"),
        (httpx.RemoteProtocolError("truncated"), True, "RemoteProtocolError"),
        (TimeoutError("timed out"), True, "TimeoutError"),
        (OSError(errno.ENETUNREACH, "unreachable"), True, "OSError"),
        (
            socket.gaierror(socket.EAI_AGAIN, "temporary DNS failure"),
            True,
            "gaierror",
        ),
        (socket.gaierror(socket.EAI_NONAME, "unknown host"), False, "gaierror"),
        (ConnectionResetError("reset"), True, "ConnectionResetError"),
        (PermissionError("denied"), False, "PermissionError"),
        (
            FileNotFoundError(errno.ENOENT, "missing directory"),
            False,
            "FileNotFoundError",
        ),
    ],
)
def test_download_document_wraps_errors(tmp_path, error, retryable, kind) -> None:
    def failing_handler(request: httpx.Request) -> httpx.Response:
        raise error

    with pytest.raises(download.UpstreamError, match="CNMV request failed:") as caught:
        download_document(
            DOCUMENT_URL,
            tmp_path / "document",
            transport=httpx.MockTransport(failing_handler),
        )
    message = str(caught.value)
    assert ("[retryable]" in message) == retryable
    assert kind in message
    assert DOCUMENT_URL in message


def test_truncated_http_response_preserves_existing_output_and_cleans_temp(
    tmp_path,
) -> None:
    transport, _ = make_transport(
        [
            httpx.Response(
                200,
                headers={"Content-Length": "10"},
                stream=ChunkStream([b"abc"]),
            )
        ]
    )
    output = tmp_path / "document"
    output.write_bytes(b"existing")

    with pytest.raises(download.UpstreamError, match=r"\[retryable\].*Content-Length"):
        download_document(DOCUMENT_URL, output, transport=transport)

    assert output.read_bytes() == b"existing"
    assert list(tmp_path.glob(".*.part")) == []


@pytest.mark.parametrize(("length", "body"), [("3", b"abc"), ("0", b"")])
def test_download_accepts_matching_content_length(tmp_path, length, body) -> None:
    transport, _ = make_transport(
        [
            httpx.Response(
                200, headers={"Content-Length": length}, stream=ChunkStream([body])
            )
        ]
    )
    output = tmp_path / "document"
    assert (
        download_document(DOCUMENT_URL, output, transport=transport)["byte_count"]
        == len(body)
    )
    assert output.read_bytes() == body


def test_download_rejects_body_longer_than_declared(tmp_path) -> None:
    transport, _ = make_transport(
        [
            httpx.Response(
                200, headers={"Content-Length": "2"}, stream=ChunkStream([b"abc"])
            )
        ]
    )
    output = tmp_path / "document"
    output.write_bytes(b"existing")

    with pytest.raises(download.UpstreamError, match="Content-Length"):
        download_document(DOCUMENT_URL, output, transport=transport)

    assert output.read_bytes() == b"existing"
    assert list(tmp_path.glob(".*.part")) == []


def test_cache_auto_only_refresh_and_off(tmp_path) -> None:
    cache_dir = tmp_path / "cache"
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        body = f"<html>v{calls}</html>".encode()
        return httpx.Response(200, headers={"Content-Type": "text/html"}, content=body)

    transport = httpx.MockTransport(handler)

    with pytest.raises(download.UpstreamError, match="cache miss"):
        download_document(
            DOCUMENT_URL,
            tmp_path / "miss.html",
            cache_mode="only",
            cache_dir=cache_dir,
            transport=transport,
        )
    assert calls == 0

    first = download_document(
        DOCUMENT_URL,
        tmp_path / "first.html",
        cache_mode="auto",
        cache_dir=cache_dir,
        transport=transport,
    )
    assert calls == 1
    assert (tmp_path / "first.html").read_bytes() == b"<html>v1</html>"

    second = download_document(
        DOCUMENT_URL,
        tmp_path / "second.html",
        cache_mode="only",
        cache_dir=cache_dir,
        transport=transport,
    )
    assert calls == 1
    assert second["sha256"] == first["sha256"]
    assert (tmp_path / "second.html").read_bytes() == b"<html>v1</html>"

    refreshed = download_document(
        DOCUMENT_URL,
        tmp_path / "third.html",
        cache_mode="refresh",
        cache_dir=cache_dir,
        transport=transport,
    )
    assert calls == 2
    assert (tmp_path / "third.html").read_bytes() == b"<html>v2</html>"
    assert refreshed["sha256"] != first["sha256"]

    fourth = download_document(
        DOCUMENT_URL,
        tmp_path / "fourth.html",
        cache_mode="only",
        cache_dir=cache_dir,
        transport=transport,
    )
    assert calls == 2
    assert fourth["sha256"] == refreshed["sha256"]


def test_cache_rejects_corrupt_blob_tampered_origin_and_metadata_substitution(
    tmp_path,
) -> None:
    cache_dir = tmp_path / "cache"
    body_a = b"<html>filing A</html>"
    body_b = b"<html>filing B</html>"
    transport, requested = make_transport(
        [
            httpx.Response(200, headers={"Content-Type": "text/html"}, content=body_a),
            httpx.Response(200, headers={"Content-Type": "text/html"}, content=body_b),
            httpx.Response(200, headers={"Content-Type": "text/html"}, content=body_a),
        ]
    )

    first = download_document(
        DOCUMENT_URL,
        tmp_path / "a.html",
        cache_mode="auto",
        cache_dir=cache_dir,
        transport=transport,
    )
    download_document(
        OTHER_DOCUMENT_URL,
        tmp_path / "b.html",
        cache_mode="auto",
        cache_dir=cache_dir,
        transport=transport,
    )
    assert len(requested) == 2

    # Substitute metadata of filing B into filing A's URL slot -> rejected!
    meta_a = cache_dir / "urls" / f"{_http._url_key(DOCUMENT_URL)}.json"
    meta_b = cache_dir / "urls" / f"{_http._url_key(OTHER_DOCUMENT_URL)}.json"
    saved_meta_a = meta_a.read_text(encoding="utf-8")
    meta_a.write_text(meta_b.read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(download.UpstreamError, match="cache miss"):
        download_document(
            DOCUMENT_URL,
            tmp_path / "substituted.html",
            cache_mode="only",
            cache_dir=cache_dir,
            transport=transport,
        )
    assert not (tmp_path / "substituted.html").exists()
    meta_a.write_text(saved_meta_a, encoding="utf-8")

    # Corrupt blob bytes -> only rejects, auto re-fetches and repairs
    blob_path = cache_dir / "blobs" / str(first["sha256"])
    blob_path.write_bytes(b"<html>tampered</html>")
    with pytest.raises(download.UpstreamError, match="cache miss"):
        download_document(
            DOCUMENT_URL,
            tmp_path / "bad.html",
            cache_mode="only",
            cache_dir=cache_dir,
            transport=transport,
        )
    assert not (tmp_path / "bad.html").exists()

    repaired = download_document(
        DOCUMENT_URL,
        tmp_path / "repaired.html",
        cache_mode="auto",
        cache_dir=cache_dir,
        transport=transport,
    )
    assert len(requested) == 3
    assert repaired["sha256"] == first["sha256"]
    assert (tmp_path / "repaired.html").read_bytes() == body_a

    # Tamper metadata final_url outside cnmv.es -> only rejects
    meta = json.loads(meta_a.read_text(encoding="utf-8"))
    meta["final_url"] = "https://evil.example/file"
    meta_a.write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(download.UpstreamError, match="cache miss"):
        download_document(
            DOCUMENT_URL,
            tmp_path / "bad_origin.html",
            cache_mode="only",
            cache_dir=cache_dir,
            transport=transport,
        )


def test_cache_hit_propagates_unwritable_output_without_network_retry(
    tmp_path,
) -> None:
    cache_dir = tmp_path / "cache"
    transport, requested = make_transport(
        [httpx.Response(200, headers={"Content-Type": "text/html"}, content=b"ok")]
    )
    download_document(
        DOCUMENT_URL,
        tmp_path / "seed.html",
        cache_mode="auto",
        cache_dir=cache_dir,
        transport=transport,
    )
    assert len(requested) == 1

    # Output path is an existing directory -> atomic replace raises OSError directly.
    dir_as_output = tmp_path / "as_dir"
    dir_as_output.mkdir()
    with pytest.raises(OSError):
        download_document(
            DOCUMENT_URL,
            dir_as_output,
            cache_mode="auto",
            cache_dir=cache_dir,
            transport=transport,
        )
    assert len(requested) == 1


def test_unwritable_cache_dir_auto_succeeds_and_refresh_raises_oserror(
    tmp_path,
) -> None:
    # File used as cache_dir causes NotADirectoryError / OSError on mkdir.
    blocked_cache = tmp_path / "not-a-dir"
    blocked_cache.write_bytes(b"blocker")
    transport, _ = make_transport(
        [
            httpx.Response(200, content=b"auto-body"),
            httpx.Response(200, content=b"refresh-body"),
        ]
    )

    auto_out = tmp_path / "auto.html"
    prov = download_document(
        DOCUMENT_URL,
        auto_out,
        cache_mode="auto",
        cache_dir=blocked_cache,
        transport=transport,
    )
    assert auto_out.read_bytes() == b"auto-body"
    assert prov["byte_count"] == len(b"auto-body")

    refresh_out = tmp_path / "refresh.html"
    refresh_out.write_bytes(b"existing")
    with pytest.raises(OSError):
        download_document(
            DOCUMENT_URL,
            refresh_out,
            cache_mode="refresh",
            cache_dir=blocked_cache,
            transport=transport,
        )
    assert refresh_out.read_bytes() == b"existing"
    assert list(tmp_path.glob(".*.part")) == []


def test_fetch_page_rejects_off_origin_redirect_and_oversized_body() -> None:
    redirect_transport, _ = make_transport(
        [httpx.Response(302, headers={"Location": "https://example.com/phish"})]
    )
    with pytest.raises(InvalidDocumentUrl, match="final URL"):
        _http.fetch_page(DOCUMENT_URL, transport=redirect_transport)

    oversized_transport, _ = make_transport(
        [httpx.Response(200, stream=ChunkStream([b"abc", b"def"]))]
    )
    with pytest.raises(download.UpstreamError, match="maximum size"):
        _http.fetch_page(DOCUMENT_URL, max_bytes=4, transport=oversized_transport)


def test_pacing_respects_explicit_interval_handles_nan_and_skips_mocked_default(
    monkeypatch,
) -> None:
    sleeps: list[float] = []
    now = [0.0]

    def fake_monotonic() -> float:
        return now[0]

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(_http.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(_http.time, "sleep", fake_sleep)
    monkeypatch.setattr(_http, "_last_request_at", None)

    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=b"ok"))
    _http.fetch_page(DOCUMENT_URL, transport=transport)
    _http.fetch_page(DOCUMENT_URL, transport=transport)
    assert sleeps == []

    # Even when monotonic starts at 0.0, consecutive paced calls sleep properly.
    _http.fetch_page(DOCUMENT_URL, transport=transport, min_interval=0.5)
    _http.fetch_page(DOCUMENT_URL, transport=transport, min_interval=0.5)
    # Non-finite interval falls back to DEFAULT_MIN_INTERVAL.
    _http.fetch_page(DOCUMENT_URL, transport=transport, min_interval=float("nan"))
    assert sleeps == [0.5, _http.DEFAULT_MIN_INTERVAL]
