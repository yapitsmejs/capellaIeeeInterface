# capella-ieee-interface

Download the Capella Open Data **IEEE 2026 GRSS Data Analysis Contest** SAR
collection and organize it by area of interest.

## Purpose

The [IEEE 2026 GRSS Data Analysis Contest](https://browser.moregeo.it/external/capella-open-data.s3.amazonaws.com/stac/capella-open-data-ieee-data-contest/collection.json),
run by the IADF Technical Committee and Capella Space, centres on the
operational reality of commercial high-resolution SAR time series. The dataset
is a STAC collection of ~1582 Capella X-band **spotlight** SAR items spanning
many areas of interest worldwide, each with **GEO** and **SLC** products plus a
metadata JSON.

The collection is large (the entire dataset is on the order of **2–3 TB** of
GeoTIFFs), spread across flat STAC item links with no per-area sub-catalogs, and
the files are big enough that a naive download dies on the first network hiccup.
Rather than pull everything, this project **groups** the items into
interferometric / change-detection stacks per area of interest and downloads
only the **latest N** images per group (the whole dataset is still available via
`--max-per-group all`). It then arranges the result into per-area, per-group
directory trees so researchers can work with it locally without writing that
plumbing themselves.

It is a **specific interface for this IEEE 2026 contest dataset**. Other Capella
open-data collections are out of scope.

## Install

This project is managed with [`uv`](https://docs.astral.sh/uv/).

```bash
uv sync --extra dev          # create .venv and install runtime + dev dependencies
```

Runtime dependencies: `pystac` (STAC parsing), `httpx` (resumable streaming
downloads over HTTP Range), `tqdm` (progress), `rasterio` (GeoTIFF access, used
from v2 onward).

## Usage

There is no CLI — run the orchestrating script directly from VS Code (F5) or the
shell. The entry point reads the STAC collection, **groups** items into
interferometric / change-detection stacks, caps each group to the latest **N**
images, re-estimates the (now bounded) total size, checks disk space, confirms
with you, then downloads and files each item under its area of interest and
group.

```bash
uv run python -m capellaIeeeInterface.downloadAll --max-per-group 20
uv run python -m capellaIeeeInterface.downloadAll --max-per-group all   # entire dataset
uv run python -m capellaIeeeInterface.downloadAll --products all        # include SLC as well as GEO
```

`--max-per-group` is the per-group image cap **N**. Each group is sorted by
acquisition `datetime` and, if it holds more than N images, only the **latest N**
are downloaded. Pass `all` (or omit the flag) to download the entire dataset.

`--products` selects which product types to download: `geo` (default, GEO
amplitude images only), `slc` (SLC only), or `all` (both GEO and SLC). GEO and
SLC never share a group, so this controls which groups are formed and
downloaded. The default (`geo`) gives amplitude change-detection stacks; pass
`all` to also pull the SLC stacks needed for coherent interferometry.

A minimal import check:

```python
import capellaIeeeInterface

print(capellaIeeeInterface.__version__)
print(capellaIeeeInterface.COLLECTION_URL)
```

### What is a "group"?

Each area of interest can contain several interferometric / change-detection
groups, because the same scene is imaged from different acquisition geometries.
A group is the set of items that share, **exactly**:

- the same **area of interest** (spatial cluster of footprints),
- the same **product type** (`GEO` / `SLC` — never mixed),
- the same **observation direction** (left / right),
- the same **orbit direction** (ascending / descending),
- the same **polarization** (`HH` / `VV`),
- the same **platform / satellite** (`capella-NN`),

…**and** whose **APC position relative to scene center** and **APC velocity**
directions each agree within **±2°**. Those two vectors (read from each item's
`_extended.json`: `collect.state.state_vectors` and
`collect.image.center_pixel.target_position`) encode every relevant angle —
look, incidence, azimuth, squint, observation and orbit direction — so this is a
single principled similarity test rather than a stack of separate angle
tolerances. Items are clustered on it (single-linkage; complete-linkage is a
tunable alternative so any two members of a group are mutually interferable).

### On-disk layout

```
<downloadRoot>/
  <areaOfInterest>/          # one folder per detected area of interest
    <groupId>/               # one folder per interferometric / change-detection group
      <item_id>/             # e.g. CAPELLA_C13_SP_GEO_HH_20251112022441_20251112022453
        CAPELLA_*.tif        # the SAR image (GEO or SLC GeoTIFF)
        CAPELLA_*_extended.json   # metadata (also used to define the group)
        CAPELLA_*_thumb.png  # thumbnail (optional)
        CAPELLA_*_preview.tif# COG overview (optional)
```

Areas of interest are derived by spatially clustering item footprints (`bbox` /
`geometry`), since the STAC collection is a flat list with no child AOI
sub-collections. Groups are derived per AOI from the APC-vector geometry
criterion above.

## Development

```bash
uv run pytest                 # run tests (dev loop, no coverage gate)
uv run ruff check .           # lint
uv run ruff format .          # format
uv run mypy src/capellaIeeeInterface     # type check
uv run python scripts/check.py   # GATE: lint + format + types + tests + branch coverage ≥ 90%
```

Run `scripts/check.py` before pushing or opening a PR — it fails if ruff is
unhappy, formatting would change, **mypy** finds a type error, or branch coverage
on the package drops below 90%. See [`CONVENTIONS.md`](CONVENTIONS.md) for the
full naming, code-style, and test-driven conventions, and
[`plans/developmentPlan.md`](plans/developmentPlan.md) for the phased roadmap.

### Automation

These run the same gate as you do locally, so a red PR cannot merge:

- **CI** (`.github/workflows/ci.yml`) runs `scripts/check.py` on every push and PR.
- **Git hooks** (`.githooks/`) are opt-in per clone — fast `ruff` checks on
  commit, the full gate on push. One-time setup:
  ```bash
  git config core.hooksPath .githooks
  git update-index --chmod=+x .githooks/pre-commit .githooks/pre-push
  ```
  Use `git commit --no-verify` during active red-phase work; the pre-push hook
  and CI still enforce before anything lands.
- **Dependabot** (`.github/dependabot.yml`) opens weekly dependency PRs (uv +
  GitHub Actions) that must pass the gate like any other.
- **PR template** (`.github/PULL_REQUEST_TEMPLATE.md`) prompts contributors for
  the red-green workflow and the gate checklist.