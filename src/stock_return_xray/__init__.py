"""stock-return-xray: Full-history 5+1 factor return decomposition & interactive HTML reports."""

from stock_return_xray.engine import (
    analyze_stock,
    format_markdown_report,
    normalize_stock_code,
)
from stock_return_xray.html_report import render_html_report

__all__ = [
    "analyze_stock",
    "format_markdown_report",
    "normalize_stock_code",
    "render_html_report",
]
__version__ = "0.1.0"
