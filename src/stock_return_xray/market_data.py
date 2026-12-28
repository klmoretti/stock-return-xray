#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Zero-JS-engine China A-share daily OHLCV & adjustment factor fetcher.

Replaces the legacy ``akshare`` / ``py_mini_racer`` Sina klc_kl.js decoder with
pure JSON public endpoints:
- Raw unadjusted full-history daily OHLCV: Tencent Finance ``newfqkline/get``
  (primary ``proxy.finance.qq.com``, fallback ``web.ifzq.gtimg.cn``).
- Exact adjustment factors (hfq / qfq): Sina Finance ``hfq.js`` / ``qfq.js``
  (plain JSON wrapped in a JS variable assignment, parsed via ``re`` + ``json``).

No ``akshare``, no V8 / ``py_mini_racer``, pure ``requests + numpy + pandas``.
"""

from __future__ import annotations

import json
import random
import re
import time
from datetime import datetime, timedelta
from functools import lru_cache

import numpy as np
import pandas as pd

from . import http_client as requests

_QQ_KLINE_ENDPOINTS = (
    "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get",
    "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
)
_QQ_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Referer": "https://gu.qq.com/",
}

SINA_HFQ_URL = "https://finance.sina.com.cn/realstock/company/{}/hfq.js"
SINA_QFQ_URL = "https://finance.sina.com.cn/realstock/company/{}/qfq.js"
_SINA_HEADERS = {
    "User-Agent": _QQ_HEADERS["User-Agent"],
    "Referer": "https://finance.sina.com.cn/",
}


class MarketDataError(RuntimeError):
    """Raised when an upstream market data response is malformed or unavailable."""


def _get_text_with_retry(
    url: str,
    headers: dict[str, str],
    timeout: int = 20,
    retries: int = 3,
) -> str:
    last: Exception | None = None
    for attempt in range(retries):
        try:
            resp = requests.get(url, headers=headers, timeout=timeout)
            resp.raise_for_status()
            return resp.text
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < retries - 1:
                time.sleep(0.6 + attempt * 1.0 + random.uniform(0, 0.3))
    raise MarketDataError(
        f"GET failed for {url}: {type(last).__name__}: {last}"
    ) from last


@lru_cache(maxsize=8)
def _fetch_qq_raw_bars(symbol: str) -> tuple[tuple[str, float, float, float, float, float], ...]:
    """Fetch full-history unadjusted daily bars for an A-share symbol (sh/sz/bjXXXXXX).

    Tencent returns rows as ``[date, open, close, high, low, volume_hand, ...]``.
    We normalize to ascending ``(date, open, high, low, close, volume_shares)``.
    """
    sym = symbol.strip().lower()
    rows: dict[str, tuple[float, float, float, float, float]] = {}
    end_d = ""
    batch_size = 640

    for _ in range(40):
        param = f"{sym},day,,{end_d},{batch_size},"
        js = None
        last_exc: Exception | None = None
        for endpoint in _QQ_KLINE_ENDPOINTS:
            try:
                js = requests.get_json(
                    endpoint,
                    params={"param": param},
                    headers=_QQ_HEADERS,
                    timeout=18,
                )
                break
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
        if js is None:
            if rows:
                break
            raise MarketDataError(
                f"Tencent kline failed for {sym}: {type(last_exc).__name__}: {last_exc}"
            ) from last_exc

        stock = (js.get("data") or {}).get(sym) or {}
        kl = stock.get("day") or stock.get("qfqday") or []
        if not kl:
            break

        oldest: str | None = None
        added = 0
        for item in kl:
            if not isinstance(item, list) or len(item) < 6:
                continue
            d = str(item[0])[:10]
            if len(d) != 10:
                continue
            if oldest is None or d < oldest:
                oldest = d
            if d in rows:
                continue
            try:
                o = float(item[1])
                c = float(item[2])
                h = float(item[3])
                lo = float(item[4])
                vol = float(item[5]) * 100.0
            except (TypeError, ValueError):
                continue
            rows[d] = (o, h, lo, c, vol)
            added += 1

        if len(kl) < batch_size or added == 0 or not oldest:
            break
        end_d = (
            datetime.strptime(oldest, "%Y-%m-%d") - timedelta(days=1)
        ).strftime("%Y-%m-%d")

    return tuple((d, *rows[d]) for d in sorted(rows))


def fetch_raw(
    symbol: str,
    start: str | None = None,
    end: str | None = None,
) -> pd.DataFrame:
    """Return unadjusted A-share daily OHLCV DataFrame (date/open/high/low/close/volume)."""
    bars = _fetch_qq_raw_bars(symbol)
    if not bars:
        return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"])
    df = pd.DataFrame(bars, columns=["date", "open", "high", "low", "close", "volume"])
    if start:
        df = df[df["date"] >= start]
    if end:
        df = df[df["date"] <= end]
    return df.reset_index(drop=True)


@lru_cache(maxsize=8)
def fetch_factor_series(
    symbol: str, kind: str = "hfq"
) -> tuple[tuple[str, float], ...]:
    """Fetch Sina adjustment factor series as ascending ``((ex_date, factor), ...)``."""
    if kind not in ("hfq", "qfq"):
        raise ValueError(f"Unsupported adjustment kind: {kind!r}")
    url = (SINA_HFQ_URL if kind == "hfq" else SINA_QFQ_URL).format(symbol.strip().lower())
    txt = _get_text_with_retry(url, headers=_SINA_HEADERS)
    m = re.search(r"\{.*\}", txt, re.S)
    if not m:
        raise MarketDataError(f"{symbol} {kind} response is not JSON: {txt[:120]!r}")
    try:
        data = json.loads(m.group(0)).get("data") or []
    except json.JSONDecodeError as exc:
        raise MarketDataError(f"{symbol} {kind} JSON parse error: {exc}") from exc
    out = sorted((str(x["d"])[:10], float(x["f"])) for x in data if x.get("d"))
    return tuple(out)


def _factor_at(factors: tuple[tuple[str, float], ...], day: str) -> float | None:
    lo, hi, hit = 0, len(factors) - 1, None
    while lo <= hi:
        mid = (lo + hi) // 2
        if factors[mid][0] <= day:
            hit = factors[mid][1]
            lo = mid + 1
        else:
            hi = mid - 1
    return hit


def fetch_adjusted(
    symbol: str,
    start: str | None = None,
    end: str | None = None,
    kind: str = "hfq",
) -> pd.DataFrame:
    """Return adjusted A-share daily OHLCV DataFrame (rounded to 2 decimals)."""
    factors = fetch_factor_series(symbol, kind)
    if not factors:
        return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"])
    df = fetch_raw(symbol, start, end)
    if df.empty:
        return df
    fac = [_factor_at(factors, d) for d in df["date"]]
    df = df[[f is not None for f in fac]].copy()
    if df.empty:
        return df.reset_index(drop=True)
    fac_arr = np.array([f for f in fac if f is not None], dtype=float)
    for col in ("open", "high", "low", "close"):
        arr = df[col].to_numpy() * fac_arr if kind == "hfq" else df[col].to_numpy() / fac_arr
        df[col] = arr.round(2)
    return df.reset_index(drop=True)
