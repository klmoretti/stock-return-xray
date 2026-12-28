#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CLI entry point for stock-return-xray.

Strict 5+1 multiplicative return decomposition (strips stock splits, isolates
real share dilution/buybacks and cross-currency FX):
    Total Return = Revenue × Net Margin × Real Share Change × PE × (FX) × Cash Div Reinv

Examples:
    stock-return-xray 600519 --yearly
    stock-return-xray 00700.HK --format html --out output/xray_00700.html
    stock-return-xray 600900 --start 2016-12-31 --end 2026-12-28 --format json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from stock_return_xray.engine import (
    DEFAULT_HIST_DB,
    DEFAULT_SELECTOR_DB,
    analyze_stock,
    format_markdown_report,
    normalize_stock_code,
)
from stock_return_xray.html_report import render_html_report


def _load_memo(memo_path: str | None) -> dict[str, Any] | str | None:
    if not memo_path:
        return None
    with open(memo_path, encoding="utf-8") as fh:
        raw = fh.read()
    if memo_path.lower().endswith(".json"):
        return json.loads(raw)
    return raw


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="stock-return-xray",
        description=(
            "Full-history 5+1 factor equity return decomposition & point-in-time "
            "PE(TTM)/PB(MRQ) valuation X-ray for China A-shares and Hong Kong stocks."
        ),
    )
    p.add_argument(
        "code",
        help=(
            "Stock code: 6-digit A-share (e.g. 600519, sh600519, 000333) or "
            "5-digit Hong Kong stock (e.g. 00700, 00700.HK, hk00700)"
        ),
    )
    p.add_argument(
        "--start", dest="start_date", default=None, help="Optional start date YYYY-MM-DD"
    )
    p.add_argument(
        "--end", dest="end_date", default=None, help="Optional end date YYYY-MM-DD"
    )
    p.add_argument(
        "--yearly", action="store_true", help="Include year-by-year decomposition table"
    )
    p.add_argument(
        "--no-realtime",
        action="store_true",
        help="Do not append intraday realtime quote; stop at latest daily close",
    )
    p.add_argument(
        "--format",
        choices=("markdown", "json", "html"),
        default="markdown",
        help="Output format (default: markdown; html writes self-contained page)",
    )
    p.add_argument(
        "--memo",
        default=None,
        help="Optional research memo (.json structured or .md text) injected into HTML",
    )
    p.add_argument(
        "--out", default=None, help="Optional output file path (default for html: output/xray_<CODE>.html)"
    )
    p.add_argument(
        "--hist-db",
        default=DEFAULT_HIST_DB,
        help="Optional local SQLite historical DB path (or XRAY_HIST_DB env var)",
    )
    p.add_argument(
        "--selector-db",
        default=DEFAULT_SELECTOR_DB,
        help="Optional local SQLite consensus DB path (or XRAY_SELECTOR_DB env var)",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    is_html = args.format == "html"
    result = analyze_stock(
        args.code,
        start_date=args.start_date,
        end_date=args.end_date,
        include_realtime=not args.no_realtime,
        include_yearly=args.yearly or is_html,
        include_financials=is_html,
        include_series=is_html,
        hist_db_path=args.hist_db or "",
        selector_db_path=args.selector_db or "",
    )
    if args.format == "json":
        text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    elif is_html:
        memo = _load_memo(args.memo)
        text = render_html_report(result, memo=memo)
    else:
        text = format_markdown_report(result)

    out_path = args.out
    if is_html and not out_path:
        std_code, _, _ = normalize_stock_code(args.code)
        out_path = os.path.join("output", f"xray_{std_code}.html")

    if out_path:
        out_dir = os.path.dirname(os.path.abspath(out_path))
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        with open(out_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        print(f"Saved report to: {out_path}")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
