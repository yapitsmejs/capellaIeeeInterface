"""Group items into interferometric / change-detection stacks by geometry.

Phase 4 of the development plan: within each (area of interest x product_type x
observation_direction x orbit_state x polarization x platform) family, cluster
items by the angular similarity of their APC position-relative and APC velocity
unit vectors -- both must agree within ``+/- toleranceDegrees``. Clustering uses
**complete-linkage**: every pair of items in a group is mutually within
tolerance, so any two members are interferable. (Single-linkage was rejected
because it can chain items that are not mutually similar.)

The two vectors encode every relevant look/geometry angle, so this is one
principled similarity test rather than a stack of separate angle tolerances.
Group ids are deterministic across reruns: families are processed in sorted
order, members are sorted before clustering, and within each AOI groups are
numbered by their sorted member ids.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from math import acos, degrees, sqrt

from capellaIeeeInterface.catalogReader import CatalogItem
from capellaIeeeInterface.metadataPrepass import ApcVectors

__all__ = [
    "DEFAULT_TOLERANCE_DEGREES",
    "GeometryGroup",
    "groupGeometries",
    "groupsToIndex",
]

DEFAULT_TOLERANCE_DEGREES = 2.0


@dataclass(frozen=True)
class GeometryGroup:
    """One interferometric / change-detection group within a single AOI.

    Attributes:
        id: Group id scoped within its area of interest, e.g. ``grp-001``.
        areaOfInterestId: The AOI id (from ``clusterAreas``) all members share.
        itemIds: Member item ids, sorted lexicographically.
        apcPosRelUnit: Representative (mean, normalised) APC position-relative
            unit vector of the group -- the geometry summary.
        apcVelUnit: Representative (mean, normalised) APC velocity unit vector.
    """

    id: str
    areaOfInterestId: str
    itemIds: tuple[str, ...]
    apcPosRelUnit: tuple[float, float, float]
    apcVelUnit: tuple[float, float, float]


def groupGeometries(
    items: Iterable[CatalogItem],
    areaOfInterest: Mapping[str, str],
    apcVectors: Mapping[str, ApcVectors],
    *,
    toleranceDegrees: float = DEFAULT_TOLERANCE_DEGREES,
) -> list[GeometryGroup]:
    """Partition items into geometry groups by complete-linkage angular clustering.

    Every item is assigned to exactly one group. Within a group, every pair of
    items has both their ``apcPosRelUnit`` and ``apcVelUnit`` angular distances
    ``<= toleranceDegrees`` (the complete-linkage guarantee). The partition and
    group ids are deterministic regardless of input order.

    Args:
        items: Catalog items to group (read once and materialised).
        areaOfInterest: Mapping ``{item id: aoiId}`` covering every input item
            (e.g. from ``clusterAreas``).
        apcVectors: Mapping ``{item id: ApcVectors}`` covering every input item
            (e.g. from ``metadataPrepass``).
        toleranceDegrees: Maximum angular distance (degrees) on each of the two
            vectors for two items to share a group.

    Returns:
        All groups as a flat list, ordered by ``(areaOfInterestId, group id)``.

    Raises:
        KeyError: If any input item is missing from ``areaOfInterest`` or
            ``apcVectors``.
    """
    families: dict[tuple[str, str, str, str, str, str], list[str]] = {}
    for it in items:
        aoi = areaOfInterest[it.id]
        key = (
            aoi,
            it.productType,
            it.observationDirection,
            it.orbitState,
            it.polarization,
            it.platform,
        )
        families.setdefault(key, []).append(it.id)

    groupsByAoi: dict[str, list[GeometryGroup]] = {}
    for key in sorted(families):
        aoi = key[0]
        memberIds = sorted(families[key])
        vectors = [apcVectors[mid] for mid in memberIds]
        for cluster in _clusterCompleteLinkage(vectors, toleranceDegrees):
            ids = tuple(memberIds[i] for i in cluster)
            repPos, repVel = _representative([vectors[i] for i in cluster])
            groupsByAoi.setdefault(aoi, []).append(
                GeometryGroup(
                    id="",
                    areaOfInterestId=aoi,
                    itemIds=ids,
                    apcPosRelUnit=repPos,
                    apcVelUnit=repVel,
                )
            )

    result: list[GeometryGroup] = []
    for aoi in sorted(groupsByAoi):
        for k, g in enumerate(sorted(groupsByAoi[aoi], key=lambda grp: grp.itemIds), start=1):
            result.append(
                GeometryGroup(
                    id=f"grp-{k:03d}",
                    areaOfInterestId=g.areaOfInterestId,
                    itemIds=g.itemIds,
                    apcPosRelUnit=g.apcPosRelUnit,
                    apcVelUnit=g.apcVelUnit,
                )
            )
    return result


def groupsToIndex(
    groups: Iterable[GeometryGroup],
) -> dict[str, dict[str, dict[str, object]]]:
    """Build the nested ``groups.json`` index from a flat group list.

    Args:
        groups: Groups (e.g. from ``groupGeometries``).

    Returns:
        ``{areaOfInterestId: {groupId: {itemIds, size, apcPosRelUnit,
        apcVelUnit}}}``, ready to serialise as JSON.
    """
    index: dict[str, dict[str, dict[str, object]]] = {}
    for g in groups:
        index.setdefault(g.areaOfInterestId, {})[g.id] = {
            "itemIds": list(g.itemIds),
            "size": len(g.itemIds),
            "apcPosRelUnit": list(g.apcPosRelUnit),
            "apcVelUnit": list(g.apcVelUnit),
        }
    return index


def _clusterCompleteLinkage(vectors: Sequence[ApcVectors], tolerance: float) -> list[list[int]]:
    """Cluster ``vectors`` by complete-linkage, stopping when the closest pair exceeds ``tolerance``.

    Returns a list of clusters, each a list of indices into ``vectors``. Every
    pair within a cluster has item distance ``<= tolerance``.
    """
    clusters: list[list[int]] = [[i] for i in range(len(vectors))]
    while len(clusters) > 1:
        bestI, bestJ, bestDist = -1, -1, float("inf")
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                d = _clusterDistance(clusters[i], clusters[j], vectors)
                if d < bestDist:
                    bestDist, bestI, bestJ = d, i, j
        if bestDist > tolerance:
            break
        clusters[bestI].extend(clusters[bestJ])
        clusters.pop(bestJ)
    return clusters


def _clusterDistance(ci: Sequence[int], cj: Sequence[int], vectors: Sequence[ApcVectors]) -> float:
    """Complete-linkage distance between two clusters: the max pairwise item distance."""
    return max(_itemDistance(vectors[a], vectors[b]) for a in ci for b in cj)


def _itemDistance(a: ApcVectors, b: ApcVectors) -> float:
    """Distance between two items: the worse of their two vector angular distances."""
    return max(
        _angleDegrees(a.apcPosRelUnit, b.apcPosRelUnit),
        _angleDegrees(a.apcVelUnit, b.apcVelUnit),
    )


def _angleDegrees(u: tuple[float, float, float], v: tuple[float, float, float]) -> float:
    """Angular distance (degrees) between two vectors via their dot product."""
    dot = u[0] * v[0] + u[1] * v[1] + u[2] * v[2]
    if dot > 1.0:
        dot = 1.0
    elif dot < -1.0:
        dot = -1.0
    return degrees(acos(dot))


def _representative(
    vecs: Sequence[ApcVectors],
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Mean (normalised) APC vectors of a group -- its geometry summary."""
    return (
        _meanUnit([v.apcPosRelUnit for v in vecs]),
        _meanUnit([v.apcVelUnit for v in vecs]),
    )


def _meanUnit(vecs: Sequence[tuple[float, float, float]]) -> tuple[float, float, float]:
    """Normalised mean of a list of (near-parallel) unit vectors."""
    sx = sum(v[0] for v in vecs)
    sy = sum(v[1] for v in vecs)
    sz = sum(v[2] for v in vecs)
    return _unit((sx, sy, sz))


def _unit(v: tuple[float, float, float]) -> tuple[float, float, float]:
    """Normalise ``v`` to unit length."""
    magnitude = _norm(v)
    return (v[0] / magnitude, v[1] / magnitude, v[2] / magnitude)


def _norm(v: tuple[float, float, float]) -> float:
    return sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
