from __future__ import annotations

from datetime import UTC, datetime

from capellaIeeeInterface.catalogReader import CatalogItem
from capellaIeeeInterface.clusterAreas import DEFAULT_EPS_METERS, _haversineMeters, clusterAreas


def _item(id_: str, lon: float, lat: float, *, span: float = 0.01) -> CatalogItem:
    """Build a CatalogItem whose bbox centroid is (lon, lat)."""
    half = span / 2
    return CatalogItem(
        id=id_,
        datetime=datetime(2025, 1, 1, tzinfo=UTC),
        bbox=[lon - half, lat - half, lon + half, lat + half],
        geometry={"type": "Polygon", "coordinates": []},
        productType="GEO",
        observationDirection="left",
        orbitState="ascending",
        polarization="HH",
        platform="capella-13",
        assets={},
    )


def testClusterAreas_twoSeparatedClusters_getTwoLabels() -> None:
    items = [
        _item("a1", 0.0, 0.0),
        _item("a2", 0.0005, 0.0005),
        _item("b1", 50.0, 50.0),
        _item("b2", 50.0005, 50.0005),
    ]

    mapping = clusterAreas(items)

    assert set(mapping.values()) == {"aoi-001", "aoi-002"}
    assert mapping["a1"] == mapping["a2"]
    assert mapping["b1"] == mapping["b2"]
    assert mapping["a1"] != mapping["b1"]


def testClusterAreas_assignsEveryItem() -> None:
    items = [_item(f"x{i}", 0.0, 0.0) for i in range(5)]

    mapping = clusterAreas(items)

    assert set(mapping) == {f"x{i}" for i in range(5)}
    assert len(set(mapping.values())) == 1


def testClusterAreas_singleItemGetsAoi001() -> None:
    mapping = clusterAreas([_item("solo", 12.0, -34.0)])

    assert mapping == {"solo": "aoi-001"}


def testClusterAreas_emptyInputReturnsEmpty() -> None:
    assert clusterAreas([]) == {}


def testClusterAreas_withinEpsMergedBeyondEpsSplit() -> None:
    # 0.0005 deg latitude ~ 55 m (within default 200 m eps); 0.4 deg ~ 44 km (beyond).
    near = [_item("near1", 0.0, 0.0), _item("near2", 0.0, 0.0005)]
    far = [_item("far1", 0.0, 0.0), _item("far2", 0.0, 0.4)]

    nearMapping = clusterAreas(near)
    farMapping = clusterAreas(far)

    assert nearMapping["near1"] == nearMapping["near2"]
    assert farMapping["far1"] != farMapping["far2"]


def testClusterAreas_explicitEpsMetersControlsMerging() -> None:
    items = [_item("p1", 0.0, 0.0), _item("p2", 0.0, 0.1)]  # ~11 km apart

    tight = clusterAreas(items, epsMeters=5_000.0)
    loose = clusterAreas(items, epsMeters=25_000.0)

    assert tight["p1"] != tight["p2"]
    assert loose["p1"] == loose["p2"]


def testClusterAreas_deterministicAcrossInputOrder() -> None:
    items = [
        _item("a1", 0.0, 0.0),
        _item("b1", 80.0, 80.0),
        _item("a2", 0.0005, 0.0),
        _item("b2", 80.0005, 80.0),
        _item("c1", -40.0, -20.0),
    ]
    shuffled = [items[3], items[0], items[4], items[1], items[2]]

    first = clusterAreas(items)
    second = clusterAreas(shuffled)

    assert first == second


def testClusterAreas_labelsOrderedSouthwestToNortheast() -> None:
    items = [
        _item("ne", 50.0, 50.0),
        _item("sw", 0.0, 0.0),
    ]

    mapping = clusterAreas(items)

    assert mapping["sw"] == "aoi-001"
    assert mapping["ne"] == "aoi-002"


def testHaversineMeters_oneDegreeLonAtEquatorIsAbout111km() -> None:
    distance = _haversineMeters(0.0, 0.0, 1.0, 0.0)

    assert 110_000.0 < distance < 112_000.0


def testHaversineMeters_coincidentPointsAreZero() -> None:
    assert _haversineMeters(123.4, 56.7, 123.4, 56.7) == 0.0


def testClusterAreas_defaultEpsIsExported() -> None:
    assert DEFAULT_EPS_METERS == 200.0
