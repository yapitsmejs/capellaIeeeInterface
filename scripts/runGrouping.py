"""Live geometry grouping: cluster AOIs, extract APC vectors, group by geometry.

Phase 4 validation run: resiliently load the catalog (httpx + retry), cluster
areas, run the metadata pre-pass (reusing the on-disk cache from runPrepass.py
so no extended metadata is refetched), then group geometries over all items.
Reports the group count, size distribution, and DoD invariants (every item
assigned exactly once; every pair within a group within +-2deg on both vectors).
Throwaway probe (not part of the test suite); writes groups.json for inspection.
"""

from __future__ import annotations

import json
import sys
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urljoin

import httpx

from capellaIeeeInterface import COLLECTION_URL
from capellaIeeeInterface.catalogReader import extractItem
from capellaIeeeInterface.clusterAreas import clusterAreas
from capellaIeeeInterface.groupGeometries import (
    DEFAULT_TOLERANCE_DEGREES,
    _angleDegrees,
    groupGeometries,
    groupsToIndex,
)
from capellaIeeeInterface.metadataPrepass import metadataPrepass

_CACHE_DIR = Path(".cache/extendedMetadata")
_GROUPS_JSON = Path(".cache/groups.json")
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

    aoi = clusterAreas(items)
    print(f"clustered into {len(set(aoi.values()))} areas of interest", flush=True)

    print(f"reading cached extended metadata from {_CACHE_DIR.resolve()} ...", flush=True)
    apc = metadataPrepass(items, _CACHE_DIR)
    print(f"extracted vectors for {len(apc)} items", flush=True)

    groups = groupGeometries(items, aoi, apc)
    print(
        f"formed {len(groups)} groups across {len({g.areaOfInterestId for g in groups})} AOIs",
        flush=True,
    )

    # DoD invariant 1: every item assigned exactly once.
    assigned = [id_ for g in groups for id_ in g.itemIds]
    assert len(assigned) == len(set(assigned)), "duplicate assignment"
    assert set(assigned) == {it.id for it in items}, "not every item assigned"
    print(f"DoD: all {len(assigned)} items assigned exactly once", flush=True)

    # DoD invariant 2: every pair within a group within tolerance on both vectors.
    maxObserved = 0.0
    for g in groups:
        members = list(g.itemIds)
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = apc[members[i]], apc[members[j]]
                maxObserved = max(
                    maxObserved,
                    _angleDegrees(a.apcPosRelUnit, b.apcPosRelUnit),
                    _angleDegrees(a.apcVelUnit, b.apcVelUnit),
                )
    print(
        f"DoD: max within-group angular distance = {maxObserved:.4f}deg "
        f"(tolerance {DEFAULT_TOLERANCE_DEGREES}deg) -> "
        f"{'OK' if maxObserved <= DEFAULT_TOLERANCE_DEGREES + 1e-9 else 'VIOLATED'}",
        flush=True,
    )

    sizes = sorted((len(g.itemIds) for g in groups), reverse=True)
    hist = Counter(sizes)
    print("group size distribution (size: count):", flush=True)
    for size in sorted(hist, reverse=True):
        print(f"  size {size:3d}: {hist[size]} groups", flush=True)
    print(
        f"groups: {len(groups)}, singletons: {hist.get(1, 0)}, "
        f"largest: {sizes[0]}, median: {sizes[len(sizes) // 2]}",
        flush=True,
    )

    _GROUPS_JSON.parent.mkdir(parents=True, exist_ok=True)
    _GROUPS_JSON.write_text(json.dumps(groupsToIndex(groups), indent=2), encoding="utf-8")
    print(f"wrote {_GROUPS_JSON.resolve()}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
