"""Offline Chinese HTML charts, Excel, CSV, Markdown and reproducible metadata for factor-lab."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import hashlib
from html import escape
import json
from pathlib import Path
import platform
import tempfile
from typing import Any
import uuid

import numpy as np
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
import pandas as pd

from lab_schema import LabCLIConfig, SCHEMA_VERSION

# Report layout/contract format version (decoupled from plugin product version in plugin.json).
REPORT_FORMAT_VERSION = "factor-lab-report-1.0"
REPORT_VERSION = REPORT_FORMAT_VERSION
PALETTE = ("#165069", "#2a7f62", "#c87d20", "#8e44ad", "#b83b3b", "#3a6ea5", "#5c6f78", "#d45079")


def _plugin_version() -> str | None:
    manifest = Path(__file__).resolve().parents[3] / "plugin.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        version = data.get("version")
        return version.strip() if isinstance(version, str) and version.strip() else None
    except (OSError, ValueError, TypeError):
        return None


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fmt_num(val: Any, digits: int = 4, pct: bool = False) -> str:
    if val is None:
        return "—"
    if isinstance(val, (float, np.floating)):
        if not np.isfinite(val):
            return "—"
        return f"{val * 100:.2f}%" if pct else f"{val:.{digits}f}"
    return str(val)


def _sanitize_json(obj: Any) -> Any:
    if isinstance(obj, pd.DataFrame):
        return [_sanitize_json(r) for r in obj.to_dict(orient="records")]
    if isinstance(obj, pd.Series):
        return _sanitize_json(obj.to_dict())
    if isinstance(obj, dict):
        return {str(k): _sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_json(v) for v in obj]
    if isinstance(obj, (float, np.floating)):
        return float(obj) if np.isfinite(obj) else None
    if isinstance(obj, (int, np.integer)):
        return int(obj)
    if isinstance(obj, (bool, np.bool_)):
        return bool(obj)
    if obj is None or isinstance(obj, str):
        return obj
    try:
        if pd.isna(obj):
            return None
    except (TypeError, ValueError):
        pass
    return str(obj)


def _svg_line_chart(
    dates: list[str],
    series_map: list[tuple[str, list[float | None], str]],
    title: str,
    y_pct: bool = False,
) -> str:
    valid_vals = [v for _, ys, _ in series_map for v in ys if v is not None and np.isfinite(v)]
    if not dates or not valid_vals:
        return f'<div class="chart-box"><h3>{escape(title)}</h3><p class="empty">暂无有效绘图数据。</p></div>'
    low, high = min(valid_vals), max(valid_vals)
    pad = (high - low) * 0.08 if high > low else 0.05
    low -= pad
    high += pad
    spread = high - low or 1.0
    n = max(1, len(dates) - 1)

    def xy(i: int, y: float) -> tuple[float, float]:
        return 68.0 + 780.0 * i / n, 245.0 - 185.0 * (y - low) / spread

    grid = []
    for step in range(5):
        val = low + spread * step / 4.0
        _, y = xy(0, val)
        lbl = f"{val * 100:.1f}%" if y_pct else f"{val:.3f}"
        grid.append(f'<line x1="68" y1="{y:.1f}" x2="848" y2="{y:.1f}" stroke="#e2e8f0" stroke-width="1"/>')
        grid.append(f'<text x="62" y="{y + 4:.1f}" text-anchor="end" fill="#64748b" font-size="11">{lbl}</text>')

    lines = []
    legend = []
    for idx, (name, ys, color) in enumerate(series_map):
        # Split into contiguous valid segments; NEVER draw a line across None/NaN valuation gaps.
        segments: list[list[tuple[int, float]]] = []
        current: list[tuple[int, float]] = []
        for i, v in enumerate(ys):
            if v is not None and np.isfinite(v):
                current.append((i, float(v)))
            else:
                if current:
                    segments.append(current)
                    current = []
        if current:
            segments.append(current)
        if not segments:
            continue
        for seg in segments:
            if len(seg) >= 2:
                poly = " ".join(f"{xy(i, v)[0]:.1f},{xy(i, v)[1]:.1f}" for i, v in seg)
                lines.append(f'<polyline data-series="{escape(name)}" points="{poly}" fill="none" stroke="{color}" stroke-width="2.1"/>')
            else:
                cx, cy = xy(seg[0][0], seg[0][1])
                lines.append(f'<circle data-series="{escape(name)}" cx="{cx:.1f}" cy="{cy:.1f}" r="2.5" fill="{color}"/>')
        lx = 68 + (idx % 5) * 155
        ly = 18 + (idx // 5) * 16
        legend.append(f'<rect x="{lx}" y="{ly - 8}" width="12" height="3" fill="{color}"/>')
        legend.append(f'<text x="{lx + 16}" y="{ly - 3}" fill="#1e293b" font-size="11">{escape(name)}</text>')

    x_labels = [
        f'<text x="68" y="268" fill="#475569" font-size="11">{escape(dates[0])}</text>',
        f'<text x="848" y="268" text-anchor="end" fill="#475569" font-size="11">{escape(dates[-1])}</text>',
    ]
    if len(dates) >= 3:
        mid = dates[len(dates) // 2]
        x_labels.append(f'<text x="458" y="268" text-anchor="middle" fill="#475569" font-size="11">{escape(mid)}</text>')

    svg = (
        f'<svg viewBox="0 0 880 282" role="img" aria-label="{escape(title)}">'
        + "".join(grid + lines + legend + x_labels)
        + "</svg>"
    )
    return f'<div class="chart-box"><h3>{escape(title)}</h3>{svg}</div>'


def _svg_bar_chart(
    categories: list[str],
    series_list: list[tuple[str, list[float | None], str]],
    title: str,
    y_pct: bool = False,
) -> str:
    valid_vals = [v for _, ys, _ in series_list for v in ys if v is not None and np.isfinite(v)]
    if not categories or not valid_vals:
        return f'<div class="chart-box"><h3>{escape(title)}</h3><p class="empty">暂无有效绘图数据。</p></div>'
    low = min(0.0, min(valid_vals))
    high = max(0.0, max(valid_vals))
    if high == low:
        high += 0.05
        low -= 0.05
    spread = high - low
    y_zero = 235.0 - 175.0 * (0.0 - low) / spread

    grid = []
    for step in range(5):
        val = low + spread * step / 4.0
        y = 235.0 - 175.0 * (val - low) / spread
        lbl = f"{val * 100:.1f}%" if y_pct else f"{val:.3f}"
        grid.append(f'<line x1="68" y1="{y:.1f}" x2="848" y2="{y:.1f}" stroke="#e2e8f0" stroke-width="1"/>')
        grid.append(f'<text x="62" y="{y + 4:.1f}" text-anchor="end" fill="#64748b" font-size="11">{lbl}</text>')
    grid.append(f'<line x1="68" y1="{y_zero:.1f}" x2="848" y2="{y_zero:.1f}" stroke="#94a3b8" stroke-width="1.2"/>')

    n_cat = len(categories)
    n_ser = max(1, len(series_list))
    slot_w = 780.0 / max(1, n_cat)
    bar_w = min(36.0, (slot_w * 0.72) / n_ser)
    bars = []
    x_labels = []
    for ci, cat in enumerate(categories):
        cx = 68.0 + ci * slot_w + slot_w / 2.0
        start_x = cx - (bar_w * n_ser) / 2.0
        for si, (_, ys, color) in enumerate(series_list):
            v = ys[ci] if ci < len(ys) else None
            if v is None or not np.isfinite(v):
                continue
            y_val = 235.0 - 175.0 * (v - low) / spread
            y_top = min(y_zero, y_val)
            h = max(1.0, abs(y_val - y_zero))
            bx = start_x + si * bar_w
            bars.append(f'<rect x="{bx:.1f}" y="{y_top:.1f}" width="{bar_w - 2:.1f}" height="{h:.1f}" fill="{color}" rx="2"/>')
        short_cat = cat if len(cat) <= 14 else cat[:13] + "…"
        x_labels.append(f'<text x="{cx:.1f}" y="258" text-anchor="middle" fill="#475569" font-size="11">{escape(short_cat)}</text>')

    legend = []
    for si, (name, _, color) in enumerate(series_list):
        lx = 68 + (si % 5) * 155
        ly = 18 + (si // 5) * 16
        legend.append(f'<rect x="{lx}" y="{ly - 8}" width="10" height="10" fill="{color}" rx="2"/>')
        legend.append(f'<text x="{lx + 15}" y="{ly + 1}" fill="#1e293b" font-size="11">{escape(name)}</text>')

    svg = (
        f'<svg viewBox="0 0 880 276" role="img" aria-label="{escape(title)}">'
        + "".join(grid + bars + legend + x_labels)
        + "</svg>"
    )
    return f'<div class="chart-box"><h3>{escape(title)}</h3>{svg}</div>'


def _html_table(headers: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return '<p class="empty">暂无记录。</p>'
    th = "".join(f"<th>{escape(h)}</th>" for h in headers)
    trs = []
    for row in rows:
        tds = "".join(f"<td>{escape(str(c))}</td>" for c in row)
        trs.append(f"<tr>{tds}</tr>")
    return f'<div class="table-wrap"><table><thead><tr>{th}</tr></thead><tbody>{"".join(trs)}</tbody></table></div>'


def _build_html(config: LabCLIConfig, result: dict[str, Any]) -> str:
    pit = result["point_in_time"]
    cost = result["cost_model"]
    scope = result["sample_scope"]
    bench = result.get("benchmark_info") or {}
    comp = result["comparison"]
    runs = result["runs"]
    primary_run = next((r for r in runs if r["summary"]["valid_periods"] > 0), runs[0] if runs else None)

    # 1. Summary comparison table
    comp_headers = [
        "全期排名", "因子", "股票池", "中性化", "状态", "组合状态", "有效期", "无效/未完成",
        "RankIC均值", "ICIR", "胜率", "单调性", "多空费前", "多空费后", "平均双边换手", "平均有效股数",
    ]
    comp_rows = [
        [
            str(r["full_period_rank"]) if r.get("full_period_rank") is not None else ("不参与排名" if r.get("portfolio_status") == "incomplete_unpriceable" else "—"),
            r["factor"], r["pool"], r["neutralize"], r["status"], str(r.get("portfolio_status") or "complete"),
            str(r["valid_periods"]), f"{r['invalid_periods']}/{r['incomplete_periods']}",
            _fmt_num(r["mean_rank_ic"]), _fmt_num(r["icir"]),
            _fmt_num(r["positive_fraction"], pct=True), _fmt_num(r["monotonicity"], 2),
            _fmt_num(r["ls_cum_return_gross"], pct=True), _fmt_num(r["ls_cum_return_net"], pct=True),
            _fmt_num(r["avg_top_two_way_turnover"], pct=True), _fmt_num(r["mean_valid_stocks"], 1),
        ]
        for r in comp
    ]

    # 2. Group NAV chart (for primary run)
    group_nav_html = ""
    if primary_run and primary_run["group_nav"]:
        gnav = primary_run["group_nav"]
        g_dates = [r.get("date") or r.get("return_end_date") or "" for r in gnav]
        q_count = config.quantiles[0]
        g_series = [
            (f"Q{q} (费前)", [r.get(f"Q{q}_nav_gross") for r in gnav], PALETTE[(q - 1) % len(PALETTE)])
            for q in range(1, q_count + 1)
        ]
        g_series.append(("多空(费前)", [r.get("ls_nav_gross") for r in gnav], "#111827"))
        g_series.append(("多空(费后)", [r.get("ls_nav_net") for r in gnav], "#dc2626"))
        group_nav_html = _svg_line_chart(
            g_dates, g_series,
            f"分组净值与多空费前/费后对比（主视图: {primary_run['run_key']}）",
        )
    else:
        group_nav_html = '<div class="chart-box"><h3>分组净值</h3><p class="empty">无有效分组净值数据。</p></div>'

    # 3. IC Decay chart
    decay_html = ""
    if primary_run and primary_run["ic_decay"]:
        dec = primary_run["ic_decay"]
        cats = [f"H={r['horizon']}" for r in dec]
        decay_html = _svg_bar_chart(
            cats,
            [
                ("Mean RankIC", [r.get("mean_rank_ic") for r in dec], "#165069"),
                ("Rank ICIR", [r.get("rank_icir", r.get("icir")) for r in dec], "#2a7f62"),
            ],
            f"IC 衰减分析（主视图: {primary_run['run_key']}）",
        )
    else:
        decay_html = '<div class="chart-box"><h3>IC 衰减</h3><p class="empty">无有效 IC 衰减数据。</p></div>'

    # 4. Rolling IC & Yearly chart/table
    rolling_html = ""
    yearly_table_html = ""
    if primary_run and primary_run["periods"]:
        p_valid = [r for r in primary_run["periods"] if r["status"] == "valid"]
        p_dates = [r.get("signal_date") or "" for r in p_valid]
        rolling_html = _svg_line_chart(
            p_dates,
            [
                ("逐期 RankIC", [r.get("rank_ic") for r in p_valid], "#94a3b8"),
                (f"{config.rolling_window}期滚动 RankIC", [r.get("rolling_ic") for r in p_valid], "#165069"),
            ],
            f"逐期与滚动 RankIC（主视图: {primary_run['run_key']}）",
        )
    else:
        rolling_html = '<div class="chart-box"><h3>滚动 RankIC</h3><p class="empty">无有效逐期 RankIC。</p></div>'

    yearly_rows = [
        [
            r["run_key"], str(r.get("year", "")), str(r.get("valid_periods", 0)),
            _fmt_num(r.get("mean_rank_ic")), _fmt_num(r.get("rank_icir", r.get("icir"))),
            _fmt_num(r.get("positive_fraction", r.get("rank_positive_ratio")), pct=True),
            _fmt_num(r.get("ls_return_gross"), pct=True), _fmt_num(r.get("ls_return_net"), pct=True),
            _fmt_num(r.get("mean_valid_stocks"), 1),
        ]
        for r in result["tables"]["yearly"]
    ]
    yearly_table_html = _html_table(
        ["组合(因子|池|中性化)", "年份", "有效期", "RankIC均值", "ICIR", "胜率", "多空费前", "多空费后", "平均有效股数"],
        yearly_rows,
    )

    # 5. Raw vs Neutralized comparison chart
    neut_cats = sorted({f"{r['factor']}|{r['pool']}" for r in comp})
    neut_modes = list(config.neutralization_modes)
    comp_lookup = {(f"{r['factor']}|{r['pool']}", r["neutralize"]): r for r in comp}
    neut_series = [
        (
            f"RankIC ({m})",
            [comp_lookup.get((cat, m), {}).get("mean_rank_ic") for cat in neut_cats],
            PALETTE[idx % len(PALETTE)],
        )
        for idx, m in enumerate(neut_modes)
    ]
    raw_vs_neut_html = _svg_bar_chart(neut_cats, neut_series, "原始 vs 中性化 / 多池对照（Mean RankIC）")

    # 6. Turnover & Cost chart
    turnover_html = ""
    if primary_run and primary_run["turnover_cost"]:
        tc = primary_run["turnover_cost"]
        tc_dates = [r.get("date") or r.get("signal_date") or "" for r in tc]
        turnover_html = _svg_line_chart(
            tc_dates,
            [
                ("多头双边换手", [r.get("long_turnover") for r in tc], "#c87d20"),
                ("空头双边换手", [r.get("short_turnover") for r in tc], "#8e44ad"),
            ],
            f"分层组合换手率趋势（主视图: {primary_run['run_key']}）",
            y_pct=True,
        )
    else:
        turnover_html = '<div class="chart-box"><h3>换手与费用</h3><p class="empty">无有效换手记录。</p></div>'

    # 7. Diagnostics & Missingness summary (top 25 rows)
    diag_rows = [
        [
            r["run_key"], str(r.get("signal_date") or ""), str(r.get("entry_date") or "—"),
            str(r.get("return_end_date") or "待定"), str(r.get("status") or ""),
            str(r.get("n_pool", 0)), str(r.get("n_valid", 0)),
            str(r.get("n_missing_factor", 0)), str(r.get("n_missing_price", 0)),
            str(r.get("unknown_universe", 0)), _fmt_num(r.get("coverage"), pct=True), str(r.get("reason") or ""),
        ]
        for r in result["tables"]["diagnostics"][:40]
    ]
    diag_html = _html_table(
        ["组合", "观测日(signal)", "成交日(entry)", "收益终点(return_end)", "状态", "池分母", "有效股数", "缺因子", "缺价格", "在市未知", "覆盖率", "原因"],
        diag_rows,
    )

    breaks = result.get("valuation_breaks") or []
    break_rows = [
        [
            str(b.get("run_key") or ""),
            str(b.get("leg") or ""),
            str(b.get("status") or "incomplete"),
            str(b.get("break_date") or "未知"),
            " 至 ".join(b["valid_range"]) if b.get("valid_range") else "无有效区间",
            str(b.get("reason") or ""),
        ]
        for b in breaks
    ]
    unpriceable = result.get("unpriceable_events") or []
    unpriceable_rows = [
        [
            str(e.get("run_key") or ""),
            str(e.get("date") or ""),
            str(e.get("leg") or ""),
            str(e.get("stock_code") or ""),
            str(e.get("reason") or ""),
        ]
        for e in unpriceable[:50]
    ]
    breaks_html = (
        '<div class="warn-box"><strong>估值中断与不完整序列披露（断点后保持空，全期指标不可用且不参与全期排名，图表不连线）：</strong></div>'
        + _html_table(["组合", "受影响腿", "状态", "断点日期", "有效区间", "中断原因"], break_rows)
        + (_html_table(["组合", "断点日期", "受影响腿", "股票代码", "无法估值原因"], unpriceable_rows) if unpriceable_rows else "")
        if (break_rows or unpriceable_rows)
        else '<p class="empty">无持仓估值中断记录。</p>'
    )

    warnings_li = "".join(f"<li>{escape(str(w))}</li>" for w in result["warnings"])

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>因子深度研究报告 (factor-lab)</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; color: #1e293b; background: #f8fafc; margin: 0; padding: 24px; line-height: 1.55; }}
  .container {{ max-width: 1140px; margin: 0 auto; }}
  h1 {{ font-size: 24px; color: #0f172a; margin: 0 0 8px; }}
  h2 {{ font-size: 18px; color: #0f172a; margin: 28px 0 12px; border-left: 4px solid #165069; padding-left: 10px; }}
  h3 {{ font-size: 15px; color: #334155; margin: 0 0 10px; }}
  .meta-bar {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; margin: 16px 0 22px; }}
  .card {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 12px 14px; }}
  .card .k {{ font-size: 12px; color: #64748b; }}
  .card .v {{ font-size: 15px; font-weight: 600; color: #0f172a; margin-top: 4px; word-break: break-all; }}
  .chart-box {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 16px; margin-bottom: 16px; }}
  svg {{ width: 100%; height: auto; display: block; }}
  .table-wrap {{ overflow-x: auto; background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; margin-bottom: 16px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th {{ background: #183a54; color: #fff; text-align: left; padding: 8px 10px; white-space: nowrap; }}
  td {{ border-top: 1px solid #e2e8f0; padding: 7px 10px; white-space: nowrap; }}
  tr:nth-child(even) td {{ background: #f8fafc; }}
  .warn-box {{ background: #fffbeb; border: 1px solid #fcd34d; border-radius: 8px; padding: 14px 18px; }}
  .warn-box ul {{ margin: 6px 0 0; padding-left: 20px; }}
  .links {{ margin-top: 18px; font-size: 13px; color: #475569; }}
  .links a {{ color: #165069; text-decoration: none; margin-right: 12px; }}
  .empty {{ color: #64748b; font-size: 13px; }}
</style>
</head>
<body>
<div class="container">
  <h1>因子深度研究报告（factor-lab）</h1>
  <div class="meta-bar">
    <div class="card"><div class="k">运行状态 / 引擎后端</div><div class="v">{escape(result['status'])} · {escape(result['backends']['engine'])}</div></div>
    <div class="card"><div class="k">观测区间（含首尾）</div><div class="v">{escape(pit['observation_start'])} 至 {escape(pit['observation_end'])}</div></div>
    <div class="card"><div class="k">报告截止日 / 价格截止</div><div class="v">as_of: {escape(str(pit.get('as_of_date') or '—'))} · price: {escape(str(pit.get('price_through') or '—'))}</div></div>
    <div class="card"><div class="k">快照版本 / 成交模式</div><div class="v">{escape(str(pit.get('snapshot_version')))} · {escape(str(pit.get('execution_mode')))}</div></div>
    <div class="card"><div class="k">同口径样本 / 最低有效股数</div><div class="v">{'是（共同样本对齐）' if scope['same_scope'] else '否'} · min={scope['min_stocks']}</div></div>
    <div class="card"><div class="k">交易成本假设（双边）</div><div class="v">{cost['round_trip_bps']:.1f} bps（含滑点 {cost['slippage_bps']:.1f} bps/单边）</div></div>
    <div class="card"><div class="k">基准口径声明</div><div class="v">{escape(str(bench.get('benchmark_label') or '同池等权（非官方指数）'))}</div></div>
  </div>

  <h2>1. 批量因子 / 多池 / 中性化总览</h2>
  {_html_table(comp_headers, comp_rows)}

  <h2>2. 分组净值与多空表现</h2>
  {group_nav_html}

  <h2>3. IC 衰减分析</h2>
  {decay_html}

  <h2>4. 滚动 RankIC 与分年表现</h2>
  {rolling_html}
  {yearly_table_html}

  <h2>5. 原始 vs 中性化与多池对照</h2>
  {raw_vs_neut_html}

  <h2>6. 换手率与费用拖累</h2>
  {turnover_html}

  <h2>7. 样本分母、日期区分与数据缺失诊断（前 40 条）</h2>
  {diag_html}

  <h2>8. 持仓估值中断与不完整腿披露</h2>
  {breaks_html}

  <h2>9. 时点、缺失与成本限制声明</h2>
  <div class="warn-box">
    <strong>研究口径与风控提示：</strong>
    <ul>{warnings_li}</ul>
  </div>

  <div class="links">
    交付文件：
    <a href="factor_lab.xlsx">factor_lab.xlsx</a>
    <a href="summary.csv">summary.csv</a>
    <a href="periods.csv">periods.csv</a>
    <a href="group_nav.csv">group_nav.csv</a>
    <a href="ic_decay.csv">ic_decay.csv</a>
    <a href="yearly.csv">yearly.csv</a>
    <a href="turnover_cost.csv">turnover_cost.csv</a>
    <a href="rebalance_log.csv">rebalance_log.csv</a>
    <a href="unpriceable_events.csv">unpriceable_events.csv</a>
    <a href="diagnostics.csv">diagnostics.csv</a>
    <a href="metadata.json">metadata.json</a>
    <a href="report.md">report.md</a>
  </div>
</div>
</body>
</html>
"""


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8-sig")
        return
    fieldnames: list[str] = []
    seen = set()
    for r in rows:
        for k in r.keys():
            if k not in seen:
                seen.add(k)
                fieldnames.append(k)
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in fieldnames})


def _write_excel(path: Path, config: LabCLIConfig, result: dict[str, Any], metadata: dict[str, Any]) -> None:
    wb = openpyxl.Workbook()
    ws_sum = wb.active
    ws_sum.title = "Summary"

    sheet_map = [
        ("Summary", result["tables"]["summary"]),
        ("Periods", result["tables"]["periods"]),
        ("Group_NAV", result["tables"]["group_nav"]),
        ("IC_Decay", result["tables"]["ic_decay"]),
        ("Yearly", result["tables"]["yearly"]),
        ("Turnover_Cost", result["tables"]["turnover_cost"]),
        ("Rebalance_Log", result["tables"].get("rebalance_log") or []),
        ("Unpriceable_Events", result["tables"].get("unpriceable_events") or []),
        ("Diagnostics", result["tables"]["diagnostics"]),
        ("Valuation_Breaks", result.get("valuation_breaks") or []),
    ]

    header_font = Font(name="Arial", bold=True, size=10, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="183A54")
    body_font = Font(name="Arial", size=10, color="1E293B")

    for idx, (sheet_name, rows) in enumerate(sheet_map):
        ws = ws_sum if idx == 0 else wb.create_sheet(sheet_name)
        if not rows:
            ws.append(["info"])
            ws.append(["暂无数据"])
        else:
            cols: list[str] = []
            seen = set()
            for r in rows:
                for k in r.keys():
                    if k not in seen:
                        seen.add(k)
                        cols.append(k)
            ws.append(cols)
            for r in rows:
                excel_row = []
                for c in cols:
                    val = r.get(c)
                    if isinstance(val, (list, tuple)):
                        excel_row.append(" 至 ".join(str(x) for x in val))
                    elif isinstance(val, dict):
                        excel_row.append(json.dumps(val, ensure_ascii=False))
                    else:
                        excel_row.append(val)
                ws.append(excel_row)
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        for cell in ws[1]:
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(vertical="center")
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                cell.font = body_font
        for col in ws.columns:
            letter = col[0].column_letter
            ws.column_dimensions[letter].width = 18

    ws_meta = wb.create_sheet("Metadata")
    ws_meta.append(["key", "value"])
    meta_pairs = [
        ("schema_version", metadata["schema_version"]),
        ("report_format_version", metadata["software"]["report_format_version"]),
        ("plugin_version", metadata["software"].get("plugin_version")),
        ("run_id", metadata["run_id"]),
        ("status", result["status"]),
        ("engine_backend", result["backends"]["engine"]),
        ("data_backend", result["backends"]["data"]),
        ("observation_start", config.start),
        ("observation_end", config.end),
        ("as_of_date", result["point_in_time"].get("as_of_date")),
        ("price_through", result["point_in_time"].get("price_through")),
        ("calendar_through", result["point_in_time"].get("calendar_through")),
        ("execution_mode", config.execution_mode),
        ("snapshot_version", result["point_in_time"].get("snapshot_version")),
        ("same_scope", str(config.same_scope)),
        ("round_trip_bps", config.cost.round_trip_bps),
        ("cost_limitations", config.cost.note),
    ]
    for k, v in meta_pairs:
        ws_meta.append([k, "" if v is None else str(v)])
    for w in result["warnings"]:
        ws_meta.append(["warning", str(w)])
    ws_meta.column_dimensions["A"].width = 24
    ws_meta.column_dimensions["B"].width = 96

    wb.save(path)
    wb.close()


def _build_markdown(config: LabCLIConfig, result: dict[str, Any]) -> str:
    pit = result["point_in_time"]
    cost = result["cost_model"]
    bench = result.get("benchmark_info") or {}
    lines = [
        "# 因子深度研究报告（factor-lab）",
        "",
        f"**状态：{result['status']}**（引擎：`{result['backends']['engine']}`，数据：`{result['backends']['data']}`）",
        "",
        f"- 因子：{', '.join(config.factors)}",
        f"- 股票池：{', '.join(p.name for p in config.pools)}；中性化：{', '.join(config.neutralization_modes)}",
        f"- 观测区间（signal_date，含首尾）：{config.start} 至 {config.end}（观测频 {config.obs_freq} / 调仓频 {config.rebalance_freq} / 成交 {config.execution_mode}）",
        f"- 报告截止日（as_of_date）：{pit.get('as_of_date') or '—'}；价格截止（price_through）：{pit.get('price_through') or '—'}；日历截止：{pit.get('calendar_through') or '—'}",
        f"- 实际收益终点范围（return_end_date）：{' 至 '.join(pit['return_end_range']) if pit.get('return_end_range') else '不可用'}",
        f"- 快照版本：{pit.get('snapshot_version')}；同口径对齐：{'是' if config.same_scope else '否'}；每期最低有效股数：{config.min_stocks}",
        f"- 交易成本假设：双边 {cost['round_trip_bps']:.1f} bps（买佣 {cost['buy_fee']*10000:.1f} / 卖佣 {cost['sell_fee']*10000:.1f} / 印花税 {cost['stamp_duty']*10000:.1f} / 单边滑点 {cost['slippage_bps']:.1f} bps）",
        f"- 基准口径：{bench.get('benchmark_label') or '同池等权（非官方指数）'}",
        "",
        "## 汇总对比",
        "",
        "| 因子 | 股票池 | 中性化 | 状态 | 有效期 | RankIC均值 | ICIR | 胜率 | 单调性 | 多空费前 | 多空费后 | 平均双边换手 | 平均有效股数 |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in result["comparison"]:
        lines.append(
            f"| {r['factor']} | {r['pool']} | {r['neutralize']} | {r['status']} | {r['valid_periods']} | "
            f"{_fmt_num(r['mean_rank_ic'])} | {_fmt_num(r['icir'])} | {_fmt_num(r['positive_fraction'], pct=True)} | "
            f"{_fmt_num(r['monotonicity'], 2)} | {_fmt_num(r['ls_cum_return_gross'], pct=True)} | "
            f"{_fmt_num(r['ls_cum_return_net'], pct=True)} | {_fmt_num(r['avg_top_two_way_turnover'], pct=True)} | "
            f"{_fmt_num(r['mean_valid_stocks'], 1)} |"
        )
    breaks = result.get("valuation_breaks") or []
    if breaks:
        lines += [
            "",
            "## 持仓估值中断与不完整腿披露",
            "",
            "| 组合 | 受影响腿 | 状态 | 断点日期 | 有效区间 | 原因 |",
            "|---|---|---|---|---|---|",
        ]
        for b in breaks:
            vr = " 至 ".join(b["valid_range"]) if b.get("valid_range") else "无有效区间"
            lines.append(
                f"| {b.get('run_key')} | {b.get('leg')} | {b.get('status')} | {b.get('break_date') or '未知'} | {vr} | {b.get('reason')} |"
            )

    lines += [
        "",
        "## 交付产物",
        "",
        "- 离线中文图表报告：`report.html`",
        "- 多表 Excel 工作簿：`factor_lab.xlsx`",
        "- 明细 CSV：`summary.csv`、`periods.csv`、`group_nav.csv`、`ic_decay.csv`、`yearly.csv`、`turnover_cost.csv`、`diagnostics.csv`",
        "- 可复算元数据：`metadata.json`",
        "",
        "## 限制与缺失提示",
        "",
    ]
    lines.extend(f"- {w}" for w in result["warnings"])
    return "\n".join(lines) + "\n"


def publish_lab_reports(
    out_parent: Path,
    config: LabCLIConfig,
    result: dict[str, Any],
    *,
    run_id: str | None = None,
) -> Path:
    """Atomically publish HTML, Excel, CSVs, Markdown and reproducible metadata.json."""
    out_parent.mkdir(parents=True, exist_ok=True)
    task_id = run_id or str(uuid.uuid4())
    target_dir = out_parent / task_id

    metadata = _sanitize_json({
        "schema_version": SCHEMA_VERSION,
        "run_id": task_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": result["status"],
        "software": {
            "plugin_version": _plugin_version(),
            "report_format_version": REPORT_FORMAT_VERSION,
            "report_version": REPORT_VERSION,
            "python": platform.python_version(),
            "numpy": np.__version__,
            "pandas": pd.__version__,
            "openpyxl": openpyxl.__version__,
        },
        "backends": result["backends"],
        "parameters": config.to_dict(),
        "point_in_time": result["point_in_time"],
        "benchmark_info": result.get("benchmark_info"),
        "cost_model": result["cost_model"],
        "sample_scope": result["sample_scope"],
        "comparison": result["comparison"],
        "downstream_payloads": result.get("downstream_payloads") or {},
        "portfolio_complete": result.get("portfolio_complete", True),
        "valuation_breaks": result.get("valuation_breaks") or [],
        "unpriceable_events": result.get("unpriceable_events") or [],
        "input_meta": result.get("input_meta") or {},
        "warnings": result["warnings"],
    })
    # Verify strict JSON before staging
    json.dumps(metadata, ensure_ascii=False, allow_nan=False)

    with tempfile.TemporaryDirectory(prefix=".factor-lab-", dir=out_parent) as tmp:
        staging = Path(tmp) / "bundle"
        staging.mkdir()

        for table_name in (
            "summary", "periods", "group_nav", "ic_decay", "yearly",
            "turnover_cost", "rebalance_log", "unpriceable_events", "diagnostics",
        ):
            _write_csv(staging / f"{table_name}.csv", result["tables"].get(table_name) or [])

        (staging / "report.html").write_text(_build_html(config, result), encoding="utf-8")
        (staging / "report.md").write_text(_build_markdown(config, result), encoding="utf-8")
        _write_excel(staging / "factor_lab.xlsx", config, result, metadata)

        # Record artifact SHA-256 hashes inside metadata.json for reproducibility
        artifacts = {}
        for f in sorted(staging.iterdir()):
            if f.is_file():
                artifacts[f.name] = _sha256_bytes(f.read_bytes())
        metadata["artifacts"] = artifacts
        meta_text = json.dumps(metadata, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        (staging / "metadata.json").write_text(meta_text, encoding="utf-8")

        if target_dir.exists():
            raise FileExistsError(f"目标输出目录已存在: {target_dir}")
        staging.rename(target_dir)

    return target_dir
