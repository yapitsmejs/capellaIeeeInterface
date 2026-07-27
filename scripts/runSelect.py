"""Live selection + estimate: select assets per group and HEAD their sizes.

Phase 5 validation run: resiliently load the catalog, cluster AOIs, run the
metadata pre-pass (reusing the on-disk cache), group geometries, then
``selectForDownload`` with the default min/max (min=20, max=50, GEO only) and
``estimateTotalBytes`` by HEADing each selected data asset's Content-Length.
Reports how many groups the minimum gate drops, the selected asset count, and
the bounded total. Throwaway probe (not part of the test suite); does not
download or prompt.
"""

from __future__ import annotations

import sys
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urljoin

import httpx

from capellaIeeeInterface import COLLECTION_URL
from capellaIeeeInterface.catalogReader import extractItem
from capellaIeeeInterface.clusterAreas import clusterAreas
from capellaIeeeInterface.groupGeometries import groupGeometries
from capellaIeeeInterface.metadataPrepass import metadataPrepass
from capellaIeeeInterface.selectAndEstimate import (
    DEFAULT_MAX_PER_GROUP,
    DEFAULT_MIN_PER_GROUP,
    DEFAULT_PRODUCTS,
    estimateTotalBytes,
    selectForDownload,
)

_CACHE_DIR = Path(".cache/extendedMetadata")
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


def main() -> None:
    with httpx.Client(timeout=60.0, headers={"Accept": "application/json"}) as client:
        collection = _fetchJsonWithRetry(client, COLLECTION_URL)
        itemHrefs = [
            urljoin(COLLECTION_URL, link["href"])
            for link in collection.get("links", [])
            if link.get("rel") == "item"
        ]
        print(f"collection has {len(itemHrefs)} item links", flush=True)
        items = []
        for i, href in enumerate(itemHrefs, start=1):
            items.append(extractItem(_fetchJsonWithRetry(client, href)))
            if i % 200 == 0:
                print(f"  ...{i} items", flush=True)
        print(f"loaded {len(items)} catalog items", flush=True)

    itemsById = {it.id: it for it in items}
    aoi = clusterAreas(items)
    apc = metadataPrepass(items, _CACHE_DIR)
    groups = groupGeometries(items, aoi, apc)
    print(
        f"clustered {len(items)} items into {len(set(aoi.values()))} AOIs, {len(groups)} groups",
        flush=True,
    )

    # Show the effect of the minimum gate (default 20) across all product types.
    eligible = [g for g in groups if len(g.itemIds) >= DEFAULT_MIN_PER_GROUP]
    dropped = [g for g in groups if len(g.itemIds) < DEFAULT_MIN_PER_GROUP]
    print(
        f"minimum gate (>= {DEFAULT_MIN_PER_GROUP}): {len(eligible)} groups eligible, "
        f"{len(dropped)} groups dropped",
        flush=True,
    )
    print(f"  dropped group sizes: {sorted(len(g.itemIds) for g in dropped)}", flush=True)

    print(
        f"selecting with products={sorted(DEFAULT_PRODUCTS)}, "
        f"min={DEFAULT_MIN_PER_GROUP}, max={DEFAULT_MAX_PER_GROUP} ...",
        flush=True,
    )
    selected = selectForDownload(
        groups,
        itemsById,
        products=DEFAULT_PRODUCTS,
        minPerGroup=DEFAULT_MIN_PER_GROUP,
        maxPerGroup=DEFAULT_MAX_PER_GROUP,
    )
    print(
        f"selected {len(selected)} assets across "
        f"{len({(a.areaOfInterestId, a.groupId) for a in selected})} groups",
        flush=True,
    )
    perGroupCount = Counter((a.areaOfInterestId, a.groupId) for a in selected)
    print(
        f"  assets per selected group: min={min(perGroupCount.values())} "
        f"max={max(perGroupCount.values())} (cap {DEFAULT_MAX_PER_GROUP})",
        flush=True,
    )

    print("HEADing selected assets for Content-Length ...", flush=True)
    with httpx.Client(timeout=60.0) as client:
        estimate = estimateTotalBytes(selected, fetchSize=_makeSizeFetcher(client))
    print(
        f"bounded total: {estimate.totalBytes} bytes "
        f"({estimate.totalBytes / 1e9:.2f} GB) across {len(estimate.perGroup)} groups",
        flush=True,
    )
    for groupId, size in sorted(estimate.perGroup.items(), key=lambda kv: kv[1], reverse=True)[:10]:
        print(f"  {groupId}: {size} bytes ({size / 1e9:.2f} GB)", flush=True)


if __name__ == "__main__":
    sys.exit(main())
