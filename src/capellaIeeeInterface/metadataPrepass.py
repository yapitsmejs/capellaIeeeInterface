"""Extract each collect's APC geometry vectors from its extended metadata.

Phase 3 of the development plan: for every catalog item, fetch the
``_extended.json`` asset, read ``collect.state.state_vectors`` and
``collect.image.center_pixel.{target_position, center_time}``, interpolate the
orbit to ``center_time``, and compute the APC position relative to scene centre
(``statePos - targetPos``) and the APC velocity. Their unit vectors are the
geometry similarity inputs for Phase 4 grouping. The extended JSON is cached on
disk so reruns do not refetch.

Capella publishes the GEO and SLC products of one collect as **separate STAC
items** with separate ``metadata`` assets, but their APC geometry is effectively
identical (same orbit, same scene centre -- geocoding is a product-level image
transform that does not move the satellite or the scene centre). So
``metadataPrepass`` fetches **one** extended-metadata document per *collect*
(identified by the item id with its ``GEO``/``SLC`` token removed) and reuses
the extracted vectors for every sibling, roughly halving the fetches versus a
per-item pass. The fetched JSON is cached under the primary sibling's id;
non-primary siblings get no cache file (their product-specific metadata, if
needed at download time, is fetched on demand by the caller).

The pure extraction (``extractApcVectors``) is dict -> vectors and has no
network; ``metadataPrepass`` is the fetching + caching layer with an injectable
fetcher so tests need no network.
"""

from __future__ import annotations

import bisect
import json
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from math import sqrt
from pathlib import Path

import httpx

from capellaIeeeInterface.catalogReader import CatalogItem

__all__ = ["ApcVectors", "extractApcVectors", "metadataPrepass"]

_MAX_ATTEMPTS = 5
_sleep: Callable[[float], None] = time.sleep


@dataclass(frozen=True)
class ApcVectors:
    """APC geometry unit vectors for one item, for ±2° interferometric grouping.

    Attributes:
        apcPosRelUnit: Unit vector of the APC position relative to the scene
            centre (``statePos - targetPos``), ECEF.
        apcVelUnit: Unit vector of the APC velocity at ``center_time``, ECEF.
    """

    apcPosRelUnit: tuple[float, float, float]
    apcVelUnit: tuple[float, float, float]


def extractApcVectors(metadata: Mapping[str, object]) -> ApcVectors:
    """Extract the APC position-relative and velocity unit vectors from extended metadata.

    The orbit (position and velocity) is linearly interpolated to the scene
    ``center_time`` between the two bracketing state vectors, clamping to the
    nearest endpoint when ``center_time`` lies outside the state-vector span.

    Args:
        metadata: The parsed ``_extended.json`` for one item.

    Returns:
        The unit ``apcPosRel`` and ``apcVel`` vectors.

    Raises:
        KeyError: If a required field (``collect``, ``state``, ``state_vectors``,
            ``image``, ``center_pixel``, ``center_time``) is absent.
        TypeError: If a required field has the wrong type.
        ValueError: If ``state_vectors`` is empty, ``center_time`` is unparseable,
            or a vector to normalise is zero-length.
    """
    collect = _requireDict(metadata, "collect")
    state = _requireDict(collect, "state")
    image = _requireDict(collect, "image")
    centerPixel = _requireDict(image, "center_pixel")
    stateVectors = _requireList(state, "state_vectors")
    targetPosition = _asVec3(centerPixel["target_position"])
    centerTime = _parseIsoUtc(_requireStr(centerPixel, "center_time"))
    statePos, stateVel = _interpolate(stateVectors, centerTime)
    apcPosRel = _subtract(statePos, targetPosition)
    return ApcVectors(_unit(apcPosRel), _unit(stateVel))


def _interpolate(
    stateVectors: list[object], centerTime: datetime
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Linearly interpolate (position, velocity) to ``centerTime`` from state vectors."""
    if not stateVectors:
        raise ValueError("state_vectors must be a non-empty list")
    parsed: list[tuple[datetime, tuple[float, float, float], tuple[float, float, float]]] = []
    for sv in stateVectors:
        if not isinstance(sv, Mapping):
            raise TypeError("each state vector must be a JSON object")
        svTime = _parseIsoUtc(_requireStr(sv, "time"))
        position = _asVec3(sv["position"])
        velocity = _asVec3(sv["velocity"])
        parsed.append((svTime, position, velocity))
    parsed.sort(key=lambda p: p[0])
    if len(parsed) == 1:
        return parsed[0][1], parsed[0][2]
    times = [p[0] for p in parsed]
    if centerTime <= times[0]:
        return parsed[0][1], parsed[0][2]
    if centerTime >= times[-1]:
        return parsed[-1][1], parsed[-1][2]
    i = bisect.bisect_right(times, centerTime) - 1
    t0, p0, v0 = parsed[i]
    t1, p1, v1 = parsed[i + 1]
    frac = (centerTime - t0).total_seconds() / (t1 - t0).total_seconds()
    return _lerp(p0, p1, frac), _lerp(v0, v1, frac)


def _fetchExtendedMetadataHttpx(
    href: str, *, transport: httpx.BaseTransport | None = None
) -> dict[str, object]:
    """Fetch extended metadata JSON for ``href`` over HTTP, retrying transient errors."""
    with httpx.Client(transport=transport, timeout=60.0) as client:
        return _retryingGetJson(client, href)


def _retryingGetJson(client: httpx.Client, href: str) -> dict[str, object]:
    """GET ``href`` as a JSON object, retrying transient HTTP/transport errors."""
    lastError: httpx.HTTPError | None = None
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            resp = client.get(href)
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict):
                raise TypeError("extended metadata is not a JSON object")
            return data
        except httpx.HTTPError as ex:
            lastError = ex
            if attempt < _MAX_ATTEMPTS:
                _sleep(2.0 * attempt)
    assert lastError is not None
    raise lastError


def metadataPrepass(
    items: Iterable[CatalogItem],
    cacheDir: Path,
    *,
    fetchExtendedMetadata: Callable[[str], Mapping[str, object]] = _fetchExtendedMetadataHttpx,
) -> dict[str, ApcVectors]:
    """Fetch (or read cached) extended metadata per *collect* and extract vectors.

    Items are grouped into collects by :func:`_collectId` (the item id with its
    ``GEO``/``SLC`` token removed). One extended-metadata document is fetched
    per collect -- from the primary (lexicographically smallest id) sibling --
    and its APC vectors are reused for every sibling, since GEO and SLC of one
    collect share the same orbit and scene centre. The fetched JSON is cached
    at ``cacheDir/<primaryItemId>_extended.json``; on a rerun the cache is read
    instead of refetched. Every item must carry a ``metadata`` asset.

    Args:
        items: Catalog items to process.
        cacheDir: Directory used to cache the raw extended-metadata JSON.
        fetchExtendedMetadata: Fetcher returning parsed metadata for a href;
            injected in tests so no network is needed.

    Returns:
        A mapping ``{item id: ApcVectors}`` covering every input item;
        siblings of one collect share the same ``ApcVectors``.

    Raises:
        KeyError: If an item lacks a ``metadata`` asset href.
    """
    cacheDir.mkdir(parents=True, exist_ok=True)
    byCollect: dict[str, list[CatalogItem]] = {}
    for item in items:
        byCollect.setdefault(_collectId(item), []).append(item)
    out: dict[str, ApcVectors] = {}
    for members in byCollect.values():
        primary = min(members, key=lambda m: m.id)
        cacheFile = cacheDir / f"{primary.id}_extended.json"
        metadata: Mapping[str, object]
        if cacheFile.exists():
            metadata = _loadJson(cacheFile)
        else:
            metadata = fetchExtendedMetadata(primary.assets["metadata"])
            _dumpJson(cacheFile, metadata)
        vectors = extractApcVectors(metadata)
        for member in members:
            out[member.id] = vectors
    return out


def _collectId(item: CatalogItem) -> str:
    """Collect id: the item id with its product-type token removed.

    A collect's GEO and SLC products share an id up to the ``GEO``/``SLC``
    token -- e.g. ``CAPELLA_C06_SP_GEO_VV_...`` and ``CAPELLA_C06_SP_SLC_VV_...``
    both map to ``CAPELLA_C06_SP_VV_...`` -- so they dedup to one fetch. If the
    product-type token is absent from the id, the id is returned unchanged (no
    sibling to dedup against: the item is its own collect).
    """
    tokens = item.id.split("_")
    if item.productType in tokens:
        tokens = [t for t in tokens if t != item.productType]
    return "_".join(tokens)


def _loadJson(path: Path) -> dict[str, object]:
    """Read a cached extended-metadata JSON object from ``path``."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TypeError(f"cached metadata is not a JSON object: {path}")
    return data


def _dumpJson(path: Path, metadata: Mapping[str, object]) -> None:
    """Write extended-metadata JSON to ``path``."""
    path.write_text(json.dumps(metadata), encoding="utf-8")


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


def _requireList(mapping: Mapping[str, object], key: str) -> list[object]:
    """Return ``mapping[key]`` as a list, raising KeyError/TypeError otherwise."""
    value = mapping[key]
    if not isinstance(value, list):
        raise TypeError(f"expected list for {key!r}, got {type(value).__name__}")
    return value


def _asVec3(value: object) -> tuple[float, float, float]:
    """Coerce a JSON value to a 3-float tuple, raising TypeError on wrong shape."""
    if not isinstance(value, list) or len(value) != 3:
        raise TypeError(f"expected 3-element list, got {type(value).__name__}")
    out: list[float] = []
    for element in value:
        if not isinstance(element, int | float):
            raise TypeError(f"expected number in vector, got {type(element).__name__}")
        out.append(float(element))
    return (out[0], out[1], out[2])


def _parseIsoUtc(value: str) -> datetime:
    """Parse an ISO-8601 datetime with a trailing ``Z`` into an aware UTC datetime."""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as ex:
        raise ValueError(f"unparseable datetime: {value!r}") from ex


def _subtract(
    a: tuple[float, float, float], b: tuple[float, float, float]
) -> tuple[float, float, float]:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _lerp(
    a: tuple[float, float, float], b: tuple[float, float, float], frac: float
) -> tuple[float, float, float]:
    return (
        a[0] + (b[0] - a[0]) * frac,
        a[1] + (b[1] - a[1]) * frac,
        a[2] + (b[2] - a[2]) * frac,
    )


def _unit(v: tuple[float, float, float]) -> tuple[float, float, float]:
    magnitude = _norm(v)
    if magnitude == 0.0:
        raise ValueError("cannot normalise a zero-length vector")
    return (v[0] / magnitude, v[1] / magnitude, v[2] / magnitude)


def _norm(v: tuple[float, float, float]) -> float:
    return sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
