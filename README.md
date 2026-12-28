# stock-return-xray

**Institutional first-step equity analysis for China A-shares and Hong Kong stocks — strict 5+1 factor return decomposition, point-in-time PE(TTM) / PB(MRQ) valuation anchors, and self-contained interactive HTML reports.**

English | [简体中文](README.zh-CN.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![Zero API Key](https://img.shields.io/badge/API%20Key-None%20Required-brightgreen.svg)](#quick-start)

> **Live Interactive Demos (GitHub Pages — single-file offline HTML, mobile-responsive):**
> - [Interactive Demo Hub](https://klmoretti.github.io/stock-return-xray/)
> - [Kweichow Moutai (`600519.SH`, A-share zero-dilution compounder)](https://klmoretti.github.io/stock-return-xray/600519_moutai.html)
> - [Tencent Holdings (`00700.HK`, HK cross-currency + 1-for-5 split + buybacks)](https://klmoretti.github.io/stock-return-xray/00700_tencent.html)
> - [Zijin Mining (`601899.SH`, cyclical M&A dilution vs. PE/PB divergence)](https://klmoretti.github.io/stock-return-xray/601899_zijin.html)
> - [CATL (`300750.SZ`, ChiNext valuation compression & negative 5Y window attribution)](https://klmoretti.github.io/stock-return-xray/300750_catl.html)

---

## Why This Tool?

Before spending hours reading annual reports, take an **X-ray of where a stock's historical returns actually came from**.

Most retail scripts and AI research wrappers either quote headline price return, mix up stock splits with real equity dilution, suffer from look-ahead bias in historical PE, or break on cross-currency Hong Kong stocks (CNY financials trading in HKD).

`stock-return-xray` enforces an **exact multiplicative identity** (closure error `< 1e-6`) from IPO to today:

$$
\text{Total Return} = \text{Revenue Growth} \times \text{Net Margin Change} \times \text{Real Share Change} \times \text{PE Change} \times [\text{FX}] \times \text{Cash Div Reinvestment}
$$

### Key Engineering Details

- **Strips stock splits & bonus issues**: isolates true capital allocation — net equity dilution (`< 1.0x`) vs. net buyback accretion (`> 1.0x`).
- **Carino-exact additive CAGR attribution**: factor CAGR contributions strictly sum to total return CAGR; sign-preserving attribution for both positive and negative return windows.
- **Point-in-time valuation (no look-ahead bias)**: clamps delayed restatement `NOTICE_DATE` fields to statutory reporting deadlines for A-shares and computes weekly PE(TTM) & PB(MRQ) percentiles across 5Y / 10Y / full history with P20/P50/P80 implied share price anchors.
- **Hong Kong exact geometric reinvestment & point-in-time FX**: avoids arithmetic-adjustment distortion on high-dividend stocks by computing strict geometric dividend reinvestment, parsing stock splits (e.g. Tencent 1-for-5) & in-specie distributions, and using historical daily FX rates (`HKD/CNY`, `USD/CNY`, `USD/HKD`) to strip currency drift into a 6th factor.
- **Zero paid API keys & ultra-light dependencies**: only requires `requests`, `numpy`, and `pandas` (no `akshare`, no `py_mini_racer` / V8, no Tushare token).
- **Zero-CDN self-contained HTML reports**: pure inline SVG + vanilla JS, desktop & mobile responsive, interactive log/linear dual-track PE/PB charts, financial bar charts, valuation scenario simulator, and optional AI research memo injection (`--memo`).

---

## Quick Start

### 1. Install

Using [`uv`](https://docs.astral.sh/uv/) (recommended):

```bash
git clone https://github.com/klmoretti/stock-return-xray.git
cd stock-return-xray
uv sync
```

Or with `pip`:

```bash
pip install -e .
```

### 2. Run CLI

```bash
# Terminal Markdown X-ray (A-share)
uv run stock-return-xray 600519 --yearly

# Self-contained interactive HTML report (Hong Kong stock)
uv run stock-return-xray 00700.HK --format html --out output/xray_00700.html

# Inject structured AI research memo JSON into HTML report
uv run stock-return-xray 600519 --yearly --format html --memo memo.json --out output/xray_600519.html

# Full structured JSON output for downstream pipelines / agents
uv run stock-return-xray 600900 --yearly --format json --out output/600900.json

# Custom date window
uv run stock-return-xray 000333 --start 2016-12-31 --end 2026-12-28
```

You can also run directly via the script entry point (convenient for Agent Skills):

```bash
uv run python scripts/stock_return_xray.py 600519 --yearly --format html
```

### 3. Use as an AI Agent Skill

This repository includes a standard [`SKILL.md`](SKILL.md) compatible with **Claude Code, Cursor, Codex, Antigravity**, and other skill-enabled coding agents.

Drop or symlink this repo into your agent's skills directory (e.g. `.agents/skills/stock-return-xray` or `~/.claude/skills/stock-return-xray`), then prompt:

> *"Run a stock return X-ray on 00700.HK, verify its latest earnings and CapEx, and generate an interactive HTML research report."*

---

## Architecture

```text
stock-return-xray/
├── SKILL.md                          # Standard Agent Skill SOP
├── pyproject.toml                    # Minimal deps: requests, numpy, pandas
├── scripts/
│   └── stock_return_xray.py          # Direct CLI shim for agent workflows
├── src/stock_return_xray/
│   ├── engine.py                     # 5+1 factor decomposition, PIT PE/PB, HK FX & splits
│   ├── html_report.py                # Zero-dependency inline SVG/JS interactive HTML renderer
│   ├── market_data.py                # Pure JSON A-share daily OHLCV (Tencent) + hfq factors (Sina)
│   ├── http_client.py                # Timeout-safe requests wrapper
│   ├── net_env.py                    # Stale CA_BUNDLE environment guard
│   └── cli.py                        # CLI argument parser
├── tests/
│   └── test_return_xray.py           # Offline unit tests (identity, splits, FX, XSS, etc.)
└── docs/                             # GitHub Pages interactive demo reports
```

---

## Maintenance & Disclaimer

- **Personal tool, shared as-is**: This project is maintained for personal research. Upstream market data comes from free public web endpoints (Tencent Finance, Sina Finance, Eastmoney) with **no SLA** — endpoints, schemas, or edge-case securities (ST stocks, negative equity, exotic corporate actions) may break at any time.
- **Contributions & Forks**: Fixes we need in our own usage will be synced here periodically. If you run into an edge case or want additional markets/data sources, **feel free to fork and customize it for your own workflow!**
- **Not Investment Advice**: All outputs, decompositions, and sample reports are for educational and research purposes only and do **not** constitute financial or investment advice.
