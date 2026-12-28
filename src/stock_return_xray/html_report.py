#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""个股全历史收益构成 X 光片 — 离线单页交互式 HTML 研报渲染器。

采用清爽亮色卡片风格（#f8fafc 浅底 + #ffffff 圆角卡片 + 零外链原生 SVG/JS），
内置：
1. 决策 Hero 卡 + 6 项核心 KPI（含 PE 历史分位条、股息率、FCF 收益率）
2. 全历史「后复权股价(对数/线性) + PE(TTM) 估值水位」双轨交互图
3. 分阶段 CAGR 正负双向条形图 + 主全景/多周期/分阶段接力表
4. 近 10 年「归母净利 vs 自由现金流」+ 近 8 季「单季净利 & 毛利率」双图
5. 交互式估值情景试算器 + 机构一致预期
6. 可选 AI 深度研判区（--memo JSON / Markdown 注入）
7. 股本纪律、靶向排雷清单与可排序逐年末明细表
"""

from __future__ import annotations

import html
import json
import re
from typing import Any


def _esc(val: Any) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def _safe_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


def _fmt_num(v: float | None, digits: int = 2, suffix: str = "") -> str:
    if v is None:
        return "-"
    return f"{v:.{digits}f}{suffix}"


def _fmt_pct(v: float | None, digits: int = 1, signed: bool = True) -> str:
    if v is None:
        return "-"
    val = 0.0 if abs(v) < 10 ** (-(digits + 1)) else v
    return f"{val:+.{digits}f}%" if signed else f"{val:.{digits}f}%"


def _fmt_cagr_dec(v: float | None, digits: int = 2) -> str:
    if v is None:
        return "-"
    val = 0.0 if abs(v) < 5e-5 else v
    return f"{val * 100:+.{digits}f}%"


def _color_cls(v: float | None) -> str:
    if v is None or abs(v) < 1e-6:
        return "neu"
    return "pos" if v > 0 else "neg"


def _archetype_accent(archetype: str) -> tuple[str, str, str]:
    """根据基因画像返回 (主强调色, 浅底色, 徽章文字色)。"""
    if "顶级" in archetype or "高成长" in archetype:
        return "#dc2626", "#fef2f2", "#b91c1c"
    if "外延" in archetype:
        return "#2563eb", "#eff6ff", "#1d4ed8"
    if "现金奶牛" in archetype or "红利" in archetype:
        return "#0f766e", "#f0fdfa", "#115e59"
    if "抽血" in archetype or "估值驱动" in archetype:
        return "#d97706", "#fffbeb", "#b45309"
    return "#334155", "#f1f5f9", "#334155"


def _inline_md(text: str) -> str:
    """将安全转义后的单行 Markdown 粗体/代码转为 HTML。"""
    s = _esc(text)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    return s


def _render_markdown_block(md_text: str) -> str:
    """轻量安全 Markdown 渲染（支持标题、列表、表格与段落）。"""
    out: list[str] = []
    in_ul = False
    table_buf: list[str] = []

    def _flush_list() -> None:
        nonlocal in_ul
        if in_ul:
            out.append("</ul>")
            in_ul = False

    def _flush_table() -> None:
        nonlocal table_buf
        if not table_buf:
            return
        rows = [
            [c.strip() for c in line.strip().strip("|").split("|")]
            for line in table_buf
        ]
        # 跳过纯分隔行 ---
        data_rows = [
            r for r in rows if not all(re.fullmatch(r"[:\-\s]+", c or "-") for c in r)
        ]
        if data_rows:
            out.append('<div class="tbl-wrap"><table class="data-tbl"><thead><tr>')
            for i, cell in enumerate(data_rows[0]):
                cls = ' class="l"' if i == 0 else ""
                out.append(f"<th{cls}>{_inline_md(cell)}</th>")
            out.append("</tr></thead><tbody>")
            for row in data_rows[1:]:
                out.append("<tr>")
                for i, cell in enumerate(row):
                    cls = ' class="l"' if i == 0 else ""
                    out.append(f"<td{cls}>{_inline_md(cell)}</td>")
                out.append("</tr>")
            out.append("</tbody></table></div>")
        table_buf = []

    for raw in md_text.splitlines():
        line = raw.strip()
        if not line:
            _flush_list()
            _flush_table()
            continue
        if line.startswith("|") and "|" in line[1:]:
            _flush_list()
            table_buf.append(line)
            continue
        _flush_table()
        if line.startswith("### "):
            _flush_list()
            out.append(f"<h4>{_inline_md(line[4:])}</h4>")
        elif line.startswith("## "):
            _flush_list()
            out.append(f"<h3>{_inline_md(line[3:])}</h3>")
        elif line.startswith(("- ", "* ")):
            if not in_ul:
                out.append('<ul class="memo-list">')
                in_ul = True
            out.append(f"<li>{_inline_md(line[2:])}</li>")
        elif re.match(r"^\d+\.\s+", line):
            if not in_ul:
                out.append('<ul class="memo-list">')
                in_ul = True
            item_text = re.sub(r"^\d+\.\s+", "", line)
            out.append(f"<li>{_inline_md(item_text)}</li>")
        else:
            _flush_list()
            out.append(f'<p class="memo-p">{_inline_md(line)}</p>')

    _flush_list()
    _flush_table()
    return "\n".join(out)


def _render_memo_section(memo: dict[str, Any] | str | None) -> str:
    if not memo:
        return ""
    if isinstance(memo, str):
        body = _render_markdown_block(memo)
        return (
            '<section id="sec-memo" class="section memo-section">'
            '<h2>深度投研研判 <span class="badge badge-blue">AI 增强笔记</span></h2>'
            f"{body}"
            "</section>"
        )

    parts: list[str] = []
    title = memo.get("title") or "深度投研研判"
    parts.append(
        f'<h2>{_esc(title)} <span class="badge badge-blue">深度研判注入</span></h2>'
    )
    if memo.get("verdict"):
        parts.append(f'<div class="verdict-box">{_inline_md(memo["verdict"])}</div>')

    sections = memo.get("sections") or []
    if sections:
        parts.append('<div class="memo-grid">')
        for sec in sections:
            st = _esc(sec.get("title") or "")
            items = sec.get("items") or sec.get("bullets") or []
            lis = "".join(f"<li>{_inline_md(x)}</li>" for x in items)
            parts.append(
                f'<div class="memo-card"><h4>{st}</h4><ul class="memo-list">{lis}</ul></div>'
            )
        parts.append("</div>")

    scenarios = memo.get("scenarios") or []
    if scenarios:
        parts.append("<h3>情景推演矩阵</h3>")
        parts.append(
            '<div class="tbl-wrap sc-desktop-only"><table class="data-tbl wrap-tbl"><thead><tr>'
            '<th class="l" style="width:18%">情景假设</th><th class="l" style="width:34%">核心前提</th>'
            '<th style="width:12%">预期净利</th><th style="width:11%">合理估值</th>'
            '<th style="width:12%">目标价区间</th><th style="width:13%">相对现价</th>'
            "</tr></thead><tbody>"
        )
        sc_cards: list[str] = []
        for sc in scenarios:
            tone = sc.get("tone") or ""
            tone_cls = f"sc-{_esc(tone)}" if tone in ("bear", "base", "bull") else ""
            row_cls = f' class="{tone_cls}"' if tone_cls else ""
            sc_assump = sc.get("assumption") or sc.get("assumptions") or ""
            sc_profit = sc.get("profit") or sc.get("net_profit") or "-"
            sc_mult = sc.get("multiple") or sc.get("pe") or sc.get("valuation") or "-"
            parts.append(
                f"<tr{row_cls}>"
                f'<td class="l"><strong>{_inline_md(sc.get("name", ""))}</strong></td>'
                f'<td class="l">{_inline_md(sc_assump)}</td>'
                f"<td>{_inline_md(sc_profit)}</td>"
                f"<td>{_inline_md(sc_mult)}</td>"
                f"<td><strong>{_inline_md(sc.get('target', '-'))}</strong></td>"
                f"<td>{_inline_md(sc.get('upside', '-'))}</td>"
                "</tr>"
            )
            sc_cards.append(
                f'<div class="sc-m-card {tone_cls}">'
                '<div class="sc-m-head">'
                f'<div class="sc-m-name">{_inline_md(sc.get("name", ""))}</div>'
                f'<div class="sc-m-target"><strong>{_inline_md(sc.get("target", "-"))}</strong>'
                f'<span class="sc-m-up">{_inline_md(sc.get("upside", "-"))}</span></div>'
                "</div>"
                f'<div class="sc-m-assump">{_inline_md(sc_assump)}</div>'
                '<div class="sc-m-meta">'
                f"<span>预期净利：<strong>{_inline_md(sc_profit)}</strong></span>"
                f"<span>合理估值：<strong>{_inline_md(sc_mult)}</strong></span>"
                "</div></div>"
            )
        parts.append("</tbody></table></div>")
        parts.append(f'<div class="sc-mobile-only">{"".join(sc_cards)}</div>')

    watchlist = memo.get("watchlist") or []
    if watchlist:
        parts.append('<h3>关键跟踪清单</h3><ul class="memo-list">')
        for w in watchlist:
            parts.append(f"<li>{_inline_md(w)}</li>")
        parts.append("</ul>")

    return f'<section id="sec-memo" class="section memo-section">{"".join(parts)}</section>'


def _render_factor_cell_html(
    contrib: float | None,
    share: float | None,
    *,
    bold: bool = False,
    extra: str = "",
) -> str:
    if contrib is None:
        return '<span class="muted">-</span>'
    c_val = 0.0 if abs(contrib) < 5e-4 else contrib
    cls = _color_cls(c_val)
    c_txt = f"{c_val * 100:+.1f}%"
    if share is not None:
        s_val = 0.0 if abs(share) < 0.5 else share
        sub = f'<span class="sub-pct">({s_val:+.0f}%)</span>'
    else:
        sub = '<span class="sub-pct" title="区间累计涨跌幅在±15%以内，分母接近0省略占比">(—)</span>'
    ex = f' <span class="sub-extra">{_esc(extra)}</span>' if extra else ""
    inner = f'<span class="{cls}">{c_txt}</span> {sub}{ex}'
    return f'<div class="cell-hi">{inner}</div>' if bold else inner


def _highlight_row_keys(w: dict[str, Any], *, show_fx: bool = False) -> set[str]:
    if not w.get("pe_valid"):
        sh = w.get("contrib_share_change")
        return {"sh"} if (sh is not None and abs(sh) >= 0.03) else set()
    vals = {
        "np": w.get("contrib_net_profit") or 0.0,
        "sh": w.get("contrib_share_change") or 0.0,
        "pe": w.get("contrib_pe") or 0.0,
        "div": w.get("contrib_cash_div") or 0.0,
    }
    if show_fx:
        vals["fx"] = w.get("contrib_fx") or 0.0
    hi: set[str] = set()
    pos = [(k, v) for k, v in vals.items() if v >= 0.02]
    neg = [(k, v) for k, v in vals.items() if v <= -0.02]
    if pos:
        hi.add(max(pos, key=lambda x: x[1])[0])
    if neg:
        hi.add(min(neg, key=lambda x: x[1])[0])
    return hi


def _render_window_table_rows(
    windows: list[dict[str, Any]], *, show_pe_range: bool, show_fx: bool = False
) -> str:
    rows: list[str] = []
    for w in windows:
        hi = _highlight_row_keys(w, show_fx=show_fx)
        cagr = w.get("cagr_total_return")
        tr_mult = w.get("m_total_return") or 1.0
        if show_pe_range:
            tr_sub = f"({(tr_mult - 1) * 100:+.0f}%)"
        else:
            tr_sub = f"({tr_mult:.2f}x)"
        tr_html = (
            f'<strong class="{_color_cls(cagr)}">{_fmt_cagr_dec(cagr, 1)}</strong> '
            f'<span class="sub-pct">{tr_sub}</span>'
        )
        pe_extra = (
            f"{w['start_pe']:.0f}→{w['end_pe']:.0f}x"
            if (
                show_pe_range
                and w.get("pe_valid")
                and w.get("start_pe")
                and w.get("end_pe")
            )
            else ""
        )
        fx_td = ""
        if show_fx:
            fx_extra = (
                f"{w['start_fx']:.2f}→{w['end_fx']:.2f}"
                if (show_pe_range and w.get("start_fx") and w.get("end_fx"))
                else ""
            )
            fx_td = f"<td>{_render_factor_cell_html(w.get('contrib_fx'), w.get('share_fx'), bold=('fx' in hi), extra=fx_extra)}</td>"
        rows.append(
            "<tr>"
            f'<td class="l"><strong>{_esc(w["label"])}</strong></td>'
            f"<td>{tr_html}</td>"
            f"<td>{_render_factor_cell_html(w.get('contrib_net_profit'), w.get('share_net_profit'), bold=('np' in hi))}</td>"
            f"<td>{_render_factor_cell_html(w.get('contrib_share_change'), w.get('share_share_change'), bold=('sh' in hi))}</td>"
            f"<td>{_render_factor_cell_html(w.get('contrib_pe'), w.get('share_pe'), bold=('pe' in hi), extra=pe_extra)}</td>"
            f"{fx_td}"
            f"<td>{_render_factor_cell_html(w.get('contrib_cash_div'), w.get('share_cash_div'), bold=('div' in hi))}</td>"
            f'<td class="l driver-cell">{_esc(w.get("dominant_driver") or "")}</td>'
            "</tr>"
        )
    return "\n".join(rows)


def _render_focus_detail_table(
    focus: dict[str, Any],
    *,
    show_fx: bool = False,
    fin_yi_unit: str = "亿",
    report_ccy: str = "CNY",
    trade_ccy: str = "CNY",
) -> str:
    sh_desc = (
        f"等效 {focus['equiv_start_shares_yi']} 亿 → {focus['end_shares_yi']} 亿"
        f"（送转 S={focus['split_factor']:.3f}x）"
    )
    sum_tgt = (
        f"{focus['share_sum_target']:+.1f}%"
        if focus.get("share_sum_target") is not None
        else "-"
    )

    def _row(
        name: str,
        detail: str,
        contrib: float | None,
        share: float | None,
        mult: float | None,
        row_cls: str = "",
    ) -> str:
        c_cls = _color_cls(contrib)
        m_s = "-" if mult is None else f"{mult:.2f}x"
        sh_s = "-" if share is None else f"{share:+.1f}%"
        cls_attr = f' class="{row_cls}"' if row_cls else ""
        return (
            f"<tr{cls_attr}>"
            f'<td class="l">{name}</td>'
            f'<td class="l muted-td">{_esc(detail)}</td>'
            f'<td class="{c_cls}"><strong>{_fmt_cagr_dec(contrib)}</strong></td>'
            f'<td class="{c_cls}">{sh_s}</td>'
            f"<td>{m_s}</td>"
            "</tr>"
        )

    rows = [
        _row(
            "<strong>1a. 营收增长</strong>",
            f"{focus['start_rev_yi']} {fin_yi_unit} → {focus['end_rev_yi']} {fin_yi_unit}",
            focus.get("contrib_revenue"),
            focus.get("share_revenue"),
            focus.get("m_revenue"),
        ),
        _row(
            "<strong>1b. 净利率变化</strong>",
            f"{focus['start_nm']}% → {focus['end_nm']}%",
            focus.get("contrib_net_margin"),
            focus.get("share_net_margin"),
            focus.get("m_net_margin"),
        ),
        _row(
            "└ 合计：归母净利（1a×1b）",
            f"{focus['start_np_yi']} {fin_yi_unit} → {focus['end_np_yi']} {fin_yi_unit}",
            focus.get("contrib_net_profit"),
            focus.get("share_net_profit"),
            focus.get("m_net_profit"),
            "sub-row",
        ),
        _row(
            "<strong>2. 真实股本变动（剥离送转）</strong>",
            sh_desc,
            focus.get("contrib_share_change"),
            focus.get("share_share_change"),
            focus.get("m_share_change"),
            "hl-share-row",
        ),
        _row(
            "└ 合计：复权 EPS（1×2）",
            "扣送转后原币种每股净利变化",
            focus.get("contrib_adj_eps"),
            focus.get("share_adj_eps"),
            focus.get("m_adj_eps"),
            "sub-row",
        ),
        _row(
            "<strong>3. 估值倍数变化（点时 PE）</strong>",
            f"{focus['start_pe']}x → {focus['end_pe']}x",
            focus.get("contrib_pe"),
            focus.get("share_pe"),
            focus.get("m_pe"),
        ),
    ]
    if show_fx:
        rows.append(
            _row(
                f"<strong>3b. 汇率变动（{report_ccy}→{trade_ccy}）</strong>",
                f"{focus.get('start_fx', 1.0):.4f} → {focus.get('end_fx', 1.0):.4f}",
                focus.get("contrib_fx"),
                focus.get("share_fx"),
                focus.get("m_fx"),
            )
        )
    rows.extend(
        [
            _row(
                "<strong>4. 纯现金分红再投</strong>",
                "含息复投相对纯股价超额",
                focus.get("contrib_cash_div"),
                focus.get("share_cash_div"),
                focus.get("m_cash_div"),
            ),
            f'<tr class="total-row">'
            f'<td class="l"><strong>总计：含息总回报</strong></td>'
            f'<td class="l muted-td">股价 {focus["start_price"]} → {focus["end_price"]}（后复权 {focus["start_hfq"]} → {focus["end_hfq"]}）</td>'
            f'<td class="{_color_cls(focus.get("cagr_total_return"))}"><strong>{_fmt_cagr_dec(focus.get("cagr_total_return"))}</strong></td>'
            f"<td><strong>{sum_tgt}</strong></td>"
            f"<td><strong>{focus['m_total_return']:.2f}x</strong></td>"
            "</tr>",
        ]
    )
    note_html = (
        f'<p class="muted">注：{_esc(focus["note"])}</p>' if focus.get("note") else ""
    )
    return (
        '<p class="scroll-hint">← 左右滑动查看完整因子列 →</p>'
        '<div class="tbl-wrap"><table class="data-tbl sticky-first"><thead><tr>'
        '<th class="l">收益因子</th><th class="l">区间变化明细</th>'
        "<th>年化贡献 (pct/年)</th><th>占总CAGR比例</th><th>乘法倍数</th>"
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
        '<p class="muted">口径说明：各因子「年化贡献」经 Carino 对数映射严格相加 = 总年化 CAGR；'
        "上涨窗口占比加总 +100%，下跌窗口加总 -100%（正号=拉升，负号=拖累）。</p>"
        f"{note_html}"
    )


def render_html_report(
    result: dict[str, Any], *, memo: dict[str, Any] | str | None = None
) -> str:
    """将 analyze_stock(...) 结果渲染为离线单文件交互式 HTML 研报。"""
    m = result["meta"]
    diag = result["diagnosis"]
    focus = result.get("custom_window") or (
        result["summary_windows"][0] if result.get("summary_windows") else None
    )
    fin = result.get("financials") or {}
    cons = result.get("consensus") or {}
    pe_stats = result.get("pe_stats") or {}
    bands = pe_stats.get("bands") or {}
    band_10y = bands.get("近10年") or bands.get("全历史") or {}
    band_5y = bands.get("近5年") or band_10y

    pb_stats = result.get("pb_stats") or {}
    pb_bands = pb_stats.get("bands") or {}
    pb_band_10y = pb_bands.get("近10年") or pb_bands.get("全历史") or {}

    accent, soft_bg, badge_fg = _archetype_accent(diag.get("archetype") or "")
    rt_tag = "盘中实时" if m.get("is_realtime_intraday") else "收盘"
    is_hk = m.get("market") == "HK"
    is_cross_fx = bool(m.get("is_cross_fx"))
    fx_latest = float(m.get("fx_latest") or 1.0)
    unit = m.get("currency_unit") or "元"
    mv_yi_unit = "亿港元" if is_hk else "亿"
    fin_yi_unit = m.get("fin_yi_unit") or mv_yi_unit
    rep_ccy = m.get("report_currency") or ("HKD" if is_hk else "CNY")
    trade_ccy = m.get("currency") or ("HKD" if is_hk else "CNY")
    fx_note = ""
    if is_cross_fx:
        fx_note = (
            f" ｜ 财报原币种 {rep_ccy}（营收/净利/净资产保留原币种，历史 PE/PB 与拆解采用当日点时历史汇率，"
            f"最新 1 {rep_ccy} = {fx_latest:.4f} {trade_ccy}）"
        )
    period_mode = fin.get("period_mode") or "quarter"
    qtr_chart_title = (
        f"近 8 期单半年度归母净利（{fin_yi_unit}）与毛利率 / 净利率（%）"
        if period_mode == "half"
        else f"近 8 季单季归母净利（{fin_yi_unit}）与毛利率 / 净利率（%）"
    )
    qtr_bar_legend = "单半年度归母净利" if period_mode == "half" else "单季归母净利"

    # KPI 计算
    mv_yi = m.get("total_mv_yi")
    price = m.get("price") or 0.0
    shares_yi = m.get("total_shares_yi") or 0.0
    pe_ttm = m.get("pe_ttm")
    pe_pct = band_10y.get("current_pct")
    pb_val = m.get("pb_mrq") if m.get("pb_mrq") is not None else m.get("pb_em")
    pb_pct = pb_band_10y.get("current_pct")
    bps = pb_stats.get("latest_bps_mrq") or fin.get("latest_bps")
    parent_eq_yi = m.get("parent_equity_yi") or pb_stats.get("latest_equity_yi")
    div_y = fin.get("div_yield_12m")
    dps_12m = fin.get("dps_12m")
    ttm_fcf = fin.get("ttm_fcf_yi")
    ttm_ocf = fin.get("ttm_ocf_yi")
    fcf_yield = (
        round((ttm_fcf * fx_latest) / mv_yi * 100, 1)
        if (ttm_fcf is not None and mv_yi and mv_yi > 0)
        else None
    )
    roe = fin.get("latest_roe")
    debt_r = fin.get("latest_debt_ratio")

    def _pct_bar_color(pct_v: float | None, mid_col: str = "#2563eb") -> str:
        if pct_v is None:
            return "#64748b"
        if pct_v <= 25:
            return "#059669"
        if pct_v >= 75:
            return "#dc2626"
        return mid_col

    pe_bar_color = _pct_bar_color(pe_pct, "#2563eb")
    pe_bar_html = ""
    if pe_pct is not None:
        pe_bar_html = (
            '<div class="pct-bar"><div class="pct-fill" '
            f'style="width:{max(2.0, min(100.0, pe_pct)):.1f}%;background:{pe_bar_color}"></div></div>'
            f'<div class="kpi-sub">近10年分位 <strong>P{pe_pct:.1f}%</strong>（中位 {band_10y.get("p50", "-")}x）</div>'
        )
    else:
        pe_bar_html = '<div class="kpi-sub">历史分位样本不足</div>'

    pb_bar_color = _pct_bar_color(pb_pct, "#0f766e")
    if pb_pct is not None:
        pb_bar_html = (
            '<div class="pct-bar"><div class="pct-fill" '
            f'style="width:{max(2.0, min(100.0, pb_pct)):.1f}%;background:{pb_bar_color}"></div></div>'
            f'<div class="kpi-sub">近10年分位 <strong>P{pb_pct:.1f}%</strong>（中位 {pb_band_10y.get("p50", "-")}x · BPS {_fmt_num(bps, 2)}）</div>'
        )
    else:
        pb_bar_html = (
            f'<div class="kpi-sub">最新每股净资产 {_fmt_num(bps, 2, f" {unit}")}</div>'
        )

    # 估值试算器默认参数（优先用 2027E 一致预期 + 近 5 年 PE 中位数，更贴合当前成长阶段）
    forecasts = cons.get("forecasts") or {}
    f26 = forecasts.get("2026") or {}
    f27 = forecasts.get("2027") or {}
    f28 = forecasts.get("2028") or {}

    def _est_ni(f_item: dict[str, Any]) -> float | None:
        if f_item.get("ni_yi") is not None:
            return float(f_item["ni_yi"])
        if f_item.get("eps") is not None and shares_yi > 0:
            return round(float(f_item["eps"]) * shares_yi, 1)
        return None

    ni26 = _est_ni(f26)
    ni27 = _est_ni(f27)
    ni28 = _est_ni(f28)
    ttm_np = m.get("ttm_np_yi") or 10.0
    sim_default_ni = round(ni27 or ni26 or (ttm_np * 1.1 if ttm_np > 0 else 10.0), 1)
    sim_default_pe = round(
        float(band_5y.get("p50") or (pe_ttm if (pe_ttm and pe_ttm < 80) else 20.0)), 1
    )
    if sim_default_pe > 50:
        sim_default_pe = 35.0
    est_payout = 40.0
    if dps_12m and shares_yi and ttm_np and ttm_np > 0:
        est_payout = min(
            95.0,
            max(10.0, round(dps_12m * shares_yi / (ttm_np * fx_latest) * 100, 0)),
        )

    # 组装前端内联 JSON payload（供双轨图、估值锚表、双向条形图、现金流/单季图、试算器使用）
    eps_ttm_curr = (
        round(float(m["ttm_np_yi"]) * fx_latest / shares_yi, 4)
        if (m.get("ttm_np_yi") and m["ttm_np_yi"] > 0 and shares_yi > 0)
        else None
    )
    bps_mrq_curr = (
        round(float(parent_eq_yi) * fx_latest / shares_yi, 4)
        if (parent_eq_yi and parent_eq_yi > 0 and shares_yi > 0)
        else bps
    )
    client_payload = {
        "meta": {
            "code": m["code"],
            "name": m["name"],
            "price": price,
            "shares_yi": shares_yi,
            "mv_yi": mv_yi,
            "pe_ttm": pe_ttm,
            "pb_mrq": pb_val,
            "ttm_np_yi": m.get("ttm_np_yi"),
            "parent_equity_yi": parent_eq_yi,
            "eps_ttm": eps_ttm_curr,
            "bps_mrq": bps_mrq_curr,
            "unit": unit,
            "mv_yi_unit": mv_yi_unit,
            "yi_unit": fin_yi_unit,
            "report_currency": rep_ccy,
            "currency": trade_ccy,
            "is_cross_fx": is_cross_fx,
            "fx_latest": fx_latest,
            "period_mode": period_mode,
            "is_hk": is_hk,
        },
        "pe_bands": bands,
        "pb_bands": pb_bands,
        "pe_band_10y": band_10y,
        "pe_band_all": bands.get("全历史") or {},
        "pb_band_10y": pb_band_10y,
        "pb_band_all": pb_bands.get("全历史") or {},
        "series": result.get("weekly_series") or [],
        "phase_windows": result.get("phase_windows") or [],
        "summary_windows": result.get("summary_windows") or [],
        "annual_fin": fin.get("annual") or [],
        "quarterly_fin": fin.get("quarterly") or [],
        "sim_defaults": {
            "ni_yi": sim_default_ni,
            "pe": sim_default_pe,
            "payout": est_payout,
            "rf": 1.55,
            "pe_p25": round(
                float(band_5y.get("p25") or max(8.0, sim_default_pe * 0.75)), 1
            ),
            "pe_p50": sim_default_pe,
            "pe_p75": round(
                float(band_5y.get("p75") or min(60.0, sim_default_pe * 1.25)), 1
            ),
        },
    }

    # 行业/标签 pills
    sector_str = cons.get("sector") or ""
    biz_str = cons.get("business") or ""
    tag_pills = "".join(
        f'<span class="pill">{_esc(t)}</span>' for t in (diag.get("tags") or [])
    )
    sector_badge = (
        f'<span class="badge badge-slate">{_esc(sector_str)}</span>'
        if sector_str
        else ""
    )

    # 一句话核心重点条
    focus_banner = ""
    if focus:
        focus_banner = (
            '<div class="focus-strip">'
            f'<span class="focus-lbl">核心全景（{focus["start_date"][:4]}年末起 · {focus["years"]:.1f}年）</span>'
            f'<span class="focus-val">年化 <strong class="{_color_cls(focus.get("cagr_total_return"))}">{_fmt_cagr_dec(focus.get("cagr_total_return"))}</strong>'
            f"（累计 <strong>{focus['m_total_return']:.2f}x</strong>）</span>"
            f'<span class="focus-arrow">→</span>'
            f'<span class="focus-driver">{_esc(focus.get("dominant_driver") or "")}</span>'
            "</div>"
        )

    # 一致预期表 HTML
    cons_rows: list[str] = []
    for yr, f_obj, est_n in [
        ("2026E", f26, ni26),
        ("2027E", f27, ni27),
        ("2028E", f28, ni28),
    ]:
        eps_v = f_obj.get("eps")
        fpe = (
            round(price / eps_v, 1)
            if (eps_v and eps_v > 0 and price > 0)
            else (round(mv_yi / est_n, 1) if (est_n and est_n > 0 and mv_yi) else None)
        )
        if eps_v is not None or est_n is not None:
            cons_rows.append(
                f"<tr><td class='l'><strong>{yr}</strong></td>"
                f"<td>{_fmt_num(eps_v, 2)}</td>"
                f"<td>{_fmt_num(est_n, 1)}</td>"
                f"<td><strong>{_fmt_num(fpe, 1, 'x')}</strong></td></tr>"
            )
    has_cons = bool(cons_rows or (cons.get("reports") or []))
    if cons_rows:
        n_inst = cons.get("n_inst")
        upd = cons.get("forecast_updated_at") or ""
        cons_meta = f"覆盖 {n_inst} 家机构 · 更新 {upd}" if n_inst else f"更新 {upd}"
        cons_table_html = (
            f'<p class="muted" style="margin-top:0">{_esc(cons_meta)}</p>'
            '<table class="data-tbl"><thead><tr>'
            '<th class="l">财年</th><th>一致 EPS(元)</th><th>预期净利(亿)</th><th>隐含 fPE</th>'
            f"</tr></thead><tbody>{''.join(cons_rows)}</tbody></table>"
        )
    else:
        cons_table_html = ""

    # 近期研报摘要（最多 5 条）
    rep_items = (cons.get("reports") or [])[:5]
    rep_html = ""
    if rep_items:
        rlis = "".join(
            f"<tr><td class='l'>{_esc(r['date'])}</td><td class='l'>{_esc(r['inst'])}</td>"
            f"<td class='l'>{_esc(r['analyst'])}</td>"
            f"<td>{_fmt_num(r['eps_2026'], 2)}</td><td>{_fmt_num(r['eps_2027'], 2)}</td><td>{_fmt_num(r['eps_2028'], 2)}</td></tr>"
            for r in rep_items
        )
        rep_html = (
            '<details style="margin-top:10px"><summary class="mini-sum">展开近期机构盈利预测明细</summary>'
            '<div class="tbl-wrap"><table class="data-tbl"><thead><tr>'
            '<th class="l">日期</th><th class="l">机构</th><th class="l">分析师</th>'
            "<th>26E</th><th>27E</th><th>28E</th>"
            f"</tr></thead><tbody>{rlis}</tbody></table></div></details>"
        )

    # 年度三表折叠明细 HTML
    ann_rows = fin.get("annual") or []
    ann_table_rows = "".join(
        f"<tr><td class='l'><strong>{_esc(r['label'])}</strong></td>"
        f"<td>{_fmt_num(r['rev_yi'], 1)}</td>"
        f"<td class='{_color_cls(r['np_yi'])}'><strong>{_fmt_num(r['np_yi'], 1)}</strong></td>"
        f"<td>{_fmt_pct(r['gpm'], 1, signed=False)}</td>"
        f"<td>{_fmt_pct(r['npm'], 1, signed=False)}</td>"
        f"<td>{_fmt_num(r['ocf_yi'], 1)}</td>"
        f"<td>{_fmt_num(r['capex_yi'], 1)}</td>"
        f"<td class='{_color_cls(r['fcf_yi'])}'><strong>{_fmt_num(r['fcf_yi'], 1)}</strong></td>"
        f"<td>{_fmt_pct(r['roe'], 1, signed=False)}</td>"
        f"<td>{_fmt_num(r.get('equity_yi'), 1)}</td>"
        f"<td>{_fmt_num(r.get('year_end_pb'), 2, 'x')}</td>"
        f"<td>{_fmt_pct(r['debt_ratio'], 1, signed=False)}</td>"
        f"<td>{_fmt_num(r['cash_yi'], 1)}</td></tr>"
        for r in ann_rows
    )

    # 分红记录
    div_rows = fin.get("recent_dividends") or []
    div_html = ""
    if div_rows:
        dtrs = "".join(
            f"<tr><td class='l'>{_esc(d['report_date'])}</td><td class='l'>{_esc(d['ex_date'])}</td>"
            f"<td class='l'>{_esc(d['profile'])}</td><td>{_fmt_num(d['est_yi'], 1)}</td></tr>"
            for d in div_rows
        )
        div_html = (
            '<details style="margin-top:10px"><summary class="mini-sum">展开近 8 次现金分红明细</summary>'
            '<div class="tbl-wrap"><table class="data-tbl"><thead><tr>'
            '<th class="l">报告期</th><th class="l">除权除息日</th><th class="l">分红方案</th><th>估算派现(亿)</th>'
            f"</tr></thead><tbody>{dtrs}</tbody></table></div></details>"
        )

    # PE / PB 水位表
    def _build_band_rows(b_dict: dict[str, Any]) -> str:
        rows_s = ""
        for bname, b in b_dict.items():
            pct_s = (
                f"<strong>{b['current_pct']:.1f}%</strong>"
                if b.get("current_pct") is not None
                else "-"
            )
            rows_s += (
                f"<tr><td class='l'><strong>{_esc(bname)}</strong></td><td>{b['weeks']}</td>"
                f"<td>{b['p10']}x</td><td>{b['p25']}x</td><td><strong>{b['p50']}x</strong></td>"
                f"<td>{b['p75']}x</td><td>{b['p90']}x</td><td>{pct_s}</td></tr>"
            )
        return rows_s

    pe_band_rows = _build_band_rows(bands)
    pb_band_rows = _build_band_rows(pb_bands)

    # 2 行历史估值锚价格对照表（SSR 首屏直出，JS 切换时间窗口时同步更新）
    def _fmt_pct_badge(pct_v: float | None) -> str:
        if pct_v is None:
            return '<span class="neu">-</span>'
        cls = "neg" if pct_v <= 25 else ("pos" if pct_v >= 75 else "neu")
        return f'<strong class="{cls}">P{pct_v:.1f}%</strong>'

    def _fmt_anchor_cell(mult: float | None, per_share: float | None) -> str:
        if mult is None:
            return "-"
        px_sub = ""
        if per_share is not None and per_share > 0 and price > 0:
            imp_px = mult * per_share
            up = (imp_px / price - 1.0) * 100
            px_fmt = f"{imp_px:.3f}" if (is_hk and imp_px < 20) else f"{imp_px:.2f}"
            up_cls = "pos" if up >= 0 else "neg"
            px_sub = f'<div class="sub-pct">≈ {px_fmt}{unit} (<span class="{up_cls}">{up:+.0f}%</span>)</div>'
        return f"<strong>{mult:.2f}x</strong>{px_sub}"

    anchor_scope_lbl = (
        "近10年" if ("近10年" in bands or "近10年" in pb_bands) else "全历史"
    )
    pe_anch = bands.get(anchor_scope_lbl) or band_10y
    pb_anch = pb_bands.get(anchor_scope_lbl) or pb_band_10y
    pe_pct_5y = (bands.get("近5年") or {}).get("current_pct")
    pe_pct_all = (bands.get("全历史") or {}).get("current_pct")
    pb_pct_5y = (pb_bands.get("近5年") or {}).get("current_pct")
    pb_pct_all = (pb_bands.get("全历史") or {}).get("current_pct")
    anchor_tbody_html = (
        f'<tr id="anchorRowPe" class="anchor-row active" data-m="pe" onclick="setValMetricByKey(this.dataset.m)">'
        f'<td class="l"><strong>PE(TTM)</strong><div class="sub-pct">EPS {_fmt_num(eps_ttm_curr, 2, unit)}</div></td>'
        f"<td><strong>{_fmt_num(pe_ttm, 2, 'x')}</strong></td>"
        f"<td>{_fmt_pct_badge(pe_pct_5y)}</td>"
        f"<td>{_fmt_pct_badge(pe_pct_all)}</td>"
        f"<td>{_fmt_anchor_cell(pe_anch.get('p20') or pe_anch.get('p25'), eps_ttm_curr)}</td>"
        f"<td>{_fmt_anchor_cell(pe_anch.get('p50'), eps_ttm_curr)}</td>"
        f"<td>{_fmt_anchor_cell(pe_anch.get('p80') or pe_anch.get('p75'), eps_ttm_curr)}</td>"
        f"</tr>"
        f'<tr id="anchorRowPb" class="anchor-row" data-m="pb" onclick="setValMetricByKey(this.dataset.m)">'
        f'<td class="l"><strong>PB(MRQ)</strong><div class="sub-pct">BPS {_fmt_num(bps_mrq_curr, 2, unit)}</div></td>'
        f"<td><strong>{_fmt_num(pb_val, 2, 'x')}</strong></td>"
        f"<td>{_fmt_pct_badge(pb_pct_5y)}</td>"
        f"<td>{_fmt_pct_badge(pb_pct_all)}</td>"
        f"<td>{_fmt_anchor_cell(pb_anch.get('p20') or pb_anch.get('p25'), bps_mrq_curr)}</td>"
        f"<td>{_fmt_anchor_cell(pb_anch.get('p50'), bps_mrq_curr)}</td>"
        f"<td>{_fmt_anchor_cell(pb_anch.get('p80') or pb_anch.get('p75'), bps_mrq_curr)}</td>"
        f"</tr>"
    )

    # 股本与送转摘要
    splits = result.get("split_events") or []
    split_txt = (
        "；".join(
            f"<code>{_esc(s['ex_date'])}</code> {_esc(s['profile'])}"
            for s in splits[-8:]
        )
        if splits
        else "上市以来无送股/转增"
    )
    rec_chgs = result.get("recent_share_changes") or []
    chg_txt = (
        "；".join(
            f"<code>{_esc(c['date'])}</code> {_esc(c['reason'])}({c['delta_pct']:+.2f}% → {c['shares_yi']}亿股)"
            for c in rec_chgs[-6:]
        )
        if rec_chgs
        else "近期无显著总股本变动"
    )

    # 靶向排雷清单
    checklist_html = "".join(
        f"<li>{_inline_md(item)}</li>" for item in (diag.get("checklist") or [])
    )

    # 逐年末明细表
    yearly = result.get("yearly") or []
    yearly_rows_html = ""
    for y in yearly:
        pe_s = f"{y['pe']}x" if y.get("pe") is not None else "-"
        px_s = (
            f"{y['close']:.3f}" if (is_hk and y["close"] < 20) else f"{y['close']:.2f}"
        )
        fx_tds = ""
        if is_cross_fx:
            fx_s = f"{y['fx']:.4f}" if y.get("fx") is not None else "-"
            fx_tds = (
                f"<td>{fx_s}</td>"
                f"<td class='{_color_cls(y.get('fx_pct'))}'>{_fmt_pct(y.get('fx_pct'))}</td>"
            )
        yearly_rows_html += (
            f"<tr><td class='l'><strong>{y['year']}</strong></td>"
            f"<td>{px_s}</td>"
            f"<td class='{_color_cls(y.get('tr_pct'))}'><strong>{_fmt_pct(y.get('tr_pct'))}</strong></td>"
            f"<td>{_fmt_num(y.get('ttm_np_yi'), 1)}</td>"
            f"<td>{_fmt_num(y.get('shares_yi'), 2)}</td>"
            f"<td>{pe_s}</td>"
            f"<td class='{_color_cls(y.get('np_pct'))}'>{_fmt_pct(y.get('np_pct'))}</td>"
            f"<td class='{_color_cls(y.get('share_chg_pct'))}'>{_fmt_pct(y.get('share_chg_pct'))}</td>"
            f"<td class='{_color_cls(y.get('pe_pct'))}'>{_fmt_pct(y.get('pe_pct'))}</td>"
            f"{fx_tds}"
            f"<td class='{_color_cls(y.get('div_pct'))}'>{_fmt_pct(y.get('div_pct'))}</td></tr>"
        )

    memo_html = _render_memo_section(memo)
    phase_table_rows = _render_window_table_rows(
        result.get("phase_windows") or [], show_pe_range=True, show_fx=is_cross_fx
    )
    summary_table_rows = _render_window_table_rows(
        result.get("summary_windows") or [], show_pe_range=False, show_fx=is_cross_fx
    )
    focus_table_html = (
        _render_focus_detail_table(
            focus,
            show_fx=is_cross_fx,
            fin_yi_unit=fin_yi_unit,
            report_ccy=rep_ccy,
            trade_ccy=trade_ccy,
        )
        if focus
        else ""
    )

    # 股息利差副标题
    div_sub = (
        f"近12月每股派现 {dps_12m:.3f} {unit} · 较1.55%国债 {div_y - 1.55:+.2f}pct"
        if (div_y is not None and div_y > 0 and dps_12m is not None)
        else "近12月无现金派息或低派息"
    )
    fcf_sub = (
        f"FCF 收益率 <strong>{fcf_yield:+.1f}%</strong> · TTM OCF {_fmt_num(ttm_ocf, 1)}{fin_yi_unit}"
        if fcf_yield is not None
        else "暂无现金流数据"
    )

    code_disp = f"{m['code']}.HK" if is_hk else m["code"]
    page_title = f"{m['name']}（{code_disp}）全历史收益构成 X 光片"

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_esc(page_title)}</title>
<style>
:root {{
  --bg: #f8fafc;
  --card: #ffffff;
  --border: #e2e8f0;
  --ink: #0f172a;
  --muted: #64748b;
  --accent: {accent};
  --soft: {soft_bg};
  --badge-fg: {badge_fg};
  --pos: #dc2626;
  --neg: #059669;
  --blue: #2563eb;
}}
* {{ box-sizing: border-box; }}
body {{
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
  max-width: 1120px;
  margin: 20px auto 48px;
  padding: 0 16px;
  color: var(--ink);
  background: var(--bg);
  font-size: 14px;
  line-height: 1.55;
  font-variant-numeric: tabular-nums;
}}
h1 {{ font-size: 22px; margin: 0 0 6px; letter-spacing: -.01em; }}
h2 {{ font-size: 16px; margin: 0 0 12px; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
h3 {{ font-size: 14px; margin: 14px 0 8px; border-left: 3px solid var(--accent); padding-left: 8px; }}
h4 {{ font-size: 13px; margin: 0 0 6px; color: #334155; }}
code {{ background: #f1f5f9; padding: 1px 5px; border-radius: 4px; font-size: 12px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }}
.header-card {{
  background: var(--card);
  border: 1px solid var(--border);
  border-left: 4px solid var(--accent);
  border-radius: 12px;
  padding: 18px 20px 16px;
  box-shadow: 0 1px 3px rgba(15,23,42,.04);
}}
.title-row {{ display: flex; align-items: baseline; justify-content: space-between; flex-wrap: wrap; gap: 10px; }}
.meta-sub {{ color: var(--muted); font-size: 12.5px; margin-bottom: 10px; }}
.badge {{ display: inline-flex; align-items: center; border-radius: 6px; padding: 2px 9px; font-size: 11.5px; font-weight: 600; }}
.badge-accent {{ background: var(--soft); color: var(--badge-fg); }}
.badge-blue {{ background: #eff6ff; color: #1d4ed8; }}
.badge-slate {{ background: #f1f5f9; color: #475569; }}
.pill-row {{ display: flex; flex-wrap: wrap; gap: 6px; margin: 8px 0 10px; }}
.pill {{ display: inline-flex; align-items: center; background: #f8fafc; border: 1px solid var(--border); border-radius: 999px; padding: 2px 10px; font-size: 12px; color: #334155; }}
.focus-strip {{
  display: flex; align-items: center; flex-wrap: wrap; gap: 8px;
  background: linear-gradient(90deg, var(--soft), #f8fafc);
  border: 1px solid var(--border); border-radius: 8px;
  padding: 9px 12px; margin-top: 8px; font-size: 13px;
}}
.focus-lbl {{ font-weight: 600; color: #334155; }}
.focus-arrow {{ color: var(--muted); }}
.focus-driver {{ font-weight: 700; color: var(--ink); }}
.kpi-grid {{
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 10px;
  margin-top: 14px;
}}
@media (max-width: 960px) {{ .kpi-grid {{ grid-template-columns: repeat(3, minmax(0, 1fr)); }} }}
@media (max-width: 560px) {{ .kpi-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }} }}
.kpi {{
  background: #f8fafc;
  border: 1px solid var(--border);
  border-radius: 9px;
  padding: 10px 12px;
}}
.kpi-lab {{ font-size: 11.5px; color: var(--muted); }}
.kpi-num {{ font-size: 20px; font-weight: 700; margin: 2px 0; line-height: 1.25; }}
.kpi-sub {{ font-size: 11px; color: var(--muted); }}
.pct-bar {{ height: 5px; background: #e2e8f0; border-radius: 999px; overflow: hidden; margin: 4px 0; }}
.pct-fill {{ height: 100%; border-radius: 999px; }}
.section {{
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 16px 20px;
  margin: 14px 0;
  box-shadow: 0 1px 2px rgba(15,23,42,.03);
}}
.sec-head {{ display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; }}
.sec-head h2 {{ margin: 0; }}
.btn-group {{ display: inline-flex; gap: 4px; flex-wrap: wrap; }}
.btn {{
  background: #f1f5f9; border: 1px solid var(--border); border-radius: 6px;
  padding: 4px 10px; font-size: 12px; cursor: pointer; color: #334155; font-weight: 500;
}}
.btn:hover {{ background: #e2e8f0; }}
.btn.active {{ background: #0f172a; border-color: #0f172a; color: #fff; }}
.pos {{ color: var(--pos); }}
.neg {{ color: var(--neg); }}
.neu {{ color: #475569; }}
.muted {{ color: var(--muted); font-size: 12px; margin: 6px 0; }}
.tbl-wrap {{
  overflow-x: auto;
  -webkit-overflow-scrolling: touch;
  max-width: 100%;
  border-radius: 6px;
}}
.scroll-hint {{
  display: none;
  font-size: 11px;
  color: var(--muted);
  margin: 0 0 4px;
}}
.data-tbl {{ border-collapse: collapse; width: 100%; font-size: 12.8px; background: #fff; margin: 4px 0; }}
.data-tbl th, .data-tbl td {{ border: 1px solid var(--border); padding: 6px 9px; text-align: right; white-space: nowrap; }}
.data-tbl th {{ background: #f1f5f9; font-weight: 600; color: #334155; }}
.data-tbl td.l, .data-tbl th.l {{ text-align: left; }}
.data-tbl td.driver-cell {{ white-space: normal; min-width: 190px; font-size: 12px; color: #334155; }}
.data-tbl td.muted-td {{ color: #475569; font-size: 12px; }}
.data-tbl tr.sub-row td {{ background: #f8fafc; font-style: italic; }}
.data-tbl tr.hl-share-row td {{ background: #fffbeb; }}
.data-tbl tr.total-row td {{ background: #f1f5f9; font-weight: 700; border-top: 2px solid #cbd5e1; }}
.data-tbl tr.sc-bear td {{ background: #ecfdf5; }}
.data-tbl tr.sc-base td {{ background: #f8fafc; }}
.data-tbl tr.sc-bull td {{ background: #fef2f2; }}
.anchor-box {{ margin-top: 12px; }}
.anchor-head {{ display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px; margin-bottom: 5px; font-size: 12.5px; font-weight: 600; color: #334155; }}
.data-tbl tr.anchor-row {{ cursor: pointer; transition: background .12s; }}
.data-tbl tr.anchor-row:hover td {{ background: #f8fafc; }}
.data-tbl tr.anchor-row.active td {{ background: #eff6ff; }}
.data-tbl tr.anchor-row.active.pb-active td {{ background: #f0fdfa; }}
.data-tbl tr.anchor-row.active td:first-child {{ box-shadow: inset 3px 0 0 #2563eb; }}
.data-tbl tr.anchor-row.active.pb-active td:first-child {{ box-shadow: inset 3px 0 0 #0f766e; }}
.btn.pb-btn.active {{ background: #0f766e; border-color: #0f766e; color: #fff; }}
.data-tbl.wrap-tbl {{ table-layout: fixed; }}
.data-tbl.wrap-tbl th, .data-tbl.wrap-tbl td {{ white-space: normal; word-break: break-word; line-height: 1.45; }}
.cell-hi {{ display: inline-block; background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 5px; padding: 1px 6px; font-weight: 700; }}
.sub-pct {{ font-size: 11px; color: var(--muted); font-weight: 400; }}
.sub-extra {{ font-size: 11px; color: #475569; font-weight: 400; }}
.chart-box {{ position: relative; width: 100%; }}
.chart-svg {{ width: 100%; height: auto; display: block; border: 1px solid var(--border); border-radius: 8px; background: #fff; touch-action: pan-y; }}
.dual-readout {{
  display: none;
  background: #f8fafc;
  border: 1px solid var(--border);
  border-radius: 7px;
  padding: 6px 10px;
  margin-bottom: 6px;
  font-size: 11.5px;
  color: #334155;
  line-height: 1.5;
}}
.dual-readout b {{ color: var(--ink); }}
.tooltip {{
  position: absolute; pointer-events: none; display: none;
  background: rgba(15, 23, 42, 0.94); color: #f8fafc;
  border-radius: 8px; padding: 8px 11px; font-size: 12px; line-height: 1.5;
  box-shadow: 0 6px 18px rgba(15,23,42,.22); z-index: 20; min-width: 180px;
}}
.legend-row {{ display: flex; flex-wrap: wrap; gap: 10px 12px; font-size: 12px; color: #475569; margin: 6px 0 8px; align-items: center; }}
.leg-item {{ display: inline-flex; align-items: center; gap: 5px; }}
.leg-dot {{ width: 10px; height: 10px; border-radius: 2px; display: inline-block; flex-shrink: 0; }}
.two-col {{ display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 14px; }}
@media (max-width: 820px) {{ .two-col {{ grid-template-columns: minmax(0, 1fr); }} }}
.tab-panel {{ display: none; }}
.tab-panel.active {{ display: block; }}
.sim-box {{ background: #f8fafc; border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; }}
.sim-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin: 10px 0 12px; }}
@media (max-width: 560px) {{ .sim-grid {{ grid-template-columns: 1fr; }} }}
.sim-ctrl label {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; font-size: 12px; color: #334155; font-weight: 600; margin-bottom: 4px; }}
.sim-ctrl input[type="range"] {{ width: 100%; accent-color: var(--blue); cursor: pointer; height: 22px; }}
.sim-num-in {{ width: 82px; border: 1px solid #cbd5e1; border-radius: 5px; padding: 3px 6px; font-size: 12.5px; text-align: right; font-variant-numeric: tabular-nums; background: #fff; }}
.sim-out-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }}
.sim-out {{ background: #fff; border: 1px solid var(--border); border-radius: 8px; padding: 9px 11px; min-width: 0; }}
.sim-out-num {{ font-size: 18px; font-weight: 700; margin-top: 2px; }}
.checklist {{ margin: 6px 0; padding-left: 18px; }}
.checklist li {{ margin: 6px 0; font-size: 13px; color: #1e293b; }}
.memo-section {{ border-left: 4px solid var(--blue); }}
.verdict-box {{ background: #eff6ff; border: 1px solid #bfdbfe; border-radius: 8px; padding: 10px 14px; font-size: 13.5px; color: #1e3a8a; margin-bottom: 12px; line-height: 1.6; }}
.memo-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin: 8px 0 12px; }}
.memo-card {{ background: #f8fafc; border: 1px solid var(--border); border-radius: 9px; padding: 12px 14px; min-width: 0; }}
.memo-list {{ margin: 4px 0; padding-left: 18px; }}
.memo-list li {{ margin: 5px 0; font-size: 12.8px; color: #334155; line-height: 1.55; }}
.memo-p {{ margin: 6px 0; font-size: 13px; color: #334155; }}
.sc-mobile-only {{ display: none; }}
.sc-m-card {{
  border: 1px solid var(--border); border-radius: 9px; padding: 11px 12px; margin-bottom: 8px; background: #f8fafc;
}}
.sc-m-card.sc-bear {{ background: #ecfdf5; border-color: #a7f3d0; }}
.sc-m-card.sc-base {{ background: #f8fafc; border-color: #cbd5e1; }}
.sc-m-card.sc-bull {{ background: #fef2f2; border-color: #fecaca; }}
.sc-m-head {{ display: flex; justify-content: space-between; align-items: baseline; gap: 8px; flex-wrap: wrap; margin-bottom: 5px; }}
.sc-m-name {{ font-weight: 700; font-size: 13.5px; color: var(--ink); }}
.sc-m-target {{ font-size: 14px; color: var(--ink); white-space: nowrap; }}
.sc-m-up {{ font-size: 12px; color: #475569; margin-left: 6px; }}
.sc-m-assump {{ font-size: 12.5px; color: #334155; line-height: 1.5; margin-bottom: 6px; }}
.sc-m-meta {{ display: flex; flex-wrap: wrap; gap: 6px 14px; font-size: 12px; color: #475569; }}
.quick-nav {{
  display: flex; gap: 6px; overflow-x: auto; -webkit-overflow-scrolling: touch;
  padding: 2px 0 4px; margin: 10px 0 2px; scrollbar-width: none;
}}
.quick-nav::-webkit-scrollbar {{ display: none; }}
.q-chip {{
  flex: 0 0 auto; text-decoration: none; font-size: 12px; font-weight: 500;
  color: #334155; background: var(--card); border: 1px solid var(--border);
  border-radius: 999px; padding: 5px 11px; white-space: nowrap;
}}
.q-chip:hover, .q-chip:active {{ background: #0f172a; color: #fff; border-color: #0f172a; }}
details.section > summary {{ cursor: pointer; font-weight: 700; font-size: 15px; list-style: none; display: flex; align-items: center; justify-content: space-between; gap: 8px; }}
details.section > summary::-webkit-details-marker {{ display: none; }}
.mini-sum {{ cursor: pointer; font-size: 12.5px; color: var(--blue); font-weight: 600; padding: 4px 0; }}
.footer {{ text-align: center; color: var(--muted); font-size: 11.5px; margin-top: 20px; }}
@media (max-width: 680px) {{
  html, body {{ overflow-x: hidden; }}
  body {{ margin: 8px auto 28px; padding: 0 10px; font-size: 13.5px; }}
  h1 {{ font-size: 19px; line-height: 1.35; }}
  h2 {{ font-size: 15px; }}
  .header-card {{ padding: 13px 12px 12px; border-radius: 10px; }}
  .section {{ padding: 13px 12px; margin: 10px 0; border-radius: 10px; }}
  .meta-sub {{ font-size: 12px; line-height: 1.6; }}
  .focus-strip {{ padding: 8px 10px; font-size: 12.5px; gap: 5px; }}
  .kpi-grid {{ gap: 8px; margin-top: 10px; }}
  .kpi {{ padding: 8px 10px; }}
  .kpi-num {{ font-size: 17px; }}
  .kpi-sub {{ font-size: 10.8px; line-height: 1.4; }}
  .btn {{ min-height: 33px; padding: 6px 10px; font-size: 12px; }}
  .btn-group {{ width: 100%; }}
  .btn-sep {{ display: none; }}
  .legend-row {{ gap: 6px 10px; font-size: 11.5px; }}
  .desk-hint {{ display: none; }}
  .dual-readout {{ display: block; }}
  .scroll-hint {{ display: block; }}
  .data-tbl {{ font-size: 12px; }}
  .data-tbl th, .data-tbl td {{ padding: 6px 7px; }}
  .data-tbl.sticky-first th:first-child,
  .data-tbl.sticky-first td:first-child {{
    position: sticky; left: 0; z-index: 2;
    box-shadow: 2px 0 4px rgba(15, 23, 42, 0.06);
  }}
  .data-tbl.sticky-first th:first-child {{ background: #f1f5f9; z-index: 3; }}
  .data-tbl.sticky-first td:first-child {{ background: #ffffff; }}
  .data-tbl.sticky-first tr.sub-row td:first-child {{ background: #f8fafc; }}
  .data-tbl.sticky-first tr.hl-share-row td:first-child {{ background: #fffbeb; }}
  .data-tbl.sticky-first tr.total-row td:first-child {{ background: #f1f5f9; }}
  .data-tbl td.driver-cell {{ min-width: 165px; font-size: 11.5px; }}
  .sim-box {{ padding: 12px; }}
  .sim-num-in {{ font-size: 16px; width: 88px; padding: 4px 6px; }}
  .sim-out {{ padding: 8px 9px; }}
  .sim-out-num {{ font-size: 16px; }}
  .memo-grid {{ grid-template-columns: minmax(0, 1fr); gap: 10px; }}
  .memo-card {{ padding: 11px 12px; }}
  .verdict-box {{ padding: 10px 11px; font-size: 13px; }}
  .sc-desktop-only {{ display: none; }}
  .sc-mobile-only {{ display: block; }}
  details.section > summary {{ font-size: 14px; }}
}}
</style>
</head>
<body>

<header class="header-card">
  <div class="title-row">
    <div>
      <h1>{_esc(m["name"])} <span style="color:#64748b;font-weight:500;font-size:17px">{
        _esc(code_disp)
    }</span>
        <span class="badge badge-accent">{_esc(diag.get("archetype") or "")}</span>
        {sector_badge}
      </h1>
      <div class="meta-sub">
        基准时点：<code>{_esc(m["asof_date"])}</code>（{rt_tag}）｜ 序列起点：<code>{
        _esc(m["ipo_date"])
    }</code> ｜ 最新财报：<code>{_esc(m["latest_report_date"])}</code>
        {f" ｜ 主营：{_esc(biz_str)}" if biz_str else ""}{_esc(fx_note)}
      </div>
    </div>
  </div>
  <div class="pill-row">{tag_pills}</div>
  {focus_banner}
  <div class="kpi-grid">
    <div class="kpi">
      <div class="kpi-lab">现价 / 总市值</div>
      <div class="kpi-num">{
        f"{price:.3f}" if is_hk else f"{price:.2f}"
    } <span style="font-size:12px;font-weight:500">{unit}</span></div>
      <div class="kpi-sub">总市值 <strong>{
        _fmt_num(mv_yi, 1 if is_hk else 0)
    }</strong> {mv_yi_unit}（{shares_yi:.2f}亿股）</div>
    </div>
    <div class="kpi">
      <div class="kpi-lab">PE(TTM) / 历史水位</div>
      <div class="kpi-num">{_fmt_num(pe_ttm, 2, "x")}</div>
      {pe_bar_html}
    </div>
    <div class="kpi">
      <div class="kpi-lab">PB(MRQ) / 历史水位</div>
      <div class="kpi-num">{_fmt_num(pb_val, 2, "x")}</div>
      {pb_bar_html}
    </div>
    <div class="kpi">
      <div class="kpi-lab">近 12 月股息率</div>
      <div class="kpi-num" style="color:#0f766e">{
        _fmt_pct(div_y, 2, signed=False)
    }</div>
      <div class="kpi-sub">{div_sub}</div>
    </div>
    <div class="kpi">
      <div class="kpi-lab">TTM 自由现金流 (FCF)</div>
      <div class="kpi-num {_color_cls(ttm_fcf)}">{
        _fmt_num(ttm_fcf, 1, f" {fin_yi_unit}")
    }</div>
      <div class="kpi-sub">{fcf_sub}</div>
    </div>
    <div class="kpi">
      <div class="kpi-lab">ROE / 资产负债率</div>
      <div class="kpi-num">{_fmt_pct(roe, 1, signed=False)}</div>
      <div class="kpi-sub">资产负债率 {_fmt_pct(debt_r, 1, signed=False)} · TTM净利 {
        _fmt_num(m.get("ttm_np_yi"), 1)
    }{fin_yi_unit}</div>
    </div>
  </div>
</header>

<nav class="quick-nav" aria-label="快速跳转">
  <a class="q-chip" href="#sec-dual">双轨走势</a>
  <a class="q-chip" href="#sec-cagr">CAGR拆解</a>
  <a class="q-chip" href="#sec-fin">财报与FCF</a>
  <a class="q-chip" href="#sec-sim">估值试算</a>
  {('<a class="q-chip" href="#sec-memo">深度研判</a>' if memo_html else "")}
  <a class="q-chip" href="#sec-check">排雷清单</a>
  <a class="q-chip" href="#sec-yearly">逐年明细</a>
</nav>

<section id="sec-dual" class="section">
  <div class="sec-head">
    <h2>一、全历史后复权股价 &amp; PE / PB 估值水位双轨图</h2>
    <div class="btn-group">
      <button class="btn active" data-metric="pe" onclick="setValMetric('pe',this)">PE(TTM)</button>
      <button class="btn pb-btn" data-metric="pb" onclick="setValMetric('pb',this)">PB(MRQ)</button>
      <span class="btn-sep" style="width:6px"></span>
      <button class="btn active" data-scale="log" onclick="setPriceScale('log',this)">对数坐标</button>
      <button class="btn" data-scale="lin" onclick="setPriceScale('lin',this)">线性坐标</button>
      <span class="btn-sep" style="width:6px"></span>
      <button class="btn active" data-range="all" onclick="setPriceRange('all',this)">全历史</button>
      <button class="btn" data-range="10y" onclick="setPriceRange('10y',this)">近10年</button>
      <button class="btn" data-range="5y" onclick="setPriceRange('5y',this)">近5年</button>
      <button class="btn" data-range="3y" onclick="setPriceRange('3y',this)">近3年</button>
    </div>
  </div>
  <div class="legend-row">
    <span class="leg-item"><span class="leg-dot" style="background:#0f172a"></span>上轨：后复权含息股价</span>
    <span class="leg-item"><span id="dualLegLineDot" class="leg-dot" style="background:#2563eb"></span><span id="dualLegLineTxt">下轨：PE(TTM) 走势</span></span>
    <span class="leg-item"><span id="dualLegBandDot" class="leg-dot" style="background:#dbeafe;border:1px solid #93c5fd"></span><span id="dualLegBandTxt">近10年 P25–P75 估值带</span></span>
    <span class="muted desk-hint" style="margin:0">（悬停同步显示 PE / PB / 净资产；点击下方估值行也可切换）</span>
  </div>
  <div id="dualReadout" class="dual-readout">轻触或左右拖动曲线，查看任意历史周的股价、PE 与 PB</div>
  <div class="chart-box" id="dualChartWrap">
    <svg id="dualChartSvg" class="chart-svg" viewBox="0 0 1060 390"></svg>
    <div id="dualTooltip" class="tooltip"></div>
  </div>
  <div class="anchor-box">
    <div class="anchor-head">
      <span>历史估值锚与隐含股价对照（点击行切换主图 PE / PB 轨）</span>
      <span id="anchorScopeBadge" class="badge badge-slate">P20/P50/P80 口径：{
        _esc(anchor_scope_lbl)
    }</span>
    </div>
    <p class="scroll-hint">← 左右滑动查看 P20 / P50 / P80 对应隐含股价 →</p>
    <div class="tbl-wrap"><table class="data-tbl sticky-first">
      <thead><tr>
        <th class="l">估值指标</th><th>当前值</th><th>近5年分位</th><th>全历史分位</th>
        <th>P20 低估锚</th><th>P50 中位锚</th><th>P80 高估锚</th>
      </tr></thead>
      <tbody id="valAnchorBody">{anchor_tbody_html}</tbody>
    </table></div>
  </div>
</section>

<section id="sec-cagr" class="section">
  <div class="sec-head">
    <h2>二、收益构成 CAGR 精准拆解（年化贡献 · 正负占比）</h2>
    <div class="btn-group">
      <button class="btn active" onclick="switchDecompTab('phase',this)">分阶段接力</button>
      <button class="btn" onclick="switchDecompTab('focus',this)">主全景 5 因子</button>
      <button class="btn" onclick="switchDecompTab('summary',this)">多周期对照</button>
    </div>
  </div>
  <div class="legend-row">
    <span class="leg-item"><span class="leg-dot" style="background:#dc2626"></span>归母净利</span>
    <span class="leg-item"><span class="leg-dot" style="background:#059669"></span>真实股本(剥离送转)</span>
    <span class="leg-item"><span class="leg-dot" style="background:#2563eb"></span>PE 估值变化</span>
    {
        (
            f'<span class="leg-item"><span class="leg-dot" style="background:#7c3aed"></span>汇率变动({rep_ccy}→{trade_ccy})</span>'
            if is_cross_fx
            else ""
        )
    }
    <span class="leg-item"><span class="leg-dot" style="background:#f59e0b"></span>纯现金分红再投</span>
    <span class="muted desk-hint" style="margin:0">（向右 = 正向拉升 pct/年，向左 = 负向拖累 pct/年，严格相加 = 总年化 CAGR）</span>
  </div>
  <div class="chart-box" style="margin-bottom:12px">
    <svg id="cagrBarSvg" class="chart-svg" viewBox="0 0 1060 220"></svg>
  </div>

  <div id="tab-phase" class="tab-panel active">
    <p class="scroll-hint">← 左右滑动查看完整因子列 →</p>
    <div class="tbl-wrap"><table class="data-tbl sticky-first">
      <thead><tr>
        <th class="l">阶段</th><th>总年化 (累计)</th><th>归母净利</th><th>真实股本</th>
        <th>PE估值 (起→止)</th>{
        ("<th>汇率变动</th>" if is_cross_fx else "")
    }<th>纯分红</th><th class="l">阶段重点</th>
      </tr></thead>
      <tbody>{phase_table_rows}</tbody>
    </table></div>
    <p class="muted" style="margin:6px 0 0">口径统一说明：各因子主数值均为 Carino 可加年化贡献（pct/年，横向严格相加 = 总年化）；括号为占总年化比例（上涨合 +100%，下跌合 -100%）；累计涨跌幅在 ±15% 以内的横盘震荡区间省略占比记为 (—) 以防小分母失真。</p>
  </div>

  <div id="tab-focus" class="tab-panel">
    {focus_table_html}
  </div>

  <div id="tab-summary" class="tab-panel">
    <p class="scroll-hint">← 左右滑动查看完整因子列 →</p>
    <div class="tbl-wrap"><table class="data-tbl sticky-first">
      <thead><tr>
        <th class="l">统计窗口</th><th>总年化 (倍数)</th><th>归母净利</th><th>真实股本</th>
        <th>PE估值</th>{
        ("<th>汇率变动</th>" if is_cross_fx else "")
    }<th>纯分红</th><th class="l">核心重点</th>
      </tr></thead>
      <tbody>{summary_table_rows}</tbody>
    </table></div>
    <p class="muted" style="margin:6px 0 0">口径统一说明：各因子主数值均为 Carino 可加年化贡献（pct/年，横向严格相加 = 总年化）；括号为占总年化比例；累计涨跌幅在 ±15% 以内的横盘震荡区间省略占比记为 (—)。</p>
  </div>
</section>

<section id="sec-fin" class="section">
  <h2>三、财报质量透视：盈利 vs 自由现金流 &amp; 单季拐点</h2>
  <div class="two-col">
    <div>
      <h4>近 10 年归母净利 vs 自由现金流 FCF（{fin_yi_unit}）</h4>
      <div class="legend-row" style="margin:3px 0 6px">
        <span class="leg-item"><span class="leg-dot" style="background:#dc2626"></span>归母净利</span>
        <span class="leg-item"><span class="leg-dot" style="background:#2563eb"></span>自由现金流 FCF (正)</span>
        <span class="leg-item"><span class="leg-dot" style="background:#94a3b8"></span>FCF (负)</span>
        <span class="leg-item"><span class="leg-dot" style="background:#0f172a"></span>经营现金流 OCF</span>
        <span class="muted desk-hint" style="margin:0">（悬浮看历年明细）</span>
      </div>
      <div id="fcfReadout" class="dual-readout">轻触或左右拖动柱区查看历年营收、净利与现金流</div>
      <div class="chart-box" id="fcfChartWrap">
        <svg id="fcfChartSvg" class="chart-svg" viewBox="0 0 520 230"></svg>
        <div id="fcfTooltip" class="tooltip"></div>
      </div>
    </div>
    <div>
      <h4>{_esc(qtr_chart_title)}</h4>
      <div class="legend-row" style="margin:3px 0 6px">
        <span class="leg-item"><span class="leg-dot" style="background:#dc2626"></span>{
        _esc(qtr_bar_legend)
    }</span>
        <span class="leg-item"><span class="leg-dot" style="background:#2563eb"></span>毛利率 %</span>
        <span class="leg-item"><span class="leg-dot" style="background:#059669"></span>净利率 %</span>
        <span class="muted desk-hint" style="margin:0">（悬浮看单期同比）</span>
      </div>
      <div id="qtrReadout" class="dual-readout">轻触或左右拖动柱区查看单季营收、净利同比与利润率</div>
      <div class="chart-box" id="qtrChartWrap">
        <svg id="qtrChartSvg" class="chart-svg" viewBox="0 0 520 230"></svg>
        <div id="qtrTooltip" class="tooltip"></div>
      </div>
    </div>
  </div>
  <details style="margin-top:12px">
    <summary class="mini-sum">展开近 10 年核心财务三表明细（金额单位：{
        fin_yi_unit
    } · 营收 / 净利 / 毛利率 / OCF / CapEx / FCF / ROE / 净资产 / 年末PB / 负债率）</summary>
    <p class="scroll-hint" style="margin-top:6px">← 左右滑动查看完整年度财务列 →</p>
    <div class="tbl-wrap" style="margin-top:4px"><table class="data-tbl sticky-first">
      <thead><tr>
        <th class="l">报告期</th><th>营收</th><th>归母净利</th><th>毛利率</th><th>净利率</th>
        <th>OCF</th><th>CapEx</th><th>FCF</th><th>ROE</th><th>归母净资产</th><th>年末PB</th><th>负债率</th><th>货币资金</th>
      </tr></thead>
      <tbody>{ann_table_rows}</tbody>
    </table></div>
  </details>
  {div_html}
</section>

<section id="sec-sim" class="section">
  <h2>{"四、机构一致预期 &amp; 交互式估值情景试算器" if has_cons else "四、交互式估值情景试算器"}</h2>
  <div class="{"two-col" if has_cons else ""}">
    {
        (
            "<div>"
            "<h4>卖方一致预期快照</h4>"
            f"{cons_table_html}"
            f"{rep_html}"
            "</div>"
        )
        if has_cons
        else ""
    }
    <div class="sim-box">
      <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px">
        <h4 style="margin:0">目标价与赔率实时试算器</h4>
        <div class="btn-group">
          <button class="btn" onclick="applyPreset('bear')">压力测试</button>
          <button class="btn active" onclick="applyPreset('base')">中性基准</button>
          <button class="btn" onclick="applyPreset('bull')">乐观顺风</button>
        </div>
      </div>
      <div class="sim-grid">
        <div class="sim-ctrl">
          <label><span>目标年归母净利 ({
        fin_yi_unit
    })</span><input id="inNiNum" class="sim-num-in" type="number" step="0.5"></label>
          <input id="inNi" type="range">
        </div>
        <div class="sim-ctrl">
          <label><span>目标估值 PE (倍)</span><input id="inPeNum" class="sim-num-in" type="number" step="0.5"></label>
          <input id="inPe" type="range" min="4" max="70" step="0.5">
        </div>
        <div class="sim-ctrl">
          <label><span>预期分红率 (%)</span><input id="inPayNum" class="sim-num-in" type="number" step="5"></label>
          <input id="inPay" type="range" min="0" max="100" step="5">
        </div>
        <div class="sim-ctrl">
          <label><span>10Y 国债收益率参考 (%)</span><input id="inRfNum" class="sim-num-in" type="number" step="0.05"></label>
          <input id="inRf" type="range" min="1.0" max="3.5" step="0.05">
        </div>
      </div>
      <div class="sim-out-grid">
        <div class="sim-out">
          <div class="kpi-lab">合理目标价 / 相对现价空间</div>
          <div class="sim-out-num" id="simPrice">-</div>
          <div class="kpi-sub" id="simUpside">-</div>
        </div>
        <div class="sim-out">
          <div class="kpi-lab">目标总市值 / 现价隐含 fPE</div>
          <div class="sim-out-num" id="simMv">-</div>
          <div class="kpi-sub" id="simFpe">-</div>
        </div>
        <div class="sim-out">
          <div class="kpi-lab">现价预期股息率 / 国债利差</div>
          <div class="sim-out-num" id="simDivNow" style="color:#0f766e">-</div>
          <div class="kpi-sub" id="simSpread">-</div>
        </div>
        <div class="sim-out">
          <div class="kpi-lab">目标价股息率 / 2年含息年化</div>
          <div class="sim-out-num" id="simAnn2y">-</div>
          <div class="kpi-sub" id="simDivTgt">-</div>
        </div>
      </div>
    </div>
  </div>
</section>

{memo_html}

<section id="sec-check" class="section">
  <h2>五、PE / PB 历史水位、股本纪律与靶向财报排雷清单</h2>
  <div class="two-col">
    <div>
      <h4>PE(TTM) 周频历史分位表</h4>
      <p class="scroll-hint">← 左右滑动查看完整分位列 →</p>
      <div class="tbl-wrap"><table class="data-tbl sticky-first">
        <thead><tr>
          <th class="l">周期</th><th>周样本</th><th>P10</th><th>P25</th><th>中位 P50</th><th>P75</th><th>P90</th><th>当前分位</th>
        </tr></thead>
        <tbody>{pe_band_rows}</tbody>
      </table></div>
      {
        (
            '<h4 style="margin-top:14px">PB(MRQ) 周频历史分位表</h4>'
            '<p class="scroll-hint">← 左右滑动查看完整分位列 →</p>'
            '<div class="tbl-wrap"><table class="data-tbl sticky-first">'
            '<thead><tr><th class="l">周期</th><th>周样本</th><th>P10</th><th>P25</th><th>中位 P50</th><th>P75</th><th>P90</th><th>当前分位</th></tr></thead>'
            f"<tbody>{pb_band_rows}</tbody></table></div>"
        )
        if pb_band_rows
        else ""
    }
      <p class="muted" style="margin-top:8px"><strong>已剥离送转拆股：</strong>{
        split_txt
    }</p>
      <p class="muted"><strong>近期显著股本变动（F10）：</strong>{chg_txt}</p>
    </div>
    <div>
      <h4>下一步进财报的靶向核查清单（自动诊断）</h4>
      <ol class="checklist">{checklist_html}</ol>
    </div>
  </div>
</section>

<details id="sec-yearly" class="section">
  <summary><span>六、上市以来逐年末收益与因子明细（点击展开 · 共 {
        len(yearly)
    } 年）</span><span class="badge badge-slate">展开 / 收起</span></summary>
  <p class="scroll-hint" style="margin-top:8px">← 左右滑动查看历年拆解列 →</p>
  <div class="tbl-wrap" style="margin-top:6px"><table class="data-tbl sticky-first">
    <thead><tr>
      <th class="l">年份</th><th>收盘价</th><th>含息涨跌</th><th>TTM净利({
        fin_yi_unit
    })</th><th>总股本(亿)</th>
      <th>PE(TTM)</th><th>净利变动</th><th>股本变动</th><th>PE变动</th>{
        ("<th>汇率</th><th>汇率变动</th>" if is_cross_fx else "")
    }<th>分红贡献</th>
    </tr></thead>
    <tbody>{yearly_rows_html}</tbody>
  </table></div>
</details>

<div class="footer">
  由 stock-return-xray 引擎生成 ｜ 严格 5 因子乘法恒等式 &amp; Carino 可加 CAGR 归因 ｜ 仅供投研参考，不构成投资建议
</div>

<script>
const DATA = {_safe_json(client_payload)};
const NS = "http://www.w3.org/2000/svg";
let valMetric = "pe";
let priceScale = "log";
let priceRange = "all";
let currentDecompTab = "phase";

function getActiveBandScope() {{
  if (priceRange === "5y" || priceRange === "3y") return "近5年";
  if (priceRange === "10y") return "近10年";
  const peB = DATA.pe_bands || {{}};
  const pbB = DATA.pb_bands || {{}};
  return (peB["近10年"] || pbB["近10年"]) ? "近10年" : "全历史";
}}

function pickBand(bandsObj, scope) {{
  if (!bandsObj) return {{}};
  return bandsObj[scope] || bandsObj["近10年"] || bandsObj["全历史"] || bandsObj["近5年"] || {{}};
}}

function fmtPxVal(v) {{
  if (v == null || !isFinite(v)) return "-";
  return (DATA.meta.is_hk && v < 20) ? v.toFixed(3) : v.toFixed(2);
}}

function renderAnchorTable() {{
  const tbody = document.getElementById("valAnchorBody");
  const badge = document.getElementById("anchorScopeBadge");
  if (!tbody) return;
  const scope = getActiveBandScope();
  const peBands = DATA.pe_bands || {{}};
  const pbBands = DATA.pb_bands || {{}};
  const peA = pickBand(peBands, scope);
  const pbA = pickBand(pbBands, scope);
  const realScope = (peBands[scope] || pbBands[scope]) ? scope : ((peBands["近10年"] || pbBands["近10年"]) ? "近10年" : "全历史");
  if (badge) badge.textContent = "P20/P50/P80 口径：" + realScope;

  const uPx = DATA.meta.unit || "元";
  const pxNow = DATA.meta.price || 0;
  const eps = DATA.meta.eps_ttm;
  const bps = DATA.meta.bps_mrq;

  function pctCell(v) {{
    if (v == null) return '<span class="neu">-</span>';
    const cls = v <= 25 ? "neg" : (v >= 75 ? "pos" : "neu");
    return '<strong class="' + cls + '">P' + v.toFixed(1) + '%</strong>';
  }}
  function anchCell(mult, perShare) {{
    if (mult == null) return "-";
    let sub = "";
    if (perShare != null && perShare > 0 && pxNow > 0) {{
      const imp = mult * perShare;
      const up = (imp / pxNow - 1) * 100;
      const cls = up >= 0 ? "pos" : "neg";
      sub = '<div class="sub-pct">≈ ' + fmtPxVal(imp) + uPx + ' (<span class="' + cls + '">' + (up >= 0 ? "+" : "") + up.toFixed(0) + '%</span>)</div>';
    }}
    return "<strong>" + mult.toFixed(2) + "x</strong>" + sub;
  }}

  const peCls = valMetric === "pe" ? "anchor-row active" : "anchor-row";
  const pbCls = valMetric === "pb" ? "anchor-row active pb-active" : "anchor-row";
  const pe5 = (peBands["近5年"] || {{}}).current_pct;
  const peAll = (peBands["全历史"] || {{}}).current_pct;
  const pb5 = (pbBands["近5年"] || {{}}).current_pct;
  const pbAll = (pbBands["全历史"] || {{}}).current_pct;

  tbody.innerHTML =
    '<tr id="anchorRowPe" class="' + peCls + '" data-m="pe" onclick="setValMetricByKey(this.dataset.m)">' +
      '<td class="l"><strong>PE(TTM)</strong><div class="sub-pct">EPS ' + (eps != null ? eps.toFixed(2) + uPx : "-") + '</div></td>' +
      '<td><strong>' + (DATA.meta.pe_ttm != null ? DATA.meta.pe_ttm.toFixed(2) + "x" : "-") + '</strong></td>' +
      '<td>' + pctCell(pe5) + '</td>' +
      '<td>' + pctCell(peAll) + '</td>' +
      '<td>' + anchCell(peA.p20 != null ? peA.p20 : peA.p25, eps) + '</td>' +
      '<td>' + anchCell(peA.p50, eps) + '</td>' +
      '<td>' + anchCell(peA.p80 != null ? peA.p80 : peA.p75, eps) + '</td>' +
    '</tr>' +
    '<tr id="anchorRowPb" class="' + pbCls + '" data-m="pb" onclick="setValMetricByKey(this.dataset.m)">' +
      '<td class="l"><strong>PB(MRQ)</strong><div class="sub-pct">BPS ' + (bps != null ? bps.toFixed(2) + uPx : "-") + '</div></td>' +
      '<td><strong>' + (DATA.meta.pb_mrq != null ? DATA.meta.pb_mrq.toFixed(2) + "x" : "-") + '</strong></td>' +
      '<td>' + pctCell(pb5) + '</td>' +
      '<td>' + pctCell(pbAll) + '</td>' +
      '<td>' + anchCell(pbA.p20 != null ? pbA.p20 : pbA.p25, bps) + '</td>' +
      '<td>' + anchCell(pbA.p50, bps) + '</td>' +
      '<td>' + anchCell(pbA.p80 != null ? pbA.p80 : pbA.p75, bps) + '</td>' +
    '</tr>';
}}

function el(tag, attrs, text) {{
  const n = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs || {{}})) n.setAttribute(k, String(v));
  if (text !== undefined) n.textContent = String(text);
  return n;
}}

function isMobileViewport() {{
  return window.innerWidth <= 680;
}}

// ---------- 1. 全历史双轨交互图 ----------
function filterSeries(range) {{
  const s = DATA.series || [];
  if (!s.length || range === "all") return s;
  const lastY = parseInt(s[s.length - 1].d.slice(0, 4), 10);
  const yrs = range === "10y" ? 10 : (range === "5y" ? 5 : 3);
  const minD = (lastY - yrs) + s[s.length - 1].d.slice(4);
  const out = s.filter(p => p.d >= minD);
  return out.length >= 10 ? out : s;
}}

function renderDualChart() {{
  const svg = document.getElementById("dualChartSvg");
  const tip = document.getElementById("dualTooltip");
  const readout = document.getElementById("dualReadout");
  svg.innerHTML = "";
  const pts = filterSeries(priceRange);
  const mob = isMobileViewport();
  const W = mob ? 420 : 1060;
  const H = mob ? 340 : 390;
  svg.setAttribute("viewBox", "0 0 " + W + " " + H);
  if (pts.length < 2) {{
    svg.appendChild(el("text", {{ x: W / 2, y: H / 2, "text-anchor": "middle", fill: "#64748b", "font-size": 13 }}, "暂无周频历史序列"));
    return;
  }}

  const padL = mob ? 42 : 58, padR = mob ? 12 : 20;
  const pTop = mob ? 16 : 18, pBot = mob ? 176 : 212;
  const eTop = mob ? 198 : 236, eBot = mob ? 310 : 358;
  const fsAxis = mob ? 11 : 10.5;
  const fsTitle = mob ? 11.5 : 11;
  const plotW = W - padL - padR;

  const hVals = pts.map(p => p.h).filter(v => v > 0);
  const minH = Math.min(...hVals), maxH = Math.max(...hVals);
  const yPrice = v => {{
    if (priceScale === "log") {{
      const lv = Math.log(Math.max(v, 1e-4)), l0 = Math.log(Math.max(minH, 1e-4)), l1 = Math.log(Math.max(maxH, 1e-4));
      return pBot - ((lv - l0) / Math.max(l1 - l0, 1e-6)) * (pBot - pTop);
    }}
    return pBot - ((v - minH) / Math.max(maxH - minH, 1e-6)) * (pBot - pTop);
  }};

  const isPb = valMetric === "pb";
  const lineCol = isPb ? "#0f766e" : "#2563eb";
  const bandFill = isPb ? "#ccfbf1" : "#dbeafe";
  const bandBorder = isPb ? "#5eead4" : "#93c5fd";
  const lineTitleCol = isPb ? "#0f766e" : "#1d4ed8";
  const scopeLbl = getActiveBandScope();
  const activeBand = pickBand(isPb ? DATA.pb_bands : DATA.pe_bands, scopeLbl);
  const legLineDot = document.getElementById("dualLegLineDot");
  const legLineTxt = document.getElementById("dualLegLineTxt");
  const legBandDot = document.getElementById("dualLegBandDot");
  const legBandTxt = document.getElementById("dualLegBandTxt");
  if (legLineDot) legLineDot.style.background = lineCol;
  if (legLineTxt) legLineTxt.textContent = isPb ? "下轨：PB(MRQ) 走势" : "下轨：PE(TTM) 走势";
  if (legBandDot) {{ legBandDot.style.background = bandFill; legBandDot.style.borderColor = bandBorder; }}
  if (legBandTxt) legBandTxt.textContent = scopeLbl + " P25–P75 " + (isPb ? "PB" : "PE") + " 估值带";

  const vKey = isPb ? "pb" : "pe";
  const mVals = pts.map(p => p[vKey]).filter(v => v != null && v > 0);
  const minValLin = mVals.length ? Math.max(0, Math.min(...mVals) * 0.85) : 0;
  const minValLog = mVals.length ? Math.max(isPb ? 0.2 : 1, Math.min(...mVals) * 0.85) : (isPb ? 0.5 : 2);
  const minVal = priceScale === "log" ? minValLog : minValLin;
  const maxVal = mVals.length ? Math.max(minVal * 1.25, Math.max(...mVals) * 1.08) : (isPb ? 6 : 50);
  const yVal = v => {{
    if (priceScale === "log") {{
      const floorV = isPb ? 0.1 : 0.5;
      const lv = Math.log(Math.max(v, floorV)), l0 = Math.log(Math.max(minVal, floorV)), l1 = Math.log(Math.max(maxVal, floorV * 2));
      return eBot - ((lv - l0) / Math.max(l1 - l0, 1e-6)) * (eBot - eTop);
    }}
    return eBot - ((v - minVal) / Math.max(maxVal - minVal, 1e-6)) * (eBot - eTop);
  }};
  const xAt = i => padL + (i / (pts.length - 1)) * plotW;

  // 背景分区与网格
  svg.appendChild(el("rect", {{ x: padL, y: pTop, width: plotW, height: pBot - pTop, fill: "#ffffff" }}));
  svg.appendChild(el("rect", {{ x: padL, y: eTop, width: plotW, height: eBot - eTop, fill: isPb ? "#f7fdfc" : "#fafcff" }}));

  // 上轨 Y 轴刻度
  const yTicksP = mob ? 3 : 4;
  for (let k = 0; k <= yTicksP; k++) {{
    const frac = k / yTicksP;
    const val = priceScale === "log"
      ? Math.exp(Math.log(minH) + frac * (Math.log(maxH) - Math.log(minH)))
      : minH + frac * (maxH - minH);
    const yy = pBot - frac * (pBot - pTop);
    svg.appendChild(el("line", {{ x1: padL, y1: yy, x2: W - padR, y2: yy, stroke: "#f1f5f9", "stroke-width": 1 }}));
    svg.appendChild(el("text", {{ x: padL - 5, y: yy + 4, "text-anchor": "end", fill: "#64748b", "font-size": fsAxis }}, val >= 100 ? val.toFixed(0) : val.toFixed(1)));
  }}

  // 下轨估值带（P25-P75 + P50 线）
  if (activeBand.p25 && activeBand.p75 && mVals.length) {{
    const y75 = Math.max(eTop, Math.min(eBot, yVal(activeBand.p75)));
    const y25 = Math.max(eTop, Math.min(eBot, yVal(activeBand.p25)));
    if (y25 > y75) {{
      svg.appendChild(el("rect", {{ x: padL, y: y75, width: plotW, height: y25 - y75, fill: bandFill, opacity: 0.55 }}));
    }}
  }}
  if (activeBand.p50 && mVals.length && activeBand.p50 >= minVal && activeBand.p50 <= maxVal) {{
    const y50 = yVal(activeBand.p50);
    svg.appendChild(el("line", {{ x1: padL, y1: y50, x2: W - padR, y2: y50, stroke: lineCol, "stroke-width": 1, "stroke-dasharray": "4,3" }}));
    const pillW = mob ? 72 : 66;
    svg.appendChild(el("rect", {{ x: W - padR - pillW - 2, y: y50 - 15, width: pillW, height: 15, rx: 3, fill: "#ffffff", opacity: 0.92 }}));
    svg.appendChild(el("text", {{ x: W - padR - 4, y: y50 - 4, "text-anchor": "end", fill: lineTitleCol, "font-size": mob ? 10.5 : 10, "font-weight": 600 }}, "P50 " + activeBand.p50 + "x"));
  }}
  const yTicksE = mob ? 3 : 3;
  for (let k = 0; k <= yTicksE; k++) {{
    const frac = k / yTicksE;
    const val = priceScale === "log"
      ? Math.exp(Math.log(minVal) + frac * (Math.log(maxVal) - Math.log(minVal)))
      : minVal + frac * (maxVal - minVal);
    const yy = eBot - frac * (eBot - eTop);
    svg.appendChild(el("line", {{ x1: padL, y1: yy, x2: W - padR, y2: yy, stroke: "#eef2f7", "stroke-width": 1 }}));
    const lbl = val < 10 ? val.toFixed(1) + "x" : val.toFixed(0) + "x";
    svg.appendChild(el("text", {{ x: padL - 5, y: yy + 4, "text-anchor": "end", fill: "#64748b", "font-size": fsAxis }}, lbl));
  }}

  // 上轨后复权面积+折线
  let dPath = "";
  pts.forEach((p, i) => {{
    dPath += (i === 0 ? "M" : "L") + xAt(i).toFixed(1) + "," + yPrice(p.h).toFixed(1);
  }});
  const areaPath = dPath + "L" + xAt(pts.length - 1).toFixed(1) + "," + pBot + "L" + padL + "," + pBot + "Z";
  svg.appendChild(el("path", {{ d: areaPath, fill: "#e2e8f0", opacity: 0.35 }}));
  svg.appendChild(el("path", {{ d: dPath, fill: "none", stroke: "#0f172a", "stroke-width": mob ? 2 : 1.8 }}));

  // 下轨 PE / PB 折线（断点处理缺失期）
  let valPath = "", inSeg = false;
  pts.forEach((p, i) => {{
    const vv = p[vKey];
    if (vv != null && vv > 0) {{
      valPath += (inSeg ? "L" : "M") + xAt(i).toFixed(1) + "," + yVal(vv).toFixed(1);
      inSeg = true;
    }} else {{
      inSeg = false;
    }}
  }});
  if (valPath) {{
    svg.appendChild(el("path", {{ d: valPath, fill: "none", stroke: lineCol, "stroke-width": mob ? 1.8 : 1.6 }}));
  }} else {{
    svg.appendChild(el("text", {{ x: padL + plotW / 2, y: (eTop + eBot) / 2, "text-anchor": "middle", fill: "#94a3b8", "font-size": 12 }}, isPb ? "暂无历史 PB 序列" : "暂无历史 PE 序列"));
  }}

  // X 轴年份刻度（按像素间距防重叠）
  const seenYr = new Set();
  const yrStep = mob ? (pts.length > 500 ? 4 : (pts.length > 260 ? 2 : 1)) : (pts.length > 700 ? 3 : (pts.length > 350 ? 2 : 1));
  const minGapX = mob ? 56 : 44;
  let lastLblX = -999;
  pts.forEach((p, i) => {{
    const yr = parseInt(p.d.slice(0, 4), 10);
    if (!seenYr.has(yr)) {{
      seenYr.add(yr);
      if (yr % yrStep === 0 || i === 0) {{
        const xx = xAt(i);
        if (xx - lastLblX >= minGapX && xx <= W - padR - 14) {{
          svg.appendChild(el("line", {{ x1: xx, y1: pTop, x2: xx, y2: eBot, stroke: "#f1f5f9", "stroke-width": 1 }}));
          svg.appendChild(el("text", {{ x: xx, y: eBot + 18, "text-anchor": "middle", fill: "#64748b", "font-size": fsAxis }}, String(yr)));
          lastLblX = xx;
        }}
      }}
    }}
  }});

  // 分隔线与轴标题
  svg.appendChild(el("line", {{ x1: padL, y1: pBot, x2: W - padR, y2: pBot, stroke: "#cbd5e1" }}));
  svg.appendChild(el("line", {{ x1: padL, y1: eBot, x2: W - padR, y2: eBot, stroke: "#cbd5e1" }}));
  svg.appendChild(el("text", {{ x: padL + 6, y: pTop + 14, fill: "#334155", "font-size": fsTitle, "font-weight": 600 }}, "后复权含息价 (" + (priceScale === "log" ? "对数" : "线性") + ")"));
  svg.appendChild(el("text", {{ x: padL + 6, y: eTop + 14, fill: lineTitleCol, "font-size": fsTitle, "font-weight": 600 }}, (isPb ? "PB(MRQ)" : "PE(TTM)") + " 估值走势 (" + (priceScale === "log" ? "对数" : "线性") + ")"));
  if (mVals.length) {{
    const pkVal = Math.max(...mVals), loVal = Math.min(...mVals);
    const fmtEx = v => v >= 100 ? v.toFixed(1) + "x" : v.toFixed(2) + "x";
    svg.appendChild(el("text", {{ x: W - padR - 6, y: eTop + 14, "text-anchor": "end", fill: "#64748b", "font-size": mob ? 10.5 : 10, "font-weight": 600 }}, "最高 " + fmtEx(pkVal) + " · 最低 " + fmtEx(loVal)));
  }}

  // 十字准星与交互层（同时支持桌面鼠标与手机触摸）
  const cross = el("line", {{ x1: 0, y1: pTop, x2: 0, y2: eBot, stroke: "#94a3b8", "stroke-width": 1, "stroke-dasharray": "3,3", display: "none" }});
  const dotP = el("circle", {{ r: 4, fill: "#0f172a", stroke: "#fff", "stroke-width": 1.5, display: "none" }});
  const dotE = el("circle", {{ r: 4, fill: lineCol, stroke: "#fff", "stroke-width": 1.5, display: "none" }});
  svg.appendChild(cross); svg.appendChild(dotP); svg.appendChild(dotE);

  const uPx = DATA.meta.unit || "元";
  const uYi = DATA.meta.yi_unit || "亿";
  function fmtPeLabel(p) {{
    if (p.pe != null) return p.pe.toFixed(2) + "x";
    if (p.np != null && p.np <= 0) return "亏损(TTM≤0)";
    if (p.np != null && p.np > 0 && p.sh != null && p.sh > 0 && p.c != null) {{
      const raw = (p.c * p.sh) / (p.np * (p.fx || 1));
      if (raw > 300) return ">300x (约" + raw.toFixed(0) + "x)";
    }}
    return "无数据";
  }}
  function fmtPbLabel(p) {{
    if (p.pb != null) return p.pb.toFixed(2) + "x";
    if (p.eq != null && p.eq <= 0) return "净资产≤0";
    if (p.eq != null && p.eq > 0 && p.sh != null && p.sh > 0 && p.c != null) {{
      const raw = (p.c * p.sh) / (p.eq * (p.fx || 1));
      if (raw > 50) return ">50x (约" + raw.toFixed(0) + "x)";
    }}
    return "无数据";
  }}

  function showAtClientX(clientX) {{
    const rect = svg.getBoundingClientRect();
    const mx = (clientX - rect.left) * (W / rect.width);
    const idx = Math.max(0, Math.min(pts.length - 1, Math.round(((mx - padL) / plotW) * (pts.length - 1))));
    const p = pts[idx];
    const xx = xAt(idx);
    cross.setAttribute("x1", xx); cross.setAttribute("x2", xx); cross.setAttribute("display", "");
    dotP.setAttribute("cx", xx); dotP.setAttribute("cy", yPrice(p.h)); dotP.setAttribute("display", "");
    const vv = p[vKey];
    if (vv != null && vv > 0) {{
      dotE.setAttribute("cx", xx); dotE.setAttribute("cy", yVal(vv)); dotE.setAttribute("display", "");
    }} else {{
      dotE.setAttribute("display", "none");
    }}
    const peStr = fmtPeLabel(p);
    const pbStr = fmtPbLabel(p);
    if (readout) {{
      readout.innerHTML =
        "<b>" + p.d + "</b> ｜ 现价 <b>" + fmtPxVal(p.c) + uPx + "</b> ｜ 后复权 <b>" + p.h.toFixed(1) + "</b>" +
        "<br>PE <b>" + peStr + "</b> ｜ PB <b>" + pbStr + "</b> ｜ 净利 <b>" + (p.np != null ? p.np.toFixed(1) + uYi : "-") + "</b> ｜ 净资产 <b>" + (p.eq != null ? p.eq.toFixed(1) + uYi : "-") + "</b>";
    }}
    if (!mob) {{
      tip.style.display = "block";
      const fxLine = p.fx != null ? ("点时汇率：<b>1 " + (DATA.meta.report_currency || "CNY") + " = " + p.fx.toFixed(4) + " " + (DATA.meta.currency || "HKD") + "</b><br>") : "";
      tip.innerHTML =
        '<div style="font-weight:700;margin-bottom:3px">' + p.d + "</div>" +
        "收盘价：<b>" + fmtPxVal(p.c) + " " + uPx + "</b><br>" +
        "后复权：<b>" + p.h.toFixed(2) + "</b><br>" +
        "PE(TTM)：<b" + (!isPb ? ' style="color:#93c5fd"' : "") + ">" + peStr + "</b><br>" +
        "PB(MRQ)：<b" + (isPb ? ' style="color:#5eead4"' : "") + ">" + pbStr + "</b><br>" +
        "TTM净利：<b>" + (p.np != null ? p.np.toFixed(1) + " " + uYi : "-") + "</b><br>" +
        "归母净资产：<b>" + (p.eq != null ? p.eq.toFixed(1) + " " + uYi : "-") + "</b><br>" +
        fxLine +
        "总股本：<b>" + (p.sh != null ? p.sh.toFixed(2) + " 亿股" : "-") + "</b>";
      const px = clientX - rect.left;
      tip.style.left = (px > rect.width * 0.65 ? px - 210 : px + 14) + "px";
      tip.style.top = "18px";
    }} else {{
      tip.style.display = "none";
    }}
  }}

  if (mob && readout && pts.length) {{
    const last = pts[pts.length - 1];
    readout.innerHTML =
      "最新 <b>" + last.d + "</b> ｜ 收盘 <b>" + fmtPxVal(last.c) + uPx + "</b> ｜ PE <b>" + fmtPeLabel(last) +
      "</b> ｜ PB <b>" + fmtPbLabel(last) +
      "</b><br><span style='color:#64748b'>轻触或左右拖动下方曲线查看任意历史周</span>";
  }}

  const hit = el("rect", {{ x: padL, y: pTop, width: plotW, height: eBot - pTop, fill: "transparent", style: "cursor:crosshair" }});
  hit.addEventListener("mousemove", ev => showAtClientX(ev.clientX));
  hit.addEventListener("mouseleave", () => {{
    if (!mob) {{
      cross.setAttribute("display", "none");
      dotP.setAttribute("display", "none");
      dotE.setAttribute("display", "none");
      tip.style.display = "none";
    }}
  }});
  hit.addEventListener("touchstart", ev => {{
    if (ev.touches && ev.touches.length) showAtClientX(ev.touches[0].clientX);
  }}, {{ passive: true }});
  hit.addEventListener("touchmove", ev => {{
    if (ev.touches && ev.touches.length) showAtClientX(ev.touches[0].clientX);
  }}, {{ passive: true }});
  hit.addEventListener("pointerdown", ev => {{
    if (ev.pointerType !== "mouse") showAtClientX(ev.clientX);
  }});
  svg.appendChild(hit);
}}

function setValMetricByKey(m) {{
  valMetric = m;
  document.querySelectorAll("[data-metric]").forEach(b => b.classList.toggle("active", b.getAttribute("data-metric") === m));
  renderDualChart();
  renderAnchorTable();
}}
function setValMetric(m, btn) {{
  setValMetricByKey(m);
}}
function setPriceScale(sc, btn) {{
  priceScale = sc;
  btn.parentNode.querySelectorAll("[data-scale]").forEach(b => b.classList.remove("active"));
  btn.classList.add("active");
  renderDualChart();
}}
function setPriceRange(rg, btn) {{
  priceRange = rg;
  btn.parentNode.querySelectorAll("[data-range]").forEach(b => b.classList.remove("active"));
  btn.classList.add("active");
  renderDualChart();
  renderAnchorTable();
}}

// ---------- 2. 分阶段 / 多周期 CAGR 双向堆叠条形图 ----------
function renderCagrBars(tab) {{
  const svg = document.getElementById("cagrBarSvg");
  svg.innerHTML = "";
  const list = tab === "summary"
    ? (DATA.summary_windows || [])
    : (DATA.phase_windows && DATA.phase_windows.length ? DATA.phase_windows : (DATA.summary_windows || []));
  if (!list.length) return;

  const mob = isMobileViewport();
  const factors = [
    ["contrib_net_profit", "#dc2626"],
    ["contrib_share_change", "#059669"],
    ["contrib_pe", "#2563eb"],
  ];
  if (DATA.meta.is_cross_fx) {{
    factors.push(["contrib_fx", "#7c3aed"]);
  }}
  factors.push(["contrib_cash_div", "#f59e0b"]);

  // 找左右最大跨度（百分点）
  let maxPos = 15, maxNeg = 15;
  list.forEach(w => {{
    let pSum = 0, nSum = 0;
    factors.forEach(([k]) => {{
      const v = (w[k] || 0) * 100;
      if (v > 0) pSum += v; else nSum += Math.abs(v);
    }});
    const tot = (w.cagr_total_return || 0) * 100;
    maxPos = Math.max(maxPos, pSum, Math.max(0, tot));
    maxNeg = Math.max(maxNeg, nSum, Math.max(0, -tot));
  }});
  const span = maxPos + maxNeg;

  if (mob) {{
    // 移动端：上下双层卡片式布局（顶部标题+总年化+重点，底部全宽双向条形）
    const W = 420, padX = 14, rowH = 74, padT = 8, padB = 22;
    const H = padT + list.length * rowH + padB;
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    const plotW = W - padX * 2;
    const zeroX = padX + (maxNeg / span) * plotW;
    const scaleX = plotW / span;

    list.forEach((w, idx) => {{
      const topY = padT + idx * rowH;
      if (idx % 2 === 1) {{
        svg.appendChild(el("rect", {{ x: 0, y: topY, width: W, height: rowH, fill: "#f8fafc" }}));
      }}
      if (idx > 0) {{
        svg.appendChild(el("line", {{ x1: padX, y1: topY, x2: W - padX, y2: topY, stroke: "#e2e8f0", "stroke-width": 0.8 }}));
      }}
      const cleanLbl = w.label.replace(/·主全景|·含次新/g, "");
      const shortLbl = cleanLbl.length > 18 ? cleanLbl.slice(0, 17) + "…" : cleanLbl;
      const tot = (w.cagr_total_return || 0) * 100;
      const totStr = (tot >= 0 ? "+" : "") + tot.toFixed(1) + "%/年";
      const tCol = tot > 0 ? "#dc2626" : (tot < 0 ? "#059669" : "#475569");
      svg.appendChild(el("text", {{ x: padX, y: topY + 18, fill: "#0f172a", "font-size": 12.5, "font-weight": 700 }}, shortLbl));
      svg.appendChild(el("text", {{ x: W - padX, y: topY + 18, "text-anchor": "end", fill: tCol, "font-size": 12.5, "font-weight": 700 }}, "总 " + totStr));

      const drv = w.dominant_driver || "";
      const drvShort = drv.length > 32 ? drv.slice(0, 31) + "…" : drv;
      svg.appendChild(el("text", {{ x: padX, y: topY + 34, fill: "#475569", "font-size": 11 }}, drvShort));

      const barY = topY + 46, barH = 16;
      svg.appendChild(el("rect", {{ x: padX, y: barY, width: plotW, height: barH, fill: "#f1f5f9", rx: 3 }}));
      svg.appendChild(el("line", {{ x1: zeroX, y1: barY - 2, x2: zeroX, y2: barY + barH + 2, stroke: "#94a3b8", "stroke-width": 1.2 }}));

      if (w.pe_valid) {{
        let pCur = zeroX, nCur = zeroX;
        factors.forEach(([k, col]) => {{
          const v = (w[k] || 0) * 100;
          if (Math.abs(v) < 0.2) return;
          const bw = Math.abs(v) * scaleX;
          if (v > 0) {{
            svg.appendChild(el("rect", {{ x: pCur, y: barY, width: bw, height: barH, fill: col, rx: 2 }}));
            pCur += bw;
          }} else {{
            nCur -= bw;
            svg.appendChild(el("rect", {{ x: nCur, y: barY, width: bw, height: barH, fill: col, rx: 2, opacity: 0.85 }}));
          }}
        }});
        const tx = zeroX + tot * scaleX;
        const cy = barY + barH / 2;
        svg.appendChild(el("polygon", {{
          points: tx + "," + (cy - 6) + " " + (tx + 5) + "," + cy + " " + tx + "," + (cy + 6) + " " + (tx - 5) + "," + cy,
          fill: "#0f172a", stroke: "#fff", "stroke-width": 1.2
        }}));
      }} else {{
        svg.appendChild(el("text", {{ x: padX + 8, y: barY + 12, fill: "#64748b", "font-size": 11 }}, "端点亏损（略去PE拆解）"));
      }}
    }});
    svg.appendChild(el("text", {{ x: zeroX, y: H - 5, "text-anchor": "middle", fill: "#64748b", "font-size": 10.5 }}, "0%/年"));
    return;
  }}

  const rowH = 42, padT = 16, padB = 24, padL = 192, padR = 290, W = 1060;
  const H = padT + list.length * rowH + padB;
  svg.setAttribute("viewBox", "0 0 " + W + " " + H);

  const plotW = W - padL - padR;
  const zeroX = padL + (maxNeg / span) * plotW;
  const scaleX = plotW / span;

  // 零轴线
  svg.appendChild(el("line", {{ x1: zeroX, y1: padT - 6, x2: zeroX, y2: H - padB, stroke: "#94a3b8", "stroke-width": 1.2 }}));
  svg.appendChild(el("text", {{ x: zeroX, y: H - 6, "text-anchor": "middle", fill: "#64748b", "font-size": 10.5 }}, "0%/年"));

  list.forEach((w, idx) => {{
    const cy = padT + idx * rowH + rowH / 2;
    const barH = 18;
    if (idx % 2 === 1) {{
      svg.appendChild(el("rect", {{ x: 0, y: padT + idx * rowH, width: W, height: rowH, fill: "#f8fafc" }}));
    }}
    // 左侧标签（精简括号后缀以防截断）
    const cleanLbl = w.label.replace(/·主全景|·含次新/g, "");
    const shortLbl = cleanLbl.length > 22 ? cleanLbl.slice(0, 21) + "…" : cleanLbl;
    svg.appendChild(el("text", {{ x: padL - 10, y: cy + 4, "text-anchor": "end", fill: "#0f172a", "font-size": 11.5, "font-weight": 600 }}, shortLbl));

    if (w.pe_valid) {{
      let pCur = zeroX, nCur = zeroX;
      factors.forEach(([k, col]) => {{
        const v = (w[k] || 0) * 100;
        if (Math.abs(v) < 0.2) return;
        const bw = Math.abs(v) * scaleX;
        if (v > 0) {{
          svg.appendChild(el("rect", {{ x: pCur, y: cy - barH / 2, width: bw, height: barH, fill: col, rx: 2 }}));
          pCur += bw;
        }} else {{
          nCur -= bw;
          svg.appendChild(el("rect", {{ x: nCur, y: cy - barH / 2, width: bw, height: barH, fill: col, rx: 2, opacity: 0.85 }}));
        }}
      }});
      // 总 CAGR 菱形锚点
      const tot = (w.cagr_total_return || 0) * 100;
      const tx = zeroX + tot * scaleX;
      svg.appendChild(el("polygon", {{
        points: tx + "," + (cy - 6) + " " + (tx + 5) + "," + cy + " " + tx + "," + (cy + 6) + " " + (tx - 5) + "," + cy,
        fill: "#0f172a", stroke: "#fff", "stroke-width": 1.2
      }}));
    }} else {{
      svg.appendChild(el("text", {{ x: zeroX + 8, y: cy + 4, fill: "#64748b", "font-size": 11 }}, "端点亏损（略去PE拆解）"));
    }}

    // 右侧总年化 + 重点摘要（给足 290px 宽度，完整不截断）
    const tot = (w.cagr_total_return || 0) * 100;
    const totStr = (tot >= 0 ? "+" : "") + tot.toFixed(1) + "%";
    const tCol = tot > 0 ? "#dc2626" : (tot < 0 ? "#059669" : "#475569");
    svg.appendChild(el("text", {{ x: W - padR + 10, y: cy - 2, fill: tCol, "font-size": 12, "font-weight": 700 }}, "总 " + totStr + "/年"));
    const drv = w.dominant_driver || "";
    const drvShort = drv.length > 34 ? drv.slice(0, 33) + "…" : drv;
    svg.appendChild(el("text", {{ x: W - padR + 10, y: cy + 13, fill: "#475569", "font-size": 10.2 }}, drvShort));
  }});
}}

function switchDecompTab(tab, btn) {{
  currentDecompTab = tab;
  btn.parentNode.querySelectorAll(".btn").forEach(b => b.classList.remove("active"));
  btn.classList.add("active");
  ["phase", "focus", "summary"].forEach(k => {{
    document.getElementById("tab-" + k).classList.toggle("active", k === tab);
  }});
  renderCagrBars(tab === "summary" ? "summary" : "phase");
}}

// ---------- 3. 近 10 年净利 vs FCF & 近 8 季单季图（支持悬浮 + 触摸交互） ----------
function fmtOpt(v, d, sfx) {{
  return v != null ? v.toFixed(d) + (sfx || "") : "-";
}}
function fmtSignedOpt(v, d, sfx) {{
  if (v == null) return "-";
  return (v >= 0 ? "+" : "") + v.toFixed(d) + (sfx || "");
}}

function renderFcfChart() {{
  const svg = document.getElementById("fcfChartSvg");
  const tip = document.getElementById("fcfTooltip");
  const readout = document.getElementById("fcfReadout");
  svg.innerHTML = "";
  const mob = isMobileViewport();
  const W = mob ? 410 : 520, H = mob ? 235 : 230;
  svg.setAttribute("viewBox", "0 0 " + W + " " + H);
  const rows = (DATA.annual_fin || []).slice(-10);
  if (!rows.length) {{
    svg.appendChild(el("text", {{ x: W / 2, y: H / 2, "text-anchor": "middle", fill: "#64748b", "font-size": 12 }}, "暂无年度现金流数据"));
    return;
  }}
  const padL = mob ? 42 : 46, padR = 12, padT = 16, padB = 28;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const allV = [];
  rows.forEach(r => {{
    if (r.np_yi != null) allV.push(r.np_yi);
    if (r.fcf_yi != null) allV.push(r.fcf_yi);
    if (r.ocf_yi != null) allV.push(r.ocf_yi);
  }});
  const minV = Math.min(0, ...allV) * 1.1;
  const maxV = Math.max(10, ...allV) * 1.12;
  const yAt = v => padT + ((maxV - v) / Math.max(maxV - minV, 1)) * plotH;
  const y0 = yAt(0);

  for (let k = 0; k <= 4; k++) {{
    const val = minV + (k / 4) * (maxV - minV);
    const yy = yAt(val);
    svg.appendChild(el("line", {{ x1: padL, y1: yy, x2: W - padR, y2: yy, stroke: "#f1f5f9" }}));
    svg.appendChild(el("text", {{ x: padL - 5, y: yy + 3.5, "text-anchor": "end", fill: "#64748b", "font-size": mob ? 10.5 : 10 }}, val.toFixed(0)));
  }}
  svg.appendChild(el("line", {{ x1: padL, y1: y0, x2: W - padR, y2: y0, stroke: "#cbd5e1", "stroke-width": 1.2 }}));

  const step = plotW / rows.length;
  const bw = Math.max(5, Math.min(14, step * 0.34));
  // 悬浮列高亮底块（绘制在柱子下方）
  const hlBand = el("rect", {{ x: 0, y: padT, width: step, height: plotH, fill: "#dbeafe", opacity: 0.42, rx: 3, display: "none" }});
  svg.appendChild(hlBand);

  let ocfPath = "", hasOcf = false;

  rows.forEach((r, i) => {{
    const cx = padL + step * (i + 0.5);
    if (r.np_yi != null) {{
      const yv = yAt(r.np_yi);
      svg.appendChild(el("rect", {{
        x: cx - bw - 1, y: Math.min(yv, y0), width: bw, height: Math.max(1, Math.abs(yv - y0)),
        fill: r.np_yi >= 0 ? "#dc2626" : "#f87171", rx: 2, opacity: 0.88
      }}));
    }}
    if (r.fcf_yi != null) {{
      const yv = yAt(r.fcf_yi);
      svg.appendChild(el("rect", {{
        x: cx + 1, y: Math.min(yv, y0), width: bw, height: Math.max(1, Math.abs(yv - y0)),
        fill: r.fcf_yi >= 0 ? "#2563eb" : "#94a3b8", rx: 2, opacity: 0.9
      }}));
    }}
    if (r.ocf_yi != null) {{
      ocfPath += (hasOcf ? "L" : "M") + cx.toFixed(1) + "," + yAt(r.ocf_yi).toFixed(1);
      hasOcf = true;
    }}
    const lblTxt = mob && r.label.length === 4 ? "'" + r.label.slice(2) : (mob ? r.label.replace(/^20/, "") : r.label);
    svg.appendChild(el("text", {{ x: cx, y: H - 8, "text-anchor": "middle", fill: "#475569", "font-size": mob ? 10.5 : 9.5 }}, lblTxt));
  }});
  if (ocfPath) {{
    svg.appendChild(el("path", {{ d: ocfPath, fill: "none", stroke: "#0f172a", "stroke-width": 1.8 }}));
    rows.forEach((r, i) => {{
      if (r.ocf_yi != null) {{
        const cx = padL + step * (i + 0.5);
        svg.appendChild(el("circle", {{ cx, cy: yAt(r.ocf_yi), r: 2.5, fill: "#0f172a" }}));
      }}
    }});
  }}

  const hlDot = el("circle", {{ r: 4.5, fill: "#0f172a", stroke: "#fff", "stroke-width": 1.6, display: "none" }});
  svg.appendChild(hlDot);

  function showFcfAt(clientX) {{
    const rect = svg.getBoundingClientRect();
    const mx = (clientX - rect.left) * (W / rect.width);
    const idx = Math.max(0, Math.min(rows.length - 1, Math.floor((mx - padL) / step)));
    const r = rows[idx];
    const cx = padL + step * (idx + 0.5);
    hlBand.setAttribute("x", padL + idx * step);
    hlBand.setAttribute("display", "");
    if (r.ocf_yi != null) {{
      hlDot.setAttribute("cx", cx);
      hlDot.setAttribute("cy", yAt(r.ocf_yi));
      hlDot.setAttribute("display", "");
    }} else {{
      hlDot.setAttribute("display", "none");
    }}
    const uYi = DATA.meta.yi_unit || "亿";
    if (readout) {{
      readout.innerHTML =
        "<b>" + r.label + "</b> ｜ 营收 <b>" + fmtOpt(r.rev_yi, 1, uYi) + "</b> ｜ 净利 <b>" + fmtOpt(r.np_yi, 1, uYi) + "</b>" +
        "<br>OCF <b>" + fmtOpt(r.ocf_yi, 1, uYi) + "</b> ｜ CapEx <b>" + fmtOpt(r.capex_yi, 1, uYi) + "</b> ｜ FCF <b>" + fmtOpt(r.fcf_yi, 1, uYi) + "</b>";
    }}
    if (!mob && tip) {{
      tip.style.display = "block";
      tip.innerHTML =
        '<div style="font-weight:700;margin-bottom:3px">' + r.label + "（" + r.report_date + "）</div>" +
        "营业收入：<b>" + fmtOpt(r.rev_yi, 1, " " + uYi) + "</b><br>" +
        "归母净利：<b>" + fmtOpt(r.np_yi, 1, " " + uYi) + "</b>（净利率 " + fmtOpt(r.npm, 1, "%") + "）<br>" +
        "经营现金流 OCF：<b>" + fmtOpt(r.ocf_yi, 1, " " + uYi) + "</b><br>" +
        "资本开支 CapEx：<b>" + fmtOpt(r.capex_yi, 1, " " + uYi) + "</b><br>" +
        "自由现金流 FCF：<b>" + fmtOpt(r.fcf_yi, 1, " " + uYi) + "</b><br>" +
        "归母净资产：<b>" + fmtOpt(r.equity_yi, 1, " " + uYi) + "</b> ｜ 年末PB <b>" + fmtOpt(r.year_end_pb, 2, "x") + "</b><br>" +
        "资产负债率：<b>" + fmtOpt(r.debt_ratio, 1, "%") + "</b> ｜ 现金 <b>" + fmtOpt(r.cash_yi, 1, " " + uYi) + "</b>";
      const px = clientX - rect.left;
      tip.style.left = (px > rect.width * 0.52 ? Math.max(4, px - 210) : px + 12) + "px";
      tip.style.top = "10px";
    }} else if (tip) {{
      tip.style.display = "none";
    }}
  }}

  if (mob && readout && rows.length) {{
    const uYi = DATA.meta.yi_unit || "亿";
    const last = rows[rows.length - 1];
    readout.innerHTML =
      "最新 <b>" + last.label + "</b> ｜ 净利 <b>" + fmtOpt(last.np_yi, 1, uYi) + "</b> ｜ FCF <b>" + fmtOpt(last.fcf_yi, 1, uYi) +
      "</b><br><span style='color:#64748b'>轻触或拖动柱区查看历年现金流明细</span>";
  }}

  const hit = el("rect", {{ x: padL, y: padT, width: plotW, height: plotH, fill: "transparent", style: "cursor:crosshair" }});
  hit.addEventListener("mousemove", ev => showFcfAt(ev.clientX));
  hit.addEventListener("mouseleave", () => {{
    if (!mob) {{
      hlBand.setAttribute("display", "none");
      hlDot.setAttribute("display", "none");
      if (tip) tip.style.display = "none";
    }}
  }});
  hit.addEventListener("touchstart", ev => {{ if (ev.touches && ev.touches.length) showFcfAt(ev.touches[0].clientX); }}, {{ passive: true }});
  hit.addEventListener("touchmove", ev => {{ if (ev.touches && ev.touches.length) showFcfAt(ev.touches[0].clientX); }}, {{ passive: true }});
  hit.addEventListener("pointerdown", ev => {{ if (ev.pointerType !== "mouse") showFcfAt(ev.clientX); }});
  svg.appendChild(hit);
}}

function renderQtrChart() {{
  const svg = document.getElementById("qtrChartSvg");
  const tip = document.getElementById("qtrTooltip");
  const readout = document.getElementById("qtrReadout");
  svg.innerHTML = "";
  const mob = isMobileViewport();
  const W = mob ? 410 : 520, H = mob ? 235 : 230;
  svg.setAttribute("viewBox", "0 0 " + W + " " + H);
  const rows = DATA.quarterly_fin || [];
  if (!rows.length) {{
    svg.appendChild(el("text", {{ x: W / 2, y: H / 2, "text-anchor": "middle", fill: "#64748b", "font-size": 12 }}, "暂无单季财务数据"));
    return;
  }}
  const padL = mob ? 40 : 44, padR = mob ? 36 : 38, padT = 18, padB = 28;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const nps = rows.map(r => r.np_yi).filter(v => v != null);
  const minNp = Math.min(0, ...nps) * 1.15;
  const maxNp = Math.max(5, ...nps) * 1.32;
  const yNp = v => padT + ((maxNp - v) / Math.max(maxNp - minNp, 1)) * plotH;
  const y0 = yNp(0);

  const mVals = [];
  rows.forEach(r => {{ if (r.gpm != null) mVals.push(r.gpm); if (r.npm != null) mVals.push(r.npm); }});
  const minM = mVals.length ? Math.min(0, Math.floor(Math.min(...mVals) / 10) * 10) : 0;
  const maxM = mVals.length ? Math.min(100, Math.ceil(Math.max(...mVals) / 10) * 10 + 5) : 100;
  const yM = v => padT + ((maxM - v) / Math.max(maxM - minM, 1)) * plotH;

  for (let k = 0; k <= 3; k++) {{
    const frac = k / 3;
    const yy = padT + frac * plotH;
    const vL = maxNp - frac * (maxNp - minNp);
    const vR = maxM - frac * (maxM - minM);
    svg.appendChild(el("line", {{ x1: padL, y1: yy, x2: W - padR, y2: yy, stroke: "#f1f5f9" }}));
    svg.appendChild(el("text", {{ x: padL - 5, y: yy + 3.5, "text-anchor": "end", fill: "#64748b", "font-size": mob ? 10.5 : 10 }}, vL.toFixed(0)));
    svg.appendChild(el("text", {{ x: W - padR + 5, y: yy + 3.5, "text-anchor": "start", fill: "#2563eb", "font-size": mob ? 10 : 9.5 }}, vR.toFixed(0) + "%"));
  }}
  svg.appendChild(el("line", {{ x1: padL, y1: y0, x2: W - padR, y2: y0, stroke: "#cbd5e1" }}));

  const step = plotW / rows.length;
  const bw = Math.max(12, Math.min(24, step * 0.48));
  const hlBand = el("rect", {{ x: 0, y: padT, width: step, height: plotH, fill: "#dbeafe", opacity: 0.42, rx: 3, display: "none" }});
  svg.appendChild(hlBand);

  let gpmPath = "", npmPath = "", hasG = false, hasN = false;

  rows.forEach((r, i) => {{
    const cx = padL + step * (i + 0.5);
    if (r.np_yi != null) {{
      const yv = yNp(r.np_yi);
      svg.appendChild(el("rect", {{
        x: cx - bw / 2, y: Math.min(yv, y0), width: bw, height: Math.max(2, Math.abs(yv - y0)),
        fill: r.np_yi >= 0 ? "#fca5a5" : "#86efac", stroke: r.np_yi >= 0 ? "#dc2626" : "#059669", "stroke-width": 1, rx: 2
      }}));
    }}
    if (r.gpm != null) {{ gpmPath += (hasG ? "L" : "M") + cx.toFixed(1) + "," + yM(r.gpm).toFixed(1); hasG = true; }}
    if (r.npm != null) {{ npmPath += (hasN ? "L" : "M") + cx.toFixed(1) + "," + yM(r.npm).toFixed(1); hasN = true; }}
    svg.appendChild(el("text", {{ x: cx, y: H - 8, "text-anchor": "middle", fill: "#475569", "font-size": mob ? 10.5 : 9.5 }}, r.label.slice(2)));
  }});
  if (gpmPath) svg.appendChild(el("path", {{ d: gpmPath, fill: "none", stroke: "#2563eb", "stroke-width": 1.9 }}));
  if (npmPath) svg.appendChild(el("path", {{ d: npmPath, fill: "none", stroke: "#059669", "stroke-width": 1.8, "stroke-dasharray": "4,2" }}));
  // 柱顶净利标签置顶绘制并加白描边，避开折线压字
  rows.forEach((r, i) => {{
    if (r.np_yi != null) {{
      const cx = padL + step * (i + 0.5);
      const yv = yNp(r.np_yi);
      const lblY = r.np_yi >= 0 ? Math.min(yv, y0) - 4 : Math.max(yv, y0) + 12;
      svg.appendChild(el("text", {{
        x: cx, y: lblY, "text-anchor": "middle", fill: "#1e293b", "font-size": mob ? 10 : 9.2, "font-weight": 600,
        style: "paint-order:stroke;stroke:#ffffff;stroke-width:3.5px;stroke-linejoin:round"
      }}, r.np_yi.toFixed(1)));
    }}
  }});

  const hlDotG = el("circle", {{ r: 4, fill: "#2563eb", stroke: "#fff", "stroke-width": 1.5, display: "none" }});
  const hlDotN = el("circle", {{ r: 4, fill: "#059669", stroke: "#fff", "stroke-width": 1.5, display: "none" }});
  svg.appendChild(hlDotG);
  svg.appendChild(hlDotN);

  function showQtrAt(clientX) {{
    const rect = svg.getBoundingClientRect();
    const mx = (clientX - rect.left) * (W / rect.width);
    const idx = Math.max(0, Math.min(rows.length - 1, Math.floor((mx - padL) / step)));
    const r = rows[idx];
    const cx = padL + step * (idx + 0.5);
    hlBand.setAttribute("x", padL + idx * step);
    hlBand.setAttribute("display", "");
    if (r.gpm != null) {{
      hlDotG.setAttribute("cx", cx); hlDotG.setAttribute("cy", yM(r.gpm)); hlDotG.setAttribute("display", "");
    }} else {{ hlDotG.setAttribute("display", "none"); }}
    if (r.npm != null) {{
      hlDotN.setAttribute("cx", cx); hlDotN.setAttribute("cy", yM(r.npm)); hlDotN.setAttribute("display", "");
    }} else {{ hlDotN.setAttribute("display", "none"); }}

    const uYi = DATA.meta.yi_unit || "亿";
    const pLbl = DATA.meta.period_mode === "half" ? "单半年度" : "单季";
    if (readout) {{
      readout.innerHTML =
        "<b>" + r.label + "</b> ｜ 营收 <b>" + fmtOpt(r.rev_yi, 1, uYi) + "</b> (" + fmtSignedOpt(r.rev_yoy, 1, "%") + ")" +
        "<br>净利 <b>" + fmtOpt(r.np_yi, 1, uYi) + "</b> (" + fmtSignedOpt(r.np_yoy, 1, "%") + ") ｜ 毛利 <b>" + fmtOpt(r.gpm, 1, "%") + "</b> ｜ 净利 <b>" + fmtOpt(r.npm, 1, "%") + "</b>";
    }}
    if (!mob && tip) {{
      tip.style.display = "block";
      tip.innerHTML =
        '<div style="font-weight:700;margin-bottom:3px">' + r.label + " " + pLbl + "</div>" +
        pLbl + "营收：<b>" + fmtOpt(r.rev_yi, 1, " " + uYi) + "</b>（同比 " + fmtSignedOpt(r.rev_yoy, 1, "%") + "）<br>" +
        pLbl + "归母净利：<b>" + fmtOpt(r.np_yi, 1, " " + uYi) + "</b>（同比 " + fmtSignedOpt(r.np_yoy, 1, "%") + "）<br>" +
        pLbl + "毛利率：<b>" + fmtOpt(r.gpm, 2, "%") + "</b><br>" +
        pLbl + "净利率：<b>" + fmtOpt(r.npm, 2, "%") + "</b>";
      const px = clientX - rect.left;
      tip.style.left = (px > rect.width * 0.52 ? Math.max(4, px - 210) : px + 12) + "px";
      tip.style.top = "10px";
    }} else if (tip) {{
      tip.style.display = "none";
    }}
  }}

  if (mob && readout && rows.length) {{
    const uYi = DATA.meta.yi_unit || "亿";
    const last = rows[rows.length - 1];
    readout.innerHTML =
      "最新 <b>" + last.label + "</b> ｜ 净利 <b>" + fmtOpt(last.np_yi, 1, uYi) + "</b> (" + fmtSignedOpt(last.np_yoy, 1, "%") + ") ｜ 毛利率 <b>" + fmtOpt(last.gpm, 1, "%") +
      "</b><br><span style='color:#64748b'>轻触或拖动柱区查看各期详细同比</span>";
  }}

  const hit = el("rect", {{ x: padL, y: padT, width: plotW, height: plotH, fill: "transparent", style: "cursor:crosshair" }});
  hit.addEventListener("mousemove", ev => showQtrAt(ev.clientX));
  hit.addEventListener("mouseleave", () => {{
    if (!mob) {{
      hlBand.setAttribute("display", "none");
      hlDotG.setAttribute("display", "none");
      hlDotN.setAttribute("display", "none");
      if (tip) tip.style.display = "none";
    }}
  }});
  hit.addEventListener("touchstart", ev => {{ if (ev.touches && ev.touches.length) showQtrAt(ev.touches[0].clientX); }}, {{ passive: true }});
  hit.addEventListener("touchmove", ev => {{ if (ev.touches && ev.touches.length) showQtrAt(ev.touches[0].clientX); }}, {{ passive: true }});
  hit.addEventListener("pointerdown", ev => {{ if (ev.pointerType !== "mouse") showQtrAt(ev.clientX); }});
  svg.appendChild(hit);
}}

// ---------- 4. 交互式估值情景试算器 ----------
const simD = DATA.sim_defaults;
const inNi = document.getElementById("inNi"), inNiNum = document.getElementById("inNiNum");
const inPe = document.getElementById("inPe"), inPeNum = document.getElementById("inPeNum");
const inPay = document.getElementById("inPay"), inPayNum = document.getElementById("inPayNum");
const inRf = document.getElementById("inRf"), inRfNum = document.getElementById("inRfNum");

function initSimBounds() {{
  const baseNi = Math.max(5, simD.ni_yi || 50);
  inNi.min = Math.max(1, Math.round(baseNi * 0.3));
  inNi.max = Math.round(baseNi * 2.0);
  inNi.step = baseNi >= 100 ? 5 : (baseNi >= 20 ? 1 : 0.5);
  inPe.max = Math.max(60, Math.round((simD.pe_p75 || 30) * 1.6));
}}

function syncSim(ni, pe, pay, rf) {{
  inNi.value = inNiNum.value = ni;
  inPe.value = inPeNum.value = pe;
  inPay.value = inPayNum.value = pay;
  inRf.value = inRfNum.value = rf;
  updateSim();
}}

function updateSim() {{
  const ni = parseFloat(inNiNum.value) || 0;
  const pe = parseFloat(inPeNum.value) || 0;
  const pay = parseFloat(inPayNum.value) || 0;
  const rf = parseFloat(inRfNum.value) || 1.55;
  const sh = DATA.meta.shares_yi || 1;
  const pxNow = DATA.meta.price || 1;
  const fxL = DATA.meta.fx_latest || 1.0;

  const niTrade = ni * fxL;
  const mvTgt = niTrade * pe;
  const pxTgt = mvTgt / sh;
  const upPct = (pxTgt / pxNow - 1) * 100;
  const fpeNow = niTrade > 0 ? (pxNow * sh) / niTrade : 0;
  const dps = (niTrade * (pay / 100)) / sh;
  const divNow = (dps / pxNow) * 100;
  const divTgt = pxTgt > 0 ? (dps / pxTgt) * 100 : 0;
  const spread = divNow - rf;
  // 2 年回归含息年化近似
  const tot2y = (pxTgt + dps * 2) / pxNow;
  const ann2y = tot2y > 0 ? (Math.pow(tot2y, 0.5) - 1) * 100 : -100;

  const uPx = DATA.meta.unit || "元";
  const uMv = DATA.meta.mv_yi_unit || DATA.meta.yi_unit || "亿";
  const pEl = document.getElementById("simPrice");
  pEl.textContent = pxTgt.toFixed(2) + " " + uPx;
  pEl.className = "sim-out-num " + (upPct >= 0 ? "pos" : "neg");
  document.getElementById("simUpside").innerHTML = "较现价 <strong>" + (upPct >= 0 ? "+" : "") + upPct.toFixed(1) + "%</strong>";
  document.getElementById("simMv").textContent = mvTgt.toFixed(mvTgt < 200 ? 1 : 0) + " " + uMv;
  document.getElementById("simFpe").textContent = "现价对应 fPE " + (fpeNow > 0 ? fpeNow.toFixed(1) + "x" : "-");
  document.getElementById("simDivNow").textContent = divNow.toFixed(2) + "%";
  document.getElementById("simSpread").textContent = "较国债利差 " + (spread >= 0 ? "+" : "") + (spread * 100).toFixed(0) + " bp（DPS " + dps.toFixed(2) + uPx + "）";
  const aEl = document.getElementById("simAnn2y");
  aEl.textContent = (ann2y >= 0 ? "+" : "") + ann2y.toFixed(1) + "%/年";
  aEl.className = "sim-out-num " + (ann2y >= 0 ? "pos" : "neg");
  document.getElementById("simDivTgt").textContent = "目标价隐含股息率 " + divTgt.toFixed(2) + "%";
}}

function applyPreset(kind) {{
  const btns = document.querySelectorAll(".sim-box .btn");
  btns.forEach(b => b.classList.remove("active"));
  if (kind === "bear") {{
    btns[0].classList.add("active");
    syncSim(Math.round(simD.ni_yi * 0.8), Math.max(6, Math.round(simD.pe_p25 * 0.9 * 2) / 2), simD.payout, 2.0);
  }} else if (kind === "bull") {{
    btns[2].classList.add("active");
    syncSim(Math.round(simD.ni_yi * 1.15), Math.round(simD.pe_p75 * 2) / 2, Math.min(95, simD.payout + 5), 1.4);
  }} else {{
    btns[1].classList.add("active");
    syncSim(simD.ni_yi, simD.pe_p50, simD.payout, simD.rf);
  }}
}}

[[inNi, inNiNum], [inPe, inPeNum], [inPay, inPayNum], [inRf, inRfNum]].forEach(([rng, num]) => {{
  rng.addEventListener("input", () => {{ num.value = rng.value; updateSim(); }});
  num.addEventListener("input", () => {{ rng.value = num.value; updateSim(); }});
}});

function renderAllCharts() {{
  renderDualChart();
  renderAnchorTable();
  renderCagrBars(currentDecompTab === "summary" ? "summary" : "phase");
  renderFcfChart();
  renderQtrChart();
}}

let _lastMobMode = isMobileViewport();
let _resizeTimer = null;
window.addEventListener("resize", () => {{
  clearTimeout(_resizeTimer);
  _resizeTimer = setTimeout(() => {{
    const nowMob = isMobileViewport();
    if (nowMob !== _lastMobMode) {{
      _lastMobMode = nowMob;
      ["dualTooltip", "fcfTooltip", "qtrTooltip"].forEach(id => {{
        const t = document.getElementById(id);
        if (t) t.style.display = "none";
      }});
      renderAllCharts();
    }}
  }}, 120);
}});

initSimBounds();
syncSim(simD.ni_yi, simD.pe_p50, simD.payout, simD.rf);
renderAllCharts();
</script>
</body>
</html>
"""
