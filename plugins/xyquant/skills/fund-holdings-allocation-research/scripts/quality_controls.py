"""Explicit checks for March 2025 legacy snapshots and classification coverage.
The alert file only identifies index codes and public display names. Never infer corrections.
"""
from functools import lru_cache
from pathlib import Path
import json

@lru_cache(maxsize=1)
def _watchlist():
    return json.loads(Path(__file__).with_name("legacy_202503.json").read_text("utf-8-sig"))

def legacy_issue(period, code):
    """Legacy raw XYQuant does not certify the repaired snapshot source."""
    if str(period).replace("-", "")[:6] != "202503":
        return None
    code = str(code).upper()
    names = _watchlist()
    if code not in names:
        return None
    name = names[code] or "指数"
    return f"{name}（{code}）的 2025 年 3 月末权重与 2 月逐项相同，尚未核实当月数据，暂不计算行业偏离。"

def classification_peaks(report):
    """One maximum per side, with the correct date. Only use computed observations."""
    obs = report.get("observations") or [report.get("before"), report.get("after")]
    if not any(obs):
        obs = [report]
    peaks = {}
    for row in obs:
        if not row or row.get("status") != "ok":
            continue
        day = row.get("period") or (row.get("fund") or {}).get("period")
        if not day:
            continue
        for side in ("fund", "benchmark"):
            val = (row.get(side) or {}).get("unclassified_pct") or 0.
            if val > peaks.get(side, {}).get("pct", 1e-9):
                peaks[side] = {"period":day, "pct":val}
    return peaks

def coverage_notice(report):
    peaks = classification_peaks(report)
    if not peaks:
        return ""
    multi = report.get("action") in ("history","changes")
    out = []
    for side, label in (("fund", "基金"), ("benchmark", "权益基准")):
        if side in peaks:
            p = peaks[side]
            rate = f"{p['pct']:.2f}%" if p["pct"] >= .005 else "不足 0.01%"
            out.append(label + ("最高" if multi else "") + "剔除" + rate + "（" + p["period"][:7] + "）")
    suffix = "。偏离仅反映各自已分类的股票，跨期差异也可能受分类覆盖变化影响。" if multi else "。偏离仅反映各自已分类的股票。"
    return "未分类股票占比按原组合计算，" + "，".join(out) + suffix

