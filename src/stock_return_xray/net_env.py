#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Clean stale CA bundle environment variables on import.

If the host shell inherits a dangling CURL_CA_BUNDLE / REQUESTS_CA_BUNDLE /
SSL_CERT_FILE pointing to a deleted file, requests fails during TLS init with
an OSError that looks like a network outage. This module only unsets variables
whose target path does not exist on disk; valid paths are left untouched.
"""

from __future__ import annotations

import os
import sys

CA_ENV_KEYS = (
    "CURL_CA_BUNDLE",
    "REQUESTS_CA_BUNDLE",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
)


def drop_stale_ca_env(verbose: bool = True) -> dict[str, str]:
    """Remove CA environment variables pointing to non-existent paths."""
    dropped: dict[str, str] = {}
    for key in CA_ENV_KEYS:
        val = os.environ.get(key)
        if val and not os.path.exists(val):
            os.environ.pop(key, None)
            dropped[key] = val
    if dropped and verbose:
        for key, val in dropped.items():
            print(f"[warn] ignored stale {key}={val}", file=sys.stderr)
    return dropped


drop_stale_ca_env()
