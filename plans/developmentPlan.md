# Development plan — capella-ieee-interface

Download the Capella Open Data IEEE 2026 GRSS Data Analysis Contest SAR
collection, **group** items into interferometric / change-detection stacks per
area of interest, and download only the **latest N** images per group (or the
entire dataset when `N` is not set). Phased roadmap synthesized from the project
intake. See [`CONVENTIONS.md`](../CONVENTIONS.md) for naming and test-driven
conventions; the gate (`uv run python scripts/check.py`) — ruff + format + mypy
+ pytest with branch coverage ≥ 90% — must stay green at every phase.

## Dataset facts (from inspecting the STAC collection + a sample item's extended metadata)

- Collection `capella-open-data-ieee-data-contest` (STAC 1.0). A **flat list of
  ~1582 items** — no child AOI sub-collections. Item links are relative
  (`../capella-open-data-by-datetime/...`) and must be resolved against the
  collection URL.
- Each item is one Capella X-band **spotlight** acquisition: `sar:product_type`
  `GEO` or `SLC`, polarization `HH` or `VV`, `platform` `capella-NN`. STAC item
  assets: the data GeoTIFF (`HH`/`VV`), metadata JSON (`*_extended.json`), a COG
  preview, a PNG thumbnail.
- STAC item **properties** carry the cheap equality keys: `sar:product_type`,
  `sar:observation_direction` (left/right), `sat:orbit_state` (asc/desc),
  `sar:polarizations`, `platform`, `datetime`, plus `bbox`/`geometry`.
- The **extended metadata** (`*_extended.json`, ~170 KB each; ~270 MB for all
  1582 items) carries the geometry vectors needed for grouping:
  - `collect.state.state_vectors[]` — ECEF **position** + **velocity** over the
    collect.
  - `collect.image.center_pixel.target_position` — the **scene-center** ECEF
    position, with `center_time`.
  - Interpolate the orbit to `center_time`; APC position relative to scene
    center = `statePos − targetPos`; APC velocity = `stateVel`.
- Sizes: GEO GeoTIFF ~1.6 GB, SLC GeoTIFF ~1.2 GB, metadata ~170 KB. Per item
  ~1.5 GB → **entire dataset ~2–3 TB**. The per-group cap N bounds this to
  roughly `N × (number of groups)`.
- S3 serves assets with `Accept-Ranges: bytes` → HTTP Range requests make
  resumable downloads possible. This is the basis for the reliability target.

## Group definition (v1)

A group = items sharing, **exactly** (the geometry family):

- same **area of interest** (spatial cluster of footprints),
- same **product type** (`GEO` / `SLC` — never mixed),
- same **observation direction** (left / right),
- same **orbit direction** (ascending / descending),
- same **polarization** (`HH` / `VV`),
- same **platform / satellite** (`capella-NN`),

…**and** whose **APC position relative to scene center** and **APC velocity**
directions each agree within **±2°** (computed from the extended metadata
vectors above). Items are clustered on these two directions with
**complete-linkage** — every pair in a group is mutually within ±2°, so any two
members are interferable (single-linkage was rejected because it can chain items
that are not mutually similar). The two vectors encode every relevant angle —
look, incidence, azimuth, squint, observation and orbit direction — so this is
one principled similarity test rather than a stack of separate angle tolerances.

## Cap N and selection

- Each group is sorted by acquisition `datetime` (newest first).
- If `len(group) > N`, keep only the **latest N**; otherwise keep all members.
- `N` is a runtime argument (`--max-per-group N`). Omit it or pass `all` to
  download the entire dataset (no cap).
- **Product selection** (`--products`): which product types to form groups for
  and download — `geo` (default, GEO only), `slc` (SLC only), or `all` (both).
  Since GEO and SLC never share a group, this is a filter applied before
  grouping: only items whose `product_type` is in the chosen set are passed to
  Phase 4 onward. The default (`geo`) yields amplitude change-detection stacks;
  `all` also pulls the SLC stacks needed for coherent interferometry.
- After grouping + capping, HEAD only the **selected** data assets and sum their
  `Content-Length` → the bounded total; `shutil.disk_usage(downloadRoot)` with a
  ×1.05 margin; prompt `y/N`; abort cleanly if declined or insufficient.

## Non-goals

- Other Capella open-data collections (only the IEEE 2026 contest dataset).
- Inventing a CLI; the project is driven by scripts run from VS Code (F5).
  `--max-per-group` is an argument to the orchestrating script, not a packaged
  command.
- Processing imagery — v1 only downloads and organizes; analysis is the
  researcher's job (v2).

## Phase 0 — Project skeleton (done as part of this setup)

- Package `capellaIeeeInterface` with `COLLECTION_URL` exported; smoke test
  imports it. Gate green on the skeleton (package fully covered by
  `tests/test_smoke.py`, zero branches → ≥ 90%).
- DoD: `uv run python scripts/check.py` passes.

## Phase 1 — Catalog reader (done)

Goal: enumerate every item with its equality keys, footprint, datetime, and asset
hrefs (no imagery, no extended metadata yet).

- Component `catalogReader`: load the collection via `pystac`, resolve relative
  links, fetch each STAC item JSON, yield item records `{id, datetime, bbox,
  geometry, productType, observationDirection, orbitState, polarization,
  platform, assets: {role: href}}`.
- DoD: against the live `COLLECTION_URL`, produce a manifest of all ~1582 items
  with their equality keys; unit-tested against a small synthetic STAC fixture
  (no network in tests).
- Verify: gate + a test that the manifest count and equality-key extraction are
  consistent.
- Result: `readCatalog(COLLECTION_URL)` yields **1582** items (== the
  collection's 1582 item links), so pystac resolves the relative `../` links
  correctly. Equality-key breakdown: productType `GEO` 791 / `SLC` 791;
  platforms `capella-13` (1012) plus 2/3/5/6/7/8/9/10/14; orbit asc 758 / desc
  824; observation left 714 / right 868; polarization HH 1520 / VV 62. Assets map
  by role (`data`, `metadata`, `overview`, `thumbnail`). Gate green, 100% branch
  coverage on `catalogReader.py`.

## Phase 2 — Area-of-interest clustering (done)

Goal: assign each item an `areaOfInterestId` from its footprint.

- Component `clusterAreas`: cluster item `bbox`/`geometry` centroids (DBSCAN on
  centroid distance; the contest AOIs are a small set of compact clusters).
- Decide a stable area label so reruns land files in the same folders.
- DoD: all items assigned; clusters spatially compact; reruns deterministic.
- Verify: gate + tests with synthetic footprints asserting cluster structure and
  determinism.
- Result: `clusterAreas(items, epsMeters=200)` returns `{itemId: aoiId}`.
  Implemented as connected components of the centroid neighbourhood graph
  (DBSCAN with `min_samples=1`, so every item is assigned — no noise), joining
  two items when their bbox-centroid great-circle distance is `< epsMeters`.
  Labels `aoi-NNN` are numbered southwest-to-northeast by mean centroid, so the
  partition and labels depend only on the footprints — reruns are deterministic
  regardless of input order (covered by a shuffle test). `epsMeters` is a
  parameter, default **200 m**, chosen from a live spike over all 1582 items.
  Findings: every acquisition is a GEO+SLC pair at ~the same centroid, so all
  cluster sizes are even down to ~200 m; below ~200 m the pairs split (odd sizes,
  singletons). The dominant AOI has sub-structure — a 376-item core (merged
  even at 100 m), +66 items at 1–2 km, +12 more at 5–10 km — so eps < ~2 km
  fragments it. At 200 m the pairs stay intact but the dominant AOI spreads
  across several `aoi-NNN` folders (~55 areas total); at 5 km it consolidates
  to one folder (~42 areas). 200 m was chosen deliberately for tighter AOIs.
  Tune `epsMeters` if areas split or merge unexpectedly. Gate green, 100%
  branch coverage on `clusterAreas.py`.

## Phase 3 — Metadata pre-pass (APC vectors) (done)

Goal: extract, per item, the APC position-relative and velocity unit vectors
needed for geometry grouping. Cache to disk so reruns don't refetch.

- Component `metadataPrepass`: fetch each item's `_extended.json` asset, extract
  `collect.state.state_vectors` and `collect.image.center_pixel.target_position`
  + `center_time`. Interpolate the orbit to `center_time` (or pick nearest state
  vector). Compute `apcPosRel = statePos − targetPos` and `apcVel = stateVel`;
  store their unit vectors keyed by item id, with the extended JSON cached on
  disk.
- DoD: every item has a cached `(apcPosRelUnit, apcVelUnit)`; reruns reuse the
  cache. Tested with a synthetic extended-metadata fixture.
- Verify: gate + tests asserting vector extraction and cache reuse.
- Result: `extractApcVectors(metadata)` is the pure dict→vectors layer;
  `metadataPrepass(items, cacheDir, *, fetchExtendedMetadata=...)` fetches each
  item's `metadata` asset (httpx, 5 attempts with backoff, injectable for tests),
  caches the raw JSON to `cacheDir/<itemId>_extended.json`, and returns
  `{itemId: ApcVectors}`. The orbit (position and velocity) is **linearly
  interpolated** to `center_time` between the bracketing state vectors (clamped
  to the nearest endpoint when out of span), then `apcPosRel = statePos −
  targetPos` and `apcVel = stateVel` are normalised to unit vectors. Schema spike
  confirmed `collect.state.state_vectors` (ECEF `{time, position[3], velocity[3]}`,
  ~100–120 per item) and `collect.image.center_pixel.{target_position, center_time}`
  are present and identically shaped across GEO and SLC items; `center_time`
  falls inside the state-vector span, so interpolation is well-posed. Cache reuse
  (read-on-rerun, fetch-and-write-on-miss) and the retry/success/raise paths are
  covered with `httpx.MockTransport` (no network). Gate green, 100% branch
  coverage on `metadataPrepass.py`.

## Phase 4 — Geometry grouping (done)

Goal: partition each AOI's items into interferometric / change-detection groups.

- Component `groupGeometries`: within each (AOI × product_type ×
  observation_direction × orbit_state × polarization × platform) family, cluster
  items by angular similarity of `apcPosRelUnit` and `apcVelUnit`, each within
  ±2°, using **complete-linkage** (every pair in a group mutually within ±2°).
  Emit an index (`groups.json`) mapping `areaOfInterestId` → `groupId` → member
  item ids + group geometry summary.
- DoD: every item belongs to exactly one group; every pair within a group is
  within ±2° on both vectors; deterministic across reruns.
- Verify: gate + tests with synthetic vectors asserting known-similar and
  known-dissimilar pairs are classified correctly, the family keys are honored,
  and complete-linkage rejects chainable-but-not-mutual members.
- Result: `groupGeometries(items, areaOfInterest, apcVectors, *,
  toleranceDegrees=2.0)` partitions items within each
  (AOI × product_type × observation_direction × orbit_state × polarization ×
  platform) family by **complete-linkage** agglomerative clustering on the item
  distance `max(angle(apcPosRelUnit), angle(apcVelUnit))`, merging the closest
  pair of clusters (by max pairwise distance) until that distance exceeds the
  ±2° tolerance. This guarantees every pair in a group is mutually within ±2°
  on both vectors (interferable) and rejects single-linkage chains. Group ids
  `grp-NNN` are scoped per AOI and deterministic (sorted family keys, sorted
  members, groups numbered by sorted member ids). `groupsToIndex` emits the
  nested `{aoi: {groupId: {itemIds, size, apcPosRelUnit, apcVelUnit}}}` for
  `groups.json`; the representative vectors are the normalised group means. Live
  run over all 1582 items: 55 AOIs → **267 groups**, every item assigned exactly
  once, max within-group angular distance **1.88°** (≤ 2°), largest groups 99 /
  95 / 93 / 88, 102 singletons, median 2. Every group size appears in even
  counts because the GEO/SLC product-type split yields parallel same-sized
  geometry groups per acquisition family. Gate green, 100% branch coverage on
  `groupGeometries.py`.

## Phase 5 — Cap N, estimate, confirm

Goal: select which images to download and bound the total before touching imagery.

- Component `selectAndEstimate`: apply the `--products` filter (default GEO
  only), **drop groups with fewer than `--min-per-group` members** (default 20 —
  groups below the minimum are not downloaded), then sort each group by
  `datetime` (newest first) and keep the latest `--max-per-group` (default 30;
  `all` for no cap). HEAD the selected data assets → per-asset `Content-Length`;
  sum per group and total. `shutil.disk_usage(downloadRoot)` with a ×1.05
  margin; prompt `y/N`; abort cleanly if declined or insufficient. `minPerGroup`
  and `maxPerGroup` are independent: the minimum is an eligibility gate, the
  maximum is a per-group cap, so a group of 40 with `min=20, max=30` is capped to
  its latest 30 while a group of 10 is dropped entirely. `minPerGroup > maxPerGroup` is a
  contradictory configuration and raises `ValueError`.
- DoD: a run with `max` set downloads ≤ max images per group; a run with `all`
  selects the entire dataset; the `--products` filter restricts which product
  types are selected (default GEO only); groups below `min` are not selected;
  all report the bounded total and abort on insufficient space or user decline.
  Tested with a mocked free-space value and a synthetic selection.
- Verify: gate + tests asserting the cap, the minimum gate, the size sum, and
  the abort paths.
- Result: `selectForDownload(groups, items, *, products, minPerGroup=20,
  maxPerGroup=30)` is the pure selection -- filter groups by product type (default
  GEO only), drop groups with `< minPerGroup` members, sort each surviving group
  newest-first by `datetime` (item id as a stable tie-break), cap to the latest
  `maxPerGroup` (or all when `None`). `minPerGroup`/`maxPerGroup` are independent
  (gate vs cap); `min > max` raises `ValueError`. `estimateTotalBytes` HEADs each
  selected asset's `Content-Length` (injectable fetcher) and sums per group
  (keyed by globally-unique `areaOfInterestId/groupId`, since group ids are
  scoped per AOI) and total. `confirmDownload` checks free space at the download
  root's nearest existing ancestor with a ×1.05 margin and prompts y/N, returning
  a `ConfirmResult`; the size fetcher, free-space probe, and prompt are all
  injectable so the abort paths (insufficient space, user decline, confirmed)
  run with no network or terminal. Live run over all 1582 items with the
  defaults (GEO, min=20, max=30): the minimum gate drops **257 of 267 groups**
  (102 singletons, 65 pairs, 26 triples, ... down to two size-16 groups) — only
  the 10 large groups (≥20 members) are eligible, of which 5 are GEO. Selection
  yields **150 assets across 5 groups** (each capped at exactly 30), bounded
  total **165.48 GB**. `scripts/runSelect.py` drives the per-stage validation;
  `scripts/runDownload.py` is the end-to-end F5 orchestrator (Phase 6) that ties
  Phase 1→6 together with a `--dry-run` that reports the same bounded total
  without downloading. Gate green, 100% branch coverage on
  `selectAndEstimate.py`.

## Phase 6 — Resumable, reliable downloader (done)

Goal: complete the download despite network disruptions; only user interrupt
stops it.

- Component `downloadAsset`: stream a single selected asset to its target path
  with `httpx` + HTTP Range to resume from the existing partial file. Verify
  final size against `Content-Length` (and a checksum if the catalog provides
  one). Retry loop with backoff for transient HTTP/transport errors; a partial
  file is continued, not restarted. Idempotent: a fully present, correct file is
  skipped.
- Component `downloadAll`: loop over the selection and write each asset via
  `downloadAsset` into `<downloadRoot>/<aoi>/<groupId>/<itemId>/`, placing the
  item's cached `_extended.json` alongside the data when a metadata provider is
  given. (This is the in-process per-asset loop, not the F5 entry.)
- Entry `scripts/runDownload.py` (the F5 orchestrator): tie Phases 1–6 together
  — resiliently load the catalog → cluster AOIs → metadata pre-pass (reusing the
  `.cache/extendedMetadata` cache) → group geometries → select (`--products`,
  `--min-per-group`, `--max-per-group`) → HEAD/estimate → confirm against free
  disk space with a y/N prompt → `downloadAll` into `<downloadRoot>`. Supports
  `--download-root`, `--products {geo,slc,all}`, `--min-per-group`,
  `--max-per-group N|all`, `--yes` (skip prompt), and `--dry-run` (estimate +
  confirm, no download).
- DoD: after a run, every selected asset exists at the expected path with the
  expected size; a rerun after a simulated interruption completes the set.
- Verify: gate + tests against a local HTTP fixture (tiny `httpx` mock server)
  asserting resume, retry, skip-if-complete, and correct on-disk layout;
  `scripts/runDownload.py --dry-run` validates the full wiring live (1582 items
  → 55 AOIs → 267 groups → 150 assets across 5 groups → 165.48 GB for the
  GEO/min=20/max=30 defaults) without downloading.
- Result: `downloadAsset(href, target, expectedSize, *, transport,
  expectedSha256, maxAttempts)` streams the asset with `httpx`, resuming from the
  on-disk partial via HTTP `Range` (a partial file is **continued**, not
  restarted; an oversize corrupt partial is truncated and re-fetched). A 200
  response that ignores `Range` restarts from offset 0. Transient `httpx` errors
  and short reads are retried with backoff, resuming each time; the loop is
  bounded by `maxAttempts` (5) total transfer attempts. A fully present file of
  the expected size (and matching optional SHA-256) is skipped; a size match with
  a checksum mismatch forces a re-download. Final size is verified. `downloadAll`
  writes each selected asset to
  `<downloadRoot>/<aoi>/<groupId>/<itemId>/<dataFilename>` via `downloadAsset`
  and, when a metadata provider is given, places the item's `_extended.json`
  alongside it; the size estimate gained a per-asset `perAsset` map feeding each
  download's expected size. Tests via a stateful `httpx.MockTransport` server
  (honouring `Range`, simulating drops and transient failures) cover full
  download, skip-if-complete, resume-from-partial, multi-request resume,
  retry-then-succeed, raise-after-max, never-completes, oversize restart,
  ignored-Range restart, checksum match/mismatch, and the `downloadAll` on-disk
  layout. **Live S3 resume smoke** (`scripts/runDownloadSmoke.py`) downloaded a
  1.43 MB thumbnail fully, then resumed a first-half partial to the full size —
  resumed bytes matched the full download by size **and** SHA-256, confirming
  `Accept-Ranges: bytes` resume on the real endpoint. Gate green, 100% branch
  coverage on `downloader.py`.

## Phase 7 (v2) — Interferometry / change-detection on the organized stacks

Goal: use the downloaded, per-group stacks for downstream processing.

- Use `rasterio` to read GeoTIFF CRS/transform/pixels where needed.
- Coherent interferometry on SLC groups; amplitude change detection on GEO (and
  SLC) groups. Reuse the `groups.json` index from Phase 4.
- DoD / verify: to be defined when v1 is stable.

## Cross-cutting risks / spikes

- **Relative STAC link resolution**: confirm `pystac` resolves the `../` item
  links against the remote collection URL. Spike early in Phase 1.
- **Extended-metadata schema**: confirm `collect.state.state_vectors` and
  `collect.image.center_pixel.target_position` are present and consistently
  shaped across GEO and SLC items and across satellites. Spike early in Phase 3.
- **Orbit interpolation to `center_time`**: confirm nearest-vs-interpolated state
  vector is accurate enough for a ±2° angular test (the state vectors are spaced
  ~seconds apart; nearest is likely fine). Phase 3.
- **Range/resume correctness on S3**: verify partial-file resume against the
  real `Accept-Ranges` endpoint with a small asset (e.g. a thumbnail) before
  trusting it on multi-GB GeoTIFFs. Phase 6.
- **Network reliability**: the retry loop must distinguish resumable
  (incomplete file) from complete (skip). Phase 6 tests must simulate both.
- **Grouping linkage**: complete-linkage guarantees every pair in a group is
  mutually within ±2° (interferable) at the cost of smaller groups; revisit if
  groups turn out too small to be useful. Phase 4.