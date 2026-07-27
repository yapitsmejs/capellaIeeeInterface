from __future__ import annotations

import json
from pathlib import Path

import pytest

from capellaIeeeInterface.catalogReader import CatalogItem, extractItem, readCatalog


def _itemDict(
    *,
    id_: str = "CAPELLA_C13_SP_GEO_HH_20251112022441_20251112022453",
    productType: str = "GEO",
    observationDirection: str = "left",
    orbitState: str = "ascending",
    polarizations: tuple[str, ...] = ("HH",),
    platform: str = "capella-13",
    datetime_: str = "2025-11-12T02:24:47.676937Z",
    withDataAsset: bool = True,
    withNoRoleAsset: bool = False,
    assetsOverride: dict[str, object] | None = None,
) -> dict[str, object]:
    """Build a minimal valid STAC item dict matching the Capella schema."""
    assets: dict[str, object] = {
        "metadata": {"href": "https://x/ext.json", "roles": ["metadata"]},
    }
    if withDataAsset:
        assets["HH"] = {"href": "https://x/data.tif", "roles": ["data"]}
    if withNoRoleAsset:
        assets["bonus"] = {"href": "https://x/bonus.tif"}  # no roles -> keyed by asset key
    if assetsOverride is not None:
        assets = assetsOverride
    return {
        "type": "Feature",
        "stac_version": "1.0",
        "id": id_,
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[0, 0], [0, 1], [1, 1], [1, 0], [0, 0]]],
        },
        "bbox": [0.0, 0.0, 1.0, 1.0],
        "properties": {
            "datetime": datetime_,
            "sar:product_type": productType,
            "sar:observation_direction": observationDirection,
            "sat:orbit_state": orbitState,
            "sar:polarizations": list(polarizations),
            "platform": platform,
        },
        "assets": assets,
        "links": [],
    }


def testExtractItem_readsAllEqualityKeysAndAssets() -> None:
    item = extractItem(_itemDict())

    assert isinstance(item, CatalogItem)
    assert item.id == "CAPELLA_C13_SP_GEO_HH_20251112022441_20251112022453"
    assert item.productType == "GEO"
    assert item.observationDirection == "left"
    assert item.orbitState == "ascending"
    assert item.polarization == "HH"
    assert item.platform == "capella-13"
    assert item.bbox == [0.0, 0.0, 1.0, 1.0]
    assert isinstance(item.geometry, dict)
    assert item.geometry["type"] == "Polygon"
    assert item.assets["data"] == "https://x/data.tif"
    assert item.assets["metadata"] == "https://x/ext.json"


def testExtractItem_polarizationsTakesFirstEntry() -> None:
    item = extractItem(_itemDict(polarizations=("VV", "VH")))

    assert item.polarization == "VV"


def testExtractItem_parsesZuluDatetimeToUtc() -> None:
    item = extractItem(_itemDict())

    assert item.datetime.year == 2025
    assert item.datetime.month == 11
    assert item.datetime.day == 12
    assert item.datetime.tzinfo is not None
    assert item.datetime.utcoffset().total_seconds() == 0


def testExtractItem_missingProductTypeRaisesKeyError() -> None:
    d = _itemDict()
    del d["properties"]["sar:product_type"]

    with pytest.raises(KeyError):
        extractItem(d)


def testExtractItem_emptyPolarizationsRaisesValueError() -> None:
    d = _itemDict(polarizations=())

    with pytest.raises(ValueError):
        extractItem(d)


def testExtractItem_assetWithoutRolesFallsBackToAssetKey() -> None:
    item = extractItem(_itemDict(withNoRoleAsset=True))

    assert item.assets["bonus"] == "https://x/bonus.tif"


def testExtractItem_nonDictPropertiesRaisesTypeError() -> None:
    d = _itemDict()
    d["properties"] = "not-a-dict"

    with pytest.raises(TypeError):
        extractItem(d)


def testExtractItem_nonStrIdRaisesTypeError() -> None:
    d = _itemDict()
    d["id"] = 5

    with pytest.raises(TypeError):
        extractItem(d)


def testExtractItem_nonListBboxRaisesTypeError() -> None:
    d = _itemDict()
    d["bbox"] = "no-bbox"

    with pytest.raises(TypeError):
        extractItem(d)


def testExtractItem_nonNumberInBboxRaisesTypeError() -> None:
    d = _itemDict()
    d["bbox"] = [0.0, "x", 1.0, 1.0]

    with pytest.raises(TypeError):
        extractItem(d)


def testExtractItem_nonStrPolarizationRaisesTypeError() -> None:
    d = _itemDict()
    d["properties"]["sar:polarizations"] = [5]

    with pytest.raises(TypeError):
        extractItem(d)


def testExtractItem_unparseableDatetimeRaisesValueError() -> None:
    d = _itemDict(datetime_="not-a-date")

    with pytest.raises(ValueError):
        extractItem(d)


def testExtractItem_skipsNonMappingAsset() -> None:
    d = _itemDict(
        withDataAsset=False,
        assetsOverride={
            "bad": "not-a-mapping",
            "good": {"href": "https://x/good.tif", "roles": ["data"]},
        },
    )

    item = extractItem(d)

    assert item.assets == {"data": "https://x/good.tif"}


def testExtractItem_skipsAssetWithoutHref() -> None:
    d = _itemDict(
        withDataAsset=False,
        assetsOverride={"nohref": {"roles": ["data"]}},
    )

    item = extractItem(d)

    assert item.assets == {}


def testExtractItem_nonStrRoleFallsBackToAssetKey() -> None:
    d = _itemDict(
        withDataAsset=False,
        assetsOverride={"bonus": {"href": "https://x/b.tif", "roles": [5]}},
    )

    item = extractItem(d)

    assert item.assets == {"bonus": "https://x/b.tif"}


def _writeFixture(tmpPath: Path, nItems: int = 2) -> str:
    """Write a synthetic STAC collection + items with relative item links."""
    itemsDir = tmpPath / "items"
    itemsDir.mkdir()
    itemLinks: list[dict[str, object]] = []
    for i in range(nItems):
        d = _itemDict(id_=f"item-{i}", platform=f"capella-{i + 1}")
        (itemsDir / f"item-{i}.json").write_text(json.dumps(d), encoding="utf-8")
        itemLinks.append(
            {"rel": "item", "href": f"items/item-{i}.json", "type": "application/json"}
        )
    collection = {
        "type": "Collection",
        "stac_version": "1.0.0",
        "id": "synthetic",
        "description": "synthetic fixture",
        "license": "proprietary",
        "extent": {
            "spatial": {"bbox": [[0.0, 0.0, 1.0, 1.0]]},
            "temporal": {"interval": [["2025-01-01T00:00:00Z", "2025-12-31T00:00:00Z"]]},
        },
        "links": itemLinks,
    }
    collPath = tmpPath / "collection.json"
    collPath.write_text(json.dumps(collection), encoding="utf-8")
    return collPath.as_uri()


def testReadCatalog_yieldsItemsResolvingRelativeLinks(tmp_path: Path) -> None:
    url = _writeFixture(tmp_path, nItems=3)

    items = list(readCatalog(url))

    assert len(items) == 3
    assert {it.id for it in items} == {"item-0", "item-1", "item-2"}
    assert items[0].platform == "capella-1"
    assert items[0].productType == "GEO"
    assert items[0].assets["data"] == "https://x/data.tif"
