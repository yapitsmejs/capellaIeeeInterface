"""Live S3 resume smoke: verify HTTP Range resume against the real endpoint.

Phase 6 cross-cutting risk: confirm partial-file resume works against the real
S3 ``Accept-Ranges`` endpoint with a small asset (a thumbnail) before trusting
it on multi-GB GeoTIFFs. Downloads a thumbnail fully, then creates a partial
(via a Range request) and resumes it with ``downloadAsset``, asserting the
resumed file's size and bytes match the full download. Throwaway probe (not
part of the test suite). Uses the real network.
"""

from __future__ import annotations

import hashlib
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urljoin

import httpx

from capellaIeeeInterface import COLLECTION_URL
from capellaIeeeInterface.catalogReader import extractItem
from capellaIeeeInterface.downloader import downloadAsset

_MAX_ATTEMPTS = 5


def _fetchJsonWithRetry(client: httpx.Client, url: str) -> dict[str, object]:
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            resp = client.get(url, timeout=30.0)
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPError:
            if attempt == _MAX_ATTEMPTS:
                raise
            time.sleep(2.0 * attempt)
    raise RuntimeError("unreachable")


def _contentLength(client: httpx.Client, href: str) -> int:
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            resp = client.head(href, timeout=30.0)
            resp.raise_for_status()
            length = resp.headers.get("Content-Length")
            if length is None:
                raise RuntimeError(f"no Content-Length for {href}")
            acceptRanges = resp.headers.get("Accept-Ranges", "(none)")
            print(f"  Accept-Ranges: {acceptRanges}", flush=True)
            return int(length)
        except httpx.HTTPError:
            if attempt == _MAX_ATTEMPTS:
                raise
            time.sleep(2.0 * attempt)
    raise RuntimeError("unreachable")


def main() -> None:
    with httpx.Client(timeout=60.0, headers={"Accept": "application/json"}) as client:
        collection = _fetchJsonWithRetry(client, COLLECTION_URL)
        itemHref = next(
            urljoin(COLLECTION_URL, link["href"])
            for link in collection.get("links", [])
            if link.get("rel") == "item"
        )
        item = extractItem(_fetchJsonWithRetry(client, itemHref))
        thumbHref = item.assets.get("thumbnail")
        if thumbHref is None:
            raise RuntimeError(f"item {item.id} has no thumbnail asset")
        print(f"item: {item.id}", flush=True)
        print(f"thumbnail: {thumbHref}", flush=True)
        expected = _contentLength(client, thumbHref)
        print(f"Content-Length: {expected} bytes", flush=True)

        # 1. Full download.
        with tempfile.TemporaryDirectory() as tmp:
            full = Path(tmp) / "full.png"
            result = downloadAsset(thumbHref, full, expected)
            print(f"full download: {result.bytes} bytes (skipped={result.skipped})", flush=True)
            assert result.bytes == expected
            fullDigest = hashlib.sha256(full.read_bytes()).hexdigest()

            # 2. Partial via a Range request, then resume.
            partial = Path(tmp) / "partial.png"
            half = expected // 2
            resp = client.get(thumbHref, headers={"Range": f"bytes=0-{half - 1}"}, timeout=30.0)
            resp.raise_for_status()
            assert resp.status_code == 206, f"expected 206, got {resp.status_code}"
            partial.write_bytes(resp.content)
            print(f"partial seed: {partial.stat().st_size} bytes (status 206)", flush=True)

            resumed = downloadAsset(thumbHref, partial, expected)
            print(f"resumed: {resumed.bytes} bytes (skipped={resumed.skipped})", flush=True)
            assert resumed.bytes == expected
            resumedDigest = hashlib.sha256(partial.read_bytes()).hexdigest()

            assert resumedDigest == fullDigest, "resumed bytes differ from full download!"
            print("OK: resumed file matches full download (size + SHA-256)", flush=True)


if __name__ == "__main__":
    sys.exit(main())
