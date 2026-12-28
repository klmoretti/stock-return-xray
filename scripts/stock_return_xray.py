#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Standalone CLI shim so agents can run `uv run python scripts/stock_return_xray.py`."""

from __future__ import annotations

import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(_ROOT, "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from stock_return_xray.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
