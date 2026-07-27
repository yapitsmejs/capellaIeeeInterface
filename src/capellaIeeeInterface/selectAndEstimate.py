"""Select which images to download and bound the total before touching imagery.

Phase 5 of the development plan: filter groups by product type and a
minimum-size threshold, sort each group by acquisition datetime (newest first),
cap to the latest ``maxPerGroup`` per group (or all when it is ``None``), HEAD
the selected data assets for their ``Content-Length``, sum per group and total,
and confirm against free disk space (x1.05 margin) with a y/N prompt. Groups
with fewer than ``minPerGroup`` members are not selected.

The pure selection (``selectForDownload``) is split from the network estimate
(``estimateTotalBytes``) and the disk/prompt confirm (``confirmDownload``) so
tests need no network and no terminal -- the size fetcher, free-space probe, and
prompt are all injectable.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx

from capellaIeeeInterface.catalogReader import CatalogItem
from capellaIeeeInterface.groupGeometries import GeometryGroup

__all__ = [
    "DEFAULT_MIN_PER_GROUP",
    "DEFAULT_MAX_PER_GROUP",
    "DEFAULT_PRODUCTS",
    "SelectedAsset",
    "SelectionEstimate",
    "ConfirmResult",
    "selectForDownload",
    "estimateTotalBytes",
    "confirmDownload",
]

DEFAULT_MIN_PER_GROUP = 20
DEFAULT_MAX_PER_GROUP = 50
DEFAULT_PRODUCTS: frozenset[str] = frozenset({"GEO"})
_DISK_MARGIN = 1.05
_input: Callable[[str], str] = input


@dataclass(frozen=True)
class SelectedAsset:
    """One data asset selected for download.

    Attributes:
        itemId: The STAC item id.
        groupId: The geometry group id (scoped within its AOI).
        areaOfInterestId: The AOI id the group belongs to.
        href: The data asset href to download.
        datetime: The acquisition datetime, used for newest-first sorting.
    """

    itemId: str
    groupId: str
    areaOfInterestId: str
    href: str
    datetime: datetime


@dataclass(frozen=True)
class SelectionEstimate:
    """Size estimate for a selection.

    Attributes:
        assets: The selected assets, in selection order.
        totalBytes: Sum of every selected asset's ``Content-Length``.
        perGroup: ``{areaOfInterestId/groupId: bytes}`` for each group with at
            least one asset (group ids are scoped per AOI, so the key is
            globally unique).
        perAsset: ``{itemId: bytes}`` for each selected asset -- the per-asset
            expected size used by the downloader to verify completion.
    """

    assets: tuple[SelectedAsset, ...]
    totalBytes: int
    perGroup: dict[str, int]
    perAsset: dict[str, int]


@dataclass(frozen=True)
class ConfirmResult:
    """Outcome of the disk-space + user-prompt confirm.

    Attributes:
        allowed: True if the download may proceed.
        reason: Why it was allowed or refused (for logging).
        requiredBytes: ``totalBytes`` scaled by the disk margin.
        freeBytes: Free bytes at the download root.
    """

    allowed: bool
    reason: str
    requiredBytes: int
    freeBytes: int


def _validateBounds(minPerGroup: int, maxPerGroup: int | None) -> None:
    """Raise ``ValueError`` for contradictory min/max configuration."""
    if minPerGroup < 0:
        raise ValueError("minPerGroup must be >= 0")
    if maxPerGroup is not None and maxPerGroup < 1:
        raise ValueError("maxPerGroup must be >= 1 or None")
    if maxPerGroup is not None and minPerGroup > maxPerGroup:
        raise ValueError("minPerGroup must be <= maxPerGroup")


def _fetchSizeHttpx(href: str, *, transport: httpx.BaseTransport | None = None) -> int:
    """HEAD ``href`` and return its ``Content-Length`` as an int."""
    with httpx.Client(transport=transport, timeout=60.0) as client:
        resp = client.head(href)
        resp.raise_for_status()
        length = resp.headers.get("Content-Length")
        if length is None:
            raise ValueError(f"no Content-Length for {href}")
        return int(length)


def _freeBytes(path: Path) -> int:
    """Free bytes at ``path``'s nearest existing ancestor."""
    p = path
    while not p.exists():
        p = p.parent
    return shutil.disk_usage(str(p)).free


def _promptConfirm(prompt: str) -> bool:
    """Read a y/N answer from stdin; ``y``/``yes`` (any case) proceeds."""
    return _input(f"{prompt} ").strip().lower() in ("y", "yes")


def _groupKey(a: SelectedAsset) -> str:
    """Globally-unique key for a group (ids are scoped per AOI): ``aoi/groupId``."""
    return f"{a.areaOfInterestId}/{a.groupId}"


def selectForDownload(
    groups: Iterable[GeometryGroup],
    items: Mapping[str, CatalogItem],
    *,
    products: Iterable[str] = DEFAULT_PRODUCTS,
    minPerGroup: int = DEFAULT_MIN_PER_GROUP,
    maxPerGroup: int | None = DEFAULT_MAX_PER_GROUP,
) -> list[SelectedAsset]:
    """Pure selection: which data assets to download, newest-first per group.

    Groups are filtered to those whose product type is in ``products``, then
    dropped if they have fewer than ``minPerGroup`` members. Each surviving group
    is sorted by acquisition ``datetime`` newest-first (item id ascending as a
    stable tie-break) and capped to the latest ``maxPerGroup`` (or kept in full
    when ``maxPerGroup is None``). A group's product type is taken from any
    member -- all members of a group share one geometry family, hence one
    product type.

    Args:
        groups: Geometry groups (e.g. from ``groupGeometries``).
        items: ``{item id: CatalogItem}`` covering every group member; each must
            carry a ``data`` asset.
        products: Product types to select (upper-cased). Default GEO only.
        minPerGroup: Minimum group size to be eligible; 0 disables the gate.
        maxPerGroup: Maximum assets kept per group, or ``None`` for no cap.

    Returns:
        Selected assets, ordered by ``(areaOfInterestId, groupId, datetime
        desc)``.

    Raises:
        ValueError: If ``minPerGroup`` is negative, ``maxPerGroup`` is a non-None
            int below 1, or ``minPerGroup > maxPerGroup``.
        KeyError: If a group member is missing from ``items`` or lacks a ``data``
            asset.
    """
    _validateBounds(minPerGroup, maxPerGroup)
    productSet = frozenset(p.upper() for p in products)

    selected: list[SelectedAsset] = []
    for g in sorted(groups, key=lambda grp: (grp.areaOfInterestId, grp.id)):
        if not g.itemIds:
            continue
        productType = items[g.itemIds[0]].productType
        if productType not in productSet:
            continue
        if len(g.itemIds) < minPerGroup:
            continue
        ordered = sorted(g.itemIds, key=lambda mid: items[mid].datetime, reverse=True)
        capped = ordered if maxPerGroup is None else ordered[:maxPerGroup]
        for mid in capped:
            item = items[mid]
            selected.append(
                SelectedAsset(
                    itemId=mid,
                    groupId=g.id,
                    areaOfInterestId=g.areaOfInterestId,
                    href=item.assets["data"],
                    datetime=item.datetime,
                )
            )
    return selected


def estimateTotalBytes(
    assets: Sequence[SelectedAsset],
    *,
    fetchSize: Callable[[str], int] = _fetchSizeHttpx,
) -> SelectionEstimate:
    """HEAD each selected asset's href and sum ``Content-Length`` per group and total.

    Args:
        assets: Selected assets (e.g. from ``selectForDownload``).
        fetchSize: Returns the byte size for a href; injected in tests so no
            network is needed.

    Returns:
        The per-group (keyed by globally-unique ``areaOfInterestId/groupId``),
        per-asset, and total size estimate.
    """
    perGroup: dict[str, int] = {}
    perAsset: dict[str, int] = {}
    total = 0
    for a in assets:
        size = fetchSize(a.href)
        key = _groupKey(a)
        perGroup[key] = perGroup.get(key, 0) + size
        perAsset[a.itemId] = size
        total += size
    return SelectionEstimate(
        assets=tuple(assets),
        totalBytes=total,
        perGroup=perGroup,
        perAsset=perAsset,
    )


def confirmDownload(
    estimate: SelectionEstimate,
    downloadRoot: Path,
    *,
    freeBytes: Callable[[Path], int] = _freeBytes,
    confirm: Callable[[str], bool] = _promptConfirm,
    margin: float = _DISK_MARGIN,
) -> ConfirmResult:
    """Check free disk space (with ``margin``) and prompt the user to proceed.

    Args:
        estimate: The size estimate (e.g. from ``estimateTotalBytes``).
        downloadRoot: Target directory; free space is probed at its nearest
            existing ancestor.
        freeBytes: Returns free bytes at a path; injected in tests.
        confirm: Prompts the user and returns True to proceed; injected in tests.
        margin: Disk-space multiplier applied to ``totalBytes``.

    Returns:
        A ``ConfirmResult`` -- ``allowed`` is False when free space is
        insufficient or the user declines.
    """
    free = freeBytes(downloadRoot)
    required = int(estimate.totalBytes * margin)
    if free < required:
        return ConfirmResult(
            allowed=False,
            reason=f"insufficient space: have {free} bytes, need {required}",
            requiredBytes=required,
            freeBytes=free,
        )
    if not confirm(
        f"About to download {estimate.totalBytes} bytes "
        f"({len(estimate.assets)} assets across {len(estimate.perGroup)} groups). "
        f"Proceed? [y/N]"
    ):
        return ConfirmResult(
            allowed=False,
            reason="declined by user",
            requiredBytes=required,
            freeBytes=free,
        )
    return ConfirmResult(
        allowed=True,
        reason="confirmed",
        requiredBytes=required,
        freeBytes=free,
    )
