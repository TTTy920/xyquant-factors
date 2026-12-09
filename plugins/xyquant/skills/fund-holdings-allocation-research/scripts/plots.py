"""Local figures for the fund holdings skill."""

from pathlib import Path


BLUE = "#1d5e88"
ORANGE = "#a55130"
GRAY = "#7c8b9a"
INK = "#1d3246"
MUTED = "#4b5e73"


def _select_signed(rows, key, limit):
    positive = sorted((row for row in rows if row[key] > 1e-9), key=lambda row: -row[key])[:limit]
    negative = sorted((row for row in rows if row[key] < -1e-9), key=lambda row: row[key])[:limit]
    return sorted(positive + negative, key=lambda row: row[key])


def _profile_spec(fund):
    fund = fund.get("fund", fund)
    if fund.get("status") != "ok":
        return None
    ordered = sorted(fund["industries"], key=lambda row: (row["sector"] != "未分类", row["fund_pct"]))
    scope = "完整持仓" if fund["scope"] == "full" else "已披露重仓股"
    if not any(row["fund_pct"] > 0 for row in ordered):
        return None
    return {
        "title": "申万一级行业配置",
        "subtitle": f"报告期 {fund['period']}　｜　{scope}",
        "note": "单位为股票资产权重。未分类单列。",
        "xlabel": "占股票总市值比例（%）",
        "rows": [(row["sector"], row["fund_pct"], GRAY if row["sector"] == "未分类" else BLUE)
                 for row in ordered],
        "signed": False,
    }


def _compare_spec(result):
    if result.get("status") != "ok":
        return _profile_spec(result["fund"])
    fund, benchmark = result["fund"], result["benchmark"]
    heavy = fund["scope"] == "heavy"
    rows = []
    for row in result["industries"]:
        if row["gap_pp"] is None:
            continue
        if heavy:
            # Plot only the bound that the available portion establishes.
            if row["direction"] not in {"超配", "低配"}:
                continue
            point = row["gap_lower_pp"] if row["direction"] == "超配" else row["gap_upper_pp"]
        else:
            point = row["gap_pp"]
        rows.append({"sector": row["sector"], "value": point, "direction": row["direction"]})
    chosen = _select_signed(rows, "value", 5)
    if not chosen:
        return _profile_spec(fund)
    subtitle = f"报告期 {fund['period']}　｜　基准 {benchmark.get('index') or '比较指数'}"
    if heavy:
        xlabel = "已能确认的超配或低配幅度下限（百分点）"
        note = "使用已披露重仓股与尚未确认的股票资产计算区间。"
    else:
        xlabel = "基金行业权重减基准行业权重（百分点）"
        note = "图示已分类持仓的权重差，灰色表示方向待确认。"
    return {
        "title": "基金行业超低配",
        "subtitle": subtitle,
        "note": note,
        "xlabel": xlabel,
        "rows": [(row["sector"], row["value"], GRAY if row["direction"] == "待确认"
                  else BLUE if row["value"] > 0 else ORANGE) for row in chosen],
        "signed": True,
    }


def _changes_spec(result):
    if result.get("status") != "ok":
        return None
    rows = _select_signed(result["industries"], "gap_change_pp", 5)
    if not rows:
        return None
    start, end = (result[key]["fund"]["period"] for key in ("before", "after"))
    return {
        "title": "相对基准的行业超低配变化",
        "subtitle": f"{start} → {end}　｜　完整持仓",
        "note": "超低配变化为基金权重变动减基准权重变动，按未舍入权重计算。",
        "xlabel": "超低配变化（百分点）",
        "rows": [(row["sector"], row["gap_change_pp"], BLUE if row["gap_change_pp"] > 0 else ORANGE)
                 for row in rows],
        "signed": True,
    }


def _format(value, signed):
    if signed:
        if abs(value) >= .01:
            return f"{value:+.2f}"
        if abs(value) < .00001:
            return "+<0.00001" if value > 0 else "−<0.00001"
        return f"{value:+.5f}".rstrip("0")
    if 0 < value < .00001:
        return "<0.00001%"
    return f"{value:.2f}%" if value >= .01 or value == 0 else f"{value:.5f}%"


def render(action, result, path):
    """Write a PNG, returning False when there is no applicable figure."""
    builders = {"profile": _profile_spec, "compare": _compare_spec, "changes": _changes_spec}
    if action not in builders:
        return False
    spec = builders[action](result)
    if not spec:
        return False
    fund_name = (result.get("fund_identity") or {}).get("requested_name")
    if fund_name:
        spec["title"] = f"{fund_name}｜{spec['title']}"

    import matplotlib

    matplotlib.use("Agg")
    from matplotlib import font_manager, pyplot as plt, ticker

    installed = {font.name for font in font_manager.fontManager.ttflist}
    font = next((name for name in ("Microsoft YaHei", "SimHei", "PingFang SC", "Noto Sans CJK SC",
                                  "Microsoft JhengHei", "Source Han Sans SC", "WenQuanYi Zen Hei")
                 if name in installed), None)
    if not font:
        return False

    rows = spec["rows"]
    tick_labels, values, colors = zip(*rows)
    signed = spec["signed"]
    span = max(max(abs(value) for value in values), .01)
    height = min(11, max(4.4, 1.95 + len(rows) * .30))
    with plt.rc_context({"font.family": font, "axes.unicode_minus": False, "font.size": 10,
                         "text.color": INK, "axes.labelcolor": INK, "xtick.color": MUTED,
                         "ytick.color": INK, "figure.facecolor": "white", "axes.facecolor": "white"}):
        fig, ax = plt.subplots(figsize=(10.5, height))
        try:
            fig.subplots_adjust(left=.185, right=.94, top=1 - 1.03/height, bottom=.78/height)
            title_size = 19 if len(spec["title"]) <= 30 else 15
            fig.text(.062, 1 - .40/height, spec["title"], fontsize=title_size, weight="bold", color=INK)
            fig.text(.062, 1 - .73/height, spec["subtitle"], fontsize=10.5, color=MUTED)
            ax.barh(tick_labels, values, color=colors, height=.57, zorder=3)
            ax.grid(axis="x", color="#e3e9ef", zorder=0)
            ax.tick_params(axis="y", length=0, pad=7)
            ax.set_xlim(-1.28*span if signed else 0, 1.28*span)
            if signed:
                ax.axvline(0, color=MUTED, linewidth=.85, zorder=2)
            else:
                ax.xaxis.set_major_formatter(ticker.PercentFormatter(xmax=100, decimals=0))
            ax.set_xlabel(spec["xlabel"], labelpad=8)
            for side in ("left", "right", "top"):
                ax.spines[side].set_visible(False)
            ax.spines["bottom"].set_color("#d0dbe6")
            for i, value in enumerate(values):
                left = value < 0
                gap = (-1 if left else 1)*span*.026
                ax.text(value + gap, i, _format(value, signed), va="center",
                        ha="right" if left else "left", color=INK)
            fig.text(.062, .19/height, spec["note"], fontsize=9, color=MUTED)
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            fig.savefig(path, dpi=170)
        finally:
            plt.close(fig)
    return True
