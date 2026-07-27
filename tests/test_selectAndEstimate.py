from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from capellaIeeeInterface import selectAndEstimate
from capellaIeeeInterface.catalogReader import CatalogItem
from capellaIeeeInterface.groupGeometries import GeometryGroup
from capellaIeeeInterface.selectAndEstimate import (
    DEFAULT_MAX_PER_GROUP,
    DEFAULT_MIN_PER_GROUP,
    DEFAULT_PRODUCTS,
    SelectedAsset,
    SelectionEstimate,
    _fetchSizeHttpx,
    _promptConfirm,
    confirmDownload,
    estimateTotalBytes,
    selectForDownload,
)


def _item(
    id_: str,
    day: int,
    *,
    productType: str = "GEO",
    dataHref: str | None = None,
) -> CatalogItem:
    return CatalogItem(
        id=id_,
        datetime=datetime(2025, 1, day, tzinfo=UTC),
        bbox=[0.0, 0.0, 1.0, 1.0],
        geometry={"type": "Polygon", "coordinates": []},
        productType=productType,
        observationDirection="left",
        orbitState="ascending",
        polarization="HH",
        platform="capella-13",
        assets={"data": dataHref if dataHref is not None else f"https://x/{id_}.tif"},
    )


def _group(id_: str, aoi: str, itemIds: tuple[str, ...]) -> GeometryGroup:
    return GeometryGroup(id_, aoi, itemIds, (1.0, 0.0, 0.0), (0.0, 1.0, 0.0))


def _itemsById(*items: CatalogItem) -> dict[str, CatalogItem]:
    return {it.id: it for it in items}


# --- defaults exported ---


def testDefaultsAreExported() -> None:
    assert DEFAULT_MIN_PER_GROUP == 20
    assert DEFAULT_MAX_PER_GROUP == 50
    assert DEFAULT_PRODUCTS == frozenset({"GEO"})


# --- cap (max) ---


def testSelectForDownload_capsToMaxPerGroup() -> None:
    ids = tuple(f"i{n}" for n in range(5))
    items = _itemsById(*[_item(i, day=k) for k, i in enumerate(ids, start=1)])
    group = _group("grp-001", "aoi-001", ids)

    selected = selectForDownload([group], items, minPerGroup=0, maxPerGroup=3)

    assert [a.itemId for a in selected] == ["i4", "i3", "i2"]  # newest 3 first


def testSelectForDownload_allSelectsEntireGroup() -> None:
    ids = tuple(f"i{n}" for n in range(4))
    items = _itemsById(*[_item(i, day=k) for k, i in enumerate(ids, start=1)])
    group = _group("grp-001", "aoi-001", ids)

    selected = selectForDownload([group], items, minPerGroup=0, maxPerGroup=None)

    assert len(selected) == 4
    assert [a.itemId for a in selected] == ["i3", "i2", "i1", "i0"]


def testSelectForDownload_sortsNewestFirstWithinGroup() -> None:
    ids = ("b", "a", "c")
    items = _itemsById(_item("a", day=1), _item("b", day=5), _item("c", day=3))
    group = _group("grp-001", "aoi-001", ids)

    selected = selectForDownload([group], items, minPerGroup=0, maxPerGroup=None)

    assert [a.itemId for a in selected] == ["b", "c", "a"]


# --- minimum gate ---


def testSelectForDownload_dropsGroupsBelowMin() -> None:
    big = _group("grp-001", "aoi-001", tuple(f"b{n}" for n in range(25)))
    small = _group("grp-002", "aoi-001", tuple(f"s{n}" for n in range(10)))
    items = _itemsById(
        *[_item(f"b{n}", day=n + 1) for n in range(25)],
        *[_item(f"s{n}", day=n + 1) for n in range(10)],
    )

    selected = selectForDownload([big, small], items, minPerGroup=20, maxPerGroup=None)

    assert {a.itemId for a in selected} == {f"b{n}" for n in range(25)}
    assert all(a.groupId == "grp-001" for a in selected)


def testSelectForDownload_minZeroKeepsAllGroups() -> None:
    small = _group("grp-001", "aoi-001", ("s1",))
    items = _itemsById(_item("s1", day=1))

    selected = selectForDownload([small], items, minPerGroup=0, maxPerGroup=None)

    assert len(selected) == 1


def testSelectForDownload_defaultMinDropsSmallGroups() -> None:
    # default min = 20; a group of 5 is dropped, a group of 20 kept.
    big = _group("grp-001", "aoi-001", tuple(f"b{n}" for n in range(20)))
    small = _group("grp-002", "aoi-001", tuple(f"s{n}" for n in range(5)))
    items = _itemsById(
        *[_item(f"b{n}", day=n + 1) for n in range(20)],
        *[_item(f"s{n}", day=n + 1) for n in range(5)],
    )

    selected = selectForDownload([big, small], items)  # defaults min=20, max=50

    assert {a.itemId for a in selected} == {f"b{n}" for n in range(20)}


# --- products filter ---


def testSelectForDownload_productsFilterRestrictsProductType() -> None:
    geo = _group("grp-001", "aoi-001", ("g1",))
    slc = _group("grp-002", "aoi-001", ("s1",))
    items = _itemsById(_item("g1", day=1, productType="GEO"), _item("s1", day=1, productType="SLC"))

    selectedGeo = selectForDownload(
        [geo, slc], items, minPerGroup=0, maxPerGroup=None, products={"GEO"}
    )
    selectedAll = selectForDownload(
        [geo, slc], items, minPerGroup=0, maxPerGroup=None, products={"geo", "slc"}
    )

    assert [a.itemId for a in selectedGeo] == ["g1"]
    assert {a.itemId for a in selectedAll} == {"g1", "s1"}


def testSelectForDownload_defaultProductsIsGeoOnly() -> None:
    geo = _group("grp-001", "aoi-001", ("g1",))
    slc = _group("grp-002", "aoi-001", ("s1",))
    items = _itemsById(_item("g1", day=1, productType="GEO"), _item("s1", day=1, productType="SLC"))

    selected = selectForDownload([geo, slc], items, minPerGroup=0, maxPerGroup=None)

    assert [a.itemId for a in selected] == ["g1"]


# --- determinism + ordering ---


def testSelectForDownload_isDeterministicAcrossGroupOrder() -> None:
    g1 = _group("grp-001", "aoi-001", ("a", "b"))
    g2 = _group("grp-002", "aoi-002", ("c",))
    items = _itemsById(_item("a", day=1), _item("b", day=2), _item("c", day=3))

    a = selectForDownload([g1, g2], items, minPerGroup=0, maxPerGroup=None)
    b = selectForDownload([g2, g1], items, minPerGroup=0, maxPerGroup=None)

    assert a == b
    assert [(x.areaOfInterestId, x.groupId) for x in a] == [
        ("aoi-001", "grp-001"),
        ("aoi-001", "grp-001"),
        ("aoi-002", "grp-002"),
    ]


# --- validation ---


def testSelectForDownload_negativeMinRaisesValueError() -> None:
    with pytest.raises(ValueError):
        selectForDownload([], {}, minPerGroup=-1)


def testSelectForDownload_maxBelowOneRaisesValueError() -> None:
    with pytest.raises(ValueError):
        selectForDownload([], {}, minPerGroup=0, maxPerGroup=0)


def testSelectForDownload_minGreaterThanMaxRaisesValueError() -> None:
    with pytest.raises(ValueError):
        selectForDownload([], {}, minPerGroup=10, maxPerGroup=5)


def testSelectForDownload_missingDataAssetRaisesKeyError() -> None:
    item = CatalogItem(
        id="x",
        datetime=datetime(2025, 1, 1, tzinfo=UTC),
        bbox=[0.0, 0.0, 1.0, 1.0],
        geometry={"type": "Polygon", "coordinates": []},
        productType="GEO",
        observationDirection="left",
        orbitState="ascending",
        polarization="HH",
        platform="capella-13",
        assets={"metadata": "https://x/ext.json"},  # no "data"
    )
    group = _group("grp-001", "aoi-001", ("x",))

    with pytest.raises(KeyError):
        selectForDownload([group], {"x": item}, minPerGroup=0, maxPerGroup=None)


def testSelectForDownload_emptyGroupsReturnsEmpty() -> None:
    assert selectForDownload([], {}, minPerGroup=0, maxPerGroup=None) == []


def testSelectForDownload_groupWithNoMembersIsSkipped() -> None:
    empty = _group("grp-001", "aoi-001", ())
    full = _group("grp-002", "aoi-001", ("a",))
    items = _itemsById(_item("a", day=1))

    selected = selectForDownload([empty, full], items, minPerGroup=0, maxPerGroup=None)

    assert [a.itemId for a in selected] == ["a"]


# --- estimateTotalBytes ---


def testEstimateTotalBytes_sumsPerGroupAndTotal() -> None:
    assets = [
        SelectedAsset(
            "a", "grp-001", "aoi-001", "https://x/a.tif", datetime(2025, 1, 1, tzinfo=UTC)
        ),
        SelectedAsset(
            "b", "grp-001", "aoi-001", "https://x/b.tif", datetime(2025, 1, 2, tzinfo=UTC)
        ),
        SelectedAsset(
            "c", "grp-002", "aoi-002", "https://x/c.tif", datetime(2025, 1, 3, tzinfo=UTC)
        ),
    ]
    sizes = {"https://x/a.tif": 100, "https://x/b.tif": 200, "https://x/c.tif": 50}

    estimate = estimateTotalBytes(assets, fetchSize=lambda href: sizes[href])

    assert estimate.totalBytes == 350
    assert estimate.perGroup == {"aoi-001/grp-001": 300, "aoi-002/grp-002": 50}
    assert estimate.perAsset == {"a": 100, "b": 200, "c": 50}
    assert len(estimate.assets) == 3


def testEstimateTotalBytes_keysByAoiToAvoidGroupIdCollision() -> None:
    # Group ids are scoped per AOI: grp-001 exists in two different AOIs and
    # must NOT be merged.
    assets = [
        SelectedAsset(
            "a", "grp-001", "aoi-001", "https://x/a.tif", datetime(2025, 1, 1, tzinfo=UTC)
        ),
        SelectedAsset(
            "b", "grp-001", "aoi-002", "https://x/b.tif", datetime(2025, 1, 2, tzinfo=UTC)
        ),
    ]
    sizes = {"https://x/a.tif": 100, "https://x/b.tif": 200}

    estimate = estimateTotalBytes(assets, fetchSize=lambda href: sizes[href])

    assert estimate.perGroup == {"aoi-001/grp-001": 100, "aoi-002/grp-001": 200}
    assert estimate.totalBytes == 300


def testEstimateTotalBytes_emptyAssetsSumsToZero() -> None:
    def boom(href: str) -> int:
        raise AssertionError("should not be called")

    estimate = estimateTotalBytes([], fetchSize=boom)

    assert estimate.totalBytes == 0
    assert estimate.perGroup == {}


def testFetchSizeHttpx_returnsContentLength() -> None:
    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, headers={"Content-Length": "12345"})
    )

    assert _fetchSizeHttpx("https://x/a.tif", transport=transport) == 12345


def testFetchSizeHttpx_missingContentLengthRaisesValueError() -> None:
    transport = httpx.MockTransport(lambda req: httpx.Response(200))

    with pytest.raises(ValueError):
        _fetchSizeHttpx("https://x/a.tif", transport=transport)


def testFetchSizeHttpx_httpErrorRaises() -> None:
    transport = httpx.MockTransport(lambda req: httpx.Response(404))

    with pytest.raises(httpx.HTTPError):
        _fetchSizeHttpx("https://x/a.tif", transport=transport)


# --- confirmDownload ---


def _estimate(totalBytes: int) -> SelectionEstimate:
    return SelectionEstimate(
        assets=(
            SelectedAsset(
                "a", "grp-001", "aoi-001", "https://x/a.tif", datetime(2025, 1, 1, tzinfo=UTC)
            ),
        ),
        totalBytes=totalBytes,
        perGroup={"grp-001": totalBytes},
        perAsset={"a": totalBytes},
    )


def testConfirmDownload_insufficientSpaceRefuses() -> None:
    result = confirmDownload(
        _estimate(1000),
        Path("."),
        freeBytes=lambda p: 100,
        confirm=lambda prompt: True,
    )

    assert not result.allowed
    assert result.reason.startswith("insufficient space")
    assert result.requiredBytes == 1050
    assert result.freeBytes == 100


def testConfirmDownload_userDeclineRefuses() -> None:
    result = confirmDownload(
        _estimate(1000),
        Path("."),
        freeBytes=lambda p: 10_000,
        confirm=lambda prompt: False,
    )

    assert not result.allowed
    assert result.reason == "declined by user"


def testConfirmDownload_confirmedAllows() -> None:
    result = confirmDownload(
        _estimate(1000),
        Path("."),
        freeBytes=lambda p: 10_000,
        confirm=lambda prompt: True,
    )

    assert result.allowed
    assert result.reason == "confirmed"
    assert result.requiredBytes == 1050


def testConfirmDownload_appliesCustomMargin() -> None:
    result = confirmDownload(
        _estimate(1000),
        Path("."),
        freeBytes=lambda p: 1500,
        confirm=lambda prompt: True,
        margin=1.5,
    )

    assert result.allowed
    assert result.requiredBytes == 1500


def testConfirmDownload_usesRealFreeBytesAndPromptedConfirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Default freeBytes (real disk, tmp_path exists) + default _promptConfirm (y).
    monkeypatch.setattr(selectAndEstimate, "_input", lambda prompt: "y")

    result = confirmDownload(_estimate(1), tmp_path)

    assert result.allowed
    assert result.freeBytes > 0


def testFreeBytes_walksUpToExistingAncestor(tmp_path: Path) -> None:
    from capellaIeeeInterface.selectAndEstimate import _freeBytes

    deep = tmp_path / "a" / "b" / "c"  # does not exist

    assert _freeBytes(deep) > 0


def testPromptConfirm_yesProceeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(selectAndEstimate, "_input", lambda prompt: "  Yes ")

    assert _promptConfirm("proceed?") is True


def testPromptConfirm_noRefuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(selectAndEstimate, "_input", lambda prompt: "n")

    assert _promptConfirm("proceed?") is False
