#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单元测试：scripts/lib/return_xray.py 与 scripts/stock_return_xray.py。"""

from __future__ import annotations

import os
import sys
import unittest

import pandas as pd

_TEST_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.dirname(_TEST_DIR)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from stock_return_xray.engine import (
    CorporateAction,
    FinancialRecord,
    ShareChangeEvent,
    _attach_parent_equity,
    _normalize_notice_date,
    _parse_hk_dividend_plan,
    build_hk_geometric_hfq,
    build_share_series,
    build_weekly_series,
    compute_pb_percentiles,
    compute_pe_percentiles,
    compute_split_factor,
    compute_ttm_financials,
    decompose_window,
    diagnose_fingerprint,
    format_markdown_report,
    normalize_a_share_code,
    normalize_stock_code,
)
from stock_return_xray.html_report import render_html_report


class TestCodeNormalization(unittest.TestCase):
    def test_valid_codes(self):
        self.assertEqual(normalize_a_share_code("600900"), ("600900", "sh600900"))
        self.assertEqual(normalize_a_share_code("sh600519"), ("600519", "sh600519"))
        self.assertEqual(normalize_a_share_code("000333.SZ"), ("000333", "sz000333"))
        self.assertEqual(normalize_a_share_code("333"), ("000333", "sz000333"))
        self.assertEqual(normalize_a_share_code("830799"), ("830799", "bj830799"))

    def test_reject_hk_5_digit_and_invalid(self):
        with self.assertRaises(ValueError):
            normalize_a_share_code("00700")
        with self.assertRaises(ValueError):
            normalize_a_share_code("AAPL")


class TestSplitAndFinancialHelpers(unittest.TestCase):
    def test_split_factor_half_open_interval(self):
        actions = [
            CorporateAction("2013-12-31", "2014-04-30", 2.0, 1.5, 10e8, "10转15派20"),
            CorporateAction("2015-12-31", "2016-05-06", 1.2, 0.5, 25e8, "10转5派12"),
        ]
        # 区间 (2014-04-30, 2016-05-06]：不含起点当日除权，含终点当日除权
        self.assertAlmostEqual(
            compute_split_factor(actions, "2014-04-30", "2016-05-06"), 1.5, places=6
        )
        # 区间 (2014-04-29, 2016-05-06]：两次均包含 -> 2.5 * 1.5 = 3.75
        self.assertAlmostEqual(
            compute_split_factor(actions, "2014-04-29", "2016-05-06"), 3.75, places=6
        )

    def test_ttm_point_in_time_no_lookahead(self):
        recs = [
            FinancialRecord("2024-09-30", "2024-10-30", 600e8, 200e8),
            FinancialRecord("2024-12-31", "2025-04-28", 800e8, 300e8),
            FinancialRecord("2025-09-30", "2025-10-30", 650e8, 240e8),
        ]
        # 2025-10-29 尚未披露 2025Q3，应看到 2024 年报
        f_before = compute_ttm_financials(recs, "2025-10-29")
        self.assertIsNotNone(f_before)
        self.assertEqual(f_before["report_date"], "2024-12-31")
        self.assertAlmostEqual(f_before["ttm_np"], 300e8)

        # 2025-10-30 披露 2025Q3 后：TTM = 240 + 300 - 200 = 340
        f_after = compute_ttm_financials(recs, "2025-10-30")
        self.assertIsNotNone(f_after)
        self.assertEqual(f_after["report_date"], "2025-09-30")
        self.assertAlmostEqual(f_after["ttm_np"], 340e8)
        self.assertAlmostEqual(f_after["ttm_rev"], 850e8)


class TestReturnDecompositionIdentity(unittest.TestCase):
    def test_five_factor_identity_with_split_and_dilution(self):
        """验证送转剥离 + 真实增发摊薄的 5 因子严格乘法恒等式与对数归因加总 100%。"""
        # 起点 2015-12-31: 价10元, hfq 10, 股本 10亿, 营收 50亿, 净利 10亿 (净利率20%, EPS=1.0, PE=10x)
        # 中间 2018-07-01: 10转5 (S=1.5 -> 等效股本15亿), 另外定增了 5亿股 -> 终点总股本 20亿 (真实股本因子=15/20=0.75)
        # 终点 2025-12-31: 价20元, 假设纯现金分红再投因子=1.40 -> hfq = 10 * (20/10) * 1.5 * 1.4 = 42.0
        # 终点财报: 营收 200亿(4x), 净利 50亿(5x, 净利率25% -> 1.25x), EPS = 50/20 = 2.5, PE = 20/2.5 = 8x (0.8x)
        # 检查乘积: Rev(4) * NM(1.25) * Dil(0.75) * PE(0.8) * CashDiv(1.4) = 4.2x == hfq(42/10)
        df = pd.DataFrame(
            [
                {"date": "2015-12-31", "close": 10.0, "hfq_close": 10.0},
                {"date": "2018-06-29", "close": 15.0, "hfq_close": 16.0},
                {"date": "2018-07-01", "close": 10.0, "hfq_close": 16.0},
                {"date": "2025-12-31", "close": 20.0, "hfq_close": 42.0},
            ]
        )
        fin = [
            FinancialRecord("2014-12-31", "2015-04-30", 50e8, 10e8),
            FinancialRecord("2024-12-31", "2025-04-30", 200e8, 50e8),
        ]
        actions = [
            CorporateAction("2017-12-31", "2018-07-01", 0.0, 0.5, 10e8, "10转5"),
        ]
        shares = {
            "2015-12-31": 10e8,
            "2018-06-29": 10e8,
            "2018-07-01": 15e8,
            "2025-12-31": 20e8,
        }

        res = decompose_window(
            "测试10年", "2015-12-31", "2025-12-31", df, fin, actions, shares
        )
        self.assertTrue(res.pe_valid)
        self.assertTrue(res.log_share_valid)
        self.assertAlmostEqual(res.m_total_return, 4.2, places=4)
        self.assertAlmostEqual(res.m_revenue, 4.0, places=4)
        self.assertAlmostEqual(res.m_net_margin, 1.25, places=4)
        self.assertAlmostEqual(res.m_net_profit, 5.0, places=4)
        self.assertAlmostEqual(res.split_factor, 1.5, places=4)
        self.assertAlmostEqual(res.m_share_change, 0.75, places=4)
        self.assertAlmostEqual(res.m_adj_eps, 3.75, places=4)
        self.assertAlmostEqual(res.m_pe, 0.8, places=4)
        self.assertAlmostEqual(res.m_cash_div, 1.4, places=4)
        self.assertLess(res.identity_error, 1e-6)

        total_share = (
            res.share_revenue
            + res.share_net_margin
            + res.share_share_change
            + res.share_pe
            + res.share_cash_div
        )
        self.assertAlmostEqual(total_share, 100.0, places=4)
        self.assertEqual(res.share_sum_target, 100.0)

        # 验证 Carino 精确可加年化贡献严格等于总 CAGR
        total_contrib = (
            res.contrib_revenue
            + res.contrib_net_margin
            + res.contrib_share_change
            + res.contrib_pe
            + res.contrib_cash_div
        )
        self.assertAlmostEqual(total_contrib, res.cagr_total_return, places=6)
        self.assertAlmostEqual(
            res.contrib_revenue + res.contrib_net_margin,
            res.contrib_net_profit,
            places=6,
        )
        self.assertAlmostEqual(
            res.contrib_net_profit + res.contrib_share_change,
            res.contrib_adj_eps,
            places=6,
        )
        self.assertTrue(len(res.dominant_driver) > 0)

    def test_net_buyback_accretion(self):
        """验证净回购注销使真实股本变动因子 > 1 并正向增厚老股东 EPS。"""
        df = pd.DataFrame(
            [
                {"date": "2020-12-31", "close": 10.0, "hfq_close": 10.0},
                {"date": "2025-12-31", "close": 15.0, "hfq_close": 18.0},
            ]
        )
        fin = [
            FinancialRecord("2019-12-31", "2020-04-30", 100e8, 10e8),
            FinancialRecord("2024-12-31", "2025-04-30", 120e8, 12e8),
        ]
        # 5 年回购注销 20% 股本: 10亿 -> 8亿，股本增厚因子 = 10/8 = 1.25x
        shares = {"2020-12-31": 10e8, "2025-12-31": 8e8}
        res = decompose_window(
            "回购测试", "2020-12-31", "2025-12-31", df, fin, [], shares
        )
        self.assertAlmostEqual(res.m_share_change, 1.25, places=4)
        self.assertAlmostEqual(res.m_adj_eps, 1.5, places=4)  # 1.2 * 1.25
        self.assertAlmostEqual(res.m_pe, 1.0, places=4)  # PE 10x -> 10x
        self.assertAlmostEqual(res.m_cash_div, 1.2, places=4)
        self.assertGreater(res.share_share_change, 0.0)

        diag = diagnose_fingerprint(res, None, {"current_pe": 10.0, "bands": {}})
        self.assertTrue(any("净回购增厚" in t for t in diag["tags"]))

    def test_loss_making_endpoint_graceful_fallback(self):
        """起点或终点亏损时，安全跳过 PE/利润倍数拆解而不抛异常。"""
        df = pd.DataFrame(
            [
                {"date": "2020-12-31", "close": 10.0, "hfq_close": 10.0},
                {"date": "2025-12-31", "close": 8.0, "hfq_close": 8.2},
            ]
        )
        fin = [
            FinancialRecord("2019-12-31", "2020-04-30", 50e8, -2e8),
            FinancialRecord("2024-12-31", "2025-04-30", 60e8, 3e8),
        ]
        shares = {"2020-12-31": 10e8, "2025-12-31": 12e8}
        res = decompose_window(
            "亏损测试", "2020-12-31", "2025-12-31", df, fin, [], shares
        )
        self.assertFalse(res.pe_valid)
        self.assertFalse(res.log_share_valid)
        self.assertIsNone(res.m_pe)
        self.assertAlmostEqual(res.m_share_change, 10.0 / 12.0, places=4)
        self.assertAlmostEqual(res.m_revenue, 1.2, places=4)

    def test_flat_suppresses_share_while_negative_preserves_sign_sum_minus_100(self):
        """小幅震荡窗口省略占比但保留可加年化贡献；显著负回报窗口符号保真且占比加总 -100%。"""
        df = pd.DataFrame(
            [
                {"date": "2024-07-17", "close": 30.0, "hfq_close": 100.0},
                {"date": "2025-12-31", "close": 22.0, "hfq_close": 78.0},
                {"date": "2026-09-30", "close": 28.0, "hfq_close": 101.5},
            ]
        )
        fin = [
            FinancialRecord("2023-12-31", "2024-04-30", 800e8, 280e8),
            FinancialRecord("2024-12-31", "2025-04-30", 840e8, 325e8),
            FinancialRecord("2025-12-31", "2026-04-30", 860e8, 345e8),
        ]
        shares = {"2024-07-17": 244e8, "2025-12-31": 244e8, "2026-09-30": 244e8}
        res_flat = decompose_window(
            "横盘测试", "2024-07-17", "2026-09-30", df, fin, [], shares
        )
        self.assertTrue(res_flat.pe_valid)
        self.assertFalse(res_flat.log_share_valid)
        self.assertIsNone(res_flat.share_pe)
        self.assertAlmostEqual(
            res_flat.contrib_net_profit
            + res_flat.contrib_share_change
            + res_flat.contrib_pe
            + res_flat.contrib_cash_div,
            res_flat.cagr_total_return,
            places=6,
        )

        # 显著负回报（-22%）：净利正增长 -> share_net_profit > 0；PE 下杀 -> share_pe < 0；加总 = -100%
        res_neg = decompose_window(
            "负回报测试", "2024-07-17", "2025-12-31", df, fin, [], shares
        )
        self.assertTrue(res_neg.pe_valid)
        self.assertTrue(res_neg.log_share_valid)
        self.assertEqual(res_neg.share_sum_target, -100.0)
        self.assertGreater(res_neg.share_net_profit, 0.0)
        self.assertLess(res_neg.share_pe, 0.0)
        neg_sum = (
            res_neg.share_net_profit
            + res_neg.share_share_change
            + res_neg.share_pe
            + res_neg.share_cash_div
        )
        self.assertAlmostEqual(neg_sum, -100.0, places=4)
        self.assertAlmostEqual(
            res_neg.contrib_net_profit
            + res_neg.contrib_share_change
            + res_neg.contrib_pe
            + res_neg.contrib_cash_div,
            res_neg.cagr_total_return,
            places=6,
        )

    def test_notice_date_clamps_next_year_restatement_lag(self):
        """东财次年对比列重述公告日应被夹紧至法定最晚披露日，消除1年滞后。"""
        self.assertEqual(
            _normalize_notice_date("2003-12-31", "2005-03-29"), "2004-04-30"
        )
        self.assertEqual(
            _normalize_notice_date("2004-09-30", "2005-10-28"), "2004-10-31"
        )
        self.assertEqual(
            _normalize_notice_date("2026-09-30", "2026-10-30"), "2026-10-30"
        )
        self.assertEqual(
            _normalize_notice_date("2025-12-31", "2025-12-01"), "2026-04-30"
        )

    def test_share_series_priority_and_render(self):
        dates = ["2024-12-31", "2025-12-31", "2026-12-28"]
        db_shares = {"2024-12-31": 10.0e8, "2025-12-31": 9.8e8}
        cap_changes = [ShareChangeEvent("2026-11-01", 9.5e8, "回购")]
        series = build_share_series(
            dates,
            db_shares,
            actions=[],
            capital_changes=cap_changes,
            latest_shares=9.4e8,
            latest_date="2026-12-28",
        )
        self.assertAlmostEqual(series["2024-12-31"], 10.0e8)
        self.assertAlmostEqual(series["2025-12-31"], 9.8e8)
        self.assertAlmostEqual(series["2026-12-28"], 9.4e8)

        # 验证 PE 分位 & Markdown 渲染无报错
        df = pd.DataFrame(
            [
                {"date": "2024-12-31", "close": 20.0, "hfq_close": 20.0},
                {"date": "2025-12-31", "close": 22.0, "hfq_close": 23.0},
                {"date": "2026-12-28", "close": 25.0, "hfq_close": 27.0},
            ]
        )
        fin = [
            FinancialRecord("2023-12-31", "2024-04-30", 100e8, 10e8),
            FinancialRecord("2024-12-31", "2025-04-30", 110e8, 12e8),
            FinancialRecord("2025-12-31", "2026-04-30", 120e8, 14e8),
        ]
        pe_stats = compute_pe_percentiles(df, fin, series)
        self.assertIsNotNone(pe_stats["current_pe"])

        w = decompose_window("全周期", "2024-12-31", "2026-12-28", df, fin, [], series)
        diag = diagnose_fingerprint(w, None, pe_stats)
        md = format_markdown_report(
            {
                "meta": {
                    "code": "000001",
                    "sina_symbol": "sz000001",
                    "name": "测试股",
                    "ipo_date": "2024-12-31",
                    "asof_date": "2026-12-28",
                    "is_realtime_intraday": False,
                    "price": 25.0,
                    "total_shares_yi": 9.4,
                    "total_mv_yi": 235.0,
                    "latest_report_date": "2025-12-31",
                    "ttm_rev_yi": 120.0,
                    "ttm_np_yi": 14.0,
                    "pe_ttm": pe_stats["current_pe"],
                    "pb_em": 2.5,
                    "db_shares_used": True,
                },
                "custom_window": None,
                "summary_windows": [w.__dict__],
                "phase_windows": [],
                "pe_stats": pe_stats,
                "diagnosis": diag,
                "split_events": [],
                "recent_share_changes": [],
                "yearly": [],
            }
        )
        self.assertIn("测试股", md)
        self.assertIn("真实股本变动", md)
        self.assertIn("年化贡献 (pct/年)", md)
        self.assertIn("核心重点", md)

    def test_html_report_render_with_memo_and_xss_safety(self):
        """验证离线 HTML 研报包含全部交互模块、支持 memo 注入且正确转义脚本标签。"""
        df = pd.DataFrame(
            [
                {"date": "2023-12-29", "close": 20.0, "hfq_close": 20.0},
                {"date": "2024-12-31", "close": 24.0, "hfq_close": 25.0},
                {"date": "2025-12-31", "close": 30.0, "hfq_close": 32.5},
            ]
        )
        fin = [
            FinancialRecord("2022-12-31", "2023-04-30", 100e8, 10e8),
            FinancialRecord("2023-12-31", "2024-04-30", 120e8, 13e8),
            FinancialRecord("2024-12-31", "2025-04-30", 150e8, 18e8),
        ]
        series = {"2023-12-29": 10e8, "2024-12-31": 10e8, "2025-12-31": 9.8e8}
        weekly = build_weekly_series(df, fin, series)
        self.assertEqual(len(weekly), 3)
        w = decompose_window("全周期", "2023-12-29", "2025-12-31", df, fin, [], series)
        pe_stats = compute_pe_percentiles(df, fin, series)
        diag = diagnose_fingerprint(w, None, pe_stats)

        payload = {
            "meta": {
                "code": "600519",
                "sina_symbol": "sh600519",
                "name": "测试茅台</script>",
                "ipo_date": "2023-12-29",
                "asof_date": "2025-12-31",
                "is_realtime_intraday": False,
                "price": 30.0,
                "total_shares_yi": 9.8,
                "total_mv_yi": 294.0,
                "latest_report_date": "2024-12-31",
                "ttm_rev_yi": 150.0,
                "ttm_np_yi": 18.0,
                "pe_ttm": pe_stats.get("current_pe"),
                "pb_em": 3.5,
                "db_shares_used": True,
            },
            "custom_window": None,
            "summary_windows": [w.__dict__],
            "phase_windows": [w.__dict__],
            "pe_stats": pe_stats,
            "diagnosis": diag,
            "split_events": [],
            "recent_share_changes": [],
            "yearly": [],
            "financials": {
                "latest_bps": 8.5,
                "latest_pb": 3.53,
                "latest_roe": 22.0,
                "latest_debt_ratio": 20.0,
                "ttm_ocf_yi": 22.0,
                "ttm_fcf_yi": 19.0,
                "dps_12m": 1.2,
                "div_yield_12m": 4.0,
                "annual": [
                    {
                        "report_date": "2024-12-31",
                        "label": "2024",
                        "is_annual": True,
                        "rev_yi": 150.0,
                        "np_yi": 18.0,
                        "gpm": 50.0,
                        "npm": 12.0,
                        "ocf_yi": 22.0,
                        "capex_yi": 3.0,
                        "fcf_yi": 19.0,
                        "cash_yi": 40.0,
                        "debt_ratio": 20.0,
                        "roe": 22.0,
                        "bps": 8.5,
                    }
                ],
                "quarterly": [
                    {
                        "report_date": "2024-12-31",
                        "label": "2024Q4",
                        "rev_yi": 40.0,
                        "np_yi": 5.0,
                        "gpm": 51.0,
                        "npm": 12.5,
                        "rev_yoy": 15.0,
                        "np_yoy": 20.0,
                    }
                ],
                "recent_dividends": [],
            },
            "consensus": {
                "sector": "白酒",
                "forecasts": {"2026": {"eps": 2.1, "ni_yi": 20.6}},
                "reports": [],
            },
            "weekly_series": weekly,
        }
        memo = {
            "verdict": "**核心结论**：测试注入成功",
            "sections": [{"title": "破案", "items": ["第一条证据"]}],
            "scenarios": [
                {
                    "name": "中性",
                    "tone": "base",
                    "assumption": "平稳",
                    "profit": "20亿",
                    "multiple": "15x",
                    "target": "30元",
                    "upside": "+0%",
                }
            ],
            "watchlist": ["盯住分红率"],
        }
        out_html = render_html_report(payload, memo=memo)
        self.assertIn("<!DOCTYPE html>", out_html)
        self.assertIn("dualChartSvg", out_html)
        self.assertIn("cagrBarSvg", out_html)
        self.assertIn("simPrice", out_html)
        self.assertIn("核心结论", out_html)
        self.assertIn("valAnchorBody", out_html)
        self.assertIn("setValMetric('pb',this)", out_html)
        # 确认 </script> 已被转义，不会提前闭合 script 标签
        self.assertNotIn("测试茅台</script>", out_html)
        self.assertIn(r"测试茅台<\/script>", out_html)

    def test_pb_mrq_split_continuity_and_percentiles(self):
        """验证 PB(MRQ) 通过报告日 BPS×总股本 还原普通股净资产后，送转除权期间 PB 保持严格连续。"""
        # 构造 40 周数据：中间发生 10 转 10（价格腰斩 20->10，股本翻倍 10亿->20亿），净资产不变（100亿）
        dates = (
            pd.date_range("2025-01-03", periods=40, freq="W-FRI")
            .strftime("%Y-%m-%d")
            .tolist()
        )
        rows = []
        shares = {"2024-12-31": 10e8}
        for i, d in enumerate(dates):
            if i < 20:
                px = 20.0 + i * 0.5  # PB = 2.0 -> 2.95
                sh = 10e8
            else:
                px = (
                    20.0 + i * 0.5
                ) / 2.0  # 10转10 除权后价格腰斩，总市值与 PB 应无缝衔接
                sh = 20e8
            rows.append(
                {"date": d, "close": px, "hfq_close": px * (2.0 if i >= 20 else 1.0)}
            )
            shares[d] = sh
        df = pd.DataFrame(rows)
        fin = [
            FinancialRecord("2024-12-31", "2025-01-01", 50e8, 10e8, bps=10.0),
        ]
        fin = _attach_parent_equity(fin, shares)
        self.assertAlmostEqual(fin[0].parent_equity, 100e8, places=2)

        weekly = build_weekly_series(df, fin, shares)
        # 第 19 周 (close=29.5, sh=10亿) PB=2.95；第 20 周除权 (close=15.0, sh=20亿) PB=3.00，无腰斩断裂
        self.assertAlmostEqual(weekly[19]["pb"], 2.95, places=2)
        self.assertAlmostEqual(weekly[20]["pb"], 3.00, places=2)
        self.assertAlmostEqual(weekly[20]["eq"], 100.0, places=2)

        pb_stats = compute_pb_percentiles(df, fin, shares)
        self.assertAlmostEqual(pb_stats["current_pb"], 3.95, places=2)
        self.assertAlmostEqual(pb_stats["latest_equity_yi"], 100.0, places=2)
        self.assertIn("全历史", pb_stats["bands"])
        self.assertIn("p20", pb_stats["bands"]["全历史"])
        self.assertIn("p80", pb_stats["bands"]["全历史"])
        self.assertGreater(
            pb_stats["bands"]["全历史"]["p80"], pb_stats["bands"]["全历史"]["p20"]
        )

    def test_cross_currency_point_in_time_fx_identity(self):
        """验证跨币种港股点时汇率 PE/PB 与 5+1 因子严格恒等式（误差 < 1e-6）。"""
        # 2025-12-31: HKD价 4.34, 股本 28亿, CNY净利 8.74亿, 汇率 1.1127 => 港元净利 9.725亿, PE=12.495x
        # 2026-12-28: HKD价 5.00, 股本 28亿, CNY净利 10.0亿, 汇率 1.1730 => 港元净利 11.73亿, PE=11.935x
        df = pd.DataFrame(
            [
                {"date": "2025-12-31", "close": 4.34, "hfq_close": 4.34},
                {"date": "2026-12-28", "close": 5.00, "hfq_close": 5.20},
            ]
        )
        fin_ann = [
            FinancialRecord(
                "2024-12-31", "2025-04-30", 200e8, 8.74e8, parent_equity=70e8
            ),
            FinancialRecord(
                "2025-12-31", "2026-04-30", 215e8, 10.0e8, parent_equity=75e8
            ),
        ]
        shares = {"2025-12-31": 28e8, "2026-12-28": 28e8}
        fx = {"2025-12-31": 1.1127, "2026-12-28": 1.1730}
        res = decompose_window(
            "跨币种测试",
            "2025-12-31",
            "2026-12-28",
            df,
            fin_ann,
            [],
            shares,
            fx_by_date=fx,
        )
        self.assertTrue(res.pe_valid)
        self.assertAlmostEqual(res.start_pe, (4.34 * 28) / (8.74 * 1.1127), places=2)
        self.assertAlmostEqual(res.end_pe, (5.00 * 28) / (10.0 * 1.1730), places=2)
        self.assertAlmostEqual(res.m_fx, 1.1730 / 1.1127, places=4)
        self.assertLess(res.identity_error, 1e-6)
        # Carino 可加年化贡献必须严格等于总 CAGR（含 contrib_fx）
        tot_c = (
            res.contrib_net_profit
            + res.contrib_share_change
            + res.contrib_pe
            + res.contrib_fx
            + res.contrib_cash_div
        )
        self.assertAlmostEqual(tot_c, res.cagr_total_return, places=6)
        # 周频序列 PE/PB 也严格按点时汇率计算
        ws = build_weekly_series(df, fin_ann, shares, fx_by_date=fx)
        self.assertAlmostEqual(
            ws[0]["pe"], round((4.34 * 28) / (8.74 * 1.1127), 2), places=2
        )
        self.assertAlmostEqual(
            ws[0]["pb"], round((4.34 * 28) / (70.0 * 1.1127), 2), places=2
        )
        self.assertAlmostEqual(ws[0]["fx"], 1.1127, places=4)

    def test_hk_code_normalization_and_dividend_parser(self):
        self.assertEqual(normalize_stock_code("00506"), ("00506", "hk00506", "HK"))
        self.assertEqual(normalize_stock_code("00700.HK"), ("00700", "hk00700", "HK"))
        self.assertEqual(normalize_stock_code("hk506"), ("00506", "hk00506", "HK"))
        self.assertEqual(normalize_stock_code("600519"), ("600519", "sh600519", "A"))

        cash, split = _parse_hk_dividend_plan(
            "每股派人民币0.154元(相当于港币0.177元)", 0.85, 6.7
        )
        self.assertAlmostEqual(cash, 0.177, places=4)
        self.assertAlmostEqual(split, 0.0, places=4)
        cash2, split2 = _parse_hk_dividend_plan("1拆5 每股派港币1.2元", 0.85, 6.7)
        self.assertAlmostEqual(cash2, 1.2, places=4)
        self.assertAlmostEqual(split2, 4.0, places=4)
        cash3, split3 = _parse_hk_dividend_plan(
            "特殊说明:每10股分派1股美团B类普通股股份(相当于每股派18.13港元)", 0.85, 6.7
        )
        self.assertAlmostEqual(cash3, 18.13, places=4)
        self.assertAlmostEqual(split3, 0.0, places=4)
        _, split4 = _parse_hk_dividend_plan("每1股拆分成5股", 0.85, 6.7)
        self.assertAlmostEqual(split4, 4.0, places=4)

    def test_hk_geometric_hfq_exact_reinvestment(self):
        df = pd.DataFrame(
            [
                {"date": "2024-06-14", "close": 10.0},
                {"date": "2024-06-17", "close": 9.0},
                {"date": "2025-06-16", "close": 10.0},
            ]
        )
        acts = [
            CorporateAction(
                report_date="2023末期",
                ex_date="2024-06-17",
                dps_pretax=1.0,
                split_ratio=0.0,
                total_shares_pre=None,
                profile="派港币1元",
            )
        ]
        out = build_hk_geometric_hfq(df, acts)
        # 除权前 10 元派 1 元，除权日开盘跌至 9 元 => 含息复利后复权应严格持平 10.0
        self.assertAlmostEqual(float(out.loc[1, "hfq_close"]), 10.0, places=3)
        # 次年填权涨回 10 元 => 含息总回报为 10 / 9 = 1.1111x
        self.assertAlmostEqual(
            float(out.loc[2, "hfq_close"]) / float(out.loc[0, "hfq_close"]),
            10.0 / 9.0,
            places=3,
        )

    def test_naked_split_propagates_share_jump_on_ex_date(self):
        """港股拆股事件缺 total_shares_pre 时，应在 ex_date 当天精准乘以拆股倍数，消除拆股后 PE 断崖。"""
        dates = [
            "2013-12-31",
            "2014-05-14",
            "2014-05-15",
            "2014-06-30",
            "2014-12-31",
        ]
        cap_changes = [
            ShareChangeEvent("2013-12-31", 18.31e8, "财报EPS推算股本"),
            ShareChangeEvent("2014-12-31", 92.32e8, "财报EPS推算股本"),
        ]
        acts = [
            CorporateAction(
                report_date="2014拆股",
                ex_date="2014-05-15",
                dps_pretax=0.0,
                split_ratio=4.0,
                total_shares_pre=None,
                profile="每1股拆分成5股",
            )
        ]
        series = build_share_series(
            dates,
            db_shares_by_date={},
            actions=acts,
            capital_changes=cap_changes,
            latest_shares=None,
            latest_date=None,
        )
        self.assertAlmostEqual(series["2014-05-14"], 18.31e8, delta=1e5)
        self.assertAlmostEqual(series["2014-05-15"], 91.55e8, delta=1e5)
        self.assertAlmostEqual(series["2014-06-30"], 91.55e8, delta=1e5)
        self.assertAlmostEqual(series["2014-12-31"], 92.32e8, delta=1e5)

        # 若除权日附近已有真实股本变动记录，不得重复乘 5
        cap_with_exact = [
            ShareChangeEvent("2013-12-31", 18.31e8, "原股本"),
            ShareChangeEvent("2014-05-15", 91.80e8, "除权日实测股本"),
        ]
        series2 = build_share_series(
            dates,
            db_shares_by_date={},
            actions=acts,
            capital_changes=cap_with_exact,
            latest_shares=None,
            latest_date=None,
        )
        self.assertAlmostEqual(series2["2014-05-15"], 91.80e8, delta=1e5)

    def test_factor_cell_format_uniform_without_unit_switch(self):
        """横盘省略占比时，HTML 与 Markdown 均统一用 (—) 占位，不得突变为 /年。"""
        from stock_return_xray.engine import _fmt_factor_cell
        from stock_return_xray.html_report import _render_factor_cell_html

        md_with = _fmt_factor_cell(0.184, 95.2)
        md_none = _fmt_factor_cell(0.184, None)
        self.assertEqual(md_with, "+18.4% (+95%)")
        self.assertEqual(md_none, "+18.4% (—)")
        self.assertNotIn("/年", md_none)

        html_with = _render_factor_cell_html(0.184, 95.2)
        html_none = _render_factor_cell_html(0.184, None)
        self.assertIn("(+95%)", html_with)
        self.assertIn("(—)", html_none)
        self.assertNotIn("/年", html_none)



class TestMarketDataZeroHeavyDeps(unittest.TestCase):
    def test_no_akshare_or_mini_racer_imported(self):
        import stock_return_xray.engine  # noqa: F401
        import stock_return_xray.market_data as md

        self.assertNotIn("akshare", sys.modules)
        self.assertNotIn("py_mini_racer", sys.modules)
        self.assertEqual(md._factor_at((("2020-06-01", 2.0), ("2021-06-01", 2.5)), "2020-05-31"), None)
        self.assertEqual(md._factor_at((("2020-06-01", 2.0), ("2021-06-01", 2.5)), "2020-06-01"), 2.0)
        self.assertEqual(md._factor_at((("2020-06-01", 2.0), ("2021-06-01", 2.5)), "2022-01-01"), 2.5)

    def test_memo_aliases_and_clean_sim_layout_without_consensus(self):
        from stock_return_xray.html_report import _render_memo_section

        html_memo = _render_memo_section(
            {
                "verdict": "核心定性",
                "sections": [{"title": "一、测试", "bullets": ["要点A"]}],
                "scenarios": [
                    {
                        "name": "中性",
                        "tone": "base",
                        "assumptions": "假设X",
                        "net_profit": "100亿",
                        "pe": "15x",
                        "target": "50元",
                        "upside": "+20%",
                    }
                ],
            }
        )
        self.assertIn("<li>要点A</li>", html_memo)
        self.assertIn("假设X", html_memo)
        self.assertIn("100亿", html_memo)
        self.assertIn("15x", html_memo)

    def test_qq_a_realtime_uses_total_shares_parts73_for_ah_dual_listed(self):
        from unittest.mock import patch

        from stock_return_xray.engine import _fetch_qq_a_realtime

        parts = [""] * 76
        parts[1] = "紫金矿业"
        parts[3] = "24.58"
        parts[4] = "24.86"
        parts[5] = "24.80"
        parts[33] = "25.00"
        parts[34] = "24.40"
        parts[39] = "9.15"
        parts[44] = "5065.11"
        parts[45] = "6537.21"
        parts[46] = "3.13"
        parts[72] = "20606643140"  # A-share float shares only
        parts[73] = "26595648241"  # Total issued A+H shares
        payload = f'v_sh601899="{"~".join(parts)}";'

        with patch("stock_return_xray.engine.requests.get_text", return_value=payload):
            rt = _fetch_qq_a_realtime("sh601899")
        self.assertAlmostEqual(rt["total_shares"], 26595648241.0, places=1)
        self.assertAlmostEqual(rt["total_mv"], 6537.21e8, places=1)

    def test_pe_cap_300_retains_growth_peak_and_tooltip_avoids_false_loss(self):
        df = pd.DataFrame(
            [
                {"date": "2021-01-08", "close": 205.0, "hfq_close": 205.0},
                {"date": "2021-01-15", "close": 420.0, "hfq_close": 420.0},
            ]
        )
        fin = [FinancialRecord("2020-12-31", "2021-01-01", 100e8, 10e8)]
        shares = {"2021-01-08": 10e8, "2021-01-15": 10e8}
        ws = build_weekly_series(df, fin, shares)
        self.assertEqual(ws[0]["pe"], 205.0)
        self.assertIsNone(ws[1]["pe"])  # >300x capped from chart line

        html = render_html_report(
            {
                "meta": {
                    "code": "300750",
                    "sina_symbol": "sz300750",
                    "name": "测试成长",
                    "ipo_date": "2021-01-08",
                    "asof_date": "2021-01-15",
                    "is_realtime_intraday": False,
                    "price": 205.0,
                    "total_shares_yi": 10.0,
                    "total_mv_yi": 2050.0,
                    "latest_report_date": "2020-12-31",
                    "ttm_rev_yi": 100.0,
                    "ttm_np_yi": 10.0,
                    "pe_ttm": 205.0,
                    "pb_em": 5.0,
                    "db_shares_used": False,
                },
                "custom_window": None,
                "summary_windows": [],
                "phase_windows": [],
                "pe_stats": {"current_pe": 205.0, "bands": {}},
                "pb_stats": {"current_pb": 5.0, "bands": {}},
                "diagnosis": {"archetype": "测试", "tags": [], "checklist": []},
                "split_events": [],
                "recent_share_changes": [],
                "yearly": [],
                "weekly_series": ws,
            }
        )
        self.assertNotIn("亏损/无", html)
        self.assertIn(">300x", html)
        self.assertIn("亏损(TTM≤0)", html)

if __name__ == "__main__":
    unittest.main()
