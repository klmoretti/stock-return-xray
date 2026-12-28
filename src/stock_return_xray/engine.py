#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""个股全历史收益构成拆解（「投研第一步」X 光片核心引擎）。

严格乘法恒等式（剥离送转拆股幻觉）：
    含息总回报 = 营收增长 × 净利率变化 × 真实股本变动(增发/回购) × PE变化 × 纯现金分红再投

其中：
    - 累计送转拆股系数 S = Π (1 + bonus_it_ratio / 10)  (区间: start_date < ex_date <= end_date)
    - 真实股本变动因子 = (Shares_0 * S) / Shares_1
        * < 1: 净增发/定增/转债/股权激励摊薄老股东
        * > 1: 净回购注销增厚老股东
    - 复权 EPS 增长 = 归母净利增长 × 真实股本变动因子
    - 纯现金分红再投 = 含息总回报 / ((P_1 / P_0) * S)
"""

from __future__ import annotations

import math
import os
import re
import sqlite3
from bisect import bisect_right
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from . import http_client as requests
from . import market_data as sina_daily

DEFAULT_HIST_DB = os.environ.get("XRAY_HIST_DB", "")
DEFAULT_SELECTOR_DB = os.environ.get("XRAY_SELECTOR_DB", "")

_EM_DATA_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_EM_QUOTE_URL = "https://push2.eastmoney.com/api/qt/stock/get"
_EM_CAPITAL_URL = (
    "https://emweb.securities.eastmoney.com/PC_HSF10/CapitalStockStructure/PageAjax"
)
_EM_ZYZB_URL = (
    "https://emweb.securities.eastmoney.com/PC_HSF10/NewFinanceAnalysis/ZYZBAjaxNew"
)
_EM_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Referer": "https://quote.eastmoney.com/",
}


@dataclass(frozen=True)
class FinancialRecord:
    """单期财报（累计值，东财全行业统一口径）。"""

    report_date: str  # YYYY-MM-DD
    notice_date: str  # YYYY-MM-DD
    revenue: float | None
    net_profit: float | None
    basic_eps: float | None = None
    bps: float | None = None
    parent_equity: float | None = None


@dataclass(frozen=True)
class CorporateAction:
    """单次分红 / 送转事件。"""

    report_date: str  # YYYY-MM-DD
    ex_date: str  # YYYY-MM-DD
    dps_pretax: float  # 每股税前现金红利（元）
    split_ratio: float  # 每股送转股数（如 10转5 -> 0.5；无送转 -> 0.0）
    total_shares_pre: float | None  # 除权前总股本（股）
    profile: str


@dataclass(frozen=True)
class ShareChangeEvent:
    """F10 股本变动明细（含变动原因）。"""

    date: str  # YYYY-MM-DD
    total_shares: float
    reason: str


@dataclass
class WindowDecomp:
    """单个起止窗口的 5 因子严格收益拆解结果。"""

    label: str
    start_date: str
    end_date: str
    years: float
    start_price: float
    end_price: float
    start_hfq: float
    end_hfq: float
    start_rev_yi: float | None
    end_rev_yi: float | None
    start_np_yi: float | None
    end_np_yi: float | None
    start_nm: float | None
    end_nm: float | None
    start_shares_yi: float
    end_shares_yi: float
    split_factor: float
    equiv_start_shares_yi: float
    start_eps: float | None
    end_eps: float | None
    start_pe: float | None
    end_pe: float | None
    start_report_date: str | None
    end_report_date: str | None
    # Multipliers
    m_total_return: float
    m_price_raw: float
    m_revenue: float | None
    m_net_margin: float | None
    m_net_profit: float | None
    m_share_change: float
    m_adj_eps: float | None
    m_pe: float | None
    m_cash_div: float
    # CAGRs (decimal, e.g. 0.12 = +12%; independent annualized rate of each factor)
    cagr_total_return: float | None
    cagr_revenue: float | None
    cagr_net_margin: float | None
    cagr_net_profit: float | None
    cagr_share_change: float | None
    cagr_adj_eps: float | None
    cagr_pe: float | None
    cagr_cash_div: float | None
    # Exact additive CAGR contributions (decimal, strictly sum to cagr_total_return)
    contrib_revenue: float | None
    contrib_net_margin: float | None
    contrib_net_profit: float | None
    contrib_share_change: float | None
    contrib_adj_eps: float | None
    contrib_pe: float | None
    contrib_cash_div: float | None
    # Sign-preserving log attribution shares (%):
    #   +100% sum for positive return windows, -100% sum for negative return windows
    #   (positive = tailwind/lift, negative = headwind/drag)
    log_share_valid: bool
    share_sum_target: float | None
    share_revenue: float | None
    share_net_margin: float | None
    share_net_profit: float | None
    share_share_change: float | None
    share_adj_eps: float | None
    share_pe: float | None
    share_cash_div: float | None
    # Concise stage highlight (key driver / drag)
    dominant_driver: str
    # Quality checks
    pe_valid: bool
    identity_error: float | None
    note: str = ""
    # Cross-currency FX factor (trading_ccy / report_ccy; 1.0 for single-currency stocks)
    start_fx: float = 1.0
    end_fx: float = 1.0
    m_fx: float = 1.0
    cagr_fx: float | None = 0.0
    contrib_fx: float | None = 0.0
    share_fx: float | None = 0.0


def normalize_a_share_code(code: str) -> tuple[str, str]:
    """规范化 A 股代码，返回 (6位代码, sina代码如 sh600900)。"""
    raw = str(code or "").strip()
    lower = raw.lower()
    explicit_prefix = None
    if lower.startswith(("sh", "sz", "bj")) and len(raw) > 2:
        explicit_prefix = lower[:2]
        digits = raw[2:].lstrip(".")
    elif "." in raw:
        parts = raw.split(".")
        if (
            len(parts) == 2
            and parts[0].isdigit()
            and parts[1].lower() in ("sh", "sz", "bj")
        ):
            digits, explicit_prefix = parts[0], parts[1].lower()
        else:
            digits = raw
    else:
        digits = raw

    if not digits.isdigit():
        raise ValueError(f"仅支持 A 股数字代码，收到: {code!r}")
    if len(digits) == 5:
        raise ValueError(
            f"拒绝 5 位代码 {digits!r}（疑似港股代码），请输入 6 位 A 股代码。"
        )
    if len(digits) > 6:
        raise ValueError(f"代码长度异常: {code!r}")

    code6 = digits.zfill(6)
    if explicit_prefix:
        prefix = explicit_prefix
    elif code6.startswith(("6", "9")):
        prefix = "sh"
    elif code6.startswith(("0", "2", "3")):
        prefix = "sz"
    elif code6.startswith(("4", "8")):
        prefix = "bj"
    else:
        raise ValueError(f"无法推断交易所前缀: {code6}")
    return code6, f"{prefix}{code6}"


def normalize_stock_code(code: str) -> tuple[str, str, str]:
    """统一规范化 A 股 / 港股代码，返回 (标准代码, 市场代码, market='A'|'HK')。

    支持：
    - A 股：600900 / sh600900 / 600900.SH / sz000725 等 -> (code6, sina_symbol, "A")
    - 港股：00506 / 00506.HK / hk00506 / 506.HK -> (code5, hk{code5}, "HK")
    """
    raw = str(code or "").strip()
    lower = raw.lower()
    is_hk = False
    digits = ""
    if lower.startswith("hk") and raw[2:].lstrip(".").isdigit():
        is_hk = True
        digits = raw[2:].lstrip(".")
    elif "." in raw:
        parts = raw.split(".")
        if len(parts) == 2 and parts[0].isdigit() and parts[1].lower() == "hk":
            is_hk = True
            digits = parts[0]
    elif raw.isdigit() and len(raw) == 5:
        is_hk = True
        digits = raw

    if is_hk:
        if not digits or len(digits) > 5:
            raise ValueError(f"港股代码长度异常: {code!r}")
        code5 = digits.zfill(5)
        return code5, f"hk{code5}", "HK"

    code6, sina_symbol = normalize_a_share_code(code)
    return code6, sina_symbol, "A"


def _em_secid(code6: str, sina_symbol: str) -> str:
    return f"{1 if sina_symbol.startswith('sh') else 0}.{code6}"


def _default_notice_date(report_date: str) -> str:
    """当 NOTICE_DATE 缺失时，按法定最晚披露日保守估计，避免未来函数。"""
    yr = int(report_date[:4])
    mmdd = report_date[5:10]
    if mmdd == "12-31":
        return f"{yr + 1}-04-30"
    if mmdd == "03-31":
        return f"{yr}-04-30"
    if mmdd == "06-30":
        return f"{yr}-08-31"
    if mmdd == "09-30":
        return f"{yr}-10-31"
    return report_date


def _normalize_notice_date(report_date: str, raw_notice: str | None) -> str:
    """规范化财报首次可见公告日。

    东财 RPT_LICO_FN_CPD 对历史报告期的 NOTICE_DATE 常记录为「次年对比列重述公告日」
    （比首次披露晚整整 1 年），导致历史 TTM 严重滞后。按 A 股法定最晚披露截止日做上界
    夹紧（同时防止早于报告期末的脏日期），既无未来函数又消除 1 年滞后污染。
    """
    deadline = _default_notice_date(report_date)
    if not raw_notice:
        return deadline
    nd = str(raw_notice)[:10]
    if nd < report_date:
        return deadline
    if nd > deadline:
        return deadline
    return nd


def _safe_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def compute_split_factor(
    actions: list[CorporateAction], start_date: str, end_date: str
) -> float:
    """计算 (start_date, end_date] 区间内的累计送转拆股系数 S。

    区间采用左开右闭：
    - ex_date == start_date：start_date 收盘价与当日股本已反映该次除权，不计入。
    - ex_date == end_date：end_date 收盘价与当日股本已反映该次除权，计入。
    """
    factor = 1.0
    for act in actions:
        if start_date < act.ex_date <= end_date and act.split_ratio > 0:
            factor *= 1.0 + act.split_ratio
    return factor


def compute_ttm_financials(
    records: list[FinancialRecord], asof_date: str
) -> dict[str, Any] | None:
    """计算 asof_date 当日市场可见的最新 TTM 营收与 TTM 归母净利润。"""
    visible: dict[str, FinancialRecord] = {}
    for rec in records:
        if rec.notice_date <= asof_date and rec.report_date <= asof_date:
            # 同一报告期如有多个记录，取通知日更晚的一条
            prev = visible.get(rec.report_date)
            if prev is None or rec.notice_date >= prev.notice_date:
                visible[rec.report_date] = rec

    if not visible:
        return None

    # 从最新报告期往回找一个能够算出有效 TTM 归母净利的报告期
    for rd in sorted(visible.keys(), reverse=True):
        rec = visible[rd]
        if rec.net_profit is None:
            continue
        yr = int(rd[:4])
        mmdd = rd[5:10]
        if mmdd == "12-31":
            return {
                "report_date": rd,
                "notice_date": rec.notice_date,
                "ttm_rev": rec.revenue,
                "ttm_np": rec.net_profit,
                "basis": "FY",
            }
        prev_fy = visible.get(f"{yr - 1}-12-31")
        prev_same = visible.get(f"{yr - 1}-{mmdd}")
        if (
            prev_fy is not None
            and prev_same is not None
            and prev_fy.net_profit is not None
            and prev_same.net_profit is not None
        ):
            ttm_np = rec.net_profit + prev_fy.net_profit - prev_same.net_profit
            if (
                rec.revenue is not None
                and prev_fy.revenue is not None
                and prev_same.revenue is not None
            ):
                ttm_rev = rec.revenue + prev_fy.revenue - prev_same.revenue
            else:
                ttm_rev = None
            return {
                "report_date": rd,
                "notice_date": rec.notice_date,
                "ttm_rev": ttm_rev,
                "ttm_np": ttm_np,
                "basis": "TTM",
            }
    return None


def build_share_series(
    dates: list[str],
    db_shares_by_date: dict[str, float],
    actions: list[CorporateAction],
    capital_changes: list[ShareChangeEvent],
    latest_shares: float | None,
    latest_date: str | None,
) -> dict[str, float]:
    """构建全历史交易日的精确总股本映射。

    优先级：
    1. 最新交易日（若与实时报价同日且实时 f84 有效）：直接取实时总股本。
    2. historical.db `total_mv / close`（覆盖上市日至 2026-07-08，逐日精准反映增发/回购/行权）。
    3. 东财 F10 `lngbbd` 股本变动表（覆盖 2026-07-08 之后最新变动，以及无本地库时的全历史变动）。
    4. 东财分红送转表的 `total_shares_pre`（注意在 ex_date 当天乘以 `1 + split_ratio` 转为除权后股本）。
    """
    # 合并离散事件锚点：(date, shares)
    event_points: list[tuple[str, float]] = []
    for act in actions:
        if act.total_shares_pre and act.total_shares_pre > 0:
            # 除权前一天用除权前股本；除权日当天按拆合股系数折算除权后股本
            mult = 1.0 + act.split_ratio
            if mult > 0:
                post_sh = act.total_shares_pre * mult
                event_points.append((act.ex_date, post_sh))
    for chg in capital_changes:
        if chg.total_shares and chg.total_shares > 0:
            event_points.append((chg.date, chg.total_shares))
    if latest_shares and latest_shares > 0 and latest_date:
        event_points.append((latest_date, latest_shares))

    event_points.sort(key=lambda x: x[0])
    # 同一天取最后一条（F10 / latest 优先级高于分红推算）
    dedup_events: list[tuple[str, float]] = []
    for d, sh in event_points:
        if dedup_events and dedup_events[-1][0] == d:
            dedup_events[-1] = (d, sh)
        else:
            dedup_events.append((d, sh))

    # 对缺失 total_shares_pre 的拆合股事件（如港股 1 拆 5），按除权日精准推算并注入股本跳变点，
    # 避免拆股日至下一次财报日之间出现市值/PE/PB 断崖失真。
    naked_splits = sorted(
        [
            act
            for act in actions
            if abs(act.split_ratio) > 1e-6
            and (1.0 + act.split_ratio) > 0
            and not (act.total_shares_pre and act.total_shares_pre > 0)
        ],
        key=lambda a: a.ex_date,
    )
    if naked_splits and dedup_events:
        for act in naked_splits:
            mult = 1.0 + act.split_ratio
            ex_dt = datetime.strptime(act.ex_date, "%Y-%m-%d").date()
            pre_ev = None
            post_ev = None
            for ev_d, ev_sh in dedup_events:
                if ev_d < act.ex_date:
                    pre_ev = (ev_d, ev_sh)
                elif post_ev is None:
                    post_ev = (ev_d, ev_sh)
            # 若除权日前后 7 天内已有反映同量级跳变的事件，则不重复叠加
            already_reflected = False
            if pre_ev is not None:
                for ev_d, ev_sh in dedup_events:
                    ev_dt = datetime.strptime(ev_d, "%Y-%m-%d").date()
                    if abs((ev_dt - ex_dt).days) <= 7 and pre_ev[1] > 0:
                        ratio = (ev_sh / pre_ev[1]) / mult
                        if 0.7 <= ratio <= 1.4:
                            already_reflected = True
                            break
            if already_reflected:
                continue
            if pre_ev is not None:
                dedup_events.append((act.ex_date, round(pre_ev[1] * mult)))
            elif post_ev is not None and dates and dates[0] < act.ex_date:
                dedup_events.append((dates[0], round(post_ev[1] / mult)))
                dedup_events.append((act.ex_date, post_ev[1]))
            dedup_events.sort(key=lambda x: x[0])
            merged_ev: list[tuple[str, float]] = []
            for d, sh in dedup_events:
                if merged_ev and merged_ev[-1][0] == d:
                    merged_ev[-1] = (d, sh)
                else:
                    merged_ev.append((d, sh))
            dedup_events = merged_ev

    db_max_date = max(db_shares_by_date.keys()) if db_shares_by_date else ""
    db_min_date = min(db_shares_by_date.keys()) if db_shares_by_date else ""

    def _lookup_event(target_date: str) -> float | None:
        if not dedup_events:
            return None
        lo, hi, hit = 0, len(dedup_events) - 1, None
        while lo <= hi:
            mid = (lo + hi) // 2
            if dedup_events[mid][0] <= target_date:
                hit = dedup_events[mid][1]
                lo = mid + 1
            else:
                hi = mid - 1
        if hit is not None:
            return hit
        # 早于首个事件日期时，回溯最早一条除权前股本或最早股本事件
        for act in sorted(actions, key=lambda a: a.ex_date):
            if act.total_shares_pre and act.total_shares_pre > 0:
                return act.total_shares_pre
        return dedup_events[0][1]

    out: dict[str, float] = {}
    last_known: float | None = None
    for d in dates:
        if latest_date and d == latest_date and latest_shares and latest_shares > 0:
            sh = latest_shares
        elif d in db_shares_by_date:
            sh = db_shares_by_date[d]
        elif db_max_date and d > db_max_date:
            # historical.db 截止日之后：优先用 > db_max_date 的离散股本事件，再其次用最新总股本或沿用最后值
            post_ev = [sh_v for ev_d, sh_v in dedup_events if db_max_date < ev_d <= d]
            if post_ev:
                sh = post_ev[-1]
            elif latest_shares and latest_shares > 0:
                sh = latest_shares
            else:
                sh = last_known or _lookup_event(d)
        elif db_min_date and d < db_min_date:
            sh = _lookup_event(d)
        else:
            sh = _lookup_event(d) or last_known
        if sh and sh > 0:
            out[d] = sh
            last_known = sh
    return out


def _cagr(mult: float | None, years: float) -> float | None:
    if mult is None or mult <= 0 or years <= 0:
        return None
    return mult ** (1.0 / years) - 1.0


def _summarize_window_driver(
    *,
    pe_valid: bool,
    contrib_np: float | None,
    contrib_sh: float | None,
    contrib_pe: float | None,
    contrib_div: float | None,
    contrib_rev: float | None,
    contrib_fx: float | None = None,
) -> str:
    """用一句话提炼该窗口的核心驱动与最大拖累，让表格一眼见重点。"""
    if not pe_valid:
        parts: list[str] = ["端点亏损"]
        if contrib_sh is not None and abs(contrib_sh) >= 0.02:
            lbl = "扩股摊薄" if contrib_sh < 0 else "回购增厚"
            parts.append(f"{lbl}({contrib_sh * 100:+.1f}%/年)")
        elif contrib_rev is not None and abs(contrib_rev) >= 0.03:
            parts.append(f"营收({contrib_rev * 100:+.1f}%/年)")
        return "，".join(parts)

    items = [
        ("净利", contrib_np or 0.0),
        ("股本", contrib_sh or 0.0),
        ("估值", contrib_pe or 0.0),
        ("分红", contrib_div or 0.0),
    ]
    if contrib_fx is not None and abs(contrib_fx) >= 0.015:
        items.append(("汇率", contrib_fx))
    pos = sorted([(k, v) for k, v in items if v >= 0.015], key=lambda x: -x[1])
    neg = sorted([(k, v) for k, v in items if v <= -0.015], key=lambda x: x[1])

    def _tag_pos(k: str, v: float) -> str:
        name = {
            "净利": "盈利拉升",
            "股本": "回购增厚",
            "估值": "拔估值",
            "分红": "高分红",
            "汇率": "汇率顺风",
        }[k]
        return f"{name}({v * 100:+.1f}%)"

    def _tag_neg(k: str, v: float) -> str:
        name = {
            "净利": "盈利下滑",
            "股本": "扩股摊薄",
            "估值": "杀估值",
            "分红": "分红拖累",
            "汇率": "汇率拖累",
        }[k]
        return f"{name}({v * 100:+.1f}%)"

    if pos and neg:
        p0, n0 = pos[0], neg[0]
        # 若存在明显双核共振（第二大同向因子 >= 第一大异向因子的 1.5 倍），优先凸显双击/双杀
        if (
            len(pos) >= 2
            and pos[1][1] >= p0[1] * 0.20
            and pos[1][1] >= abs(n0[1]) * 1.5
            and p0[1] >= abs(n0[1]) * 2.0
        ):
            top2_keys = {p0[0], pos[1][0]}
            prefix = "戴维斯双击：" if top2_keys == {"净利", "估值"} else ""
            return f"{prefix}{_tag_pos(*p0)} + {_tag_pos(*pos[1])}"
        if (
            len(neg) >= 2
            and abs(neg[1][1]) >= abs(n0[1]) * 0.20
            and abs(neg[1][1]) >= p0[1] * 1.5
            and abs(n0[1]) >= p0[1] * 2.0
        ):
            top2_keys = {n0[0], neg[1][0]}
            prefix = "戴维斯双杀：" if top2_keys == {"净利", "估值"} else ""
            return f"{prefix}{_tag_neg(*n0)} + {_tag_neg(*neg[1])}"
        if p0[1] >= abs(n0[1]):
            return f"{_tag_pos(*p0)} 抵消 {_tag_neg(*n0)}"
        return f"{_tag_neg(*n0)} 压过 {_tag_pos(*p0)}"
    if pos:
        if len(pos) >= 2 and pos[1][1] >= pos[0][1] * 0.25:
            # 净利+估值同向正向 => 戴维斯双击
            top2_keys = {pos[0][0], pos[1][0]}
            prefix = "戴维斯双击：" if top2_keys == {"净利", "估值"} else ""
            return f"{prefix}{_tag_pos(*pos[0])} + {_tag_pos(*pos[1])}"
        return f"单核{_tag_pos(*pos[0])}"
    if neg:
        if len(neg) >= 2 and abs(neg[1][1]) >= abs(neg[0][1]) * 0.25:
            top2_keys = {neg[0][0], neg[1][0]}
            prefix = "戴维斯双杀：" if top2_keys == {"净利", "估值"} else ""
            return f"{prefix}{_tag_neg(*neg[0])} + {_tag_neg(*neg[1])}"
        return f"主导{_tag_neg(*neg[0])}"
    return "各因子平稳"


def decompose_window(
    label: str,
    start_date: str,
    end_date: str,
    df_price: pd.DataFrame,
    fin_records: list[FinancialRecord],
    actions: list[CorporateAction],
    shares_by_date: dict[str, float],
    fx_by_date: dict[str, float] | None = None,
) -> WindowDecomp:
    """对 [start_date, end_date] 区间做严格 5 因子（跨币种为 5+1 含汇率因子）乘法收益拆解。"""
    s_sub = df_price[df_price["date"] <= start_date]
    e_sub = df_price[df_price["date"] <= end_date]
    if s_sub.empty or e_sub.empty:
        raise ValueError(f"窗口 [{start_date}, {end_date}] 缺少行情数据")

    s_row = s_sub.iloc[-1]
    e_row = e_sub.iloc[-1]
    s_d = str(s_row["date"])
    e_d = str(e_row["date"])
    if s_d >= e_d:
        raise ValueError(f"起点交易日 {s_d} 必须早于终点交易日 {e_d}")

    p0, hfq0 = float(s_row["close"]), float(s_row["hfq_close"])
    p1, hfq1 = float(e_row["close"]), float(e_row["hfq_close"])
    sh0 = shares_by_date.get(s_d)
    sh1 = shares_by_date.get(e_d)
    if not sh0 or not sh1:
        raise ValueError(f"窗口 [{s_d}, {e_d}] 缺少总股本数据")

    fx0 = float(fx_by_date.get(s_d, 1.0)) if fx_by_date else 1.0
    fx1 = float(fx_by_date.get(e_d, 1.0)) if fx_by_date else 1.0
    m_fx = fx1 / fx0

    years = (
        datetime.strptime(e_d, "%Y-%m-%d") - datetime.strptime(s_d, "%Y-%m-%d")
    ).days / 365.2425
    if years <= 0:
        years = 1.0 / 365.2425

    split_s = compute_split_factor(actions, s_d, e_d)
    m_tr = hfq1 / hfq0
    m_price = p1 / p0
    m_share_change = (sh0 * split_s) / sh1
    m_cash_div = m_tr / (m_price * split_s)

    s_fin = compute_ttm_financials(fin_records, s_d)
    e_fin = compute_ttm_financials(fin_records, e_d)

    rev0 = s_fin["ttm_rev"] if s_fin else None
    rev1 = e_fin["ttm_rev"] if e_fin else None
    np0 = s_fin["ttm_np"] if s_fin else None
    np1 = e_fin["ttm_np"] if e_fin else None

    m_rev = (rev1 / rev0) if (rev0 and rev1 and rev0 > 0 and rev1 > 0) else None
    nm0 = (np0 / rev0) if (rev0 and np0 is not None and rev0 > 0) else None
    nm1 = (np1 / rev1) if (rev1 and np1 is not None and rev1 > 0) else None

    eps0 = (np0 / sh0) if np0 is not None else None
    eps1 = (np1 / sh1) if np1 is not None else None

    pe_valid = (
        np0 is not None
        and np1 is not None
        and np0 > 0
        and np1 > 0
        and eps0 is not None
        and eps1 is not None
        and eps0 > 0
        and eps1 > 0
    )

    note_parts: list[str] = []
    if pe_valid:
        pe0 = p0 / (eps0 * fx0)  # type: ignore[operator]
        pe1 = p1 / (eps1 * fx1)  # type: ignore[operator]
        m_np = np1 / np0  # type: ignore[operator]
        m_nm = (nm1 / nm0) if (nm0 and nm1 and nm0 > 0 and nm1 > 0) else None
        m_adj_eps = m_np * m_share_change
        m_pe = pe1 / pe0
        prod = m_np * m_share_change * m_pe * m_fx * m_cash_div
        id_err = abs(prod - m_tr) / m_tr
        if m_rev is not None and m_nm is not None:
            prod5 = m_rev * m_nm * m_share_change * m_pe * m_fx * m_cash_div
            id_err = max(id_err, abs(prod5 - m_tr) / m_tr)
    else:
        pe0 = (p0 / (eps0 * fx0)) if (eps0 and eps0 > 0) else None
        pe1 = (p1 / (eps1 * fx1)) if (eps1 and eps1 > 0) else None
        m_np = None
        m_nm = None
        m_adj_eps = None
        m_pe = None
        id_err = None
        note_parts.append("起点或终点TTM归母净利润非正，PE/利润倍数拆解自动跳过")

    cagr_tr = _cagr(m_tr, years)
    ln_tr = math.log(m_tr)
    cont_tr = ln_tr / years
    # Carino 连续-离散映射因子 k = cagr_tr / (ln(m_tr)/years) > 0 恒成立，
    # 保证所有因子的年化贡献严格相加等于离散 CAGR 且正负号永不反转。
    if cagr_tr is not None and abs(cont_tr) > 1e-9:
        carino_k = cagr_tr / cont_tr
    else:
        carino_k = 1.0

    def _contrib(m: float | None) -> float | None:
        if m is None or m <= 0:
            return None
        return carino_k * (math.log(m) / years)

    # 符号保真占比：除以 |ln(m_tr)|，上涨区间加总 = +100%，下跌区间加总 = -100%，
    # 正因子永远为正%，负拖累永远为负%。在近零震荡区间 (|ln(m_tr)| < 0.15，约 -14%~+16%)
    # 隐藏百分比占比以避免小分母放大出上千%的噪声，此时仍完整展示可加年化贡献 (pct/年)。
    log_share_valid = pe_valid and abs(ln_tr) >= 0.15
    share_sum_target: float | None = None
    if log_share_valid:
        share_sum_target = 100.0 if ln_tr > 0 else -100.0
    elif pe_valid:
        note_parts.append(
            "区间累计涨跌幅较小(约-14%~+16%)，占比分母过小已略去，请直接看各因子年化贡献(pct/年)"
        )

    def _log_share(m: float | None) -> float | None:
        if not log_share_valid or m is None or m <= 0:
            return None
        return math.log(m) / abs(ln_tr) * 100.0

    contrib_rev = _contrib(m_rev)
    contrib_nm = _contrib(m_nm)
    contrib_np = _contrib(m_np)
    contrib_sh = _contrib(m_share_change)
    contrib_eps = _contrib(m_adj_eps)
    contrib_pe = _contrib(m_pe)
    contrib_fx = _contrib(m_fx)
    contrib_div = _contrib(m_cash_div)

    dominant_driver = _summarize_window_driver(
        pe_valid=pe_valid,
        contrib_np=contrib_np,
        contrib_sh=contrib_sh,
        contrib_pe=contrib_pe,
        contrib_div=contrib_div,
        contrib_rev=contrib_rev,
        contrib_fx=contrib_fx if fx_by_date else None,
    )

    # 校验纯现金分红再投 vs 理论现金分红（提示配股或差异化派息）
    theo_div = 1.0
    date_to_pos = {str(d): i for i, d in enumerate(df_price["date"])}
    for act in actions:
        if s_d < act.ex_date <= e_d and act.dps_pretax > 0:
            pos = date_to_pos.get(act.ex_date)
            if pos and pos > 0:
                prev_c = float(df_price.iloc[pos - 1]["close"])
                if prev_c > act.dps_pretax:
                    theo_div *= prev_c / (prev_c - act.dps_pretax)
    if theo_div > 0 and abs(m_cash_div / theo_div - 1.0) > 0.06:
        note_parts.append(
            f"复权现金因子({m_cash_div:.2f}x)与纯派息理论值({theo_div:.2f}x)存在差异，可能含配股折价/差异化派息或停牌除权"
        )

    return WindowDecomp(
        label=label,
        start_date=s_d,
        end_date=e_d,
        years=round(years, 2),
        start_price=round(p0, 2),
        end_price=round(p1, 2),
        start_hfq=round(hfq0, 2),
        end_hfq=round(hfq1, 2),
        start_rev_yi=round(rev0 / 1e8, 2) if rev0 is not None else None,
        end_rev_yi=round(rev1 / 1e8, 2) if rev1 is not None else None,
        start_np_yi=round(np0 / 1e8, 2) if np0 is not None else None,
        end_np_yi=round(np1 / 1e8, 2) if np1 is not None else None,
        start_nm=round(nm0 * 100, 2) if nm0 is not None else None,
        end_nm=round(nm1 * 100, 2) if nm1 is not None else None,
        start_shares_yi=round(sh0 / 1e8, 2),
        end_shares_yi=round(sh1 / 1e8, 2),
        split_factor=round(split_s, 4),
        equiv_start_shares_yi=round((sh0 * split_s) / 1e8, 2),
        start_eps=round(eps0, 4) if eps0 is not None else None,
        end_eps=round(eps1, 4) if eps1 is not None else None,
        start_pe=round(pe0, 2) if pe0 is not None else None,
        end_pe=round(pe1, 2) if pe1 is not None else None,
        start_report_date=s_fin["report_date"] if s_fin else None,
        end_report_date=e_fin["report_date"] if e_fin else None,
        m_total_return=round(m_tr, 4),
        m_price_raw=round(m_price, 4),
        m_revenue=round(m_rev, 4) if m_rev is not None else None,
        m_net_margin=round(m_nm, 4) if m_nm is not None else None,
        m_net_profit=round(m_np, 4) if m_np is not None else None,
        m_share_change=round(m_share_change, 4),
        m_adj_eps=round(m_adj_eps, 4) if m_adj_eps is not None else None,
        m_pe=round(m_pe, 4) if m_pe is not None else None,
        m_cash_div=round(m_cash_div, 4),
        cagr_total_return=cagr_tr,
        cagr_revenue=_cagr(m_rev, years),
        cagr_net_margin=_cagr(m_nm, years),
        cagr_net_profit=_cagr(m_np, years),
        cagr_share_change=_cagr(m_share_change, years),
        cagr_adj_eps=_cagr(m_adj_eps, years),
        cagr_pe=_cagr(m_pe, years),
        cagr_cash_div=_cagr(m_cash_div, years),
        contrib_revenue=contrib_rev,
        contrib_net_margin=contrib_nm,
        contrib_net_profit=contrib_np,
        contrib_share_change=contrib_sh,
        contrib_adj_eps=contrib_eps,
        contrib_pe=contrib_pe,
        contrib_cash_div=contrib_div,
        log_share_valid=log_share_valid,
        share_sum_target=share_sum_target,
        share_revenue=_log_share(m_rev),
        share_net_margin=_log_share(m_nm),
        share_net_profit=_log_share(m_np),
        share_share_change=_log_share(m_share_change),
        share_adj_eps=_log_share(m_adj_eps),
        share_pe=_log_share(m_pe),
        share_cash_div=_log_share(m_cash_div),
        dominant_driver=dominant_driver,
        pe_valid=pe_valid,
        identity_error=id_err,
        note="；".join(note_parts),
        start_fx=round(fx0, 4),
        end_fx=round(fx1, 4),
        m_fx=round(m_fx, 4),
        cagr_fx=_cagr(m_fx, years),
        contrib_fx=contrib_fx,
        share_fx=_log_share(m_fx),
    )


def compute_pe_percentiles(
    df_price: pd.DataFrame,
    fin_records: list[FinancialRecord],
    shares_by_date: dict[str, float],
    max_pe_cap: float = 300.0,
    fx_by_date: dict[str, float] | None = None,
) -> dict[str, Any]:
    """按周频点时口径计算全历史、近 10 年、近 5 年 PE(TTM) 分位（跨币种采用当日点时汇率）。"""
    # 取每周最后一个交易日以兼顾速度和抗日内脉冲噪点
    df = df_price.copy()
    df["ym_w"] = pd.to_datetime(df["date"]).dt.to_period("W-SUN")
    weekly = df.groupby("ym_w", as_index=False).tail(1).reset_index(drop=True)

    # 按公告日推进计算每周可见 TTM
    sorted_fin = sorted(fin_records, key=lambda r: (r.notice_date, r.report_date))
    vis: dict[str, FinancialRecord] = {}
    f_idx = 0
    rows_pe: list[tuple[str, float]] = []

    for _, row in weekly.iterrows():
        d = str(row["date"])
        while f_idx < len(sorted_fin) and sorted_fin[f_idx].notice_date <= d:
            rec = sorted_fin[f_idx]
            if rec.report_date <= d:
                vis[rec.report_date] = rec
            f_idx += 1
        sh = shares_by_date.get(d)
        if not sh or not vis:
            continue
        # 找最新可算 TTM 净利
        ttm_np = None
        for rd in sorted(vis.keys(), reverse=True):
            r = vis[rd]
            if r.net_profit is None:
                continue
            yr, mmdd = int(rd[:4]), rd[5:10]
            if mmdd == "12-31":
                ttm_np = r.net_profit
                break
            pf = vis.get(f"{yr - 1}-12-31")
            ps = vis.get(f"{yr - 1}-{mmdd}")
            if pf and ps and pf.net_profit is not None and ps.net_profit is not None:
                ttm_np = r.net_profit + pf.net_profit - ps.net_profit
                break
        if ttm_np and ttm_np > 0:
            fx_t = float(fx_by_date.get(d, 1.0)) if fx_by_date else 1.0
            pe = float(row["close"]) / ((ttm_np * fx_t) / sh)
            if 0 < pe <= max_pe_cap:
                rows_pe.append((d, pe))

    # 最新日精确 PE
    last_row = df_price.iloc[-1]
    last_d = str(last_row["date"])
    last_fin = compute_ttm_financials(fin_records, last_d)
    last_sh = shares_by_date.get(last_d)
    fx_last = float(fx_by_date.get(last_d, 1.0)) if fx_by_date else 1.0
    curr_pe = None
    if last_fin and last_fin["ttm_np"] and last_fin["ttm_np"] > 0 and last_sh:
        curr_pe = round(
            float(last_row["close"]) / ((last_fin["ttm_np"] * fx_last) / last_sh), 2
        )

    if not rows_pe:
        return {"current_pe": curr_pe, "bands": {}}

    end_yr = int(last_d[:4])
    bands: dict[str, Any] = {}
    for name, min_date in [
        ("全历史", "1990-01-01"),
        ("近10年", f"{end_yr - 10}-{last_d[5:]}"),
        ("近5年", f"{end_yr - 5}-{last_d[5:]}"),
    ]:
        vals = np.array([pe for d, pe in rows_pe if d >= min_date], dtype=float)
        if len(vals) < 30:
            continue
        q = np.quantile(vals, [0.1, 0.2, 0.25, 0.5, 0.75, 0.8, 0.9])
        pct = round(float(np.mean(vals < curr_pe) * 100), 1) if curr_pe else None
        bands[name] = {
            "weeks": int(len(vals)),
            "p10": round(float(q[0]), 2),
            "p20": round(float(q[1]), 2),
            "p25": round(float(q[2]), 2),
            "p50": round(float(q[3]), 2),
            "p75": round(float(q[4]), 2),
            "p80": round(float(q[5]), 2),
            "p90": round(float(q[6]), 2),
            "current_pct": pct,
        }
    return {"current_pe": curr_pe, "bands": bands}


def _attach_parent_equity(
    fin_records: list[FinancialRecord],
    shares_by_date: dict[str, float],
) -> list[FinancialRecord]:
    """用报告日总股本 × BPS 还原归属普通股股东净资产（天然剥离银行永续债/优先股且免疫送转拆股）。"""
    if not fin_records:
        return fin_records
    sorted_dates = sorted(shares_by_date.keys())
    out: list[FinancialRecord] = []
    for rec in fin_records:
        if rec.parent_equity is not None:
            out.append(rec)
            continue
        peq = None
        if rec.bps is not None and rec.bps > 0 and sorted_dates:
            sh = shares_by_date.get(rec.report_date)
            if sh is None:
                idx = bisect_right(sorted_dates, rec.report_date)
                if idx > 0:
                    sh = shares_by_date[sorted_dates[idx - 1]]
                else:
                    sh = shares_by_date[sorted_dates[0]]
            if sh and sh > 0:
                peq = rec.bps * sh
        out.append(
            FinancialRecord(
                report_date=rec.report_date,
                notice_date=rec.notice_date,
                revenue=rec.revenue,
                net_profit=rec.net_profit,
                basic_eps=rec.basic_eps,
                bps=rec.bps,
                parent_equity=peq,
            )
        )
    return out


def compute_pb_percentiles(
    df_price: pd.DataFrame,
    fin_records: list[FinancialRecord],
    shares_by_date: dict[str, float],
    max_pb_cap: float = 50.0,
    fx_by_date: dict[str, float] | None = None,
) -> dict[str, Any]:
    """按周频点时口径计算全历史、近 10 年、近 5 年 PB(MRQ) 分位（跨币种采用当日点时汇率）。"""
    df = df_price.copy()
    df["ym_w"] = pd.to_datetime(df["date"]).dt.to_period("W-SUN")
    weekly = df.groupby("ym_w", as_index=False).tail(1).reset_index(drop=True)

    sorted_fin = sorted(fin_records, key=lambda r: (r.notice_date, r.report_date))
    vis: dict[str, FinancialRecord] = {}
    f_idx = 0
    rows_pb: list[tuple[str, float]] = []

    for _, row in weekly.iterrows():
        d = str(row["date"])
        while f_idx < len(sorted_fin) and sorted_fin[f_idx].notice_date <= d:
            rec = sorted_fin[f_idx]
            if rec.report_date <= d:
                vis[rec.report_date] = rec
            f_idx += 1
        sh = shares_by_date.get(d)
        if not sh or not vis:
            continue
        parent_eq = None
        for rd in sorted(vis.keys(), reverse=True):
            r = vis[rd]
            if r.parent_equity is not None and r.parent_equity > 0:
                parent_eq = r.parent_equity
                break
        if parent_eq and parent_eq > 0:
            fx_t = float(fx_by_date.get(d, 1.0)) if fx_by_date else 1.0
            pb = (float(row["close"]) * sh) / (parent_eq * fx_t)
            if 0 < pb <= max_pb_cap:
                rows_pb.append((d, pb))

    # 最新日精确 PB(MRQ)
    last_row = df_price.iloc[-1]
    last_d = str(last_row["date"])
    last_sh = shares_by_date.get(last_d)
    fx_last = float(fx_by_date.get(last_d, 1.0)) if fx_by_date else 1.0
    latest_eq = None
    latest_eq_rd = None
    for rec in sorted(
        [r for r in fin_records if r.notice_date <= last_d and r.report_date <= last_d],
        key=lambda r: r.report_date,
        reverse=True,
    ):
        if rec.parent_equity is not None and rec.parent_equity > 0:
            latest_eq = rec.parent_equity
            latest_eq_rd = rec.report_date
            break

    curr_pb = None
    latest_bps_mrq = None
    if latest_eq and latest_eq > 0 and last_sh and last_sh > 0:
        curr_pb = round((float(last_row["close"]) * last_sh) / (latest_eq * fx_last), 2)
        latest_bps_mrq = round((latest_eq * fx_last) / last_sh, 3)

    base_out: dict[str, Any] = {
        "current_pb": curr_pb,
        "latest_equity_yi": round(latest_eq / 1e8, 2) if latest_eq else None,
        "latest_bps_mrq": latest_bps_mrq,
        "latest_report_date": latest_eq_rd,
        "bands": {},
    }
    if not rows_pb:
        return base_out

    end_yr = int(last_d[:4])
    bands: dict[str, Any] = {}
    for name, min_date in [
        ("全历史", "1990-01-01"),
        ("近10年", f"{end_yr - 10}-{last_d[5:]}"),
        ("近5年", f"{end_yr - 5}-{last_d[5:]}"),
    ]:
        vals = np.array([pb for d, pb in rows_pb if d >= min_date], dtype=float)
        if len(vals) < 30:
            continue
        q = np.quantile(vals, [0.1, 0.2, 0.25, 0.5, 0.75, 0.8, 0.9])
        pct = round(float(np.mean(vals < curr_pb) * 100), 1) if curr_pb else None
        bands[name] = {
            "weeks": int(len(vals)),
            "p10": round(float(q[0]), 2),
            "p20": round(float(q[1]), 2),
            "p25": round(float(q[2]), 2),
            "p50": round(float(q[3]), 2),
            "p75": round(float(q[4]), 2),
            "p80": round(float(q[5]), 2),
            "p90": round(float(q[6]), 2),
            "current_pct": pct,
        }
    base_out["bands"] = bands
    return base_out


def _enrich_annual_pb_equity(
    financials: dict[str, Any] | None,
    df_price: pd.DataFrame,
    fin_records: list[FinancialRecord],
    shares_by_date: dict[str, float],
    latest_pb: float | None,
    fx_by_date: dict[str, float] | None = None,
) -> None:
    """为年度三表补齐归母净资产（原币种亿）与年末/最新点时 PB(MRQ)。"""
    if not financials or not financials.get("annual"):
        return
    eq_by_rd = {
        r.report_date: r.parent_equity
        for r in fin_records
        if r.parent_equity is not None and r.parent_equity > 0
    }
    df_yr = df_price.copy()
    df_yr["yr"] = df_yr["date"].str[:4]
    yr_last = {
        str(row["yr"]): (str(row["date"]), float(row["close"]))
        for _, row in df_yr.groupby("yr", as_index=False).tail(1).iterrows()
    }
    for row in financials["annual"]:
        rd = str(row.get("report_date") or "")
        peq = eq_by_rd.get(rd)
        if peq is None and row.get("bps") is not None:
            sh_rd = shares_by_date.get(rd)
            if sh_rd:
                peq = float(row["bps"]) * sh_rd
        row["equity_yi"] = round(peq / 1e8, 2) if (peq and peq > 0) else None

        if not row.get("is_annual"):
            row["year_end_pb"] = latest_pb
            continue
        yr = rd[:4]
        yr_info = yr_last.get(yr)
        if yr_info and peq and peq > 0:
            y_dt, y_close = yr_info
            y_sh = shares_by_date.get(y_dt)
            fx_y = float(fx_by_date.get(y_dt, 1.0)) if fx_by_date else 1.0
            if y_sh and y_sh > 0:
                pb_v = (y_close * y_sh) / (peq * fx_y)
                row["year_end_pb"] = round(pb_v, 2) if 0 < pb_v <= 200 else None
            else:
                row["year_end_pb"] = None
        else:
            row["year_end_pb"] = None


def diagnose_fingerprint(
    primary: WindowDecomp | None,
    recent_5y: WindowDecomp | None,
    pe_stats: dict[str, Any],
) -> dict[str, Any]:
    """根据收益 X 光片自动生成「公司历史基因画像」与「下一步财报核查清单」。"""
    if primary is None:
        return {"archetype": "样本不足", "tags": [], "checklist": []}

    tags: list[str] = []
    checklist: list[str] = []

    # 1. 股本纪律诊断（老大最看重的维度）
    sh_cagr = primary.cagr_share_change or 0.0
    if primary.m_share_change >= 1.02:
        tags.append(
            f"净回购增厚({primary.m_share_change:.2f}x, {sh_cagr * 100:+.2f}%/年)"
        )
        checklist.append(
            "【资本配置】公司历史上靠回购注销真实增厚了老股东 EPS；财报重点核查自由现金流(FCF)是否足以持续覆盖「分红+回购」，避免举债硬撑。"
        )
    elif primary.m_share_change >= 0.92:
        tags.append(
            f"股本克制({primary.m_share_change:.2f}x, {sh_cagr * 100:+.2f}%/年)"
        )
        checklist.append(
            "【资本配置】长期几乎不靠增发抽血，老股东完整吃下公司利润增长；财报核查 ROE 稳定性与在手现金再投资去向。"
        )
    else:
        # 有明显扩股：判断是“增厚型并购”还是“抽血摊薄”
        if (
            primary.m_adj_eps is not None
            and primary.m_adj_eps >= 2.0
            and (primary.cagr_adj_eps or 0) >= 0.06
        ):
            tags.append(
                f"外延扩股但净增厚(股本{primary.m_share_change:.2f}x → EPS仍{primary.m_adj_eps:.2f}x)"
            )
            checklist.append(
                "【并购与摊薄】历史上存在显著增发扩股，但换回了更高的利润增长（增厚型外延）；财报优先核查：① 还有无新一轮可注入优质资产；② 商誉、有息负债及财务费用压降空间。"
            )
        else:
            tags.append(
                f"股本摊薄拖累明显({primary.m_share_change:.2f}x, {sh_cagr * 100:+.2f}%/年)"
            )
            checklist.append(
                "【重点排雷：抽血风险】真实股本扩张严重稀释了老股东每股收益！进财报第一件事查历年定增/配股/可转债融资总额 vs 累计现金分红，以及自由现金流是否长期为负、ROIC 是否低于融资成本。"
            )

    # 2. 盈利质量（营收 vs 净利率）
    if primary.m_revenue is not None and primary.m_net_margin is not None:
        if primary.m_revenue >= 2.0 and primary.m_net_margin >= 1.15:
            tags.append(
                f"量利齐升(营收{primary.m_revenue:.1f}x, 净利率{primary.m_net_margin:.2f}x)"
            )
            checklist.append(
                "【盈利护城河】历史呈现「营收扩张 + 净利率抬升」的优质双击；财报核查毛利率/费用率驱动源是否已触及行业天花板，观察近 4 季毛利率是否开始拐头。"
            )
        elif primary.m_revenue >= 2.0 and primary.m_net_margin <= 0.80:
            tags.append(
                f"增收压利(营收{primary.m_revenue:.1f}x, 净利率{primary.m_net_margin:.2f}x)"
            )
            checklist.append(
                "【盈利质量排雷】规模扩张但净利率显著下滑；财报核查是结构性业务切换（如低毛利新业务并表），还是行业价格战/内卷与费用失控。"
            )

    # 3. 估值驱动 vs 基本面驱动
    if primary.share_pe is not None and primary.share_pe >= 40.0:
        tags.append(f"估值贡献偏高(占比{primary.share_pe:.1f}%)")
        checklist.append(
            "【估值锚核验】长期收益中估值扩张占比偏高，切忌直接把历史年化收益外推到未来！必须核查估值重估背后的锚（无风险利率/行业格局/商业模式变化）是否仍牢固。"
        )
    elif primary.share_pe is not None and primary.share_pe <= -10.0:
        tags.append(f"消化估值型长牛(PE贡献{primary.share_pe:+.1f}%)")
        checklist.append(
            "【历史消化能力】长期跑赢是在估值下杀背景下靠硬盈利+分红扛出来的，基本面成色较扎实；重点排查当前增长斜率是否已进入成熟换挡期。"
        )

    # 4. 分红贡献
    if (primary.cagr_cash_div or 0) >= 0.03:
        tags.append(f"高现金回报(分红年化+{(primary.cagr_cash_div or 0) * 100:.2f}%)")
        checklist.append(
            "【分红可持续性】现金分红复投是总回报的重要支柱；财报核查「经营现金流 - 资本开支(FCF)」对现金分红的覆盖倍数及未来分红政策承诺。"
        )

    # 5. 近 5 年换挡检查 + 当前估值水位
    if (
        recent_5y
        and recent_5y.cagr_adj_eps is not None
        and primary.cagr_adj_eps is not None
    ):
        if recent_5y.cagr_adj_eps < primary.cagr_adj_eps - 0.04:
            tags.append(
                f"近5年EPS降速({recent_5y.cagr_adj_eps * 100:+.1f}%/年 vs 长期{primary.cagr_adj_eps * 100:+.1f}%/年)"
            )
            checklist.append(
                "【增速换挡警戒】近 5 年复权 EPS 增速显著低于长期均值，切勿套用历史高增速估值；需用未来 3 年内生增速 + 股息率重锚预期回报。"
            )

    band_10y = (pe_stats.get("bands") or {}).get("近10年") or (
        pe_stats.get("bands") or {}
    ).get("全历史")
    if band_10y and band_10y.get("current_pct") is not None:
        pct = band_10y["current_pct"]
        if pct >= 80:
            checklist.append(
                f"【当前位置警示】当前 PE(TTM) {pe_stats.get('current_pe')}x 处于历史 {pct:.1f}% 高分位，安全边际依赖利率或盈利超预期，需防杀估值横盘。"
            )
        elif pct <= 25:
            checklist.append(
                f"【当前位置关注】当前 PE(TTM) {pe_stats.get('current_pe')}x 处于历史 {pct:.1f}% 低分位，财报重点核查是周期低谷/情绪错杀，还是基本面永久受损的价值陷阱。"
            )

    # 综合画像命名
    cagr_eps = primary.cagr_adj_eps or 0.0
    cagr_div = primary.cagr_cash_div or 0.0
    if not primary.pe_valid:
        archetype = "盈利波动/周期或亏损样本（需结合营收与现金流判断）"
    elif cagr_eps >= 0.12 and primary.m_share_change >= 0.92:
        archetype = "顶级内生复利型"
    elif cagr_eps >= 0.15 and primary.m_share_change >= 0.80:
        archetype = "高成长复利型（轻度扩股）"
    elif cagr_eps >= 0.07 and primary.m_share_change < 0.85:
        archetype = "外延并购增厚型" + (" + 高红利" if cagr_div >= 0.03 else "")
    elif cagr_div >= 0.035 and primary.m_share_change >= 0.90:
        archetype = "现金奶牛 / 价值红利型"
    elif primary.m_share_change < 0.70 and cagr_eps < 0.05:
        archetype = "股本扩张抽血型（警惕增发摊薄）"
    elif (primary.share_pe or 0) >= 45:
        archetype = "估值驱动型（警惕均值回归）"
    else:
        archetype = "稳健均衡 / 周期成长型"

    return {
        "archetype": archetype,
        "tags": tags,
        "checklist": checklist,
    }


def _fetch_db_shares(
    sina_symbol: str, db_path: str = DEFAULT_HIST_DB
) -> dict[str, float]:
    """从本地 historical.db 只读提取逐日总股本（total_mv / close）。"""
    if not db_path or not os.path.exists(db_path):
        return {}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT trade_date, close, total_mv FROM daily_bars "
            "WHERE stock_code=? AND close > 0 AND total_mv IS NOT NULL AND total_mv > 0 "
            "ORDER BY trade_date",
            (sina_symbol,),
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()
    return {str(d): float(mv) / float(c) for d, c, mv in rows}


def _fetch_em_financials(code6: str) -> list[FinancialRecord]:
    """从东财拉取全历史季度/年度主要业绩指标（全行业统一字段）。"""
    resp = requests.get_json(
        _EM_DATA_URL,
        params={
            "reportName": "RPT_LICO_FN_CPD",
            "columns": "REPORTDATE,NOTICE_DATE,BASIC_EPS,BPS,TOTAL_OPERATE_INCOME,PARENT_NETPROFIT",
            "filter": f'(SECURITY_CODE="{code6}")',
            "sortColumns": "REPORTDATE",
            "sortTypes": "1",
            "pageSize": "250",
        },
        headers=_EM_HEADERS,
        timeout=20,
    )
    rows = (resp.get("result") or {}).get("data") or []
    out: list[FinancialRecord] = []
    for row in rows:
        rd_raw = row.get("REPORTDATE")
        if not rd_raw:
            continue
        rd = str(rd_raw)[:10]
        nd_raw = row.get("NOTICE_DATE")
        nd = _normalize_notice_date(rd, str(nd_raw)[:10] if nd_raw else None)
        out.append(
            FinancialRecord(
                report_date=rd,
                notice_date=nd,
                revenue=_safe_float(row.get("TOTAL_OPERATE_INCOME")),
                net_profit=_safe_float(row.get("PARENT_NETPROFIT")),
                basic_eps=_safe_float(row.get("BASIC_EPS")),
                bps=_safe_float(row.get("BPS")),
            )
        )
    return out


def _fetch_em_corporate_actions(code6: str) -> list[CorporateAction]:
    """从东财拉取全历史现金分红与送转拆股记录。"""
    resp = requests.get_json(
        _EM_DATA_URL,
        params={
            "reportName": "RPT_SHAREBONUS_DET",
            "columns": (
                "REPORT_DATE,EX_DIVIDEND_DATE,IMPL_PLAN_PROFILE,"
                "PRETAX_BONUS_RMB,BONUS_IT_RATIO,BONUS_RATIO,IT_RATIO,TOTAL_SHARES"
            ),
            "filter": f'(SECURITY_CODE="{code6}")',
            "sortColumns": "EX_DIVIDEND_DATE",
            "sortTypes": "1",
            "pageSize": "150",
        },
        headers=_EM_HEADERS,
        timeout=20,
    )
    rows = (resp.get("result") or {}).get("data") or []
    out: list[CorporateAction] = []
    for row in rows:
        ex_raw = row.get("EX_DIVIDEND_DATE")
        if not ex_raw:
            continue
        ex_date = str(ex_raw)[:10]
        rd = str(row.get("REPORT_DATE") or "")[:10]
        dps10 = _safe_float(row.get("PRETAX_BONUS_RMB")) or 0.0
        bonus_it = _safe_float(row.get("BONUS_IT_RATIO"))
        if bonus_it is None:
            bonus_it = (_safe_float(row.get("BONUS_RATIO")) or 0.0) + (
                _safe_float(row.get("IT_RATIO")) or 0.0
            )
        out.append(
            CorporateAction(
                report_date=rd,
                ex_date=ex_date,
                dps_pretax=dps10 / 10.0,
                split_ratio=bonus_it / 10.0,
                total_shares_pre=_safe_float(row.get("TOTAL_SHARES")),
                profile=str(row.get("IMPL_PLAN_PROFILE") or ""),
            )
        )
    out.sort(key=lambda a: a.ex_date)
    return out


def _fetch_em_capital_changes(sina_symbol: str) -> list[ShareChangeEvent]:
    """从东财 F10 拉取历次股本变动及原因（含回购/定增/配售/行权）。"""
    em_code = sina_symbol.upper()
    try:
        js = requests.get_json(
            _EM_CAPITAL_URL,
            params={"code": em_code},
            headers=_EM_HEADERS,
            timeout=15,
        )
    except Exception:
        return []
    rows = js.get("lngbbd") or []
    out: list[ShareChangeEvent] = []
    for row in rows:
        d_raw = row.get("END_DATE")
        sh = _safe_float(row.get("TOTAL_SHARES"))
        if not d_raw or not sh or sh <= 0:
            continue
        out.append(
            ShareChangeEvent(
                date=str(d_raw)[:10],
                total_shares=sh,
                reason=str(row.get("CHANGE_REASON") or ""),
            )
        )
    out.sort(key=lambda x: x.date)
    return out


def _secucode(code6: str, sina_symbol: str) -> str:
    ex = sina_symbol[:2].upper()
    return f"{code6}.{ex}"


def _fetch_em_dmsk(report_name: str, secucode: str, page_size: int = 50) -> list[dict]:
    """从东财 datacenter 拉取三大表标准记录（失败安全降级为空列表）。"""
    try:
        resp = requests.get_json(
            _EM_DATA_URL,
            params={
                "reportName": report_name,
                "columns": "ALL",
                "filter": f'(SECUCODE="{secucode}")',
                "sortColumns": "REPORT_DATE",
                "sortTypes": "-1",
                "pageSize": str(page_size),
            },
            headers=_EM_HEADERS,
            timeout=15,
        )
        return (resp.get("result") or {}).get("data") or []
    except Exception:
        return []


def _fetch_em_financial_statements(
    code6: str, sina_symbol: str, actions: list[CorporateAction], price: float
) -> dict[str, Any]:
    """拉取近 10 年年度三表、近 8 季单季业绩、最新 BPS/ROE 及近 12 个月股息率。"""
    secu = _secucode(code6, sina_symbol)
    inc = _fetch_em_dmsk("RPT_DMSK_FN_INCOME", secu, page_size=50)
    bs = _fetch_em_dmsk("RPT_DMSK_FN_BALANCE", secu, page_size=50)
    cf = _fetch_em_dmsk("RPT_DMSK_FN_CASHFLOW", secu, page_size=50)

    inc_map = {str(r["REPORT_DATE"])[:10]: r for r in inc if r.get("REPORT_DATE")}
    bs_map = {str(r["REPORT_DATE"])[:10]: r for r in bs if r.get("REPORT_DATE")}
    cf_map = {str(r["REPORT_DATE"])[:10]: r for r in cf if r.get("REPORT_DATE")}

    # ZYZB 补充最新 BPS、ROE、资产负债率
    zyzb_rows: list[dict[str, Any]] = []
    try:
        z_resp = requests.get_json(
            _EM_ZYZB_URL,
            params={"type": "0", "code": sina_symbol.upper()},
            headers=_EM_HEADERS,
            timeout=15,
        )
        zyzb_rows = z_resp.get("data") or []
    except Exception:
        zyzb_rows = []
    zyzb_by_date: dict[str, dict[str, Any]] = {}
    for row in zyzb_rows:
        rd = str(row.get("REPORT_DATE") or "")[:10]
        if rd:
            zyzb_by_date[rd] = row

    all_dates = sorted(inc_map.keys())
    ann_dates = [d for d in all_dates if d.endswith("-12-31")][-10:]
    latest_rd = all_dates[-1] if all_dates else None
    display_dates = list(ann_dates)
    if latest_rd and latest_rd not in display_dates:
        display_dates.append(latest_rd)

    annual_rows: list[dict[str, Any]] = []
    for d in display_dates:
        i = inc_map.get(d) or {}
        b = bs_map.get(d) or {}
        c = cf_map.get(d) or {}
        z = zyzb_by_date.get(d) or {}
        rev = _safe_float(i.get("TOTAL_OPERATE_INCOME"))
        cost = _safe_float(i.get("OPERATE_COST"))
        np_v = _safe_float(i.get("PARENT_NETPROFIT"))
        ocf = _safe_float(c.get("NETCASH_OPERATE"))
        capex = _safe_float(c.get("CONSTRUCT_LONG_ASSET"))
        cash = _safe_float(b.get("MONETARYFUNDS"))
        ta = _safe_float(b.get("TOTAL_ASSETS"))
        tl = _safe_float(b.get("TOTAL_LIABILITIES"))

        gpm = (
            round((rev - cost) / rev * 100, 2)
            if (rev and rev > 0 and cost is not None)
            else None
        )
        npm = (
            round(np_v / rev * 100, 2)
            if (rev and rev > 0 and np_v is not None)
            else None
        )
        fcf = (ocf - capex) if (ocf is not None and capex is not None) else None
        dr = (
            round(tl / ta * 100, 1)
            if (ta and ta > 0 and tl is not None)
            else _safe_float(z.get("ZCFZL"))
        )
        annual_rows.append(
            {
                "report_date": d,
                "label": d[:4]
                if d.endswith("-12-31")
                else f"{d[:4]}Q{int(d[5:7]) // 3}",
                "is_annual": d.endswith("-12-31"),
                "rev_yi": round(rev / 1e8, 2) if rev is not None else None,
                "np_yi": round(np_v / 1e8, 2) if np_v is not None else None,
                "gpm": gpm,
                "npm": npm,
                "ocf_yi": round(ocf / 1e8, 2) if ocf is not None else None,
                "capex_yi": round(capex / 1e8, 2) if capex is not None else None,
                "fcf_yi": round(fcf / 1e8, 2) if fcf is not None else None,
                "cash_yi": round(cash / 1e8, 2) if cash is not None else None,
                "debt_ratio": round(dr, 1) if dr is not None else None,
                "roe": round(float(z["ROEJQ"]), 2)
                if _safe_float(z.get("ROEJQ")) is not None
                else None,
                "bps": round(float(z["BPS"]), 3)
                if _safe_float(z.get("BPS")) is not None
                else None,
            }
        )

    # 近 8 季单季拆分（含同比计算）
    quarter_rows: list[dict[str, Any]] = []
    q_dates = [d for d in all_dates if d[5:10] in ("03-31", "06-30", "09-30", "12-31")]
    q_map_single: dict[str, dict[str, float | None]] = {}
    for d in q_dates[-16:]:
        yr = int(d[:4])
        mmdd = d[5:10]
        q_num = {"03-31": 1, "06-30": 2, "09-30": 3, "12-31": 4}[mmdd]
        cur = inc_map.get(d) or {}
        if q_num == 1:
            prev = None
        else:
            prev_mmdd = {2: "03-31", 3: "06-30", 4: "09-30"}[q_num]
            prev = inc_map.get(f"{yr}-{prev_mmdd}")
            if prev is None:
                continue

        def _qdiff(field: str) -> float | None:
            cv = _safe_float(cur.get(field))
            if cv is None:
                return None
            if prev is None:
                return cv
            pv = _safe_float(prev.get(field))
            return (cv - pv) if pv is not None else None

        rev_q = _qdiff("TOTAL_OPERATE_INCOME")
        cost_q = _qdiff("OPERATE_COST")
        np_q = _qdiff("PARENT_NETPROFIT")
        q_map_single[d] = {"rev": rev_q, "cost": cost_q, "np": np_q}

    for d in q_dates[-8:]:
        if d not in q_map_single:
            continue
        yr = int(d[:4])
        mmdd = d[5:10]
        q_num = {"03-31": 1, "06-30": 2, "09-30": 3, "12-31": 4}[mmdd]
        cur_s = q_map_single[d]
        prev_y = q_map_single.get(f"{yr - 1}-{mmdd}")
        rev_q, cost_q, np_q = cur_s["rev"], cur_s["cost"], cur_s["np"]
        gpm_q = (
            round((rev_q - cost_q) / rev_q * 100, 2)
            if (rev_q and rev_q > 0 and cost_q is not None)
            else None
        )
        npm_q = (
            round(np_q / rev_q * 100, 2)
            if (rev_q and rev_q > 0 and np_q is not None)
            else None
        )
        rev_yoy = (
            round((rev_q / prev_y["rev"] - 1) * 100, 1)
            if (rev_q is not None and prev_y and prev_y["rev"] and prev_y["rev"] > 0)
            else None
        )
        np_yoy = (
            round((np_q / prev_y["np"] - 1) * 100, 1)
            if (np_q is not None and prev_y and prev_y["np"] and prev_y["np"] > 0)
            else None
        )
        quarter_rows.append(
            {
                "report_date": d,
                "label": f"{yr}Q{q_num}",
                "rev_yi": round(rev_q / 1e8, 2) if rev_q is not None else None,
                "np_yi": round(np_q / 1e8, 2) if np_q is not None else None,
                "gpm": gpm_q,
                "npm": npm_q,
                "rev_yoy": rev_yoy,
                "np_yoy": np_yoy,
            }
        )

    # TTM FCF（最新期 + 上年年报 - 上年同期）
    ttm_fcf_yi = None
    ttm_ocf_yi = None
    if latest_rd:
        yr_l, mmdd_l = int(latest_rd[:4]), latest_rd[5:10]
        c_cur = cf_map.get(latest_rd) or {}
        if mmdd_l == "12-31":
            ocf_t = _safe_float(c_cur.get("NETCASH_OPERATE"))
            cap_t = _safe_float(c_cur.get("CONSTRUCT_LONG_ASSET"))
        else:
            c_fy = cf_map.get(f"{yr_l - 1}-12-31") or {}
            c_prev = cf_map.get(f"{yr_l - 1}-{mmdd_l}") or {}
            o1, o2, o3 = (
                _safe_float(c_cur.get("NETCASH_OPERATE")),
                _safe_float(c_fy.get("NETCASH_OPERATE")),
                _safe_float(c_prev.get("NETCASH_OPERATE")),
            )
            k1, k2, k3 = (
                _safe_float(c_cur.get("CONSTRUCT_LONG_ASSET")),
                _safe_float(c_fy.get("CONSTRUCT_LONG_ASSET")),
                _safe_float(c_prev.get("CONSTRUCT_LONG_ASSET")),
            )
            ocf_t = (o1 + o2 - o3) if None not in (o1, o2, o3) else None
            cap_t = (k1 + k2 - k3) if None not in (k1, k2, k3) else None
        if ocf_t is not None:
            ttm_ocf_yi = round(ocf_t / 1e8, 2)
            if cap_t is not None:
                ttm_fcf_yi = round((ocf_t - cap_t) / 1e8, 2)

    # 最新 BPS / ROE / 负债率
    latest_z = zyzb_rows[0] if zyzb_rows else {}
    latest_bps = _safe_float(latest_z.get("BPS"))
    latest_pb = (
        round(price / latest_bps, 2)
        if (latest_bps and latest_bps > 0 and price > 0)
        else None
    )
    latest_roe = _safe_float(latest_z.get("ROEJQ"))
    latest_dr = _safe_float(latest_z.get("ZCFZL"))

    # 近 12 个月已除权现金分红合计（TTM 股息率）
    today_d = datetime.now().strftime("%Y-%m-%d")
    cutoff_1y = f"{int(today_d[:4]) - 1}{today_d[4:]}"
    dps_12m = sum(
        a.dps_pretax
        for a in actions
        if cutoff_1y < a.ex_date <= today_d and a.dps_pretax > 0
    )
    div_yield_12m = (
        round(dps_12m / price * 100, 2) if (dps_12m > 0 and price > 0) else 0.0
    )
    recent_divs = [
        {
            "report_date": a.report_date,
            "ex_date": a.ex_date,
            "dps": round(a.dps_pretax, 4),
            "profile": a.profile,
            "est_yi": round(a.dps_pretax * a.total_shares_pre / 1e8, 1)
            if (a.total_shares_pre and a.dps_pretax > 0)
            else None,
        }
        for a in reversed(actions)
        if a.dps_pretax > 0
    ][:8]

    return {
        "latest_bps": round(latest_bps, 2) if latest_bps is not None else None,
        "latest_pb": latest_pb,
        "latest_roe": round(latest_roe, 2) if latest_roe is not None else None,
        "latest_debt_ratio": round(latest_dr, 1) if latest_dr is not None else None,
        "ttm_ocf_yi": ttm_ocf_yi,
        "ttm_fcf_yi": ttm_fcf_yi,
        "dps_12m": round(dps_12m, 4),
        "div_yield_12m": div_yield_12m,
        "annual": annual_rows,
        "quarterly": quarter_rows,
        "recent_dividends": recent_divs,
    }


def _fetch_local_consensus(
    code6: str, db_path: str = DEFAULT_SELECTOR_DB
) -> dict[str, Any]:
    """从本地 stock_selector.db 只读提取行业、一致预期与近期机构研报。"""
    import json as _json

    if not db_path or not os.path.exists(db_path):
        return {}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        out: dict[str, Any] = {}
        s = conn.execute(
            "SELECT name, company_type, business FROM stocks WHERE code=?", (code6,)
        ).fetchone()
        if s:
            out["company_type"] = s["company_type"] or ""
            out["business"] = s["business"] or ""
        ind = conn.execute(
            "SELECT sector_name, type_raw FROM industry_cache WHERE stock_code=?",
            (code6,),
        ).fetchone()
        if ind:
            out["sector"] = ind["sector_name"] or ""
            out["industry_type"] = ind["type_raw"] or ""

        # THS 预测缓存
        ths = conn.execute(
            "SELECT payload_json, updated_at FROM ths_forecast_cache WHERE stock_code=?",
            (code6,),
        ).fetchone()
        forecasts: dict[str, dict[str, float | None]] = {}
        if ths and ths["payload_json"]:
            try:
                pl = _json.loads(ths["payload_json"])
                if isinstance(pl, dict):
                    out["forecast_updated_at"] = str(ths["updated_at"] or "")[:10]
                    out["n_inst"] = pl.get("n_inst") or len(pl.get("insts") or [])
                    for yr in ("2025", "2026", "2027", "2028", "2029"):
                        ev = _safe_float(pl.get(f"eps{yr}_mean"))
                        nv = _safe_float(pl.get(f"ni{yr}_mean"))
                        if ev is not None or nv is not None:
                            forecasts[yr] = {
                                "eps": round(ev, 3) if ev is not None else None,
                                "ni_yi": round(nv, 2) if nv is not None else None,
                            }
            except Exception:
                pass

        # 若 THS 缺失，回退最新 scan_results 快照
        if not forecasts:
            sr = conn.execute(
                "SELECT eps_2025, eps_2026, eps_2027, eps_2028 "
                "FROM scan_results WHERE stock_code=? ORDER BY session_id DESC LIMIT 1",
                (code6,),
            ).fetchone()
            if sr:
                for yr in ("2025", "2026", "2027", "2028"):
                    ev = _safe_float(sr[f"eps_{yr}"])
                    if ev is not None:
                        forecasts[yr] = {"eps": round(ev, 3), "ni_yi": None}

        out["forecasts"] = forecasts

        # 近期研报前 8 条
        reps = conn.execute(
            "SELECT institution_name, analyst, report_date, eps_2026, eps_2027, eps_2028 "
            "FROM institution_reports WHERE stock_code=? ORDER BY report_date DESC LIMIT 8",
            (code6,),
        ).fetchall()
        out["reports"] = [
            {
                "inst": r["institution_name"] or "",
                "analyst": r["analyst"] or "",
                "date": str(r["report_date"] or "")[:10],
                "eps_2026": _safe_float(r["eps_2026"]),
                "eps_2027": _safe_float(r["eps_2027"]),
                "eps_2028": _safe_float(r["eps_2028"]),
            }
            for r in reps
        ]
        return out
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()


def build_weekly_series(
    df_price: pd.DataFrame,
    fin_records: list[FinancialRecord],
    shares_by_date: dict[str, float],
    max_pe_cap: float = 300.0,
    max_pb_cap: float = 50.0,
    fx_by_date: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """构建周频历史序列（供 HTML 双轨交互图渲染：日期/收盘/后复权/TTM净利/归母净资产/总股本/PE/PB/点时汇率）。"""
    df = df_price.copy()
    df["ym_w"] = pd.to_datetime(df["date"]).dt.to_period("W-SUN")
    weekly = df.groupby("ym_w", as_index=False).tail(1).reset_index(drop=True)

    sorted_fin = sorted(fin_records, key=lambda r: (r.notice_date, r.report_date))
    vis: dict[str, FinancialRecord] = {}
    f_idx = 0
    out: list[dict[str, Any]] = []

    for _, row in weekly.iterrows():
        d = str(row["date"])
        while f_idx < len(sorted_fin) and sorted_fin[f_idx].notice_date <= d:
            rec = sorted_fin[f_idx]
            if rec.report_date <= d:
                vis[rec.report_date] = rec
            f_idx += 1
        sh = shares_by_date.get(d)
        ttm_np = None
        parent_eq = None
        if vis:
            for rd in sorted(vis.keys(), reverse=True):
                r = vis[rd]
                if (
                    parent_eq is None
                    and r.parent_equity is not None
                    and r.parent_equity > 0
                ):
                    parent_eq = r.parent_equity
                if ttm_np is None and r.net_profit is not None:
                    yr, mmdd = int(rd[:4]), rd[5:10]
                    if mmdd == "12-31":
                        ttm_np = r.net_profit
                    else:
                        pf = vis.get(f"{yr - 1}-12-31")
                        ps = vis.get(f"{yr - 1}-{mmdd}")
                        if (
                            pf
                            and ps
                            and pf.net_profit is not None
                            and ps.net_profit is not None
                        ):
                            ttm_np = r.net_profit + pf.net_profit - ps.net_profit
                if ttm_np is not None and parent_eq is not None:
                    break
        close_v = float(row["close"])
        hfq_v = float(row["hfq_close"])
        fx_t = float(fx_by_date.get(d, 1.0)) if fx_by_date else 1.0
        pe_v = None
        if ttm_np and ttm_np > 0 and sh and sh > 0:
            raw_pe = close_v / ((ttm_np * fx_t) / sh)
            if 0 < raw_pe <= max_pe_cap:
                pe_v = round(raw_pe, 2)
        pb_v = None
        if parent_eq and parent_eq > 0 and sh and sh > 0:
            raw_pb = (close_v * sh) / (parent_eq * fx_t)
            if 0 < raw_pb <= max_pb_cap:
                pb_v = round(raw_pb, 2)
        pt: dict[str, Any] = {
            "d": d,
            "c": round(close_v, 3 if close_v < 20 else 2),
            "h": round(hfq_v, 2),
            "np": round(ttm_np / 1e8, 2) if ttm_np is not None else None,
            "eq": round(parent_eq / 1e8, 2) if parent_eq is not None else None,
            "sh": round(sh / 1e8, 2) if sh else None,
            "pe": pe_v,
            "pb": pb_v,
        }
        if fx_by_date:
            pt["fx"] = round(fx_t, 4)
        out.append(pt)
    return out


def _lookup_local_stock_name(code6: str, db_path: str = DEFAULT_SELECTOR_DB) -> str:
    """从本地 stock_selector.db 只读兜底查询股票简称。"""
    if not db_path or not os.path.exists(db_path):
        return ""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = conn.execute("SELECT name FROM stocks WHERE code=?", (code6,)).fetchone()
        return str(row[0]) if (row and row[0]) else ""
    except sqlite3.OperationalError:
        return ""
    finally:
        conn.close()


def _fetch_qq_a_realtime(sina_symbol: str) -> dict[str, Any]:
    """腾讯实时行情兜底（东财 push2 断连/限流时获取 A 股名称、现价与最新总股本）。"""
    try:
        txt = requests.get_text(
            f"https://qt.gtimg.cn/q={sina_symbol}",
            encoding="gbk",
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"},
            timeout=10,
        )
        m = re.search(r'"([^"]+)"', txt)
        if not m:
            return {}
        parts = m.group(1).split("~")
        if len(parts) < 47:
            return {}
        price = _safe_float(parts[3])
        mv_yi = _safe_float(parts[45])
        # parts[72] is float/A-share shares only (omits H-shares & restricted shares);
        # parts[73] is total issued shares (A+H). Fall back to total_mv / price before parts[72].
        shares = _safe_float(parts[73]) if len(parts) > 73 else None
        if not (shares and shares > 0):
            if mv_yi and mv_yi > 0 and price and price > 0:
                shares = (mv_yi * 1e8) / price
            elif len(parts) > 72:
                shares = _safe_float(parts[72])
        return {
            "name": str(parts[1] or "").strip(),
            "price": price,
            "prev_close": _safe_float(parts[4]),
            "open": _safe_float(parts[5]),
            "high": _safe_float(parts[33]),
            "low": _safe_float(parts[34]),
            "total_shares": shares if (shares and shares > 0) else None,
            "total_mv": (mv_yi * 1e8) if (mv_yi and mv_yi > 0) else None,
            "pe_ttm_em": _safe_float(parts[39]),
            "pb_em": _safe_float(parts[46]),
        }
    except Exception:
        return {}


def _fetch_em_realtime(code6: str, sina_symbol: str) -> dict[str, Any]:
    """拉取东财实时报价与最新总股本/名称（失败时自动回退腾讯实时行情）。"""
    import time

    secid = _em_secid(code6, sina_symbol)
    data: dict[str, Any] = {}
    for attempt in range(2):
        try:
            resp = requests.get_json(
                _EM_QUOTE_URL,
                params={
                    "secid": secid,
                    "fields": "f43,f44,f45,f46,f47,f57,f58,f60,f84,f116,f164,f167,f170",
                },
                headers=_EM_HEADERS,
                timeout=10,
            )
            data = resp.get("data") or {}
            if data:
                break
        except Exception:
            if attempt == 0:
                time.sleep(0.4)
    if not data:
        return _fetch_qq_a_realtime(sina_symbol)

    def _scaled(key: str, div: float = 100.0) -> float | None:
        val = _safe_float(data.get(key))
        return (val / div) if val is not None else None

    out = {
        "name": str(data.get("f58") or ""),
        "price": _scaled("f43"),
        "high": _scaled("f44"),
        "low": _scaled("f45"),
        "open": _scaled("f46"),
        "prev_close": _scaled("f60"),
        "total_shares": _safe_float(data.get("f84")),
        "total_mv": _safe_float(data.get("f116")),
        "pe_ttm_em": _scaled("f164"),
        "pb_em": _scaled("f167"),
    }
    if not out["name"] or out["price"] is None:
        qq = _fetch_qq_a_realtime(sina_symbol)
        for k, v in qq.items():
            if not out.get(k) and v is not None:
                out[k] = v
    return out


def _build_default_windows(
    df_price: pd.DataFrame,
    fin_records: list[FinancialRecord],
    shares_by_date: dict[str, float],
    actions: list[CorporateAction],
    fx_by_date: dict[str, float] | None = None,
) -> tuple[list[WindowDecomp], list[WindowDecomp]]:
    """自动构建标准投研切片 + 首尾相接的分阶段接力链。"""
    first_date = str(df_price["date"].iloc[0])
    last_date = str(df_price["date"].iloc[-1])
    ipo_yr = int(first_date[:4])
    end_yr = int(last_date[:4])

    # 1. 核心多窗口切片
    candidates: list[tuple[str, str]] = []
    # 上市首个完整财年末（剔除 IPO 当年次新溢价与业绩未满产噪音）
    first_full_fy_end = f"{ipo_yr + 1}-12-31"
    ipo_yr_end = f"{ipo_yr}-12-31"
    if first_full_fy_end < last_date and (df_price["date"] <= first_full_fy_end).any():
        candidates.append(
            (f"上市满1年至今 ({ipo_yr + 1}年末起·主全景)", first_full_fy_end)
        )
    if ipo_yr_end < last_date and (df_price["date"] <= ipo_yr_end).any():
        candidates.append((f"上市首年末至今 ({ipo_yr}年末起·含次新)", ipo_yr_end))
    if not candidates:
        candidates.append((f"上市至今 ({first_date}起)", first_date))

    for span in (10, 5, 3):
        dt = f"{end_yr - span}-12-31"
        if dt > first_date and dt < last_date:
            # 避免与主全景日期重复
            if all(dt != c[1] for c in candidates):
                candidates.append((f"近{span}年 ({end_yr - span}年末起)", dt))

    summary_windows: list[WindowDecomp] = []
    for lbl, s_dt in candidates:
        try:
            summary_windows.append(
                decompose_window(
                    lbl,
                    s_dt,
                    last_date,
                    df_price,
                    fin_records,
                    actions,
                    shares_by_date,
                    fx_by_date=fx_by_date,
                )
            )
        except ValueError:
            continue

    # 2. 首尾相接的分阶段接力链（从主全景起点到最新，按 4-5 年切分）
    phase_windows: list[WindowDecomp] = []
    if summary_windows:
        anchor_start = summary_windows[0].start_date
        anchor_yr = int(anchor_start[:4])
        total_span = end_yr - anchor_yr
        if total_span >= 4:
            # 按 ~4-5 年均匀划分，尽量落到整 5 年或年末节点
            n_segs = min(5, max(2, round(total_span / 4.5)))
            step = total_span / n_segs
            knots = [anchor_start]
            for i in range(1, n_segs):
                ky = anchor_yr + round(step * i)
                if anchor_yr < ky < end_yr:
                    knots.append(f"{ky}-12-31")
            knots.append(last_date)
            # 去重保持有序
            knots = sorted(set(knots))
            for i in range(len(knots) - 1):
                ks, ke = knots[i], knots[i + 1]
                # 12 月末锚点（含因周末落在 12-28~12-30 的年末最后交易日）均视为下一年起点
                is_yearend = int(ks[5:7]) == 12 and int(ks[8:10]) >= 25
                s_yr = int(ks[:4]) + 1 if is_yearend else int(ks[:4])
                e_yr = int(ke[:4])
                lbl = f"{s_yr}-{e_yr}" if s_yr < e_yr else f"{e_yr}"
                try:
                    phase_windows.append(
                        decompose_window(
                            lbl,
                            ks,
                            ke,
                            df_price,
                            fin_records,
                            actions,
                            shares_by_date,
                            fx_by_date=fx_by_date,
                        )
                    )
                except ValueError:
                    continue

    return summary_windows, phase_windows


def build_yearly_rows(
    df_price: pd.DataFrame,
    fin_records: list[FinancialRecord],
    shares_by_date: dict[str, float],
    actions: list[CorporateAction],
    start_year: int | None = None,
    fx_by_date: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """构建逐年末明细（价格、含息回报、原币种TTM净利、总股本、点时PE、各因子变动）。"""
    df = df_price.copy()
    df["yr"] = df["date"].str.slice(0, 4).astype(int)
    if start_year is not None:
        df = df[df["yr"] >= start_year]

    yr_ends = df.groupby("yr", as_index=False).tail(1).reset_index(drop=True)
    rows: list[dict[str, Any]] = []
    prev_item: dict[str, Any] | None = None

    for _, r in yr_ends.iterrows():
        d = str(r["date"])
        yr = int(r["yr"])
        p = float(r["close"])
        hfq = float(r["hfq_close"])
        sh = shares_by_date.get(d)
        fx_t = float(fx_by_date.get(d, 1.0)) if fx_by_date else 1.0
        fin = compute_ttm_financials(fin_records, d)
        np_v = fin["ttm_np"] if fin else None
        eps = (np_v / sh) if (np_v is not None and sh) else None
        pe = (p / (eps * fx_t)) if (eps is not None and eps > 0) else None

        item: dict[str, Any] = {
            "year": yr,
            "date": d,
            "close": round(p, 3 if p < 20 else 2),
            "hfq": round(hfq, 2),
            "ttm_np_yi": round(np_v / 1e8, 2) if np_v is not None else None,
            "shares_yi": round(sh / 1e8, 2) if sh else None,
            "eps": round(eps, 4) if eps is not None else None,
            "pe": round(pe, 2) if pe is not None else None,
            "fx": round(fx_t, 4) if fx_by_date else None,
            "tr_pct": None,
            "np_pct": None,
            "share_chg_pct": None,
            "pe_pct": None,
            "fx_pct": None,
            "div_pct": None,
        }
        if prev_item is not None and sh and prev_item["shares_yi"]:
            s_fac = compute_split_factor(actions, prev_item["date"], d)
            m_tr = hfq / prev_item["hfq"]
            m_p = p / prev_item["close"]
            m_div = m_tr / (m_p * s_fac)
            sh_prev = shares_by_date.get(prev_item["date"])
            m_sh = (sh_prev * s_fac) / sh if sh_prev else None
            item["tr_pct"] = round((m_tr - 1) * 100, 1)
            item["div_pct"] = round((m_div - 1) * 100, 1)
            if m_sh is not None:
                item["share_chg_pct"] = round((m_sh - 1) * 100, 1)
            if (
                np_v is not None
                and prev_item["ttm_np_yi"] is not None
                and np_v > 0
                and prev_item["ttm_np_yi"] > 0
            ):
                item["np_pct"] = round(
                    ((np_v / 1e8) / prev_item["ttm_np_yi"] - 1) * 100, 1
                )
            if pe and prev_item["pe"]:
                item["pe_pct"] = round((pe / prev_item["pe"] - 1) * 100, 1)
            if fx_by_date and prev_item.get("fx"):
                item["fx_pct"] = round((fx_t / prev_item["fx"] - 1) * 100, 1)

        rows.append(item)
        prev_item = item
    return rows


# =============================================================================
# 港股数据采集与严格几何复利后复权引擎
# =============================================================================


def _round_opt(v: float | None, digits: int = 2) -> float | None:
    return round(v, digits) if v is not None else None


def _fetch_hk_fx_rates() -> dict[str, float]:
    """通过新浪外汇获取实时港币/美元兑人民币汇率，失败兜底近似值。"""
    rates = {"hkd_to_cny": 0.90, "usd_to_cny": 7.05}
    try:
        r = requests.get(
            "https://hq.sinajs.cn/list=fx_shkdcny,fx_susdcny",
            headers={
                "Referer": "https://finance.sina.com.cn",
                "User-Agent": "Mozilla/5.0",
            },
            timeout=10,
        )
        for line in r.text.splitlines():
            if "fx_shkdcny=" in line:
                parts = line.split('"')[1].split(",")
                if len(parts) > 1 and float(parts[1]) > 0.5:
                    rates["hkd_to_cny"] = float(parts[1])
            elif "fx_susdcny=" in line:
                parts = line.split('"')[1].split(",")
                if len(parts) > 1 and float(parts[1]) > 4.0:
                    rates["usd_to_cny"] = float(parts[1])
    except Exception:
        pass
    return rates


def _fetch_sina_fx_daily(symbol: str) -> list[tuple[str, float]]:
    """从新浪外汇拉取日频历史收盘汇率 [(YYYY-MM-DD, close), ...]。"""
    try:
        r = requests.get(
            f"https://vip.stock.finance.sina.com.cn/forex/api/jsonp.php/var%20x=/NewForexService.getDayKLine?symbol={symbol}",
            headers={
                "Referer": "https://finance.sina.com.cn/",
                "User-Agent": "Mozilla/5.0",
            },
            timeout=15,
        )
        m = re.search(r'"([^"]+)"', r.text)
        if not m:
            return []
        out: list[tuple[str, float]] = []
        for seg in m.group(1).split("|"):
            parts = seg.split(",")
            if len(parts) < 5:
                continue
            dt = parts[0].strip()[:10]
            cl = _safe_float(parts[4])
            if dt and cl and cl > 0:
                out.append((dt, cl))
        out.sort(key=lambda x: x[0])
        return out
    except Exception:
        return []


def _fetch_hk_fx_history(
    report_currency: str,
    dates: list[str],
    rt_fx: dict[str, float],
) -> dict[str, float] | None:
    """构建港股跨币种点时历史汇率映射 date -> (HKD per 1 report_currency)。

    - report_currency == "HKD" 时返回 None（单币种无需换算）。
    - report_currency == "CNY" 时：2014-11-07 起直接用 fx_shkdcny (1 / HKDCNY)，
      更早年份用 fx_susdhkd / fx_susdcny 交叉汇率精准拼接（覆盖至 1994 年）。
    - report_currency == "USD" 时：直接用 fx_susdhkd（覆盖至 1990 年）。
    - 最新交易日若晚于最新日线，自动衔接实时汇率 rt_fx；接口异常时优雅降级为实时汇率。
    """
    if report_currency == "HKD" or not dates:
        return None

    hkd_to_cny_rt = max(rt_fx.get("hkd_to_cny", 0.90), 0.5)
    usd_to_cny_rt = max(rt_fx.get("usd_to_cny", 7.05), 4.0)
    fallback_rate = (
        (1.0 / hkd_to_cny_rt)
        if report_currency == "CNY"
        else (usd_to_cny_rt / hkd_to_cny_rt)
    )

    series: list[tuple[str, float]] = []
    if report_currency == "CNY":
        hkdcny = _fetch_sina_fx_daily("fx_shkdcny")
        usdcny = _fetch_sina_fx_daily("fx_susdcny")
        usdhkd = _fetch_sina_fx_daily("fx_susdhkd")
        first_direct = hkdcny[0][0] if hkdcny else "9999-12-31"
        by_d: dict[str, float] = {}
        if usdcny:
            uh_dates = [x[0] for x in usdhkd]
            for d, uc in usdcny:
                if d >= first_direct:
                    continue
                if uh_dates:
                    idx = bisect_right(uh_dates, d)
                    uh_v = usdhkd[idx - 1][1] if idx > 0 else usdhkd[0][1]
                else:
                    uh_v = 7.78
                if uc > 0:
                    by_d[d] = uh_v / uc
        for d, hc in hkdcny:
            if hc > 0:
                by_d[d] = 1.0 / hc
        series = sorted(by_d.items())
    elif report_currency == "USD":
        series = _fetch_sina_fx_daily("fx_susdhkd")

    if not series:
        return {d: fallback_rate for d in dates}

    fx_dates = [x[0] for x in series]
    last_fx_date = fx_dates[-1]
    out: dict[str, float] = {}
    for d in dates:
        if d > last_fx_date:
            out[d] = fallback_rate
            continue
        idx = bisect_right(fx_dates, d)
        out[d] = series[idx - 1][1] if idx > 0 else series[0][1]
    return out


def _fetch_hk_realtime(code5: str) -> dict[str, Any]:
    """通过腾讯行情接口获取港股实时价格、名称与总市值（港元）。"""
    out: dict[str, Any] = {}
    try:
        r = requests.get(
            f"https://qt.gtimg.cn/q=r_hk{code5}",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=10,
        )
        r.encoding = "gbk"
        m = re.search(r'"([^"]+)"', r.text)
        if not m:
            return out
        f = m.group(1).split("~")
        if len(f) < 46:
            return out
        name = f[1].strip()
        px = _safe_float(f[3])
        op = _safe_float(f[5])
        hi = _safe_float(f[33])
        lo = _safe_float(f[34])
        mv_yi = _safe_float(f[45]) or _safe_float(f[44])
        date_str = f[30][:10].replace("/", "-") if len(f) > 30 and f[30] else ""
        if name:
            out["name"] = name
        if px and px > 0:
            out["price"] = px
            out["open"] = op or px
            out["high"] = hi or px
            out["low"] = lo or px
        if mv_yi and mv_yi > 0:
            out["mv_hkd"] = mv_yi * 1e8
            if px and px > 0:
                out["total_shares"] = round(mv_yi * 1e8 / px)
        if date_str:
            out["date"] = date_str
    except Exception:
        pass
    return out


def _parse_hk_dividend_plan(
    plan: str, hkd_to_cny: float, usd_to_cny: float
) -> tuple[float, float]:
    """解析港股分红拆股方案，返回 (每股港币现金派息, split_ratio)。"""
    text = str(plan or "")
    cash_hkd = 0.0
    split_ratio = 0.0

    # 优先匹配括号内已换算好的港币金额，例如 "每股派人民币0.154元(相当于港币0.177元)" 或 "(相当于每股派18.13港元)"
    m_eq = re.search(
        r"(?:相当于|折合)(?:每股派)?(?:港[币元])?\s*([0-9]+(?:\.[0-9]+)?)\s*(?:元|港[币元])",
        text,
    )
    if m_eq:
        cash_hkd = float(m_eq.group(1))
    else:
        m_hk = re.search(
            r"派(?:发)?(?:特别)?(?:股息|现金)?\s*港[币元]\s*([0-9]+(?:\.[0-9]+)?)", text
        )
        m_rmb = re.search(
            r"派(?:发)?(?:特别)?(?:股息|现金)?\s*人民币\s*([0-9]+(?:\.[0-9]+)?)", text
        )
        m_usd = re.search(
            r"派(?:发)?(?:特别)?(?:股息|现金)?\s*美元\s*([0-9]+(?:\.[0-9]+)?)", text
        )
        if m_hk:
            cash_hkd = float(m_hk.group(1))
        elif m_rmb:
            cash_hkd = float(m_rmb.group(1)) / max(hkd_to_cny, 0.5)
        elif m_usd:
            cash_hkd = float(m_usd.group(1)) * (usd_to_cny / max(hkd_to_cny, 0.5))

    # 拆股 / 合股 / 送红股（支持 "1拆5"、"每1股拆分成5股"、"每10股合并为1股"、"10送2"）
    m_sp_full = re.search(
        r"每\s*([0-9]+(?:\.[0-9]+)?)\s*股拆(?:分)?(?:成|为)\s*([0-9]+(?:\.[0-9]+)?)\s*股",
        text,
    )
    m_mg_full = re.search(
        r"每\s*([0-9]+(?:\.[0-9]+)?)\s*股合(?:并)?(?:成|为)\s*([0-9]+(?:\.[0-9]+)?)\s*股",
        text,
    )
    m_split = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*拆\s*([0-9]+(?:\.[0-9]+)?)", text)
    if m_sp_full:
        a, b = float(m_sp_full.group(1)), float(m_sp_full.group(2))
        if a > 0 and b > 0:
            split_ratio = b / a - 1.0
    elif m_mg_full:
        a, b = float(m_mg_full.group(1)), float(m_mg_full.group(2))
        if a > 0 and b > 0:
            split_ratio = b / a - 1.0
    elif m_split:
        a, b = float(m_split.group(1)), float(m_split.group(2))
        if a > 0 and b > 0:
            split_ratio = b / a - 1.0
    else:
        m_bonus = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*送\s*([0-9]+(?:\.[0-9]+)?)", text)
        if m_bonus:
            base, add = float(m_bonus.group(1)), float(m_bonus.group(2))
            if base > 0 and add > 0:
                split_ratio = add / base
    return cash_hkd, split_ratio


def _fetch_hk_corporate_actions(
    code5: str, fx_rates: dict[str, float]
) -> list[CorporateAction]:
    """拉取港股历年分红、特别息与拆股/送红股事件。"""
    secucode = f"{code5}.HK"
    rows: list[dict[str, Any]] = []
    try:
        for page in range(1, 5):
            r = requests.get(
                "https://datacenter.eastmoney.com/securities/api/data/v1/get",
                params={
                    "reportName": "RPT_HKF10_INFO_DIVIDEND",
                    "columns": "EX_DIVIDEND_DATE,ASSIGN_PERIOD,PLAN_EXPLAIN,DIVIDEND_DATE,IS_DIVIDEND",
                    "filter": f'(SECUCODE="{secucode}")',
                    "pageSize": "100",
                    "pageNumber": str(page),
                    "sortColumns": "EX_DIVIDEND_DATE",
                    "sortTypes": "-1",
                },
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=15,
            )
            res = r.json().get("result") or {}
            data = res.get("data") or []
            rows.extend(data)
            if len(data) < 100 or page >= (res.get("pages") or 1):
                break
    except Exception:
        return []

    hkd_cny = fx_rates.get("hkd_to_cny", 0.90)
    usd_cny = fx_rates.get("usd_to_cny", 7.05)
    out: list[CorporateAction] = []
    for row in rows:
        ex_raw = row.get("EX_DIVIDEND_DATE")
        if not ex_raw:
            continue
        ex_date = str(ex_raw)[:10]
        plan = str(row.get("PLAN_EXPLAIN") or "").strip()
        period = str(row.get("ASSIGN_PERIOD") or "").strip()
        cash_hkd, split_r = _parse_hk_dividend_plan(plan, hkd_cny, usd_cny)
        if cash_hkd <= 0 and abs(split_r) < 1e-6:
            continue
        out.append(
            CorporateAction(
                ex_date=ex_date,
                report_date=period or ex_date,
                split_ratio=split_r,
                dps_pretax=cash_hkd,
                total_shares_pre=None,
                profile=f"{period} {plan}".strip(),
            )
        )
    out.sort(key=lambda x: x.ex_date)
    return out


def build_hk_geometric_hfq(
    df_raw: pd.DataFrame, actions: list[CorporateAction]
) -> pd.DataFrame:
    """基于港股不复权日线与精确除权派息/拆股事件，构建严格几何复利后复权序列。

    腾讯港股内置 hfqday 采用加法复权，会严重低估高息股的复利再投收益；
    此处按标准几何再投公式在每个除权日累乘：
        mult_t = (1 + split_t) * P_{t-1} / max(P_{t-1} - cash_t, P_{t-1} * 0.05)
    """
    df = df_raw.sort_values("date").reset_index(drop=True).copy()
    if df.empty:
        df["hfq_close"] = []
        return df

    # 按除权日合并同日多笔派息/拆股（如末期息 + 特别息）
    by_ex: dict[str, tuple[float, float]] = {}
    for act in actions:
        prev_c, prev_s = by_ex.get(act.ex_date, (0.0, 1.0))
        by_ex[act.ex_date] = (
            prev_c + max(0.0, act.dps_pretax),
            prev_s * (1.0 + max(0.0, act.split_ratio)),
        )

    dates = list(df["date"])
    closes = [float(x) for x in df["close"]]
    # 将落在非交易日的除权日映射到其后首个交易日
    ex_on_idx: dict[int, tuple[float, float]] = {}
    import bisect

    for ex_d, (cash_v, s_mult) in sorted(by_ex.items()):
        idx = bisect.bisect_left(dates, ex_d)
        if 0 < idx < len(dates):
            pc, ps = ex_on_idx.get(idx, (0.0, 1.0))
            ex_on_idx[idx] = (pc + cash_v, ps * s_mult)

    cum_mult = 1.0
    hfq_vals: list[float] = []
    for i, c in enumerate(closes):
        if i in ex_on_idx:
            cash_v, s_mult = ex_on_idx[i]
            p_prev = closes[i - 1]
            if p_prev > 0:
                eff_denom = max(p_prev - cash_v, p_prev * 0.05)
                cum_mult *= s_mult * (p_prev / eff_denom)
        hfq_vals.append(round(c * cum_mult, 4))

    df["hfq_close"] = hfq_vals
    return df


def _fetch_hk_price_df(code5: str, actions: list[CorporateAction]) -> pd.DataFrame:
    """从腾讯财经按 2 年分段拉取港股全历史不复权日线，并计算严格几何后复权价。"""
    sess = requests.Session()
    sess.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Referer": "https://gu.qq.com/",
        }
    )
    kline_urls = [
        "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get",
        "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
    ]
    cur_yr = datetime.now().year
    by_date: dict[str, tuple[float, float, float, float, float]] = {}
    kline_splits: dict[str, tuple[float, str]] = {}

    for yr in range(2000, cur_yr + 1, 2):
        end_yr = min(yr + 1, cur_yr)
        bars: list[Any] = []
        for k_url in kline_urls:
            try:
                r = sess.get(
                    k_url,
                    params={"param": f"hk{code5},day,{yr}-01-01,{end_yr}-12-31,640,"},
                    timeout=15,
                )
                if r.status_code != 200:
                    continue
                d = (r.json().get("data") or {}).get(f"hk{code5}") or {}
                bars = d.get("day") or []
                if bars:
                    break
            except Exception:
                continue
        for row in bars:
            if len(row) < 6:
                continue
            dt = str(row[0])[:10]
            op, cl, hi, lo = (
                float(row[1]),
                float(row[2]),
                float(row[3]),
                float(row[4]),
            )
            vol = float(row[5]) if row[5] not in (None, "") else 0.0
            if cl > 0:
                by_date[dt] = (op, hi, lo, cl, vol)
            if len(row) > 6 and isinstance(row[6], dict):
                hgcg = str(row[6].get("hgcgContent") or "").strip()
                if hgcg:
                    _, sp_r = _parse_hk_dividend_plan(hgcg, 0.9, 7.0)
                    if abs(sp_r) > 1e-6:
                        kline_splits[dt] = (sp_r, hgcg)

    if not by_date:
        return pd.DataFrame()

    # 将腾讯日线自带的拆合股事件合并进 actions（东财分红表不含纯拆合股）
    existing_split_dates = {a.ex_date for a in actions if abs(a.split_ratio) > 1e-6}
    for ex_d, (sp_r, txt) in sorted(kline_splits.items()):
        if ex_d not in existing_split_dates:
            actions.append(
                CorporateAction(
                    report_date=ex_d,
                    ex_date=ex_d,
                    dps_pretax=0.0,
                    split_ratio=sp_r,
                    total_shares_pre=None,
                    profile=txt,
                )
            )
    actions.sort(key=lambda a: a.ex_date)

    rows = [
        {
            "date": d,
            "open": v[0],
            "high": v[1],
            "low": v[2],
            "close": v[3],
            "volume": v[4],
        }
        for d, v in sorted(by_date.items())
    ]
    df_raw = pd.DataFrame(rows)
    return build_hk_geometric_hfq(df_raw, actions)


def _fetch_hk_financials_bundle(
    code5: str,
    actions: list[CorporateAction],
    last_price_hkd: float,
    latest_shares: float | None,
    latest_mv_hkd: float | None,
    fx_rates: dict[str, float],
) -> tuple[
    list[FinancialRecord],
    list[ShareChangeEvent],
    dict[str, Any],
    str,
    float,
]:
    """拉取港股全历史财报主指标与年报 CapEx，自动识别财报币种并统一折算为港元口径。"""
    secucode = f"{code5}.HK"
    sess = requests.Session()
    sess.headers.update({"User-Agent": "Mozilla/5.0"})

    mi_rows: list[dict[str, Any]] = []
    for page in range(1, 5):
        r = sess.get(
            "https://datacenter.eastmoney.com/securities/api/data/v1/get",
            params={
                "reportName": "RPT_HKF10_FN_MAININDICATOR",
                "columns": (
                    "REPORT_DATE,DATE_TYPE_CODE,REPORT_TYPE,OPERATE_INCOME,HOLDER_PROFIT,"
                    "BASIC_EPS,TOTAL_PARENT_EQUITY,BPS,GROSS_PROFIT_RATIO,NET_PROFIT_RATIO,"
                    "NETCASH_OPERATE,NETCASH_INVEST,END_CASH,DEBT_ASSET_RATIO,ROE_YEARLY,"
                    "PE_TTM,PB_TTM,DPS_HKD,ISSUED_COMMON_SHARES,TOTAL_MARKET_CAP,FISCAL_YEAR"
                ),
                "filter": f'(SECUCODE="{secucode}")',
                "pageSize": "50",
                "pageNumber": str(page),
                "sortColumns": "REPORT_DATE",
                "sortTypes": "-1",
            },
            timeout=15,
        )
        res = r.json().get("result") or {}
        data = res.get("data") or []
        mi_rows.extend(data)
        if len(data) < 50 or page >= (res.get("pages") or 1):
            break

    if not mi_rows:
        return [], [], {}, "HKD", 1.0

    # 若东财港股主指标存在缺失年报营收/归母净利/EPS（如腾讯 2007/2008/2011），自动从年报利润表回填
    missing_annual_rds = {
        str(r.get("REPORT_DATE") or "")[:10]
        for r in mi_rows
        if str(r.get("DATE_TYPE_CODE")) == "001"
        and (
            r.get("HOLDER_PROFIT") is None
            or r.get("OPERATE_INCOME") is None
            or r.get("BASIC_EPS") is None
        )
    }
    if missing_annual_rds:
        try:
            inc_by_rd: dict[str, dict[str, float]] = {}
            for page in range(1, 8):
                r_inc = sess.get(
                    "https://datacenter.eastmoney.com/securities/api/data/v1/get",
                    params={
                        "reportName": "RPT_HKF10_FN_INCOME_PC",
                        "columns": "REPORT_DATE,DATE_TYPE_CODE,STD_ITEM_NAME,AMOUNT",
                        "filter": f'(SECUCODE="{secucode}")(DATE_TYPE_CODE="001")',
                        "pageSize": "500",
                        "pageNumber": str(page),
                        "sortColumns": "REPORT_DATE",
                        "sortTypes": "-1",
                    },
                    timeout=15,
                )
                res_inc = r_inc.json().get("result") or {}
                data_inc = res_inc.get("data") or []
                for irow in data_inc:
                    rd = str(irow.get("REPORT_DATE") or "")[:10]
                    if rd not in missing_annual_rds:
                        continue
                    nm = str(irow.get("STD_ITEM_NAME") or "")
                    amt = _safe_float(irow.get("AMOUNT"))
                    if nm and amt is not None:
                        inc_by_rd.setdefault(rd, {})[nm] = amt
                if len(data_inc) < 500 or page >= (res_inc.get("pages") or 1):
                    break
            for row in mi_rows:
                if str(row.get("DATE_TYPE_CODE")) != "001":
                    continue
                rd = str(row.get("REPORT_DATE") or "")[:10]
                items = inc_by_rd.get(rd)
                if not items:
                    continue
                if row.get("OPERATE_INCOME") is None:
                    for key in ("营运收入", "营业额", "营业总收入", "收入总额"):
                        if key in items:
                            row["OPERATE_INCOME"] = items[key]
                            break
                if row.get("HOLDER_PROFIT") is None:
                    for key in (
                        "股东应占溢利",
                        "本公司拥有人应占溢利",
                        "归属于母公司股东的净利润",
                    ):
                        if key in items:
                            row["HOLDER_PROFIT"] = items[key]
                            break
                if row.get("BASIC_EPS") is None:
                    for key in ("每股基本盈利", "基本每股收益"):
                        if key in items:
                            row["BASIC_EPS"] = items[key]
                            break
        except Exception:
            pass

    # 拉取年报精准 CapEx（购建固定资产）
    capex_by_date: dict[str, float] = {}
    try:
        r_cf = sess.get(
            "https://datacenter.eastmoney.com/securities/api/data/v1/get",
            params={
                "reportName": "RPT_HKF10_FN_CASHFLOW_PC",
                "columns": "REPORT_DATE,DATE_TYPE_CODE,STD_ITEM_NAME,AMOUNT",
                "filter": f'(SECUCODE="{secucode}")(DATE_TYPE_CODE="001")',
                "pageSize": "500",
                "sortColumns": "REPORT_DATE",
                "sortTypes": "-1",
            },
            timeout=15,
        )
        for row in (r_cf.json().get("result") or {}).get("data") or []:
            nm = str(row.get("STD_ITEM_NAME") or "")
            if nm in ("购建固定资产", "购买物业、厂房及设备", "购置物业、厂房及设备"):
                rd = str(row.get("REPORT_DATE") or "")[:10]
                amt = _safe_float(row.get("AMOUNT"))
                if rd and amt is not None:
                    capex_by_date[rd] = abs(amt)
    except Exception:
        pass

    # 自动识别财报原币种 -> 统一换算为港元 HKD
    hkd_to_cny = fx_rates.get("hkd_to_cny", 0.90)
    usd_to_cny = fx_rates.get("usd_to_cny", 7.05)
    cny_to_hkd = 1.0 / max(hkd_to_cny, 0.5)
    usd_to_hkd = usd_to_cny / max(hkd_to_cny, 0.5)

    # 先构建未换算的临时 FinancialRecord 计算原始 TTM 净利，与东财 PE_TTM 交叉比对识别币种
    raw_recs: list[FinancialRecord] = []
    for row in mi_rows:
        rd = str(row.get("REPORT_DATE") or "")[:10]
        if not rd:
            continue
        raw_recs.append(
            FinancialRecord(
                report_date=rd,
                notice_date=_default_notice_date(rd),
                revenue=_safe_float(row.get("OPERATE_INCOME")),
                net_profit=_safe_float(row.get("HOLDER_PROFIT")),
                basic_eps=_safe_float(row.get("BASIC_EPS")),
                bps=_safe_float(row.get("BPS")),
                parent_equity=_safe_float(row.get("TOTAL_PARENT_EQUITY")),
            )
        )
    latest_mi = mi_rows[0]
    raw_ttm = compute_ttm_financials(raw_recs, "2099-12-31")
    pe_em = _safe_float(latest_mi.get("PE_TTM"))
    mv_hkd_ref = latest_mv_hkd or _safe_float(latest_mi.get("TOTAL_MARKET_CAP"))

    report_currency = "HKD"
    scale_to_hkd = 1.0
    if (
        raw_ttm
        and raw_ttm.get("ttm_np")
        and raw_ttm["ttm_np"] > 0
        and pe_em
        and pe_em > 0
        and mv_hkd_ref
        and mv_hkd_ref > 0
    ):
        raw_pe = mv_hkd_ref / raw_ttm["ttm_np"]
        scale_est = raw_pe / pe_em
        if 1.04 <= scale_est <= 1.38:
            report_currency = "CNY"
            scale_to_hkd = cny_to_hkd
        elif 6.2 <= scale_est <= 9.2:
            report_currency = "USD"
            scale_to_hkd = usd_to_hkd
    else:
        # 兜底看分红公告是否以人民币计价
        if any("人民币" in a.profile for a in actions[-5:]):
            report_currency = "CNY"
            scale_to_hkd = cny_to_hkd

    # 保留财报原币种 FinancialRecord（避免静态汇率扭曲历史 PE/PB 与利润；估值时按点时历史汇率折算）
    fin_records = sorted(raw_recs, key=lambda x: x.report_date)

    # 通过各期财报 HOLDER_PROFIT / BASIC_EPS 还原真实历史总股本变动（剔除静态填充污染）
    ref_sh = latest_shares or _safe_float(latest_mi.get("ISSUED_COMMON_SHARES"))
    capital_changes: list[ShareChangeEvent] = []
    split_dates_sorted = sorted(
        [
            (a.ex_date, 1.0 + a.split_ratio)
            for a in actions
            if abs(a.split_ratio) > 1e-6 and (1.0 + a.split_ratio) > 0
        ]
    )
    annual_mi = [r for r in mi_rows if str(r.get("DATE_TYPE_CODE")) == "001"]
    valid_mi = [
        r
        for r in mi_rows
        if str(r.get("DATE_TYPE_CODE")) in ("001", "002", "003", "004")
    ]
    for row in sorted(valid_mi, key=lambda x: str(x.get("REPORT_DATE") or "")):
        rd = str(row.get("REPORT_DATE") or "")[:10]
        dtc = str(row.get("DATE_TYPE_CODE") or "")
        hp = _safe_float(row.get("HOLDER_PROFIT"))
        eps = _safe_float(row.get("BASIC_EPS"))
        min_eps = 0.005 if dtc == "001" else 0.05
        if not (hp and eps and abs(eps) >= min_eps):
            continue
        sh_impl = hp / eps
        if sh_impl <= 0:
            continue
        # 若之后存在拆合股且隐含股本更接近拆合股后当前股本，说明东财已追溯重述 EPS，需除回未来拆合股倍数
        fut_split = 1.0
        for ex_d, sm in split_dates_sorted:
            if ex_d > rd:
                fut_split *= sm
        if ref_sh and abs(fut_split - 1.0) > 0.05:
            if abs(math.log(sh_impl / ref_sh)) < abs(
                math.log((sh_impl * fut_split) / ref_sh)
            ):
                sh_impl = sh_impl / fut_split
        if ref_sh and not (
            0.05 * ref_sh / max(fut_split, 1.0)
            <= sh_impl
            <= 5.0 * ref_sh / min(fut_split, 1.0)
        ):
            continue
        capital_changes.append(
            ShareChangeEvent(
                date=rd, total_shares=round(sh_impl), reason="财报EPS推算股本"
            )
        )

    # 汇总 10 年年报（+最新一期非年报）供财务图表与三表展示（严格保留财报原币种口径）
    by_rd: dict[str, dict[str, Any]] = {}
    for row in mi_rows:
        rd = str(row.get("REPORT_DATE") or "")[:10]
        if rd:
            by_rd[rd] = row

    def _to_yi_orig(v: Any) -> float | None:
        fv = _safe_float(v)
        return round(fv / 1e8, 2) if fv is not None else None

    annual_list: list[dict[str, Any]] = []
    ann_sorted = sorted(annual_mi, key=lambda x: str(x.get("REPORT_DATE") or ""))[-10:]
    for row in ann_sorted:
        rd = str(row.get("REPORT_DATE") or "")[:10]
        ocf_v = _safe_float(row.get("NETCASH_OPERATE"))
        cap_v = capex_by_date.get(rd)
        if cap_v is None:
            inv_v = _safe_float(row.get("NETCASH_INVEST"))
            cap_v = abs(inv_v) if (inv_v is not None and inv_v < 0) else None
        fcf_v = (ocf_v - cap_v) if (ocf_v is not None and cap_v is not None) else None
        annual_list.append(
            {
                "report_date": rd,
                "label": rd[:4],
                "is_annual": True,
                "rev_yi": _to_yi_orig(row.get("OPERATE_INCOME")),
                "np_yi": _to_yi_orig(row.get("HOLDER_PROFIT")),
                "gpm": _round_opt(_safe_float(row.get("GROSS_PROFIT_RATIO")), 2),
                "npm": _round_opt(_safe_float(row.get("NET_PROFIT_RATIO")), 2),
                "ocf_yi": _to_yi_orig(ocf_v),
                "capex_yi": _to_yi_orig(cap_v),
                "fcf_yi": _to_yi_orig(fcf_v),
                "cash_yi": _to_yi_orig(row.get("END_CASH")),
                "debt_ratio": _round_opt(_safe_float(row.get("DEBT_ASSET_RATIO")), 1),
                "roe": _round_opt(_safe_float(row.get("ROE_YEARLY")), 2),
                "bps": _round_opt(_safe_float(row.get("BPS")), 3),
            }
        )

    # 追加最新一期中报/三季报
    lat_rd = str(latest_mi.get("REPORT_DATE") or "")[:10]
    lat_code = str(latest_mi.get("DATE_TYPE_CODE") or "")
    if lat_rd and lat_code != "001":
        lbl_map = {"002": "H1", "003": "Q1", "004": "Q3"}
        ocf_v = _safe_float(latest_mi.get("NETCASH_OPERATE"))
        inv_v = _safe_float(latest_mi.get("NETCASH_INVEST"))
        cap_v = abs(inv_v) if (inv_v is not None and inv_v < 0) else None
        fcf_v = (ocf_v - cap_v) if (ocf_v is not None and cap_v is not None) else None
        annual_list.append(
            {
                "report_date": lat_rd,
                "label": f"{lat_rd[:4]}{lbl_map.get(lat_code, '期')}",
                "is_annual": False,
                "rev_yi": _to_yi_orig(latest_mi.get("OPERATE_INCOME")),
                "np_yi": _to_yi_orig(latest_mi.get("HOLDER_PROFIT")),
                "gpm": _round_opt(_safe_float(latest_mi.get("GROSS_PROFIT_RATIO")), 2),
                "npm": _round_opt(_safe_float(latest_mi.get("NET_PROFIT_RATIO")), 2),
                "ocf_yi": _to_yi_orig(ocf_v),
                "capex_yi": _to_yi_orig(cap_v),
                "fcf_yi": _to_yi_orig(fcf_v),
                "cash_yi": _to_yi_orig(latest_mi.get("END_CASH")),
                "debt_ratio": _round_opt(
                    _safe_float(latest_mi.get("DEBT_ASSET_RATIO")), 1
                ),
                "roe": _round_opt(_safe_float(latest_mi.get("ROE_YEARLY")), 2),
                "bps": _round_opt(_safe_float(latest_mi.get("BPS")), 3),
            }
        )

    # 单期图：判断该港股是季报制还是半年报制
    recent_codes = {str(r.get("DATE_TYPE_CODE")) for r in mi_rows[:8]}
    has_quarters = bool(recent_codes & {"003", "004"})
    qtr_list: list[dict[str, Any]] = []
    period_mode = "quarter" if has_quarters else "half"

    if not has_quarters:
        # 半年报制：拆出近 8 个单半年度（H1 = 中报，H2 = 年报 - 中报）
        half_periods: list[dict[str, Any]] = []
        valid_rds = sorted([rd for rd in by_rd if rd.endswith(("-06-30", "-12-31"))])
        for rd in valid_rds[-12:]:
            row = by_rd[rd]
            yr = rd[:4]
            rev_c = _safe_float(row.get("OPERATE_INCOME"))
            np_c = _safe_float(row.get("HOLDER_PROFIT"))
            gp_ratio = _safe_float(row.get("GROSS_PROFIT_RATIO"))
            if rd.endswith("-06-30"):
                rev_s, np_s, lbl = rev_c, np_c, f"{yr}H1"
                gpm_s = gp_ratio
            else:
                h1 = by_rd.get(f"{yr}-06-30")
                if not h1:
                    continue
                rev_h1 = _safe_float(h1.get("OPERATE_INCOME"))
                np_h1 = _safe_float(h1.get("HOLDER_PROFIT"))
                rev_s = (
                    (rev_c - rev_h1)
                    if (rev_c is not None and rev_h1 is not None)
                    else None
                )
                np_s = (
                    (np_c - np_h1) if (np_c is not None and np_h1 is not None) else None
                )
                lbl = f"{yr}H2"
                gpm_s = gp_ratio
                # 精确推算 H2 毛利率
                gpm_h1 = _safe_float(h1.get("GROSS_PROFIT_RATIO"))
                if (
                    rev_c
                    and rev_h1
                    and rev_s
                    and rev_s > 0
                    and gp_ratio is not None
                    and gpm_h1 is not None
                ):
                    gpm_s = (rev_c * gp_ratio - rev_h1 * gpm_h1) / rev_s
            npm_s = (
                (np_s / rev_s * 100.0)
                if (np_s is not None and rev_s and rev_s > 0)
                else None
            )
            half_periods.append(
                {
                    "report_date": rd,
                    "label": lbl,
                    "rev_raw": rev_s,
                    "np_raw": np_s,
                    "rev_yi": _to_yi_orig(rev_s),
                    "np_yi": _to_yi_orig(np_s),
                    "gpm": _round_opt(gpm_s, 2),
                    "npm": _round_opt(npm_s, 2),
                }
            )
        by_lbl = {x["label"]: x for x in half_periods}
        for item in half_periods[-8:]:
            yr_i = int(item["label"][:4])
            prev_same = by_lbl.get(f"{yr_i - 1}{item['label'][4:]}")
            rev_yoy = (
                round((item["rev_raw"] / prev_same["rev_raw"] - 1) * 100, 1)
                if (
                    prev_same
                    and item["rev_raw"] is not None
                    and prev_same["rev_raw"]
                    and prev_same["rev_raw"] > 0
                )
                else None
            )
            np_yoy = (
                round((item["np_raw"] / prev_same["np_raw"] - 1) * 100, 1)
                if (
                    prev_same
                    and item["np_raw"] is not None
                    and prev_same["np_raw"]
                    and prev_same["np_raw"] > 0
                )
                else None
            )
            qtr_list.append(
                {
                    "report_date": item["report_date"],
                    "label": item["label"],
                    "rev_yi": item["rev_yi"],
                    "np_yi": item["np_yi"],
                    "gpm": item["gpm"],
                    "npm": item["npm"],
                    "rev_yoy": rev_yoy,
                    "np_yoy": np_yoy,
                }
            )
    else:
        # 季报制港股（如腾讯）
        q_map = {"03-31": "Q1", "06-30": "Q2", "09-30": "Q3", "12-31": "Q4"}
        prev_q_mmdd = {"06-30": "03-31", "09-30": "06-30", "12-31": "09-30"}
        q_items: list[dict[str, Any]] = []
        for rd in sorted(by_rd.keys())[-14:]:
            mmdd = rd[5:10]
            if mmdd not in q_map:
                continue
            row = by_rd[rd]
            rev_c = _safe_float(row.get("OPERATE_INCOME"))
            np_c = _safe_float(row.get("HOLDER_PROFIT"))
            if mmdd == "03-31":
                rev_s, np_s = rev_c, np_c
            else:
                pr = by_rd.get(f"{rd[:4]}-{prev_q_mmdd[mmdd]}")
                if not pr:
                    continue
                rev_p = _safe_float(pr.get("OPERATE_INCOME"))
                np_p = _safe_float(pr.get("HOLDER_PROFIT"))
                rev_s = (
                    (rev_c - rev_p)
                    if (rev_c is not None and rev_p is not None)
                    else None
                )
                np_s = (
                    (np_c - np_p) if (np_c is not None and np_p is not None) else None
                )
            npm_s = (
                (np_s / rev_s * 100.0)
                if (np_s is not None and rev_s and rev_s > 0)
                else None
            )
            q_items.append(
                {
                    "report_date": rd,
                    "label": f"{rd[:4]}{q_map[mmdd]}",
                    "rev_raw": rev_s,
                    "np_raw": np_s,
                    "rev_yi": _to_yi_orig(rev_s),
                    "np_yi": _to_yi_orig(np_s),
                    "gpm": _round_opt(_safe_float(row.get("GROSS_PROFIT_RATIO")), 2),
                    "npm": _round_opt(npm_s, 2),
                }
            )
        by_lbl = {x["label"]: x for x in q_items}
        for item in q_items[-8:]:
            yr_i = int(item["label"][:4])
            prev_same = by_lbl.get(f"{yr_i - 1}{item['label'][4:]}")
            rev_yoy = (
                round((item["rev_raw"] / prev_same["rev_raw"] - 1) * 100, 1)
                if (
                    prev_same
                    and item["rev_raw"] is not None
                    and prev_same["rev_raw"]
                    and prev_same["rev_raw"] > 0
                )
                else None
            )
            np_yoy = (
                round((item["np_raw"] / prev_same["np_raw"] - 1) * 100, 1)
                if (
                    prev_same
                    and item["np_raw"] is not None
                    and prev_same["np_raw"]
                    and prev_same["np_raw"] > 0
                )
                else None
            )
            qtr_list.append(
                {
                    "report_date": item["report_date"],
                    "label": item["label"],
                    "rev_yi": item["rev_yi"],
                    "np_yi": item["np_yi"],
                    "gpm": item["gpm"],
                    "npm": item["npm"],
                    "rev_yoy": rev_yoy,
                    "np_yoy": np_yoy,
                }
            )

    # TTM OCF / FCF（优先用最新年报或滚动 H1+FY-prevH1）
    ttm_ocf_yi = annual_list[-1]["ocf_yi"] if annual_list else None
    ttm_fcf_yi = annual_list[-1]["fcf_yi"] if annual_list else None
    if annual_list and not annual_list[-1]["is_annual"] and len(annual_list) >= 2:
        lat_y = annual_list[-1]["report_date"][:4]
        lat_mm = annual_list[-1]["report_date"][5:10]
        prev_fy_row = by_rd.get(f"{int(lat_y) - 1}-12-31")
        prev_sm_row = by_rd.get(f"{int(lat_y) - 1}-{lat_mm}")
        cur_row = by_rd.get(annual_list[-1]["report_date"])
        if cur_row and prev_fy_row and prev_sm_row:
            o0 = _safe_float(cur_row.get("NETCASH_OPERATE"))
            o1 = _safe_float(prev_fy_row.get("NETCASH_OPERATE"))
            o2 = _safe_float(prev_sm_row.get("NETCASH_OPERATE"))
            if o0 is not None and o1 is not None and o2 is not None:
                ttm_ocf_raw = o0 + o1 - o2
                ttm_ocf_yi = _to_yi_orig(ttm_ocf_raw)
                prev_cap = capex_by_date.get(f"{int(lat_y) - 1}-12-31")
                if prev_cap is not None:
                    ttm_fcf_yi = _to_yi_orig(ttm_ocf_raw - prev_cap)
    elif annual_list and annual_list[-1]["is_annual"]:
        ttm_ocf_yi = annual_list[-1]["ocf_yi"]
        ttm_fcf_yi = annual_list[-1]["fcf_yi"]

    # 近 12 月现金分红与分红表
    cutoff_12m = (datetime.now() - timedelta(days=370)).strftime("%Y-%m-%d")
    dps_12m = sum(
        a.dps_pretax for a in actions if a.ex_date >= cutoff_12m and a.dps_pretax > 0
    )
    if dps_12m <= 0:
        dps_12m = _safe_float(latest_mi.get("DPS_HKD")) or 0.0
    div_yield_12m = (
        round(dps_12m / last_price_hkd * 100.0, 2)
        if (last_price_hkd > 0 and dps_12m > 0)
        else 0.0
    )
    recent_divs = [
        {
            "report_date": a.report_date,
            "ex_date": a.ex_date,
            "dps": round(a.dps_pretax, 4),
            "profile": a.profile,
            "est_yi": round(a.dps_pretax * ref_sh / 1e8, 2) if ref_sh else None,
        }
        for a in reversed(actions)
        if a.dps_pretax > 0
    ][:8]

    bps_hkd = (
        round(_safe_float(latest_mi.get("BPS")) * scale_to_hkd, 2)
        if _safe_float(latest_mi.get("BPS")) is not None
        else None
    )
    pb_val = (
        round(last_price_hkd / bps_hkd, 2)
        if (bps_hkd and bps_hkd > 0 and last_price_hkd > 0)
        else _round_opt(_safe_float(latest_mi.get("PB_TTM")), 2)
    )

    fin_dict = {
        "latest_bps": bps_hkd,
        "latest_pb": pb_val,
        "latest_roe": _round_opt(_safe_float(latest_mi.get("ROE_YEARLY")), 2),
        "latest_debt_ratio": _round_opt(
            _safe_float(latest_mi.get("DEBT_ASSET_RATIO")), 1
        ),
        "ttm_ocf_yi": ttm_ocf_yi,
        "ttm_fcf_yi": ttm_fcf_yi,
        "dps_12m": round(dps_12m, 3),
        "div_yield_12m": div_yield_12m,
        "recent_dividends": recent_divs,
        "annual": annual_list,
        "quarterly": qtr_list,
        "period_mode": period_mode,
    }
    return fin_records, capital_changes, fin_dict, report_currency, scale_to_hkd


def analyze_stock(
    code: str,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    include_realtime: bool = True,
    include_yearly: bool = False,
    include_financials: bool = False,
    include_series: bool = False,
    hist_db_path: str = DEFAULT_HIST_DB,
    selector_db_path: str = DEFAULT_SELECTOR_DB,
) -> dict[str, Any]:
    """端到端运行个股收益构成 X 光片分析（支持 A 股与港股）。"""
    std_code, market_symbol, market = normalize_stock_code(code)

    if market == "HK":
        fx_rates = _fetch_hk_fx_rates()
        rt = _fetch_hk_realtime(std_code)
        actions = _fetch_hk_corporate_actions(std_code, fx_rates)
        df_price = _fetch_hk_price_df(std_code, actions)
        if df_price.empty:
            raise RuntimeError(f"未能获取到港股 {std_code}.HK 的历史日线")

        stock_name = rt.get("name") or f"{std_code}.HK"
        latest_shares = rt.get("total_shares")
        today_str = datetime.now().strftime("%Y-%m-%d")
        is_realtime_appended = False
        if (
            include_realtime
            and rt.get("price")
            and rt["price"] > 0
            and df_price["date"].iloc[-1] < today_str
            and (end_date is None or end_date >= today_str)
            and datetime.now().weekday() < 5
        ):
            last_r = df_price.iloc[-1]
            hfq_mult = float(last_r["hfq_close"]) / float(last_r["close"])
            px = float(rt["price"])
            new_row = {
                "date": today_str,
                "open": float(rt.get("open") or px),
                "high": float(rt.get("high") or px),
                "low": float(rt.get("low") or px),
                "close": px,
                "volume": 0.0,
                "hfq_close": round(px * hfq_mult, 4),
            }
            df_price = pd.concat([df_price, pd.DataFrame([new_row])], ignore_index=True)
            is_realtime_appended = True

        latest_date = str(df_price["date"].iloc[-1])
        last_price = round(float(df_price["close"].iloc[-1]), 3)
        (
            fin_records,
            capital_changes,
            hk_financials,
            report_currency,
            _scale_to_hkd,
        ) = _fetch_hk_financials_bundle(
            std_code,
            actions,
            last_price,
            latest_shares,
            rt.get("mv_hkd"),
            fx_rates,
        )
        if not fin_records:
            raise RuntimeError(f"未能从东财获取到港股 {std_code}.HK 的历史财务数据")
        db_shares: dict[str, float] = {}
        currency_code = "HKD"
        currency_unit = "港元"
        fx_hkd_to_cny = round(fx_rates.get("hkd_to_cny", 0.90), 4)
        fx_by_date = _fetch_hk_fx_history(
            report_currency, [str(d) for d in df_price["date"]], fx_rates
        )
        code6, sina_symbol = std_code, market_symbol
    else:
        code6, sina_symbol = std_code, market_symbol
        df_raw = sina_daily.fetch_raw(sina_symbol)
        df_hfq = sina_daily.fetch_adjusted(sina_symbol, kind="hfq")
        if df_raw.empty or df_hfq.empty:
            raise RuntimeError(f"未能从新浪获取到 {sina_symbol} 的未复权/后复权日线")

        df_price = df_raw[["date", "open", "high", "low", "close", "volume"]].merge(
            df_hfq[["date", "close"]].rename(columns={"close": "hfq_close"}),
            on="date",
            how="inner",
        )
        df_price["date"] = df_price["date"].astype(str)
        df_price = df_price.sort_values("date").reset_index(drop=True)

        rt = _fetch_em_realtime(code6, sina_symbol)
        stock_name = rt.get("name") or _lookup_local_stock_name(code6) or code6
        latest_shares = rt.get("total_shares")
        today_str = datetime.now().strftime("%Y-%m-%d")

        # 盘中/最新价仅在内存拼接，不写库
        is_realtime_appended = False
        if (
            include_realtime
            and rt.get("price")
            and rt["price"] > 0
            and df_price["date"].iloc[-1] < today_str
            and (end_date is None or end_date >= today_str)
        ):
            weekday = datetime.now().weekday()
            if weekday < 5:
                last_r = df_price.iloc[-1]
                hfq_mult = float(last_r["hfq_close"]) / float(last_r["close"])
                px = float(rt["price"])
                new_row = {
                    "date": today_str,
                    "open": float(rt.get("open") or px),
                    "high": float(rt.get("high") or px),
                    "low": float(rt.get("low") or px),
                    "close": px,
                    "volume": 0.0,
                    "hfq_close": round(px * hfq_mult, 2),
                }
                df_price = pd.concat(
                    [df_price, pd.DataFrame([new_row])], ignore_index=True
                )
                is_realtime_appended = True

        fin_records = _fetch_em_financials(code6)
        if not fin_records:
            raise RuntimeError(f"未能从东财获取到 {code6} 的历史财务数据")
        actions = _fetch_em_corporate_actions(code6)
        capital_changes = _fetch_em_capital_changes(sina_symbol)
        db_shares = _fetch_db_shares(sina_symbol, db_path=hist_db_path)
        latest_date = str(df_price["date"].iloc[-1])
        hk_financials = None
        currency_code = "CNY"
        currency_unit = "元"
        report_currency = "CNY"
        fx_hkd_to_cny = None
        fx_by_date = None
    all_share_dates = sorted(
        set(str(d) for d in df_price["date"]) | {r.report_date for r in fin_records}
    )
    shares_by_date = build_share_series(
        all_share_dates,
        db_shares,
        actions,
        capital_changes,
        latest_shares=latest_shares,
        latest_date=latest_date,
    )
    fin_records = _attach_parent_equity(fin_records, shares_by_date)

    custom_window: WindowDecomp | None = None
    if start_date or end_date:
        s_dt = start_date or str(df_price["date"].iloc[0])
        e_dt = end_date or latest_date
        custom_window = decompose_window(
            f"自定义窗口 ({s_dt} → {e_dt})",
            s_dt,
            e_dt,
            df_price,
            fin_records,
            actions,
            shares_by_date,
            fx_by_date=fx_by_date,
        )

    summary_windows, phase_windows = _build_default_windows(
        df_price, fin_records, shares_by_date, actions, fx_by_date=fx_by_date
    )
    pe_stats = compute_pe_percentiles(
        df_price, fin_records, shares_by_date, fx_by_date=fx_by_date
    )
    pb_stats = compute_pb_percentiles(
        df_price, fin_records, shares_by_date, fx_by_date=fx_by_date
    )

    primary = custom_window or (summary_windows[0] if summary_windows else None)
    recent_5y = next((w for w in summary_windows if w.label.startswith("近5年")), None)
    diagnosis = diagnose_fingerprint(primary, recent_5y, pe_stats)

    # 汇总送转事件与近期股本变动（过滤掉纯解锁等总股本未变的记录）
    split_events = [
        {"ex_date": a.ex_date, "split_ratio": a.split_ratio, "profile": a.profile}
        for a in actions
        if a.split_ratio > 0
    ]
    major_share_changes: list[dict[str, Any]] = []
    prev_sh = None
    for ev in capital_changes:
        if prev_sh is not None and abs(ev.total_shares / prev_sh - 1.0) >= 0.002:
            major_share_changes.append(
                {
                    "date": ev.date,
                    "shares_yi": round(ev.total_shares / 1e8, 3),
                    "delta_pct": round((ev.total_shares / prev_sh - 1.0) * 100, 2),
                    "reason": ev.reason,
                }
            )
        prev_sh = ev.total_shares

    yearly_rows = (
        build_yearly_rows(
            df_price,
            fin_records,
            shares_by_date,
            actions,
            start_year=int(start_date[:4]) if start_date else None,
            fx_by_date=fx_by_date,
        )
        if include_yearly
        else []
    )

    last_row = df_price.iloc[-1]
    last_fin = compute_ttm_financials(fin_records, latest_date)
    last_sh = shares_by_date.get(latest_date)
    last_price = round(float(last_row["close"]), 3 if market == "HK" else 2)

    if include_financials:
        if market == "HK":
            financials = hk_financials
            consensus = None
        else:
            financials = _fetch_em_financial_statements(
                code6, sina_symbol, actions, last_price
            )
            consensus = _fetch_local_consensus(code6, db_path=selector_db_path)
    else:
        financials = None
        consensus = None

    weekly_series = (
        build_weekly_series(
            df_price, fin_records, shares_by_date, fx_by_date=fx_by_date
        )
        if include_series
        else []
    )
    pb_val = rt.get("pb_em")
    if pb_val is None and financials and financials.get("latest_pb") is not None:
        pb_val = financials["latest_pb"]
    if pb_val is None and pb_stats.get("current_pb") is not None:
        pb_val = pb_stats["current_pb"]
    _enrich_annual_pb_equity(
        financials,
        df_price,
        fin_records,
        shares_by_date,
        pb_stats.get("current_pb") or pb_val,
        fx_by_date=fx_by_date,
    )

    is_cross_fx = bool(fx_by_date)
    fx_latest = round(float(fx_by_date.get(latest_date, 1.0)), 4) if fx_by_date else 1.0
    if market == "HK":
        fin_yi_unit = (
            "亿人民币"
            if report_currency == "CNY"
            else ("亿美元" if report_currency == "USD" else "亿港元")
        )
        fin_unit = (
            "元"
            if report_currency == "CNY"
            else ("美元" if report_currency == "USD" else "港元")
        )
    else:
        fin_yi_unit = "亿"
        fin_unit = "元"

    return {
        "meta": {
            "code": code6,
            "market": market,
            "currency": currency_code,
            "currency_unit": currency_unit,
            "report_currency": report_currency,
            "is_cross_fx": is_cross_fx,
            "fx_latest": fx_latest,
            "fx_hkd_to_cny": fx_hkd_to_cny,
            "fin_yi_unit": fin_yi_unit,
            "fin_unit": fin_unit,
            "sina_symbol": sina_symbol,
            "name": stock_name,
            "ipo_date": str(df_price["date"].iloc[0]),
            "asof_date": latest_date,
            "is_realtime_intraday": is_realtime_appended,
            "price": last_price,
            "total_shares_yi": round(last_sh / 1e8, 2) if last_sh else None,
            "total_mv_yi": round(float(last_row["close"]) * last_sh / 1e8, 2)
            if last_sh
            else None,
            "latest_report_date": last_fin["report_date"] if last_fin else None,
            "ttm_rev_yi": round(last_fin["ttm_rev"] / 1e8, 2)
            if (last_fin and last_fin["ttm_rev"] is not None)
            else None,
            "ttm_np_yi": round(last_fin["ttm_np"] / 1e8, 2)
            if (last_fin and last_fin["ttm_np"] is not None)
            else None,
            "parent_equity_yi": pb_stats.get("latest_equity_yi"),
            "pe_ttm": pe_stats.get("current_pe"),
            "pb_em": pb_val,
            "pb_mrq": pb_stats.get("current_pb"),
            "db_shares_used": bool(db_shares),
        },
        "custom_window": asdict(custom_window) if custom_window else None,
        "summary_windows": [asdict(w) for w in summary_windows],
        "phase_windows": [asdict(w) for w in phase_windows],
        "pe_stats": pe_stats,
        "pb_stats": pb_stats,
        "diagnosis": diagnosis,
        "split_events": split_events,
        "recent_share_changes": major_share_changes[-10:],
        "yearly": yearly_rows,
        "financials": financials,
        "consensus": consensus,
        "weekly_series": weekly_series,
    }


def _fmt_mult(v: float | None) -> str:
    return "-" if v is None else f"{v:.2f}x"


def _fmt_cagr(v: float | None) -> str:
    if v is None:
        return "-"
    val = 0.0 if abs(v) < 5e-5 else v
    return f"{val * 100:+.2f}%"


def _fmt_cagr_short(v: float | None) -> str:
    if v is None:
        return "-"
    val = 0.0 if abs(v) < 5e-4 else v
    return f"{val * 100:+.1f}%"


def _fmt_share(v: float | None) -> str:
    if v is None:
        return "-"
    val = 0.0 if abs(v) < 0.05 else v
    return f"{val:+.1f}%"


def _fmt_factor_cell(
    contrib: float | None,
    share: float | None,
    *,
    bold: bool = False,
    extra: str = "",
) -> str:
    """格式化阶段/切片表的单个因子单元格：年化贡献 (占CAGR%)。"""
    if contrib is None:
        return "-"
    c_val = 0.0 if abs(contrib) < 5e-4 else contrib
    c_str = f"{c_val * 100:+.1f}%"
    if share is not None:
        s_val = 0.0 if abs(share) < 0.5 else share
        inner = f"{c_str} ({s_val:+.0f}%)"
    else:
        inner = f"{c_str} (—)"
    if extra:
        inner = f"{inner} · {extra}"
    return f"**{inner}**" if bold else inner


def _highlight_keys(w: dict[str, Any]) -> set[str]:
    """找出单行中最显著的正向驱动与负向拖累（用于表格加粗突出重点）。"""
    if not w.get("pe_valid"):
        # 端点亏损时，若股本变动明显（|年化|>=3%）仍高亮
        sh = w.get("contrib_share_change")
        return {"sh"} if (sh is not None and abs(sh) >= 0.03) else set()
    vals = {
        "np": w.get("contrib_net_profit") or 0.0,
        "sh": w.get("contrib_share_change") or 0.0,
        "pe": w.get("contrib_pe") or 0.0,
        "div": w.get("contrib_cash_div") or 0.0,
    }
    hi: set[str] = set()
    pos = [(k, v) for k, v in vals.items() if v >= 0.02]
    neg = [(k, v) for k, v in vals.items() if v <= -0.02]
    if pos:
        hi.add(max(pos, key=lambda x: x[1])[0])
    if neg:
        hi.add(min(neg, key=lambda x: x[1])[0])
    return hi


def format_markdown_report(result: dict[str, Any]) -> str:
    """将结构化分析结果渲染为简洁易读的 Markdown / 终端报告。"""
    m = result["meta"]
    diag = result["diagnosis"]
    lines: list[str] = []

    rt_tag = "（盘中实时）" if m["is_realtime_intraday"] else "（收盘）"
    lines.append(f"# {m['name']}（{m['code']}）全历史收益构成 X 光片")
    lines.append("")
    lines.append(
        f"- **基准时点**：`{m['asof_date']}`{rt_tag} ｜ 现价 `{m['price']:.2f}` 元 ｜ "
        f"总股本 `{m['total_shares_yi']}` 亿股 ｜ 总市值 `{m['total_mv_yi']}` 亿元"
    )
    pb_part = f" ｜ PB `{m['pb_em']}x`" if m.get("pb_em") is not None else ""
    pe_part = f"`{m['pe_ttm']}x`" if m.get("pe_ttm") is not None else "`-`"
    lines.append(
        f"- **最新财报**：`{m['latest_report_date']}` ｜ TTM 营收 `{m['ttm_rev_yi']}` 亿 ｜ "
        f"TTM 归母净利 `{m['ttm_np_yi']}` 亿 ｜ PE(TTM) {pe_part}{pb_part}"
    )
    lines.append(f"- **基因画像**：**{diag['archetype']}**")
    if diag["tags"]:
        lines.append(f"- **核心指纹**：{' ｜ '.join(diag['tags'])}")
    lines.append("")

    # 1. 主窗口明细（以可加 CAGR 贡献 + 占比为主角，倍数作为辅助对照）
    focus = result["custom_window"] or (
        result["summary_windows"][0] if result["summary_windows"] else None
    )
    if focus:
        lines.append(
            f"## 一、核心拆解：{focus['label']}（`{focus['start_date']} → {focus['end_date']}`，{focus['years']:.2f} 年）"
        )
        lines.append("")
        if focus.get("dominant_driver"):
            lines.append(
                f"- **一句话拆解重点**：年化 **{_fmt_cagr(focus['cagr_total_return'])}**（累计 `{focus['m_total_return']:.2f}x`）→ **{focus['dominant_driver']}**"
            )
            lines.append("")
        lines.append(
            "| 收益因子 | 区间变化明细 | 年化贡献 (pct/年) | 占总CAGR比例 | 乘法倍数 |"
        )
        lines.append("| :--- | :--- | :---: | :---: | :---: |")
        lines.append(
            f"| **1a. 营收增长** | {focus['start_rev_yi']} 亿 → {focus['end_rev_yi']} 亿 | "
            f"{_fmt_cagr(focus['contrib_revenue'])} | {_fmt_share(focus['share_revenue'])} | {_fmt_mult(focus['m_revenue'])} |"
        )
        lines.append(
            f"| **1b. 净利率变化** | {focus['start_nm']}% → {focus['end_nm']}% | "
            f"{_fmt_cagr(focus['contrib_net_margin'])} | {_fmt_share(focus['share_net_margin'])} | {_fmt_mult(focus['m_net_margin'])} |"
        )
        lines.append(
            f"| *└ 合计：归母净利（1a×1b）* | *{focus['start_np_yi']} 亿 → {focus['end_np_yi']} 亿* | "
            f"*{_fmt_cagr(focus['contrib_net_profit'])}* | *{_fmt_share(focus['share_net_profit'])}* | *{_fmt_mult(focus['m_net_profit'])}* |"
        )
        sh_desc = (
            f"等效 {focus['equiv_start_shares_yi']} 亿 → {focus['end_shares_yi']} 亿"
            f"（送转 S={focus['split_factor']:.3f}x）"
        )
        lines.append(
            f"| **2. 真实股本变动（剥离送转）** | {sh_desc} | "
            f"**{_fmt_cagr(focus['contrib_share_change'])}** | **{_fmt_share(focus['share_share_change'])}** | **{_fmt_mult(focus['m_share_change'])}** |"
        )
        lines.append(
            f"| *└ 合计：复权 EPS 增长（1×2）* | *扣送转后每股净利变化* | "
            f"*{_fmt_cagr(focus['contrib_adj_eps'])}* | *{_fmt_share(focus['share_adj_eps'])}* | *{_fmt_mult(focus['m_adj_eps'])}* |"
        )
        lines.append(
            f"| **3. 估值倍数变化（PE）** | {focus['start_pe']}x → {focus['end_pe']}x | "
            f"{_fmt_cagr(focus['contrib_pe'])} | {_fmt_share(focus['share_pe'])} | {_fmt_mult(focus['m_pe'])} |"
        )
        lines.append(
            f"| **4. 纯现金分红再投（剥离送转）** | 含息复投相对纯股价超额 | "
            f"{_fmt_cagr(focus['contrib_cash_div'])} | {_fmt_share(focus['share_cash_div'])} | {_fmt_mult(focus['m_cash_div'])} |"
        )
        sum_tgt = (
            f"{focus['share_sum_target']:+.1f}%"
            if focus.get("share_sum_target") is not None
            else "-"
        )
        lines.append(
            f"| **总计：含息总回报** | 股价 {focus['start_price']} → {focus['end_price']}（后复权 {focus['start_hfq']} → {focus['end_hfq']}） | "
            f"**{_fmt_cagr(focus['cagr_total_return'])}** | **{sum_tgt}** | **{_fmt_mult(focus['m_total_return'])}** |"
        )
        lines.append(
            "> 口径说明：各因子「年化贡献」经 Carino 对数映射严格相加 = 总年化 CAGR；上涨窗口占比加总 `+100%`，下跌窗口加总 `-100%`（正号=拉升，负号=拖累）。"
        )
        if focus["note"]:
            lines.append(f"> 注：{focus['note']}")
        lines.append("")

    # 2. 多周期横向对照（以 CAGR 拆解 + 占比 + 重点为主角）
    if result["summary_windows"]:
        lines.append("## 二、多周期 CAGR 拆解对照（年化贡献 · 占总CAGR比例）")
        lines.append("")
        lines.append(
            "| 统计窗口 | **总年化 (倍数)** | 归母净利 | 真实股本 | PE估值 | 纯分红 | 核心重点 |"
        )
        lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :--- |")
        for w in result["summary_windows"]:
            hi = _highlight_keys(w)
            tr_txt = f"**{_fmt_cagr_short(w['cagr_total_return'])}** ({w['m_total_return']:.2f}x)"
            np_cell = _fmt_factor_cell(
                w["contrib_net_profit"], w["share_net_profit"], bold=("np" in hi)
            )
            sh_cell = _fmt_factor_cell(
                w["contrib_share_change"], w["share_share_change"], bold=("sh" in hi)
            )
            pe_cell = _fmt_factor_cell(
                w["contrib_pe"], w["share_pe"], bold=("pe" in hi)
            )
            div_cell = _fmt_factor_cell(
                w["contrib_cash_div"], w["share_cash_div"], bold=("div" in hi)
            )
            lines.append(
                f"| {w['label']} | {tr_txt} | {np_cell} | {sh_cell} | {pe_cell} | {div_cell} | {w['dominant_driver']} |"
            )
        lines.append("")

    # 3. 分阶段接力拆解（完整拆分每一阶段的 CAGR 贡献与正负占比）
    if result["phase_windows"]:
        lines.append(
            "## 三、分阶段 CAGR 接力拆解（看清每个阶段谁拉涨、谁拖累、各占多少比例）"
        )
        lines.append("")
        lines.append(
            "| 阶段 | **总年化 (累计)** | 归母净利 | 真实股本 | PE估值 (起→止) | 纯分红 | 阶段重点 |"
        )
        lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :--- |")
        for w in result["phase_windows"]:
            hi = _highlight_keys(w)
            tr_pct = (w["m_total_return"] - 1) * 100
            tr_txt = f"**{_fmt_cagr_short(w['cagr_total_return'])}** ({tr_pct:+.0f}%)"
            np_cell = _fmt_factor_cell(
                w["contrib_net_profit"], w["share_net_profit"], bold=("np" in hi)
            )
            sh_cell = _fmt_factor_cell(
                w["contrib_share_change"], w["share_share_change"], bold=("sh" in hi)
            )
            pe_extra = (
                f"{w['start_pe']:.0f}→{w['end_pe']:.0f}x" if w["pe_valid"] else ""
            )
            pe_cell = _fmt_factor_cell(
                w["contrib_pe"], w["share_pe"], bold=("pe" in hi), extra=pe_extra
            )
            div_cell = _fmt_factor_cell(
                w["contrib_cash_div"], w["share_cash_div"], bold=("div" in hi)
            )
            lines.append(
                f"| {w['label']} | {tr_txt} | {np_cell} | {sh_cell} | {pe_cell} | {div_cell} | {w['dominant_driver']} |"
            )
        lines.append("")

    # 4. 估值分位 & 股本变动记录
    bands = (result.get("pe_stats") or {}).get("bands") or {}
    pb_bands = (result.get("pb_stats") or {}).get("bands") or {}
    if bands or pb_bands:
        lines.append("## 四、PE(TTM) & PB(MRQ) 历史水位与股本事件摘要")
        lines.append("")
    if bands:
        lines.append("### PE(TTM) 历史分位")
        lines.append("")
        lines.append(
            "| 周期 | 周样本数 | P10 | P25 | 中位数 P50 | P75 | P90 | 当前分位 |"
        )
        lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
        for bname, b in bands.items():
            pct_s = (
                f"**{b['current_pct']:.1f}%**" if b["current_pct"] is not None else "-"
            )
            lines.append(
                f"| {bname} | {b['weeks']} | {b['p10']}x | {b['p25']}x | "
                f"{b['p50']}x | {b['p75']}x | {b['p90']}x | {pct_s} |"
            )
        lines.append("")
    if pb_bands:
        lines.append("### PB(MRQ) 历史分位")
        lines.append("")
        lines.append(
            "| 周期 | 周样本数 | P10 | P25 | 中位数 P50 | P75 | P90 | 当前分位 |"
        )
        lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
        for bname, b in pb_bands.items():
            pct_s = (
                f"**{b['current_pct']:.1f}%**" if b["current_pct"] is not None else "-"
            )
            lines.append(
                f"| {bname} | {b['weeks']} | {b['p10']}x | {b['p25']}x | "
                f"{b['p50']}x | {b['p75']}x | {b['p90']}x | {pct_s} |"
            )
        lines.append("")

    splits = result.get("split_events") or []
    if splits:
        s_txt = "；".join(f"`{s['ex_date']}` {s['profile']}" for s in splits[-8:])
        extra = f"（共 {len(splits)} 次，列最近 8 次）" if len(splits) > 8 else ""
        lines.append(f"- **已剥离送转拆股{extra}**：{s_txt}")
    else:
        lines.append("- **已剥离送转拆股**：上市以来无送股/转增")

    rec_chgs = result.get("recent_share_changes") or []
    if rec_chgs:
        c_txt = "；".join(
            f"`{c['date']}` {c['reason']}({c['delta_pct']:+.2f}% → {c['shares_yi']}亿股)"
            for c in rec_chgs[-6:]
        )
        lines.append(f"- **近期显著股本变动（F10）**：{c_txt}")
    lines.append("")

    # 5. 靶向财报核查清单
    if diag["checklist"]:
        lines.append("## 五、下一步进财报的靶向核查清单")
        lines.append("")
        for i, item in enumerate(diag["checklist"], 1):
            lines.append(f"{i}. {item}")
        lines.append("")

    # 6. 可选逐年明细
    yearly = result.get("yearly") or []
    if yearly:
        lines.append("## 六、逐年末明细（--yearly）")
        lines.append("")
        lines.append(
            "| 年份 | 收盘价 | 含息涨跌 | TTM净利(亿) | 总股本(亿) | PE(TTM) | 净利变动 | 股本变动 | PE变动 | 分红贡献 |"
        )
        lines.append(
            "| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |"
        )

        def _fmt_p(v: float | None) -> str:
            return "-" if v is None else f"{v:+.1f}%"

        for y in yearly:
            pe_s = f"{y['pe']}x" if y["pe"] is not None else "-"
            lines.append(
                f"| {y['year']} | {y['close']:.2f} | {_fmt_p(y['tr_pct'])} | "
                f"{y['ttm_np_yi'] if y['ttm_np_yi'] is not None else '-'} | "
                f"{y['shares_yi'] if y['shares_yi'] is not None else '-'} | "
                f"{pe_s} | "
                f"{_fmt_p(y['np_pct'])} | {_fmt_p(y['share_chg_pct'])} | "
                f"{_fmt_p(y['pe_pct'])} | {_fmt_p(y['div_pct'])} |"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
