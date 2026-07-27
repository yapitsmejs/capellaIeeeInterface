"""Cluster catalog items into areas of interest by footprint proximity.

Phase 2 of the development plan: assign each item a stable ``areaOfInterestId``
from its footprint so later phases can group interferometric / change-detection
stacks per area. The contest collection is a flat list with no per-area
sub-catalogs, so areas are recovered by spatial clustering of the item
footprints.

Clustering is the connected components of the centroid neighbourhood graph --
equivalent to DBSCAN with ``min_samples=1``: two items join the same area when
their bbox centroids are within ``epsMeters`` on a great-circle distance. This
keeps every item assigned (no noise points) and is deterministic across reruns:
the partition depends only on the footprints, and labels are assigned by sorting
clusters from southwest to northeast.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from math import asin, cos, radians, sin, sqrt

from capellaIeeeInterface.catalogReader import CatalogItem

__all__ = ["DEFAULT_EPS_METERS", "clusterAreas"]

DEFAULT_EPS_METERS = 200.0
_EARTH_RADIUS_M = 6_371_000.0


def clusterAreas(
    items: Iterable[CatalogItem], *, epsMeters: float = DEFAULT_EPS_METERS
) -> dict[str, str]:
    """Map each item id to a stable area-of-interest id.

    Items whose bbox centroids are within ``epsMeters`` (great-circle) of each
    other are joined transitively into one area. Every item is assigned an id
    of the form ``aoi-NNN``; areas are numbered from southwest to northeast by
    their mean centroid, so the same input always yields the same labels
    regardless of input order.

    Args:
        items: Catalog items to cluster (read once and materialised).
        epsMeters: Maximum great-circle distance between two centroids for the
            items to share an area. The default (200 m) keeps the GEO+SLC pairs
            of one acquisition together while splitting apart looks whose
            scene centres drift further; tune it if areas split or merge
            unexpectedly.

    Returns:
        A mapping ``{item id: areaOfInterestId}`` covering every input item.
    """
    itemList = list(items)
    n = len(itemList)
    if n == 0:
        return {}

    centroids = [_centroid(it.bbox) for it in itemList]
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[max(ri, rj)] = min(ri, rj)

    for i in range(n):
        lonI, latI = centroids[i]
        for j in range(i + 1, n):
            lonJ, latJ = centroids[j]
            if _haversineMeters(lonI, latI, lonJ, latJ) < epsMeters:
                union(i, j)

    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)

    return _labelByCentroid(groups, centroids, itemList)


def _centroid(bbox: Sequence[float]) -> tuple[float, float]:
    """Return the (lon, lat) centre of a ``[west, south, east, north]`` bbox."""
    west, south, east, north = bbox
    return ((west + east) / 2.0, (south + north) / 2.0)


def _labelByCentroid(
    groups: dict[int, list[int]],
    centroids: list[tuple[float, float]],
    itemList: list[CatalogItem],
) -> dict[str, str]:
    """Number clusters southwest-to-northeast and map each member id to its label."""
    labelled: list[tuple[float, float, list[int]]] = []
    for idxs in groups.values():
        ordered = sorted(idxs)
        lon = sum(centroids[i][0] for i in ordered) / len(ordered)
        lat = sum(centroids[i][1] for i in ordered) / len(ordered)
        labelled.append((round(lat, 4), round(lon, 4), ordered))
    labelled.sort(key=lambda g: (g[0], g[1]))

    out: dict[str, str] = {}
    for k, (_, _, idxs) in enumerate(labelled, start=1):
        label = f"aoi-{k:03d}"
        for idx in idxs:
            out[itemList[idx].id] = label
    return out


def _haversineMeters(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """Great-circle distance between two (lon, lat) points, in metres."""
    rlat1, rlat2 = radians(lat1), radians(lat2)
    dlat = radians(lat2 - lat1)
    dlon = radians(lon2 - lon1)
    h = sin(dlat / 2) ** 2 + cos(rlat1) * cos(rlat2) * sin(dlon / 2) ** 2
    return 2 * _EARTH_RADIUS_M * asin(sqrt(h))
