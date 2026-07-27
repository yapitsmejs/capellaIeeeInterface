"""Live spike: cluster the real catalog at several epsMeters and report.

Throwaway tuning probe for Phase 2 -- loads the live collection once (the slow
part: ~1582 HTTP fetches) then runs clusterAreas at a few eps values so we can
see how the AOI count and per-area sizes respond. Not part of the test suite.

The load is done with httpx + retry rather than pystac's lazy (no-retry) fetch,
so a single connection reset from S3 does not kill the whole run.
"""

from __future__ import annotations

import time
from collections import Counter
from urllib.parse import urljoin

import httpx

from capellaIeeeInterface import COLLECTION_URL
from capellaIeeeInterface.catalogReader import extractItem
from capellaIeeeInterface.clusterAreas import clusterAreas

_EPS_METERS = [100.0, 200.0, 300.0, 400.0]
_MAX_ATTEMPTS = 5


def _fetchJsonWithRetry(client: httpx.Client, url: str) -> dict[str, object]:
    """GET url as JSON, retrying transient transport/HTTP errors with backoff."""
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
        print(f"loaded {len(items)} items", flush=True)

    for eps in _EPS_METERS:
        mapping = clusterAreas(items, epsMeters=eps)
        sizes = Counter(mapping.values())
        sizeHistogram = Counter(sizes.values())
        largest = sorted(sizes.values(), reverse=True)[:10]
        print(
            f"eps={eps:>8.0f} m -> {len(sizes)} areas; "
            f"size histogram (areaSize: nAreas) "
            f"{dict(sorted(sizeHistogram.items()))}; "
            f"largest 10 sizes {largest}",
            flush=True,
        )


if __name__ == "__main__":
    main()
