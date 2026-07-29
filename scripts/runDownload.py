"""End-to-end v1 runner (the F5 entry): download the selected stacks.

Ties Phases 1-6 together: resiliently load the catalog -> cluster AOIs ->
metadata pre-pass (reusing the on-disk cache) -> group geometries -> select
(products + min/max per group) -> estimate sizes (HEAD) -> confirm against free
disk space with a y/N prompt -> resumable download into
``<downloadRoot>/<aoi>/<groupId>/<itemId>/``, copying each item's cached
``_extended.json`` alongside the data.

Examples::

    uv run python scripts/runDownload.py --dry-run          # estimate + confirm, no download
    uv run python scripts/runDownload.py                     # defaults: GEO, min 20, max 30
    uv run python scripts/runDownload.py --products all --max-per-group all
    uv run python scripts/runDownload.py --download-root D:/capella --yes
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from urllib.parse import urljoin

import httpx

from capellaIeeeInterface import COLLECTION_URL
from capellaIeeeInterface.catalogReader import CatalogItem, extractItem
from capellaIeeeInterface.clusterAreas import clusterAreas
from capellaIeeeInterface.downloader import downloadAll
from capellaIeeeInterface.groupGeometries import groupGeometries
from capellaIeeeInterface.metadataPrepass import metadataPrepass
from capellaIeeeInterface.selectAndEstimate import (
    DEFAULT_MAX_PER_GROUP,
    DEFAULT_MIN_PER_GROUP,
    confirmDownload,
    estimateTotalBytes,
    selectForDownload,
)

_CACHE_DIR = Path(".cache/extendedMetadata")
_MAX_ATTEMPTS = 5
_PRODUCT_CHOICES = {"geo": {"GEO"}, "slc": {"SLC"}, "all": {"GEO", "SLC"}}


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


def _makeSizeFetcher(client: httpx.Client):
    def fetchSize(href: str) -> int:
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                resp = client.head(href, timeout=30.0)
                resp.raise_for_status()
                length = resp.headers.get("Content-Length")
                if length is None:
                    raise ValueError(f"no Content-Length for {href}")
                return int(length)
            except httpx.HTTPError:
                if attempt == _MAX_ATTEMPTS:
                    raise
                time.sleep(2.0 * attempt)
        raise RuntimeError("unreachable")

    return fetchSize


def _fetchBytesWithRetry(client: httpx.Client, url: str) -> bytes:
    """GET ``url`` as bytes, retrying transient HTTP/transport errors."""
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            resp = client.get(url, timeout=30.0)
            resp.raise_for_status()
            return resp.content
        except httpx.HTTPError:
            if attempt == _MAX_ATTEMPTS:
                raise
            time.sleep(2.0 * attempt)
    raise RuntimeError("unreachable")


def _makeMetadataFetcher(
    itemsById: dict[str, CatalogItem], cacheDir: Path, client: httpx.Client
) -> Callable[[str], bytes | None]:
    """Build a ``getMetadata(itemId)`` that reads the cache or fetches on miss.

    The prepass caches extended metadata only for the primary sibling of each
    collect, so a selected non-primary item's metadata may be absent. Fetch it
    on demand (and cache it) so every downloaded stack still gets its own
    ``_extended.json``. A fetch failure warns and returns None rather than
    aborting the data download.
    """

    def get(itemId: str) -> bytes | None:
        cacheFile = cacheDir / f"{itemId}_extended.json"
        if cacheFile.exists():
            return cacheFile.read_bytes()
        href = itemsById[itemId].assets["metadata"]
        try:
            data = _fetchBytesWithRetry(client, href)
        except httpx.HTTPError:
            print(f"  warning: could not fetch metadata for {itemId}", flush=True)
            return None
        cacheFile.write_bytes(data)
        return data

    return get


def _maxPerGroupType(value: str) -> int | None:
    if value.lower() == "all":
        return None
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be an int or 'all'") from None
    if n < 1:
        raise argparse.ArgumentTypeError("must be >= 1 or 'all'")
    return n


def _loadCatalog() -> list[CatalogItem]:
    with httpx.Client(timeout=60.0, headers={"Accept": "application/json"}) as client:
        collection = _fetchJsonWithRetry(client, COLLECTION_URL)
        itemHrefs = [
            urljoin(COLLECTION_URL, link["href"])
            for link in collection.get("links", [])
            if link.get("rel") == "item"
        ]
        print(f"collection has {len(itemHrefs)} item links", flush=True)
        items: list[CatalogItem] = []
        for i, href in enumerate(itemHrefs, start=1):
            items.append(extractItem(_fetchJsonWithRetry(client, href)))
            if i % 200 == 0:
                print(f"  ...{i} items", flush=True)
        print(f"loaded {len(items)} catalog items", flush=True)
    return items


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download the selected Capella SAR stacks.")
    parser.add_argument(
        "--download-root", default="downloads", help="root for <aoi>/<group>/<item>/ layout"
    )
    parser.add_argument(
        "--products",
        choices=sorted(_PRODUCT_CHOICES),
        default="geo",
        help="product types to select (default: geo)",
    )
    parser.add_argument(
        "--min-per-group",
        type=int,
        default=DEFAULT_MIN_PER_GROUP,
        help="drop groups with fewer than this many members (default: %(default)s)",
    )
    parser.add_argument(
        "--max-per-group",
        type=_maxPerGroupType,
        default=DEFAULT_MAX_PER_GROUP,
        help="latest N per group, or 'all' (default: %(default)s)",
    )
    parser.add_argument(
        "--yes", action="store_true", help="skip the y/N prompt (disk check still runs)"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="estimate + confirm, then stop (no download)"
    )
    args = parser.parse_args(argv)

    products = _PRODUCT_CHOICES[args.products]
    downloadRoot = Path(args.download_root)

    items = _loadCatalog()
    itemsById = {it.id: it for it in items}

    aoi = clusterAreas(items)
    print(f"clustered into {len(set(aoi.values()))} areas of interest", flush=True)
    apc = metadataPrepass(items, _CACHE_DIR)
    print(f"extracted vectors for {len(apc)} items", flush=True)
    groups = groupGeometries(items, aoi, apc)
    print(f"formed {len(groups)} groups", flush=True)

    selected = selectForDownload(
        groups,
        itemsById,
        products=products,
        minPerGroup=args.min_per_group,
        maxPerGroup=args.max_per_group,
    )
    if not selected:
        print("nothing selected with the given filters; nothing to download.", flush=True)
        return 0
    print(
        f"selected {len(selected)} assets across "
        f"{len({(a.areaOfInterestId, a.groupId) for a in selected})} groups "
        f"(products={sorted(products)}, min={args.min_per_group}, max={args.max_per_group})",
        flush=True,
    )

    print("HEADing selected assets for Content-Length ...", flush=True)
    with httpx.Client(timeout=60.0) as client:
        estimate = estimateTotalBytes(selected, fetchSize=_makeSizeFetcher(client))
    print(
        f"bounded total: {estimate.totalBytes} bytes ({estimate.totalBytes / 1e9:.2f} GB) "
        f"across {len(estimate.perGroup)} groups",
        flush=True,
    )

    if args.dry_run:
        print("dry run: skipping download.", flush=True)
        return 0

    if args.yes:
        confirmed = confirmDownload(estimate, downloadRoot, confirm=lambda prompt: True)
    else:
        confirmed = confirmDownload(estimate, downloadRoot)
    if not confirmed.allowed:
        print(f"aborted: {confirmed.reason}", flush=True)
        return 1

    print(f"downloading into {downloadRoot.resolve()} ...", flush=True)
    with httpx.Client(timeout=60.0) as metaClient:
        getMetadata = _makeMetadataFetcher(itemsById, _CACHE_DIR, metaClient)
        results = downloadAll(
            selected, itemsById, estimate, downloadRoot, getMetadata=getMetadata
        )
    skipped = sum(1 for r in results if r.skipped)
    print(
        f"done: {len(results)} assets ({skipped} already complete, "
        f"{len(results) - skipped} downloaded), {sum(r.bytes for r in results)} bytes on disk",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
