from __future__ import annotations

from datetime import UTC, datetime
from math import cos, isclose, radians, sin, sqrt

import pytest

from capellaIeeeInterface.catalogReader import CatalogItem
from capellaIeeeInterface.groupGeometries import (
    DEFAULT_TOLERANCE_DEGREES,
    GeometryGroup,
    _angleDegrees,
    groupGeometries,
    groupsToIndex,
)
from capellaIeeeInterface.metadataPrepass import ApcVectors


def _item(
    id_: str,
    *,
    productType: str = "GEO",
    observationDirection: str = "left",
    orbitState: str = "ascending",
    polarization: str = "HH",
    platform: str = "capella-13",
) -> CatalogItem:
    return CatalogItem(
        id=id_,
        datetime=datetime(2025, 1, 1, tzinfo=UTC),
        bbox=[0.0, 0.0, 1.0, 1.0],
        geometry={"type": "Polygon", "coordinates": []},
        productType=productType,
        observationDirection=observationDirection,
        orbitState=orbitState,
        polarization=polarization,
        platform=platform,
        assets={},
    )


def _unitAt(deg: float) -> tuple[float, float, float]:
    """Unit vector in the xy-plane at ``deg`` degrees from +x."""
    r = radians(deg)
    return (cos(r), sin(r), 0.0)


def _apc(posDeg: float, velDeg: float | None = None) -> ApcVectors:
    return ApcVectors(_unitAt(posDeg), _unitAt(velDeg if velDeg is not None else posDeg))


def _aoiMap(*ids: str, aoi: str = "aoi-001") -> dict[str, str]:
    return {id_: aoi for id_ in ids}


def _vecMap(pairs: list[tuple[str, ApcVectors]]) -> dict[str, ApcVectors]:
    return dict(pairs)


def _assertAllPairsWithinTolerance(
    groups: list[GeometryGroup],
    apc: dict[str, ApcVectors],
    tol: float,
) -> None:
    """DoD invariant: every pair in every group is within ``tol`` on both vectors."""
    for g in groups:
        members = list(g.itemIds)
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = apc[members[i]], apc[members[j]]
                assert _angleDegrees(a.apcPosRelUnit, b.apcPosRelUnit) <= tol + 1e-9
                assert _angleDegrees(a.apcVelUnit, b.apcVelUnit) <= tol + 1e-9


# --- classification ---


def testGroupGeometries_similarItemsAreGrouped() -> None:
    items = [_item("a"), _item("b")]
    apc = _vecMap([("a", _apc(0.0)), ("b", _apc(1.0))])

    groups = groupGeometries(items, _aoiMap("a", "b"), apc)

    assert len(groups) == 1
    assert set(groups[0].itemIds) == {"a", "b"}


def testGroupGeometries_dissimilarItemsAreSplit() -> None:
    items = [_item("a"), _item("b")]
    apc = _vecMap([("a", _apc(0.0)), ("b", _apc(10.0))])

    groups = groupGeometries(items, _aoiMap("a", "b"), apc)

    assert len(groups) == 2
    assert {g.itemIds[0] for g in groups} == {"a", "b"}


def testGroupGeometries_allSimilarMergeIntoOneGroup() -> None:
    items = [_item("a"), _item("b"), _item("c"), _item("d")]
    apc = _vecMap([("a", _apc(0.0)), ("b", _apc(0.5)), ("c", _apc(1.0)), ("d", _apc(1.5))])

    groups = groupGeometries(items, _aoiMap("a", "b", "c", "d"), apc)

    assert len(groups) == 1
    assert set(groups[0].itemIds) == {"a", "b", "c", "d"}
    _assertAllPairsWithinTolerance(groups, apc, DEFAULT_TOLERANCE_DEGREES)


# --- complete-linkage: rejects chains ---


def testGroupGeometries_completeLinkageRejectsChains() -> None:
    # a-b 1.5deg, b-c 1.5deg, but a-c 3deg > 2deg tolerance.
    # Single-linkage would chain all three; complete-linkage must keep c out.
    items = [_item("a"), _item("b"), _item("c")]
    apc = _vecMap([("a", _apc(0.0)), ("b", _apc(1.5)), ("c", _apc(3.0))])

    groups = groupGeometries(items, _aoiMap("a", "b", "c"), apc)

    byId = {g.itemIds[0]: g for g in groups if len(g.itemIds) == 1}
    pairGroup = next(g for g in groups if len(g.itemIds) == 2)

    assert set(pairGroup.itemIds) == {"a", "b"}
    assert set(byId) == {"c"}
    # a and c are NOT in the same group
    allGroups = {id_: g.id for g in groups for id_ in g.itemIds}
    assert allGroups["a"] != allGroups["c"]
    _assertAllPairsWithinTolerance(groups, apc, DEFAULT_TOLERANCE_DEGREES)


# --- family keys honored ---


def testGroupGeometries_familyKeysAreHonored() -> None:
    # Identical vectors, but different product type -> different families -> two groups.
    items = [_item("a", productType="GEO"), _item("b", productType="SLC")]
    apc = _vecMap([("a", _apc(0.0)), ("b", _apc(0.0))])

    groups = groupGeometries(items, _aoiMap("a", "b"), apc)

    assert len(groups) == 2
    assert {g.itemIds[0] for g in groups} == {"a", "b"}
    assert {g.id for g in groups} == {"grp-001", "grp-002"}
    assert {g.areaOfInterestId for g in groups} == {"aoi-001"}


def testGroupGeometries_differentAoiSameFamilySplitsByAoi() -> None:
    items = [_item("a"), _item("b")]
    aoi = {"a": "aoi-001", "b": "aoi-002"}
    apc = _vecMap([("a", _apc(0.0)), ("b", _apc(0.0))])

    groups = groupGeometries(items, aoi, apc)

    assert len(groups) == 2
    byAoi = {g.areaOfInterestId: g.id for g in groups}
    assert byAoi == {"aoi-001": "grp-001", "aoi-002": "grp-001"}


# --- DoD invariants ---


def testGroupGeometries_everyItemAssignedExactlyOnce() -> None:
    items = [_item("a"), _item("b"), _item("c"), _item("d")]
    apc = _vecMap([("a", _apc(0.0)), ("b", _apc(1.0)), ("c", _apc(10.0)), ("d", _apc(11.0))])

    groups = groupGeometries(items, _aoiMap("a", "b", "c", "d"), apc)

    assigned = [id_ for g in groups for id_ in g.itemIds]
    assert sorted(assigned) == ["a", "b", "c", "d"]
    assert len(assigned) == len(set(assigned))  # no duplicates
    _assertAllPairsWithinTolerance(groups, apc, DEFAULT_TOLERANCE_DEGREES)


def testGroupGeometries_isDeterministicAcrossInputOrder() -> None:
    apc = _vecMap([("a", _apc(0.0)), ("b", _apc(1.0)), ("c", _apc(10.0)), ("d", _apc(11.0))])
    aoi = _aoiMap("a", "b", "c", "d")
    itemsA = [_item("a"), _item("b"), _item("c"), _item("d")]
    itemsB = [_item("d"), _item("c"), _item("b"), _item("a")]

    groupsA = groupGeometries(itemsA, aoi, apc)
    groupsB = groupGeometries(itemsB, aoi, apc)

    assert groupsA == groupsB


def testGroupGeometries_groupIdsScopedPerAoiAndStable() -> None:
    # aoi-001: two dissimilar items -> grp-001, grp-002; aoi-002: one item -> grp-001.
    items = [_item("a"), _item("b"), _item("c")]
    aoi = {"a": "aoi-001", "b": "aoi-001", "c": "aoi-002"}
    apc = _vecMap([("a", _apc(0.0)), ("b", _apc(10.0)), ("c", _apc(0.0))])

    groups = groupGeometries(items, aoi, apc)

    byAoi: dict[str, list[str]] = {}
    for g in groups:
        byAoi.setdefault(g.areaOfInterestId, []).append(g.id)
    assert byAoi == {"aoi-001": ["grp-001", "grp-002"], "aoi-002": ["grp-001"]}


def testGroupGeometries_defaultToleranceIsExported() -> None:
    assert DEFAULT_TOLERANCE_DEGREES == 2.0


def testGroupGeometries_emptyInputReturnsEmpty() -> None:
    assert groupGeometries([], {}, {}) == []


def testGroupGeometries_missingItemInApcRaisesKeyError() -> None:
    items = [_item("a")]
    with pytest.raises(KeyError):
        groupGeometries(items, _aoiMap("a"), {})


# --- representative vectors ---


def testGroupGeometries_representativeVectorsAreUnitLength() -> None:
    items = [_item("a"), _item("b"), _item("c")]
    apc = _vecMap([("a", _apc(0.0)), ("b", _apc(0.5)), ("c", _apc(1.0))])

    groups = groupGeometries(items, _aoiMap("a", "b", "c"), apc)

    assert len(groups) == 1
    g = groups[0]
    for v in (g.apcPosRelUnit, g.apcVelUnit):
        assert isclose(sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2), 1.0, abs_tol=1e-9)


# --- _angleDegrees clamp ---


def testAngleDegrees_clampsAboveOne() -> None:
    # dot = 2.0 -> clamped to 1.0 -> 0deg
    assert _angleDegrees((2.0, 0.0, 0.0), (1.0, 0.0, 0.0)) == 0.0


def testAngleDegrees_clampsBelowMinusOne() -> None:
    # dot = -2.0 -> clamped to -1.0 -> 180deg
    assert _angleDegrees((-2.0, 0.0, 0.0), (1.0, 0.0, 0.0)) == 180.0


def testAngleDegrees_inRangeIsExact() -> None:
    assert _angleDegrees((1.0, 0.0, 0.0), (0.0, 1.0, 0.0)) == 90.0


# --- groupsToIndex ---


def testGroupsToIndex_buildsNestedStructure() -> None:
    groups = [
        GeometryGroup("grp-001", "aoi-001", ("a", "b"), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
        GeometryGroup("grp-001", "aoi-002", ("c",), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)),
    ]

    index = groupsToIndex(groups)

    assert index == {
        "aoi-001": {
            "grp-001": {
                "itemIds": ["a", "b"],
                "size": 2,
                "apcPosRelUnit": [1.0, 0.0, 0.0],
                "apcVelUnit": [0.0, 1.0, 0.0],
            }
        },
        "aoi-002": {
            "grp-001": {
                "itemIds": ["c"],
                "size": 1,
                "apcPosRelUnit": [0.0, 0.0, 1.0],
                "apcVelUnit": [1.0, 0.0, 0.0],
            }
        },
    }


def testGroupsToIndex_emptyIsEmpty() -> None:
    assert groupsToIndex([]) == {}
