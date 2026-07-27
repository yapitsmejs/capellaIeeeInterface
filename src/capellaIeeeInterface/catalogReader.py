"""Read the IEEE 2026 contest STAC collection into cheap per-item records.

Phase 1 of the development plan: enumerate every item with its equality keys
(AOI is derived later from the footprint), footprint, datetime, and asset
hrefs. No imagery or extended metadata is fetched here -- those land in later
phases.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime

import pystac

__all__ = ["CatalogItem", "extractItem", "readCatalog"]


@dataclass(frozen=True)
class CatalogItem:
    """One STAC item's equality keys, footprint, datetime, and asset hrefs.

    No imagery or extended metadata is fetched to build this; it is the cheap
    per-item record consumed by area clustering and geometry grouping.

    Attributes:
        id: STAC item id, e.g. ``CAPELLA_C13_SP_GEO_HH_...``.
        datetime: Acquisition datetime parsed from ``properties.datetime`` (UTC).
        bbox: Item bbox as ``[west, south, east, north]``.
        geometry: GeoJSON geometry dict.
        productType: ``sar:product_type`` (``GEO`` / ``SLC``).
        observationDirection: ``sar:observation_direction`` (``left`` / ``right``).
        orbitState: ``sat:orbit_state`` (``ascending`` / ``descending``).
        polarization: First entry of ``sar:polarizations`` (``HH`` / ``VV``).
        platform: ``platform`` (``capella-NN``).
        assets: Mapping of asset role -> href (``data``, ``metadata``, ...). An
            asset with no roles is keyed by its STAC asset key instead.
    """

    id: str
    datetime: datetime
    bbox: list[float]
    geometry: dict[str, object]
    productType: str
    observationDirection: str
    orbitState: str
    polarization: str
    platform: str
    assets: dict[str, str]


def extractItem(itemDict: Mapping[str, object]) -> CatalogItem:
    """Extract a CatalogItem from a STAC item JSON dict.

    Args:
        itemDict: A STAC item as parsed JSON (e.g. ``pystac.Item.to_dict()``).

    Returns:
        The cheap per-item record (equality keys + asset hrefs).

    Raises:
        KeyError: If a required field (``id``, ``bbox``, ``geometry``, or any
            equality key in ``properties``) is absent.
        ValueError: If ``datetime`` cannot be parsed or ``sar:polarizations``
            is empty.
        TypeError: If a required field has the wrong type.
    """
    properties = _requireDict(itemDict, "properties")
    assets = _requireDict(itemDict, "assets")
    return CatalogItem(
        id=_requireStr(itemDict, "id"),
        datetime=_parseDatetime(_requireStr(properties, "datetime")),
        bbox=_requireFloatList(itemDict, "bbox"),
        geometry=_requireDict(itemDict, "geometry"),
        productType=_requireStr(properties, "sar:product_type"),
        observationDirection=_requireStr(properties, "sar:observation_direction"),
        orbitState=_requireStr(properties, "sat:orbit_state"),
        polarization=_requireFirstStr(properties, "sar:polarizations"),
        platform=_requireStr(properties, "platform"),
        assets=_extractAssets(assets),
    )


def readCatalog(collectionUrl: str) -> Iterator[CatalogItem]:
    """Yield a CatalogItem for every item in the STAC collection at ``collectionUrl``.

    Loads the collection with ``pystac`` (which resolves the relative ``../``
    item links against the collection URL) and extracts each item's cheap
    record. This is the network-touching entry point; tests exercise
    ``extractItem`` and a local on-disk fixture instead of the live collection.

    Args:
        collectionUrl: Absolute URL or ``file://`` URI of the collection JSON.

    Yields:
        One CatalogItem per STAC item in the collection.
    """
    collection = pystac.Collection.from_file(collectionUrl)
    for item in collection.get_items():
        yield extractItem(item.to_dict(transform_hrefs=False))


def _requireDict(mapping: Mapping[str, object], key: str) -> dict[str, object]:
    """Return ``mapping[key]`` as a dict, raising KeyError/TypeError otherwise."""
    value = mapping[key]
    if not isinstance(value, dict):
        raise TypeError(f"expected dict for {key!r}, got {type(value).__name__}")
    return value


def _requireStr(mapping: Mapping[str, object], key: str) -> str:
    """Return ``mapping[key]`` as a str, raising KeyError/TypeError otherwise."""
    value = mapping[key]
    if not isinstance(value, str):
        raise TypeError(f"expected str for {key!r}, got {type(value).__name__}")
    return value


def _requireFloatList(mapping: Mapping[str, object], key: str) -> list[float]:
    """Return ``mapping[key]`` as a list of floats, raising on wrong types."""
    value = mapping[key]
    if not isinstance(value, list):
        raise TypeError(f"expected list for {key!r}, got {type(value).__name__}")
    out: list[float] = []
    for element in value:
        if not isinstance(element, int | float):
            raise TypeError(f"expected number in {key!r}, got {type(element).__name__}")
        out.append(float(element))
    return out


def _requireFirstStr(mapping: Mapping[str, object], key: str) -> str:
    """Return the first element of ``mapping[key]`` as a str (the polarization)."""
    value = mapping[key]
    if not isinstance(value, list) or not value:
        raise ValueError(f"expected non-empty list for {key!r}")
    first = value[0]
    if not isinstance(first, str):
        raise TypeError(f"expected str in {key!r}[0], got {type(first).__name__}")
    return first


def _parseDatetime(value: str) -> datetime:
    """Parse a STAC ISO-8601 datetime (handles the trailing ``Z``)."""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as ex:
        raise ValueError(f"unparseable datetime: {value!r}") from ex


def _extractAssets(assets: Mapping[str, object]) -> dict[str, str]:
    """Map each asset's first role (or its key if roleless) to its href."""
    out: dict[str, str] = {}
    for assetKey, asset in assets.items():
        if not isinstance(asset, Mapping):
            continue
        href = asset.get("href")
        if not isinstance(href, str):
            continue
        role = _firstRole(asset.get("roles")) or assetKey
        out[role] = href
    return out


def _firstRole(roles: object) -> str | None:
    """Return the first role as a str, or None if there is no usable role."""
    if isinstance(roles, list) and roles:
        first = roles[0]
        if isinstance(first, str):
            return first
    return None
