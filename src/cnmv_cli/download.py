from __future__ import annotations

from pathlib import Path

import httpx

from ._http import (
    MAX_DOWNLOAD_BYTES,
    CacheMode,
    InvalidDocumentUrl,
    UpstreamError,
    download_to_path,
)

__all__ = [
    "MAX_DOWNLOAD_BYTES",
    "CacheMode",
    "InvalidDocumentUrl",
    "UpstreamError",
    "download_document",
]


def download_document(
    url: str,
    output: Path,
    *,
    cache_mode: CacheMode | str = CacheMode.off,
    cache_dir: Path | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, object]:
    return download_to_path(
        url,
        output,
        max_bytes=MAX_DOWNLOAD_BYTES,
        cache_mode=cache_mode,
        cache_dir=cache_dir,
        transport=transport,
    )
