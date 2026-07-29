"""Download the Capella Open Data IEEE 2026 contest SAR collection and organize it by area of interest."""

from __future__ import annotations

from capellaIeeeInterface._tls import configureTls

__version__ = "0.1.0"

# Route TLS verification through the OS-native trust store. Must run before any
# httpx.Client is created; doing it at package import covers every script and
# src/ module. See _tls.py for the full rationale.
configureTls()

# STAC Collection describing the IEEE 2026 GRSS Data Analysis Contest dataset:
# a flat list of ~1582 Capella X-band spotlight SAR items (GEO + SLC products).
# Resolved item links are relative to this URL (see `../` links in the catalog).
COLLECTION_URL = (
    "https://capella-open-data.s3.amazonaws.com/stac/"
    "capella-open-data-ieee-data-contest/collection.json"
)

__all__ = ["__version__", "COLLECTION_URL"]
