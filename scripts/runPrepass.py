"""Live prepass: fetch all extended metadata, cache it, extract APC vectors.

Phase 3 validation run: resiliently load the catalog (httpx + retry, since
pystac's lazy fetch has no retry), then run metadataPrepass over every item to
populate the on-disk extended-metadata cache and extract real APC vectors.
Reports counts, a few sample vectors, and a unit-length sanity check. Throwaway
probe (not part of the test suite); the cache it writes is reused by later
phases.
"""

from __future__ import annotations

import sys
import time
from math import sqrt
from pathlib import Path
from urllib.parse import urljoin

import httpx

from capellaIeeeInterface import COLLECTION_URL
from capellaIeeeInterface.catalogReader import extractItem
from capellaIeeeInterface.metadataPrepass import metadataPrepass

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

    print(f"caching extended metadata to {_CACHE_DIR.resolve()} ...", flush=True)
    vectors = metadataPrepass(items, _CACHE_DIR)
    print(f"extracted vectors for {len(vectors)} items", flush=True)

    # sanity: every vector is unit-length (both components)
    bad = 0
    for apc in vectors.values():
        for v in (apc.apcPosRelUnit, apc.apcVelUnit):
            if abs(sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2) - 1.0) > 1e-6:
                bad += 1
    print(f"non-unit vectors: {bad}", flush=True)

    sampleId = items[0].id
    apc = vectors[sampleId]
    print(
        f"sample {sampleId}: apcPosRelUnit={apc.apcPosRelUnit} apcVelUnit={apc.apcVelUnit}",
        flush=True,
    )


if __name__ == "__main__":
    sys.exit(main())
