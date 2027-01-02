"""Client-facing heat map of independently evaluated half-year equity exposures."""

from pathlib import Path
import re
from index_labels import index_label
from plots import BLUE, ORANGE, INK, MUTED, _font, _fund_label, _lines, _bench_lines, _wrap_header, _exclusion_note


def _full_history(report):
    """Check both the requested periods and each source disclosure before plotting."""
    periods = report.get("periods") or []
    if report.get("scope") != "full" or not periods or not all(
            re.fullmatch(r"[0-9]{4}-(06-30|12-31)", str(period)) for period in periods):
        return False
    for obs in report.get("observations") or []:
        fund = obs.get("fund") or {}
        if (obs.get("period") not in periods or fund.get("period", obs["period"]) != obs["period"]
                or obs.get("scope", "full") != "full" or fund.get("scope", "full") != "full"):
            return False
        # Older snapshots omit the per-period scope. Reject partial stock coverage too.
        total = fund.get("weight_sum_pct")
        if obs.get("status") == "ok" and total is not None:
            from allocation import SUM_TOLERANCE_PP, EPSILON
            if not abs(total - 100.0) <= SUM_TOLERANCE_PP + EPSILON:
                return False
    return True


def _label(v):
    if abs(v) <= 1e-9:
        return "0.00"
    if abs(v) < .005:
        return "+<0.01" if v > 0 else "−<0.01"
    return f"{v:+.2f}"


def render(report, pngpath):
    """Plot full-disclosure point estimates. Missing observations stay neutral."""
    from product_scope import guard_report
    report = guard_report(report)
    if report.get("status") != "ok" or not report.get("sectors") or not _full_history(report):
        return False
    periods = report["periods"]
    sectors = [sector for sector in report["sectors"] if sector != "未分类"]
    missing = set(report.get("missing_periods", []))
    comparable = [o for o in report.get("observations", []) if o["status"] == "ok"
                  and o["period"] not in missing and o.get("benchmark", {}) is not None]
    rows = {(o["period"], r["sector"]): r["gap_pp"] for o in comparable
            for r in o["industries"] if r["sector"] in sectors and r.get("gap_pp") is not None}
    if not rows:
        return False
    valid = {period for period, _ in rows}
    import matplotlib as mpl
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.colors import LinearSegmentedColormap
    from matplotlib.figure import Figure
    from matplotlib.patches import Rectangle

    font = _font()
    if not font:
        return False
    adjacent = set(zip(periods, periods[1:]))
    switch = {x["to_period"]: x for x in report.get("benchmark_switches", [])
              if x["equity_mix_changed"] and not report.get("benchmark_override")
              and (x["from_period"], x["to_period"]) in adjacent}
    name = _fund_label(report) or "基金"
    n, k = len(periods), len(sectors)
    width = max(10.5, 1.8 + n * .97)
    titles = _lines(name + "｜申万一级行业超低配", font, 16, width-.5, bold=True)
    terms = _bench_lines([o for o in comparable if o["period"] in valid])
    if not terms and report.get("benchmark_override"):
        terms = ["本次指定比较指数　" + index_label(None, report["benchmark_override"])]
    subtitles = _wrap_header(terms or ["各期业绩比较基准的权益部分"], font, width-.5)
    notes = ["基金与基准逐期剔除未分类股票，各自归一化至 100%。偏离为基金行业权重减基准行业权重，颜色越深，偏离越大。"]
    excluded = _exclusion_note([o for o in comparable if o["period"] in valid])
    if excluded:
        notes.append(excluded + "各期仅比较已分类股票，解读跨期变化时需考虑分类覆盖差异。")
    if len(valid) < n:
        notes.append("缺少完整持仓或可用基准的期次以横线标记，不补值。跨缺失期不判断偏离的连续性。")
    if switch:
        notes.append("*  表示与上个半年末相比，权益指数或归一化比例发生变化。")
    notes = [line for note in notes for line in _lines(note, font, 9.1, width-.5)]
    shift = (len(titles)-1)*.35 + (len(subtitles)-1)*.25
    header = 1.65 + shift
    footer = .32 + .245*len(notes)
    height = header + k * .305 + footer
    colors = LinearSegmentedColormap.from_list("gap", [ORANGE, "#efc8b4", "#fcfcfc",
                                                        "#bdd9eb", BLUE], N=1025)
    # A shared scale across all periods, softened near zero for readability.
    span = max(max(map(abs, rows.values())), .1)
    with mpl.rc_context({"text.parse_math": False, "font.family": font, "text.color": INK, "font.size": 10,
                         "figure.facecolor": "white", "axes.unicode_minus": False}):
        fig = Figure(figsize=(width, height))
        FigureCanvasAgg(fig)

        def line(x, y, label, **kw):
            fig.text(x / width, 1 - y / height, label, va="center", **kw)

        for i, text in enumerate(titles):
            line(.25, .29 + i * .35, text, fontsize=16, weight="bold")
        for i, text in enumerate(subtitles):
            line(.25, .65 + (len(titles)-1)*.35 + i*.25, text, fontsize=10.5, color=MUTED)
        legend = [("超配", BLUE), ("低配", ORANGE), ("持平", "#fcfcfc"),
                  ("— 缺少可比数据", "#eef2f5")]
        for x, (label, color) in zip((.26, 1.16, 2.06, 2.96), legend):
            fig.add_artist(Rectangle((x/width, 1-(1.07+shift)/height),
                                     .14/width, .14/height, facecolor=color, edgecolor="#bdc9d3",
                                     linewidth=.45, transform=fig.transFigure))
            line(x+.21, 1+shift, label, color=MUTED, fontsize=9.5)
        line(width-.24, 1+shift, f"半年报及年报完整持仓　｜　可比期数  {len(valid)} / {n}　｜　单位  百分点",
             ha="right", color=MUTED, fontsize=9.5)
        ax = fig.add_axes([.22/width, footer/height, (width-.44)/width, k*.305/height])
        ax.set_xlim(-1.14*n/(width-1.58), n)
        ax.set_ylim(k, 0)
        ax.set_axis_off()
        x0 = ax.get_xlim()[0]
        label_x = x0 + .085*n/(width-1.58)
        ax.text(label_x, -.65, "申万一级", ha="left", va="center", weight="bold")
        for j, period in enumerate(periods):
            label = period[:7] + ("*" if period in switch else "")
            ax.text(j+.5, -.65, label, ha="center", va="center", fontsize=9.3, weight="bold",
                    color=INK if period in valid else MUTED)
        for i, sector in enumerate(sectors):
            ax.add_patch(Rectangle((x0, i), -x0, 1, facecolor="#edf2f6" if i % 2 == 0 else "#f6f8fa",
                                   edgecolor="white", lw=1))
            ax.text(label_x, i+.5, sector, va="center", ha="left", color=INK)
            for j, period in enumerate(periods):
                val = rows.get((period, sector))
                if val is None:
                    fill, ink, text = "#eef2f5", "#728597", "—"
                else:
                    magnitude = 0 if abs(val) <= 1e-9 else (abs(val) / span) ** .60
                    fill = colors(.5 + (.5 if val >= 0 else -.5) * magnitude)
                    luminance = sum(c*w for c, w in zip(fill, (.213, .715, .072)))
                    ink, text = ("white" if luminance < .48 else INK), _label(val)
                ax.add_patch(Rectangle((j, i), 1, 1, facecolor=fill, edgecolor="white", lw=1))
                ax.text(j+.5, i+.5, text, ha="center", va="center", color=ink, fontsize=9.1)
        for i, text in enumerate(notes):
            line(.25, height-footer+.265+i*.245, text, fontsize=9.1, color=MUTED)
        path = Path(pngpath)
        path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(path, dpi=175, format="png")
        fig.clear()
    return True
