from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from capellaIeeeInterface import metadataPrepass
from capellaIeeeInterface.catalogReader import CatalogItem
from capellaIeeeInterface.metadataPrepass import (
    ApcVectors,
    _collectId,
    _fetchExtendedMetadataHttpx,
    extractApcVectors,
)
from capellaIeeeInterface.metadataPrepass import (
    metadataPrepass as runPrepass,
)


def _sv(time: str, position: list[float], velocity: list[float]) -> dict[str, object]:
    return {"time": time, "position": position, "velocity": velocity}


def _metadata(
    stateVectors: list[dict[str, object]],
    targetPosition: list[float],
    centerTime: str,
) -> dict[str, object]:
    return {
        "collect": {
            "state": {"state_vectors": stateVectors},
            "image": {
                "center_pixel": {
                    "target_position": targetPosition,
                    "center_time": centerTime,
                }
            },
        }
    }


def _catalogItem(id_: str = "item-1", metadataHref: str = "https://x/ext.json") -> CatalogItem:
    return CatalogItem(
        id=id_,
        datetime=datetime(2025, 1, 1, tzinfo=UTC),
        bbox=[0.0, 0.0, 1.0, 1.0],
        geometry={"type": "Polygon", "coordinates": []},
        productType="GEO",
        observationDirection="left",
        orbitState="ascending",
        polarization="HH",
        platform="capella-13",
        assets={"metadata": metadataHref},
    )


def _siblingItem(product: str) -> CatalogItem:
    """A GEO or SLC sibling of one collect, keyed to share a collect id."""
    return CatalogItem(
        id=f"CAPELLA_C06_SP_{product}_VV_20230820182819_20230820182842",
        datetime=datetime(2025, 1, 1, tzinfo=UTC),
        bbox=[0.0, 0.0, 1.0, 1.0],
        geometry={"type": "Polygon", "coordinates": []},
        productType=product,
        observationDirection="left",
        orbitState="ascending",
        polarization="VV",
        platform="capella-06",
        assets={"metadata": f"https://x/{product}.json"},
    )


# --- extractApcVectors: interpolation behaviour ---


def testExtractApcVectors_interpolatesBetweenStateVectors() -> None:
    md = _metadata(
        [
            _sv("2025-01-01T00:00:00Z", [0.0, 0.0, 0.0], [10.0, 0.0, 0.0]),
            _sv("2025-01-01T00:00:10Z", [100.0, 0.0, 0.0], [20.0, 0.0, 0.0]),
        ],
        targetPosition=[0.0, 0.0, 0.0],
        centerTime="2025-01-01T00:00:05Z",
    )

    v = extractApcVectors(md)

    assert v.apcPosRelUnit == pytest.approx((1.0, 0.0, 0.0))
    assert v.apcVelUnit == pytest.approx((1.0, 0.0, 0.0))


def testExtractApcVectors_clampsBeforeFirstStateVector() -> None:
    md = _metadata(
        [
            _sv("2025-01-01T00:00:00Z", [10.0, 0.0, 0.0], [1.0, 0.0, 0.0]),
            _sv("2025-01-01T00:00:10Z", [20.0, 0.0, 0.0], [2.0, 0.0, 0.0]),
        ],
        targetPosition=[0.0, 0.0, 0.0],
        centerTime="2024-12-31T23:59:55Z",
    )

    v = extractApcVectors(md)

    assert v.apcPosRelUnit == pytest.approx((1.0, 0.0, 0.0))
    assert v.apcVelUnit == pytest.approx((1.0, 0.0, 0.0))


def testExtractApcVectors_clampsAfterLastStateVector() -> None:
    md = _metadata(
        [
            _sv("2025-01-01T00:00:00Z", [10.0, 0.0, 0.0], [1.0, 0.0, 0.0]),
            _sv("2025-01-01T00:00:10Z", [20.0, 0.0, 0.0], [2.0, 0.0, 0.0]),
        ],
        targetPosition=[0.0, 0.0, 0.0],
        centerTime="2025-01-01T00:00:20Z",
    )

    v = extractApcVectors(md)

    assert v.apcPosRelUnit == pytest.approx((1.0, 0.0, 0.0))
    assert v.apcVelUnit == pytest.approx((1.0, 0.0, 0.0))


def testExtractApcVectors_singleStateVectorUsedAsIs() -> None:
    md = _metadata(
        [_sv("2025-01-01T00:00:00Z", [5.0, 0.0, 0.0], [0.0, 5.0, 0.0])],
        targetPosition=[0.0, 0.0, 0.0],
        centerTime="2025-01-01T00:00:00Z",
    )

    v = extractApcVectors(md)

    assert v.apcPosRelUnit == pytest.approx((1.0, 0.0, 0.0))
    assert v.apcVelUnit == pytest.approx((0.0, 1.0, 0.0))


def testExtractApcVectors_normalizesToUnitLength() -> None:
    md = _metadata(
        [_sv("2025-01-01T00:00:00Z", [3.0, 4.0, 0.0], [0.0, 3.0, 4.0])],
        targetPosition=[0.0, 0.0, 0.0],
        centerTime="2025-01-01T00:00:00Z",
    )

    v = extractApcVectors(md)

    assert v.apcPosRelUnit == pytest.approx((0.6, 0.8, 0.0))
    assert v.apcVelUnit == pytest.approx((0.0, 0.6, 0.8))


# --- extractApcVectors: error paths ---


def testExtractApcVectors_emptyStateVectorsRaisesValueError() -> None:
    md = _metadata([], targetPosition=[0.0, 0.0, 0.0], centerTime="2025-01-01T00:00:00Z")

    with pytest.raises(ValueError):
        extractApcVectors(md)


def testExtractApcVectors_nonObjectStateVectorRaisesTypeError() -> None:
    md = _metadata(
        ["not-a-dict"],  # type: ignore[list-item]
        targetPosition=[0.0, 0.0, 0.0],
        centerTime="2025-01-01T00:00:00Z",
    )

    with pytest.raises(TypeError):
        extractApcVectors(md)


def testExtractApcVectors_zeroPosRelRaisesValueError() -> None:
    md = _metadata(
        [_sv("2025-01-01T00:00:00Z", [1.0, 2.0, 3.0], [0.0, 5.0, 0.0])],
        targetPosition=[1.0, 2.0, 3.0],  # == state position -> zero apcPosRel
        centerTime="2025-01-01T00:00:00Z",
    )

    with pytest.raises(ValueError):
        extractApcVectors(md)


def testExtractApcVectors_missingCollectRaisesKeyError() -> None:
    with pytest.raises(KeyError):
        extractApcVectors({"not-collect": {}})


def testExtractApcVectors_nonDictCollectRaisesTypeError() -> None:
    with pytest.raises(TypeError):
        extractApcVectors({"collect": "not-a-dict"})


def testExtractApcVectors_nonListStateVectorsRaisesTypeError() -> None:
    md = _metadata(
        [],  # placeholder, overridden below
        targetPosition=[0.0, 0.0, 0.0],
        centerTime="2025-01-01T00:00:00Z",
    )
    md["collect"]["state"]["state_vectors"] = "not-a-list"  # type: ignore[index]

    with pytest.raises(TypeError):
        extractApcVectors(md)


def testExtractApcVectors_nonStrCenterTimeRaisesTypeError() -> None:
    md = _metadata(
        [_sv("2025-01-01T00:00:00Z", [5.0, 0.0, 0.0], [0.0, 5.0, 0.0])],
        targetPosition=[0.0, 0.0, 0.0],
        centerTime="2025-01-01T00:00:00Z",
    )
    md["collect"]["image"]["center_pixel"]["center_time"] = 5  # type: ignore[index]

    with pytest.raises(TypeError):
        extractApcVectors(md)


def testExtractApcVectors_unparseableCenterTimeRaisesValueError() -> None:
    md = _metadata(
        [_sv("2025-01-01T00:00:00Z", [5.0, 0.0, 0.0], [0.0, 5.0, 0.0])],
        targetPosition=[0.0, 0.0, 0.0],
        centerTime="not-a-date",
    )

    with pytest.raises(ValueError):
        extractApcVectors(md)


def testExtractApcVectors_targetPositionNotListRaisesTypeError() -> None:
    md = _metadata(
        [_sv("2025-01-01T00:00:00Z", [5.0, 0.0, 0.0], [0.0, 5.0, 0.0])],
        targetPosition=[0.0, 0.0, 0.0],
        centerTime="2025-01-01T00:00:00Z",
    )
    md["collect"]["image"]["center_pixel"]["target_position"] = 5  # type: ignore[index]

    with pytest.raises(TypeError):
        extractApcVectors(md)


def testExtractApcVectors_targetPositionWrongLengthRaisesTypeError() -> None:
    md = _metadata(
        [_sv("2025-01-01T00:00:00Z", [5.0, 0.0, 0.0], [0.0, 5.0, 0.0])],
        targetPosition=[1.0, 2.0],
        centerTime="2025-01-01T00:00:00Z",
    )

    with pytest.raises(TypeError):
        extractApcVectors(md)


def testExtractApcVectors_nonNumberInTargetPositionRaisesTypeError() -> None:
    md = _metadata(
        [_sv("2025-01-01T00:00:00Z", [5.0, 0.0, 0.0], [0.0, 5.0, 0.0])],
        targetPosition=[1.0, 2.0, "x"],
        centerTime="2025-01-01T00:00:00Z",
    )

    with pytest.raises(TypeError):
        extractApcVectors(md)


# --- _fetchExtendedMetadataHttpx (via MockTransport, no real network) ---


def _syntheticPayload() -> dict[str, object]:
    return _metadata(
        [
            _sv("2025-01-01T00:00:00Z", [0.0, 0.0, 0.0], [10.0, 0.0, 0.0]),
            _sv("2025-01-01T00:00:10Z", [100.0, 0.0, 0.0], [20.0, 0.0, 0.0]),
        ],
        targetPosition=[0.0, 0.0, 0.0],
        centerTime="2025-01-01T00:00:05Z",
    )


def testFetchExtendedMetadataHttpx_successFirstTry() -> None:
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=_syntheticPayload()))

    data = _fetchExtendedMetadataHttpx("https://x/ext.json", transport=transport)

    assert isinstance(data, dict)
    assert "collect" in data


def testFetchExtendedMetadataHttpx_retriesThenSucceeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(metadataPrepass, "_sleep", lambda s: None)
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503)
        return httpx.Response(200, json=_syntheticPayload())

    transport = httpx.MockTransport(handler)

    data = _fetchExtendedMetadataHttpx("https://x/ext.json", transport=transport)

    assert calls["n"] == 3
    assert isinstance(data, dict)


def testFetchExtendedMetadataHttpx_raisesAfterMaxAttempts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(metadataPrepass, "_sleep", lambda s: None)
    transport = httpx.MockTransport(lambda req: httpx.Response(503))

    with pytest.raises(httpx.HTTPError):
        _fetchExtendedMetadataHttpx("https://x/ext.json", transport=transport)


def testFetchExtendedMetadataHttpx_nonObjectJsonRaisesTypeError() -> None:
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=[1, 2, 3]))

    with pytest.raises(TypeError):
        _fetchExtendedMetadataHttpx("https://x/ext.json", transport=transport)


# --- metadataPrepass: cache reuse ---


def testMetadataPrepass_readsFromCacheWithoutFetching(tmp_path: Path) -> None:
    cacheFile = tmp_path / "item-1_extended.json"
    cacheFile.write_text(json.dumps(_syntheticPayload()), encoding="utf-8")

    def boom(href: str) -> dict[str, object]:
        raise AssertionError("should not fetch; cache should be used")

    result = runPrepass([_catalogItem()], tmp_path, fetchExtendedMetadata=boom)

    assert set(result) == {"item-1"}
    assert isinstance(result["item-1"], ApcVectors)
    assert result["item-1"].apcPosRelUnit == pytest.approx((1.0, 0.0, 0.0))


def testMetadataPrepass_fetchesAndCachesWhenAbsent(tmp_path: Path) -> None:
    payload = _syntheticPayload()

    def fetch(href: str) -> dict[str, object]:
        return payload

    result = runPrepass([_catalogItem()], tmp_path, fetchExtendedMetadata=fetch)

    cacheFile = tmp_path / "item-1_extended.json"
    assert cacheFile.exists()
    assert json.loads(cacheFile.read_text(encoding="utf-8")) == payload
    assert result["item-1"].apcVelUnit == pytest.approx((1.0, 0.0, 0.0))


def testMetadataPrepass_reusesCacheOnRerun(tmp_path: Path) -> None:
    calls = {"n": 0}

    def fetch(href: str) -> dict[str, object]:
        calls["n"] += 1
        return _syntheticPayload()

    items = [_catalogItem("a"), _catalogItem("b")]

    first = runPrepass(items, tmp_path, fetchExtendedMetadata=fetch)
    second = runPrepass(items, tmp_path, fetchExtendedMetadata=fetch)

    assert calls["n"] == 2  # fetched once per item, only on the first pass
    assert first == second
    assert set(first) == {"a", "b"}


def testMetadataPrepass_createsCacheDir(tmp_path: Path) -> None:
    cacheDir = tmp_path / "nested" / "cache"

    def fetch(href: str) -> dict[str, object]:
        return _syntheticPayload()

    runPrepass([_catalogItem()], cacheDir, fetchExtendedMetadata=fetch)

    assert cacheDir.is_dir()


def testMetadataPrepass_nonObjectCacheRaisesTypeError(tmp_path: Path) -> None:
    cacheFile = tmp_path / "item-1_extended.json"
    cacheFile.write_text("[1, 2, 3]", encoding="utf-8")

    with pytest.raises(TypeError):
        runPrepass(
            [_catalogItem()], tmp_path, fetchExtendedMetadata=lambda href: _syntheticPayload()
        )


# --- metadataPrepass: per-collect dedup of GEO/SLC siblings ---


def testCollectId_stripsProductTokenSoSiblingsShare() -> None:
    geo = _siblingItem("GEO")
    slc = _siblingItem("SLC")

    assert _collectId(geo) == _collectId(slc)
    assert _collectId(geo) == "CAPELLA_C06_SP_VV_20230820182819_20230820182842"


def testCollectId_fallsBackToFullIdWhenProductTokenAbsent() -> None:
    # _catalogItem() has id "item-1" and productType "GEO" (not a token in the id).
    assert _collectId(_catalogItem()) == "item-1"


def testMetadataPrepass_fetchesOncePerCollectForGEOandSLCSiblings(tmp_path: Path) -> None:
    calls: list[str] = []

    def fetch(href: str) -> dict[str, object]:
        calls.append(href)
        return _syntheticPayload()

    items = [_siblingItem("SLC"), _siblingItem("GEO")]  # order shouldn't matter

    result = runPrepass(items, tmp_path, fetchExtendedMetadata=fetch)

    assert len(calls) == 1  # one fetch per collect, not per item
    assert set(result) == {items[0].id, items[1].id}
    # siblings share the primary's vectors (GEO sorts before SLC -> GEO is primary).
    assert result[items[0].id] == result[items[1].id]
    assert (tmp_path / f"{items[1].id}_extended.json").exists()  # primary (GEO) cached
    assert not (tmp_path / f"{items[0].id}_extended.json").exists()  # SLC not cached


def testMetadataPrepass_dedupsAcrossManyCollects(tmp_path: Path) -> None:
    # Two collects (two start timestamps), each with a GEO+SLC sibling pair.
    items = [
        _siblingItem("GEO"),
        _siblingItem("SLC"),
        CatalogItem(
            id="CAPELLA_C06_SP_GEO_VV_20230827191514_20230827191542",
            datetime=datetime(2025, 1, 1, tzinfo=UTC),
            bbox=[0.0, 0.0, 1.0, 1.0],
            geometry={"type": "Polygon", "coordinates": []},
            productType="GEO",
            observationDirection="left",
            orbitState="ascending",
            polarization="VV",
            platform="capella-06",
            assets={"metadata": "https://x/geo2.json"},
        ),
        CatalogItem(
            id="CAPELLA_C06_SP_SLC_VV_20230827191514_20230827191542",
            datetime=datetime(2025, 1, 1, tzinfo=UTC),
            bbox=[0.0, 0.0, 1.0, 1.0],
            geometry={"type": "Polygon", "coordinates": []},
            productType="SLC",
            observationDirection="left",
            orbitState="ascending",
            polarization="VV",
            platform="capella-06",
            assets={"metadata": "https://x/slc2.json"},
        ),
    ]
    calls: list[str] = []

    def fetch(href: str) -> dict[str, object]:
        calls.append(href)
        return _syntheticPayload()

    result = runPrepass(items, tmp_path, fetchExtendedMetadata=fetch)

    assert len(calls) == 2  # one fetch per collect, two collects
    assert set(result) == {i.id for i in items}
