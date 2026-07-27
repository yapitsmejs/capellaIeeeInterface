"""Resumable, reliable download of the selected data assets.

Phase 6 of the development plan: stream each selected asset to its target path
with ``httpx`` + HTTP ``Range`` so a partial file is *continued*, not restarted.
A transient HTTP/transport error is retried with backoff; an interrupted transfer
resumes from the on-disk partial on the next attempt (or the next run). A fully
present, correct file is skipped (idempotent). Final size is verified against
the expected ``Content-Length`` (and an optional SHA-256 checksum). Only a user
interrupt ends the run -- a rerun completes the set.

``downloadAll`` ties Phases 1-6 together: download every selected data asset
into ``<downloadRoot>/<aoi>/<groupId>/<itemId>/`` and place the item's
``_extended.json`` alongside it.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import httpx

from capellaIeeeInterface.catalogReader import CatalogItem
from capellaIeeeInterface.selectAndEstimate import SelectedAsset, SelectionEstimate

__all__ = ["DownloadResult", "downloadAsset", "downloadAll"]

_MAX_ATTEMPTS = 5
_SLEEP: Callable[[float], None] = time.sleep
_CHUNK = 1 << 20  # 1 MiB stream/write chunk


@dataclass(frozen=True)
class DownloadResult:
    """Outcome of one asset download.

    Attributes:
        path: The file the asset was written to.
        bytes: The final on-disk size (== the expected size on success).
        skipped: True if the asset was already present and correct.
    """

    path: Path
    bytes: int
    skipped: bool


def downloadAsset(
    href: str,
    target: Path,
    expectedSize: int,
    *,
    transport: httpx.BaseTransport | None = None,
    expectedSha256: str | None = None,
    maxAttempts: int = _MAX_ATTEMPTS,
) -> DownloadResult:
    """Download (or resume) one asset to ``target``, verifying its size.

    If ``target`` already exists with the expected size (and matching checksum
    when ``expectedSha256`` is given), it is left untouched (idempotent skip).
    Otherwise the asset is fetched with HTTP ``Range`` from the current partial
    size and appended; transient HTTP/transport errors and short reads are
    retried with backoff, resuming from the partial each time. The loop is
    bounded by ``maxAttempts`` transfer attempts.

    Args:
        href: The asset href to download.
        target: Destination file path (parent dirs are created).
        expectedSize: Expected ``Content-Length``; the final file must match it.
        transport: Injected ``httpx`` transport for tests (no real network).
        expectedSha256: Optional hex SHA-256 digest to verify the final file.
        maxAttempts: Maximum transfer attempts before giving up.

    Returns:
        A ``DownloadResult``.

    Raises:
        httpx.HTTPError: If a transient error exhausts ``maxAttempts``.
        RuntimeError: If the file is still incomplete or oversize after
            ``maxAttempts``, or the final size/checksum does not match.
    """
    if target.exists() and target.stat().st_size == expectedSize:
        if expectedSha256 is None or _sha256Matches(target, expectedSha256):
            return DownloadResult(target, expectedSize, skipped=True)
        # Present but checksum mismatch: re-download.
        target.write_bytes(b"")

    target.parent.mkdir(parents=True, exist_ok=True)
    attempt = 0
    while True:
        partial = target.stat().st_size if target.exists() else 0
        if partial > expectedSize:
            target.write_bytes(b"")
            partial = 0
        headers = {"Range": f"bytes={partial}-"} if partial > 0 else {}
        try:
            with httpx.Client(transport=transport, timeout=60.0) as client:
                with client.stream("GET", href, headers=headers) as resp:
                    resp.raise_for_status()
                    mode = "ab" if resp.status_code == 206 else "wb"
                    with target.open(mode) as f:
                        for chunk in resp.iter_bytes(_CHUNK):
                            f.write(chunk)
        except httpx.HTTPError:
            attempt += 1
            if attempt >= maxAttempts:
                raise
            _SLEEP(2.0 * attempt)
            continue
        size = target.stat().st_size
        if size == expectedSize:
            break
        attempt += 1
        if attempt >= maxAttempts:
            raise RuntimeError(f"incomplete after {maxAttempts} attempts: {size}/{expectedSize}")
        _SLEEP(2.0 * attempt)

    if expectedSha256 is not None and not _sha256Matches(target, expectedSha256):
        raise RuntimeError(f"checksum mismatch for {target}")
    return DownloadResult(target, target.stat().st_size, skipped=False)


def downloadAll(
    selected: Sequence[SelectedAsset],
    itemsById: Mapping[str, CatalogItem],
    estimate: SelectionEstimate,
    downloadRoot: Path,
    *,
    downloadData: Callable[..., DownloadResult] = downloadAsset,
    getMetadata: Callable[[str], bytes | None] | None = None,
) -> list[DownloadResult]:
    """Download every selected asset into ``<downloadRoot>/<aoi>/<groupId>/<itemId>/``.

    Each selected data asset is written to
    ``<downloadRoot>/<areaOfInterestId>/<groupId>/<itemId>/<dataFilename>`` via
    ``downloadData`` (the data asset's basename is preserved). When
    ``getMetadata`` is provided, the item's ``_extended.json`` is also placed in
    the same item folder so each downloaded stack is self-describing.

    Args:
        selected: Selected assets (e.g. from ``selectForDownload``).
        itemsById: ``{item id: CatalogItem}`` covering every selected item.
        estimate: Size estimate providing each asset's expected size.
        downloadRoot: Root directory for the on-disk layout.
        downloadData: Asset downloader (``(href, target, expectedSize, ...)``);
            injected in tests.
        getMetadata: Returns the item's extended-metadata bytes for an item id
            (or ``None`` to skip); injected in tests.

    Returns:
        One ``DownloadResult`` per selected asset, in selection order.
    """
    results: list[DownloadResult] = []
    for a in selected:
        item = itemsById[a.itemId]
        itemDir = downloadRoot / a.areaOfInterestId / a.groupId / a.itemId
        itemDir.mkdir(parents=True, exist_ok=True)
        dataPath = itemDir / _basename(a.href)
        results.append(downloadData(a.href, dataPath, estimate.perAsset[a.itemId]))
        if getMetadata is not None:
            metadata = getMetadata(a.itemId)
            if metadata is not None:
                metaHref = item.assets["metadata"]
                (itemDir / _basename(metaHref)).write_bytes(metadata)
    return results


def _basename(href: str) -> str:
    """Return the final path segment of ``href`` (the asset filename)."""
    return href.rsplit("/", 1)[-1]


def _sha256Matches(path: Path, expected: str) -> bool:
    """True if ``path``'s SHA-256 hex digest equals ``expected``."""
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest() == expected
