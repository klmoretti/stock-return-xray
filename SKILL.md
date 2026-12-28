---
name: stock-return-xray
description: >-
  Run institutional first-step equity analysis for China A-shares (6-digit) and Hong Kong
  stocks (5-digit) using scripts/stock_return_xray.py: full-history 5+1 factor return
  decomposition (strip stock splits, isolate share dilution/buybacks and cross-currency FX),
  point-in-time PE(TTM)/PB(MRQ) valuation anchors, targeted fundamental verification,
  and self-contained mobile-responsive interactive HTML report rendering with memo injection.
  Use whenever the user asks to analyze an A-share or HK stock's return drivers, run a stock
  X-ray ("跑一下 X 光片" / "analyze stock return drivers"), or generate an equity research HTML report.
---

# Equity Return Decomposition X-Ray & Research SOP (`stock-return-xray`)

## Step 1: Run the Quantitative X-Ray Engine (A-shares & Hong Kong Stocks)

Run from the skill/repository root (only requires `requests`, `numpy`, `pandas` — no paid API keys):

```bash
uv run python scripts/stock_return_xray.py <CODE> --yearly --format json --out output/<CODE>_full.json
```

Or if installed as a package:

```bash
stock-return-xray <CODE> --yearly --format json --out output/<CODE>_full.json
```

- Supported codes: 6-digit China A-shares (`600519`, `300750`, `600900`, `000333`) and 5-digit Hong Kong stocks (`00700`, `00700.HK`, `00506.HK`).
- Inspect the JSON output carefully before doing any qualitative research:
  1. **Identity closure**: verify `identity_error < 1e-6` on the multiplicative identity (`Total Return = Revenue × Net Margin × Real Share Change × PE × [FX] × Cash Div Reinv`);
  2. **Share discipline**: check `split_events` and `m_share_change` (stock splits/bonus issues are stripped; `< 1.0` means net equity dilution, `> 1.0` means net buyback accretion);
  3. **Point-in-time valuation anchors**: inspect `pe_stats` and `pb_stats` across 5Y / 10Y / full history, including P20/P50/P80 implied share prices;
  4. **Hong Kong specifics**:
     - Cross-currency HK stocks (e.g. CNY financials + HKD trading price) automatically use point-in-time historical FX rates and isolate the 6th factor `m_fx`;
     - For investment-heavy HK tech companies (e.g. Tencent) where standard Eastmoney cash flow statements omit standalone PPE CapEx, the engine falls back to `NETCASH_INVEST` — verify true CapEx and FCF from the latest official annual/quarterly filing before writing the thesis;
     - For in-specie dividends lacking per-share cash-equivalent text in Eastmoney notices (e.g. JD.com distribution), note it explicitly in the research memo.

## Step 2: Targeted Fundamental Verification

Use your host agent's web search / document reading tools to verify the latest facts flagged by the X-ray checklist (never fabricate figures from memory):
- Latest annual/quarterly revenue, GAAP & Non-IFRS net profit, gross margin, true CapEx, and free cash flow;
- Real catalysts behind recent price moves (product cycle, commodity/input pricing, AI CapEx cycle, major shareholder buybacks or reductions);
- For asset-heavy or holding-company discounts (especially HK equities), compute a clean SOTP (strip net cash and listed/unlisted investment portfolio fair value to derive core operating PE).

## Step 3: Inject Structured `memo.json` and Render Self-Contained HTML Report

Create `output/<CODE>_memo.json` with keys `title` (optional), `verdict`, `sections` (`[{title, items}]`), `scenarios` (`[{name, tone: "bear"|"base"|"bull", assumption, profit, multiple, target, upside}]`), and `watchlist`, then render a zero-dependency interactive HTML report:

```bash
uv run python scripts/stock_return_xray.py <CODE> --yearly --format html --memo output/<CODE>_memo.json --out output/xray_<CODE>.html
```

**Verification**:
- Confirm the generated HTML opens cleanly and contains zero JavaScript syntax errors (e.g. extract inline `<script>` and check with `node --check` if Node.js is available);
- Deliver a concise structured summary alongside the generated local HTML report path.
