from __future__ import annotations

import capellaIeeeInterface


def testVersionIsSet():
    assert isinstance(capellaIeeeInterface.__version__, str)
    assert capellaIeeeInterface.__version__


def testCollectionUrlIsSet():
    assert isinstance(capellaIeeeInterface.COLLECTION_URL, str)
    assert capellaIeeeInterface.COLLECTION_URL.startswith("https://")
