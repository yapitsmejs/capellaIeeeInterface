from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from capellaIeeeInterface import downloader
from capellaIeeeInterface.catalogReader import CatalogItem
from capellaIeeeInterface.downloader import DownloadResult, downloadAll, downloadAsset
from capellaIeeeInterface.selectAndEstimate import SelectedAsset, SelectionEstimate


def _asset(itemId: str = "item-1", href: str = "https://x/a.tif") -> SelectedAsset:
    return SelectedAsset(itemId, "grp-001", "aoi-001", href, datetime(2025, 1, 1, tzinfo=UTC))


def _makeServer(
    fullContent: bytes,
    *,
    dropAfter: int | None = None,
    failFirst: int = 0,
):
    """Stateful mock server honouring Range, optionally dropping/truncating and failing.

    Returns ``(handler, state)`` where ``state`` records call count.
    """
    state = {"calls": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        state["calls"] += 1
        if state["calls"] <= failFirst:
            raise httpx.ConnectError("transient", request=req)
        start = 0
        rangeHeader = req.headers.get("range")
        if rangeHeader:
            start = int(rangeHeader.split("=")[1].split("-")[0])
        end = len(fullContent)
        if dropAfter is not None:
            end = min(end, start + dropAfter)
        body = fullContent[start:end]
        total = len(fullContent)
        if start == 0 and end == total:
            return httpx.Response(200, content=body, headers={"Content-Length": str(len(body))})
        return httpx.Response(
            206,
            content=body,
            headers={
                "Content-Length": str(len(body)),
                "Content-Range": f"bytes {start}-{end - 1}/{total}",
            },
        )

    return handler, state


# --- downloadAsset: full / skip ---


def testDownloadAsset_downloadsFullFileWhenAbsent(tmp_path: Path) -> None:
    content = b"hello, resumable world"
    handler, _ = _makeServer(content)
    transport = httpx.MockTransport(handler)
    target = tmp_path / "a.tif"

    result = downloadAsset("https://x/a.tif", target, len(content), transport=transport)

    assert target.read_bytes() == content
    assert result.bytes == len(content)
    assert not result.skipped


def testDownloadAsset_skipsWhenAlreadyComplete(tmp_path: Path) -> None:
    content = b"already here"
    target = tmp_path / "a.tif"
    target.write_bytes(content)

    def boom(req: httpx.Request) -> httpx.Response:
        raise AssertionError("should not fetch a complete file")

    result = downloadAsset(
        "https://x/a.tif", target, len(content), transport=httpx.MockTransport(boom)
    )

    assert result.skipped
    assert result.bytes == len(content)
    assert target.read_bytes() == content


def testDownloadAsset_createsParentDirs(tmp_path: Path) -> None:
    content = b"x"
    handler, _ = _makeServer(content)
    target = tmp_path / "nested" / "deep" / "a.tif"

    downloadAsset("https://x/a.tif", target, 1, transport=httpx.MockTransport(handler))

    assert target.read_bytes() == content


# --- resume ---


def testDownloadAsset_resumesFromPartialFile(tmp_path: Path) -> None:
    content = b"0123456789ABCDEF"  # 16 bytes
    target = tmp_path / "a.tif"
    target.write_bytes(content[:7])  # partial: first 7 bytes

    handler, state = _makeServer(content)
    downloadAsset("https://x/a.tif", target, len(content), transport=httpx.MockTransport(handler))

    assert target.read_bytes() == content
    # The one request must have asked for bytes 7- (Range resume), not a full GET.
    assert state["calls"] == 1


def testDownloadAsset_simulatedInterruptionResumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(downloader, "_SLEEP", lambda s: None)
    content = b"0123456789ABCDEF" * 4  # 64 bytes
    handler, state = _makeServer(content, dropAfter=16)  # each request yields 16 bytes
    target = tmp_path / "a.tif"

    downloadAsset("https://x/a.tif", target, len(content), transport=httpx.MockTransport(handler))

    assert target.read_bytes() == content
    assert state["calls"] == 4  # 4 transfers of 16 bytes each


# --- retry / errors ---


def testDownloadAsset_retriesTransientErrorThenSucceeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(downloader, "_SLEEP", lambda s: None)
    content = b"retry me"
    handler, state = _makeServer(content, failFirst=2)
    target = tmp_path / "a.tif"

    downloadAsset("https://x/a.tif", target, len(content), transport=httpx.MockTransport(handler))

    assert target.read_bytes() == content
    assert state["calls"] == 3  # 2 failures + 1 success


def testDownloadAsset_raisesAfterMaxAttempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(downloader, "_SLEEP", lambda s: None)
    handler, state = _makeServer(b"x", failFirst=100)  # always fails
    target = tmp_path / "a.tif"

    with pytest.raises(httpx.HTTPError):
        downloadAsset(
            "https://x/a.tif", target, 1, transport=httpx.MockTransport(handler), maxAttempts=3
        )

    assert state["calls"] == 3


def testDownloadAsset_raisesWhenStreamNeverCompletes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(downloader, "_SLEEP", lambda s: None)
    target = tmp_path / "a.tif"

    # Server always returns a short body (200, ignoring Range) so the file never
    # reaches the expected size -- the incomplete-after-max-attempts path.
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"short", headers={"Content-Length": "5"})

    with pytest.raises(RuntimeError, match="incomplete after"):
        downloadAsset(
            "https://x/a.tif", target, 20, transport=httpx.MockTransport(handler), maxAttempts=3
        )

    assert target.read_bytes() == b"short"


def testDownloadAsset_oversizePartialRestarts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(downloader, "_SLEEP", lambda s: None)
    content = b"correct"
    target = tmp_path / "a.tif"
    target.write_bytes(b"X" * 99)  # oversize corrupt partial

    handler, state = _makeServer(content)
    downloadAsset("https://x/a.tif", target, len(content), transport=httpx.MockTransport(handler))

    assert target.read_bytes() == content
    assert state["calls"] == 1


def testDownloadAsset_serverIgnoresRangeRestartsFromZero(tmp_path: Path) -> None:
    content = b"full-content-here"
    target = tmp_path / "a.tif"
    target.write_bytes(content[:5])  # partial

    # Server always returns the full body with 200, ignoring Range.
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=content, headers={"Content-Length": str(len(content))})

    downloadAsset("https://x/a.tif", target, len(content), transport=httpx.MockTransport(handler))

    assert target.read_bytes() == content


# --- checksum ---


def testDownloadAsset_skipsWhenChecksumMatches(tmp_path: Path) -> None:
    content = b"check me"
    target = tmp_path / "a.tif"
    target.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()

    def boom(req: httpx.Request) -> httpx.Response:
        raise AssertionError("should not fetch")

    result = downloadAsset(
        "https://x/a.tif",
        target,
        len(content),
        transport=httpx.MockTransport(boom),
        expectedSha256=digest,
    )

    assert result.skipped


def testDownloadAsset_redownloadsWhenChecksumMismatches(tmp_path: Path) -> None:
    content = b"good content"
    target = tmp_path / "a.tif"
    target.write_bytes(b"corrupt but right length")  # wrong bytes, matching-ish length? no
    # Make the corrupt file exactly the expected length so the skip path engages,
    # then the checksum must force a re-download.
    corrupt = b"c" * len(content)
    target.write_bytes(corrupt)
    goodDigest = hashlib.sha256(content).hexdigest()

    handler, _ = _makeServer(content)
    result = downloadAsset(
        "https://x/a.tif",
        target,
        len(content),
        transport=httpx.MockTransport(handler),
        expectedSha256=goodDigest,
    )

    assert not result.skipped
    assert target.read_bytes() == content


def testDownloadAsset_raisesWhenFinalChecksumMismatches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(downloader, "_SLEEP", lambda s: None)
    content = b"abcdef"
    target = tmp_path / "a.tif"
    handler, _ = _makeServer(content)

    with pytest.raises(RuntimeError, match="checksum mismatch"):
        downloadAsset(
            "https://x/a.tif",
            target,
            len(content),
            transport=httpx.MockTransport(handler),
            expectedSha256="00" * 32,  # wrong digest
        )


# --- downloadAll: layout ---


def _catalogItem(itemId: str, dataHref: str, metaHref: str) -> CatalogItem:
    return CatalogItem(
        id=itemId,
        datetime=datetime(2025, 1, 1, tzinfo=UTC),
        bbox=[0.0, 0.0, 1.0, 1.0],
        geometry={"type": "Polygon", "coordinates": []},
        productType="GEO",
        observationDirection="left",
        orbitState="ascending",
        polarization="HH",
        platform="capella-13",
        assets={"data": dataHref, "metadata": metaHref},
    )


def _estimateFor(assets: list[SelectedAsset], sizes: dict[str, int]) -> SelectionEstimate:
    total = sum(sizes.values())
    perGroup: dict[str, int] = {}
    for a in assets:
        key = f"{a.areaOfInterestId}/{a.groupId}"
        perGroup[key] = perGroup.get(key, 0) + sizes[a.itemId]
    return SelectionEstimate(
        assets=tuple(assets),
        totalBytes=total,
        perGroup=perGroup,
        perAsset=sizes,
    )


def testDownloadAll_writesEachAssetToAoiGroupItemLayout(tmp_path: Path) -> None:
    assets = [
        _asset("item-1", "https://x/item-1.tif"),
        SelectedAsset(
            "item-2", "grp-002", "aoi-002", "https://x/item-2.tif", datetime(2025, 1, 2, tzinfo=UTC)
        ),
    ]
    itemsById = {
        "item-1": _catalogItem("item-1", "https://x/item-1.tif", "https://x/item-1_extended.json"),
        "item-2": _catalogItem("item-2", "https://x/item-2.tif", "https://x/item-2_extended.json"),
    }
    estimate = _estimateFor(assets, {"item-1": 100, "item-2": 200})
    calls: list[tuple[str, Path, int]] = []

    def fakeDownload(href: str, target: Path, expectedSize: int) -> DownloadResult:
        calls.append((href, target, expectedSize))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x" * expectedSize)
        return DownloadResult(target, expectedSize, skipped=False)

    def getMetadata(itemId: str) -> bytes | None:
        return f'{{"id":"{itemId}"}}'.encode()

    results = downloadAll(
        assets, itemsById, estimate, tmp_path, downloadData=fakeDownload, getMetadata=getMetadata
    )

    assert len(results) == 2
    assert calls == [
        ("https://x/item-1.tif", tmp_path / "aoi-001" / "grp-001" / "item-1" / "item-1.tif", 100),
        ("https://x/item-2.tif", tmp_path / "aoi-002" / "grp-002" / "item-2" / "item-2.tif", 200),
    ]
    assert (tmp_path / "aoi-001" / "grp-001" / "item-1" / "item-1_extended.json").read_bytes() == (
        b'{"id":"item-1"}'
    )
    assert (tmp_path / "aoi-002" / "grp-002" / "item-2" / "item-2_extended.json").read_bytes() == (
        b'{"id":"item-2"}'
    )


def testDownloadAll_skipsMetadataWhenProviderReturnsNone(tmp_path: Path) -> None:
    assets = [_asset("item-1", "https://x/item-1.tif")]
    itemsById = {"item-1": _catalogItem("item-1", "https://x/item-1.tif", "https://x/m.json")}
    estimate = _estimateFor(assets, {"item-1": 10})

    def fakeDownload(href: str, target: Path, expectedSize: int) -> DownloadResult:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x" * expectedSize)
        return DownloadResult(target, expectedSize, skipped=False)

    downloadAll(
        assets, itemsById, estimate, tmp_path, downloadData=fakeDownload, getMetadata=lambda i: None
    )

    itemDir = tmp_path / "aoi-001" / "grp-001" / "item-1"
    assert (itemDir / "item-1.tif").exists()
    assert not list(itemDir.glob("*.json"))


def testDownloadAll_omitsMetadataWhenNoProvider(tmp_path: Path) -> None:
    assets = [_asset("item-1", "https://x/item-1.tif")]
    itemsById = {"item-1": _catalogItem("item-1", "https://x/item-1.tif", "https://x/m.json")}
    estimate = _estimateFor(assets, {"item-1": 10})

    def fakeDownload(href: str, target: Path, expectedSize: int) -> DownloadResult:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x" * expectedSize)
        return DownloadResult(target, expectedSize, skipped=False)

    downloadAll(assets, itemsById, estimate, tmp_path, downloadData=fakeDownload)

    itemDir = tmp_path / "aoi-001" / "grp-001" / "item-1"
    assert (itemDir / "item-1.tif").exists()
    assert not list(itemDir.glob("*.json"))
