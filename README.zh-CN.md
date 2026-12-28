# stock-return-xray（个股收益构成 X 光片）

**A 股 & 港股投研第一步引擎：全历史严格 5+1 因子收益拆解、点时无未来函数 PE(TTM)/PB(MRQ) 估值锚、以及零外链离线交互式 HTML 研报（同时内置标准 Agent Skill）。**

[English](README.md) | 简体中文

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![Zero API Key](https://img.shields.io/badge/API%20Key-无需配置-brightgreen.svg)](#快速开始)

> **在线交互式示例（GitHub Pages — 单文件离线 HTML，桌面与手机自适应）：**
> - [在线 Demo 导航页](https://klmoretti.github.io/stock-return-xray/)
> - [贵州茅台（`600519.SH`，A 股 25 年全史 + 剥离 8 次送转 + 零摊薄现金牛）](https://klmoretti.github.io/stock-return-xray/600519_moutai.html)
> - [腾讯控股（`00700.HK`，港股跨币种点时汇率 + 1 拆 5 + 实物派息 + 回购增厚）](https://klmoretti.github.io/stock-return-xray/00700_tencent.html)
> - [紫金矿业（`601899.SH`，资源周期并购扩股 `0.82x` + PE 0.2% vs PB 44% 估值剪刀差）](https://klmoretti.github.io/stock-return-xray/601899_zijin.html)
> - [宁德时代（`300750.SZ`，创业板高成长杀估值 + 近 5 年负回报窗口 Carino 归因）](https://klmoretti.github.io/stock-return-xray/300750_catl.html)

---

## 为什么做这个工具？

在啃几百页年报之前，先给股票拍一张 **「上市以来收益构成 X 光片」** —— 看清这只票历史上赚的钱，到底来自**内生营收、利润率提升、真金白银回购、分红再投**，还是纯靠**拔估值/画饼增发抽血**。

本引擎在上市日至今的全历史上强制满足**严格乘法恒等式**（闭合误差 `< 1e-6`）：

$$
\text{含息总回报} = \text{营收增长} \times \text{净利率变化} \times \text{真实股本变动} \times \text{PE 变化} \times [\text{汇率变动}] \times \text{纯现金分红再投}
$$

### 核心工程特性

- **彻底剥离送转/拆股幻觉**：独立分离历史送转/拆合股与真实股本变动——净增发/转债摊薄（`< 1.0x`）与净回购注销增厚（`> 1.0x`）一目了然。
- **Carino 严格可加 CAGR 归因**：各因子年化贡献严格相加等于总年化回报；负收益/横盘窗口自动保持正负方向直觉，不出现负分母反号误导。
- **点时无未来函数 PE(TTM) / PB(MRQ) 估值锚**：修复东财早期财报 `NOTICE_DATE` 滞后 1 年重述坑（按 A 股法定最晚披露日夹紧），输出近 5 年 / 近 10 年 / 全历史周频分位及 P20 / P50 / P80 隐含股价锚。
- **港股高阶适配**：
  - 避开部分门户接口算术复权对高息股的失真，基于分红与拆合股自算**严格几何复利后复权**；
  - 自动解析拆合股（如腾讯 2014 年 1 拆 5）与实物派息折价文本（如派发美团）；
  - 跨币种港股（CNY 财报 + HKD 交易）自动拉取新浪全历史日线点时汇率计算历史估值，并把汇率波动独立拆为第 6 因子。
- **极简三依赖 + 零付费 API Key**：仅需 `requests`、`numpy`、`pandas`（已彻底摘除 `akshare` 与 `py_mini_racer`/V8 引擎依赖，Windows / macOS / Linux / ARM 秒装）。
- **零外链单页离线 HTML 研报**：原生 SVG + 原生 JS，断网可看、微信/浏览器直开，内置后复权股价与 PE/PB 双轨交互图（对数/线性联动）、财报双图、估值情景试算器，并支持 `--memo` 注入结构化 AI 研判。

---

## 快速开始

### 1. 安装

推荐使用 [`uv`](https://docs.astral.sh/uv/)：

```bash
git clone https://github.com/klmoretti/stock-return-xray.git
cd stock-return-xray
uv sync
```

或直接 `pip` 安装：

```bash
pip install -e .
```

### 2. 命令行用法

```bash
# 终端输出 Markdown X 光片（A 股 6 位代码）
uv run stock-return-xray 600519 --yearly

# 生成零外链交互式 HTML 研报（港股 5 位代码）
uv run stock-return-xray 00700.HK --format html --out output/xray_00700.html

# 注入结构化深度研判 memo.json 生成完整研报
uv run stock-return-xray 600519 --yearly --format html --memo memo.json --out output/xray_600519.html

# 导出结构化 JSON 供脚本或 AI Agent 下游消费
uv run stock-return-xray 600900 --yearly --format json --out output/600900.json

# 指定任意起止区间拆解
uv run stock-return-xray 000333 --start 2016-12-31 --end 2026-12-28
```

也可直接运行脚本入口（兼容各类 Agent Skill 调用习惯）：

```bash
uv run python scripts/stock_return_xray.py 600519 --yearly --format html
```

### 3. 作为 AI Agent Skill 使用

仓库根目录内置标准 [`SKILL.md`](SKILL.md)，兼容 **Claude Code / Cursor / Codex / Antigravity** 等支持 Agent Skill 的工具。将其放入你的 skills 目录后，直接对话触发：

> 「帮我跑一下腾讯（00700.HK）的收益 X 光片，顺便核查最新季报 CapEx 和现金流，出一份交互式 HTML 研报」

---

## 维护声明与免责条款

- **自用开源，随缘同步**：本项目源自个人投研工具抽离，后续我们自用过程中遇到的 Bug 与改进会同步更新；公开免费财经接口（腾讯、新浪、东财）随时可能改版或限流，对长尾奇葩股票（ST、资不抵债、复杂供股合股等）亦不做 SLA 承诺。**如遇问题或有定制需求，欢迎直接 Fork 魔改！**
- **免责声明**：本工具及示例报告仅供个人量化与财务研究参考，不构成任何投资建议。
