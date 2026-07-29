"""Wire up a TLS trust store for the standalone uv-managed CPython on Windows.

The uv-installed CPython (``cpython-...-windows-x86_64-none``) bundles OpenSSL
but is **not** wired to the Windows system certificate store, and ``httpx``
(unlike ``requests``) does not load the ``certifi`` bundle when given
``verify=True`` -- it falls back to ``ssl.create_default_context()``, which on
this build finds no CA certs. Every HTTPS call then fails with::

    [SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer certificate

``truststore`` fixes this by routing ``ssl`` through the OS-native trust store
(Windows SChannel). The native store carries both the public CAs (so public
endpoints like ``s3.amazonaws.com`` verify) **and** any corporate root CAs
your IT department installed, so the same code works on corporate and
non-corporate machines. If ``truststore`` is somehow unavailable, fall back to
``certifi`` via the ``SSL_CERT_FILE`` env var that OpenSSL honors directly.

Call :func:`configureTls` once at import time (see ``__init__.py``); the
injection is process-global, so every ``httpx.Client`` created afterwards --
in scripts and in ``src/`` modules alike -- is covered.
"""

from __future__ import annotations

import os


def configureTls() -> None:
    """Use the OS-native trust store for TLS verification, else certifi."""
    try:
        import truststore
    except ModuleNotFoundError:
        import certifi

        # OpenSSL reads SSL_CERT_FILE as its default CA bundle, so
        # ssl.create_default_context() (what httpx uses for verify=True) will
        # load certifi. setdefault so a caller's explicit choice wins.
        os.environ.setdefault("SSL_CERT_FILE", certifi.where())
        return
    truststore.inject_into_ssl()
