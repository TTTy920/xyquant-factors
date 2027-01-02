"""Local figures for the fund holdings skill."""

from pathlib import Path
import re

from index_labels import index_label


BLUE = "#1d5e88"
ORANGE = "#a55130"
INK = "#1d3246"
MUTED = "#4b5e73"


def _font():
    from matplotlib import font_manager
    installed = {font.name for font in font_manager.fontManager.ttflist}
    return next((name for name in ("Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC",
                                    "Source Han Sans SC", "Microsoft JhengHei", "SimHei",
                                    "WenQuanYi Zen Hei") if name in installed), None)


def _lines(text, font, size, width, bold=False):
    """Wrap mixed Chinese and index codes to a physical width before laying out the figure."""
    from matplotlib.backends.backend_agg import RendererAgg
    from matplotlib.font_manager import FontProperties
    renderer = RendererAgg(1, 1, 144)
    prop = FontProperties(family=font, size=size, weight="bold" if bold else "normal")
    limit = width * 144 * .97
    lines = []
    current = ""
    for token in re.findall(r"[A-Za-z0-9_.%+-]+|.", text):
        if current and renderer.get_text_width_height_descent(current + token, prop, False)[0] > limit:
            lines.append(current.rstrip())
            current = ""
        current += token if current else token.lstrip()
    return lines + [current]


def _fund_label(report):
    fund = report.get("fund_identity") or {}
    name = fund.get("requested_name") or fund.get("initial_name") or ""
    code = fund.get("requested_code") or fund.get("initial_code") or ""
    return f"{name}  {code}".strip()


def _select_signed(rows, key, limit):
    positive = sorted((row for row in rows if row[key] > 1e-9), key=lambda row: -row[key])[:limit]
    negative = sorted((row for row in rows if row[key] < -1e-9), key=lambda row: row[key])[:limit]
    return sorted(positive + negative, key=lambda row: row[key])


def _raw_formula(raw):
    """Use Wind's original constituents and weights, with readable math separators."""
    text = " ".join(str(raw or "").split())
    text = re.sub(r"\s*[*×]\s*", " × ", text)
    return re.sub(r"(?<=[%％])\s*\+\s*", " + ", text)


def _equity_formula(selection):
    # The name belongs to the weight series. Don't infer a name from the current fund.
    components = selection.get("components") or []
    ratios = selection.get("ratios") or {}
    # JSON keys can be sorted by MCP. Keep the contractual order in both renderers.
    codes = list(dict.fromkeys([c["code"] for c in components if c.get("code") in ratios] + list(ratios)))
    terms = []
    for code in codes:
        label = index_label(selection, code)
        terms.append(f"{label} {ratios[code]:.2%}")
    return "  +  ".join(terms)


def _bench_lines(observations):
    """Describe the actual contract separately from the equity mix used for comparison."""
    groups = []
    for obs in observations:
        selection = obs.get("benchmark_selection") or {}
        context = selection.get("display_contract") or obs.get("contract_context") or {}
        override = selection.get("source") == "指定指数"
        raw = _raw_formula(context.get("raw") if override else selection.get("raw") or context.get("raw"))
        effective = (context if override else selection).get("effective_from")
        period = (obs.get("period") or (obs.get("fund") or {}).get("period") or "")[:7]
        compare = _equity_formula(selection)
        if not compare and not raw:
            continue
        key = (raw, compare, override, effective)
        if groups and groups[-1][0] == key:
            groups[-1][2] = period
        else:
            groups.append([key, period, period])
    subtitles = []
    for (raw, compare, override, effective), start, end in groups:
        prefix = ""
        if len(groups) > 1:
            dates = start if start == end else f"{start} 至 {end}"
            prefix = f"{dates}　" if dates else ""
        if raw:
            kind = "合同基准（仅供参考）" if override else "原始业绩比较基准"
            subtitles.append(f"{prefix}{kind}　{raw}")
        if compare:
            kind = "本次指定比较指数" if override else "归一化权益基准　"
            subtitles.append(f"{prefix}{kind}　{compare}")
    return subtitles


def _wrap_header(lines, font, width):
    output = []
    for line in lines:
        if not line:
            continue
        # Prefer a line break between whole contract legs, not inside an index name.
        wrapped = _lines(line, font, 10.5, width)
        if len(wrapped) == 1 or " + " not in line:
            output.extend(wrapped)
            continue
        parts = re.split(r" +\+ +", line)
        current = parts[0]
        for part in parts[1:]:
            if len(_lines(current+" + "+part, font, 10.5, width)) == 1:
                current += " + " + part
            else:
                output.extend(_lines(current, font, 10.5, width))
                current = "　　　　+ " + part
        output.extend(_lines(current, font, 10.5, width))
    return output


def _exclusion_note(observations, sides=("fund", "benchmark")):
    """Show the original weight removed, with its peak date on multi-period charts."""
    parts = []
    for side in sides:
        pct, period = max(
            ((row[side]["unclassified_pct"], (row.get("fund") or {}).get("period") or row.get("period", ""))
             for row in observations if (row.get(side) or {}).get("unclassified_pct") is not None),
            default=(0, ""),
        )
        if pct > 1e-9:
            label = "基金" if side == "fund" else "基准"
            weight = f"{pct:.2f}%" if pct >= .01 else "不足 0.01%"
            if len(observations) > 1:
                parts.append(f"{label}剔除比例最高为 {weight}（{period[:7]}）")
            else:
                parts.append(f"{label}剔除比例为 {weight}")
    return "，".join(parts) + "。" if parts else ""


def _profile_spec(fund):
    fallback = fund.get("action") == "compare" and fund.get("status") != "ok"
    info = _bench_lines([fund]) if fallback else []
    fund = fund.get("fund", fund)
    if fund.get("status") != "ok":
        return None
    ordered = sorted((row for row in fund["industries"] if row["sector"] != "未分类"),
                     key=lambda row: row["fund_pct"])
    full = fund["scope"] == "full"
    scope = "完整持仓" if full else "已披露重仓股"
    if not any(row["fund_pct"] > 0 for row in ordered):
        return None
    if full:
        note = "剔除未分类股票后，将其余股票权重归一化至 100%。"
        note += _exclusion_note([{"fund": fund}], ("fund",))
    else:
        scope += f"（覆盖股票资产的 {fund['weight_sum_pct']:.2f}%）"
        note = "仅列已披露重仓股的行业权重下限，分母为全部股票市值。"
    if fallback:
        scope += "　｜　本期无法计算相对基准偏离"
    return {
        "title": "申万一级行业配置",
        "subtitle": f"报告期 {fund['period']}　｜　{scope}",
        "bench_lines": info,
        "note": note,
        "xlabel": "占已分类股票市值比例（%）" if full else "已披露重仓股占全部股票市值（%）",
        "rows": [(row["sector"], row["fund_pct"], BLUE) for row in ordered],
        "signed": False,
    }


def _compare_spec(result):
    if result.get("status") != "ok":
        return _profile_spec(result)
    fund = result["fund"]
    if fund["scope"] == "heavy":
        # Show what the report actually disclosed. Confirmed minimum deviations go in the text.
        spec = _profile_spec(result)
        if spec:
            spec["title"] = "季报重仓股的申万一级行业分布"
            spec["bench_lines"] = _bench_lines([result])
            spec["note"] = "各行业仅统计已披露重仓股，占比的分母为全部股票市值。未披露的股票可能增加相应行业权重。"
        return spec
    rows = [dict(sector=r["sector"], value=r["gap_pp"]) for r in result["industries"]
            if r["sector"] != "未分类" and r.get("gap_pp") is not None]
    chosen = _select_signed(rows, "value", 5)
    if not chosen:
        spec = _profile_spec(fund)
        if spec:
            spec["subtitle"] += "　｜　本期行业权重与基准一致"
            spec["bench_lines"] = _bench_lines([result])
        return spec
    subtitle = f'{fund["period"]}　｜　完整持仓'
    xlabel = "基金行业权重减基准行业权重（百分点）"
    note = "基金与基准各自剔除未分类股票后，分别归一化至 100%。正负各列至多五项。"
    note += _exclusion_note([result])
    return {
        "title": "申万一级行业超低配",
        "bench_lines": _bench_lines([result]),
        "subtitle": subtitle,
        "note": note,
        "xlabel": xlabel,
        "rows": [(row["sector"], row["value"], BLUE if row["value"] > 0 else ORANGE)
                 for row in chosen],
        "signed": True,
    }


def _changes_spec(result):
    if result.get("status") != "ok":
        return None
    observations = [result["before"], result["after"]]
    if any(obs["fund"].get("scope") != "full" for obs in observations):
        return None
    rows = _select_signed([r for r in result["industries"] if r["sector"] != "未分类"
                           and r["gap_change_pp"] is not None], "gap_change_pp", 5)
    if not rows:
        return None
    start, end = (result[key]["fund"]["period"] for key in ("before", "after"))
    scope = "权益基准切换" if result.get("equity_mix_changed") else "完整持仓"
    note = "各期基金与基准分别剔除未分类股票并归一化至 100%。基金行业权重变动减同期基准行业权重变动，正负各列至多五项。"
    if result.get("equity_mix_changed"):
        note += "变化包含基准切换影响。"
    note += _exclusion_note(observations)
    return {
        "title": "相对基准的行业超低配变化",
        "subtitle": f"{start} → {end}　｜　{scope}",
        "bench_lines": _bench_lines(observations),
        "note": note,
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
    from product_scope import guard_report
    result = guard_report(result)
    if result.get("status") == "lookthrough_required":
        return False
    builders = {"profile": _profile_spec, "compare": _compare_spec, "changes": _changes_spec}
    if action not in builders:
        return False
    spec = builders[action](result)
    if not spec:
        return False
    if result.get("scope_note"):
        spec["title"] = "直接持股的申万一级行业分布"
        spec["subtitle"] = spec["subtitle"].replace("完整持仓", "全部直接持股")
        spec["note"] = result["scope_note"] + spec.get("note", "")
    fund_name = _fund_label(result)
    if fund_name:
        spec["title"] = f"{fund_name}｜{spec['title']}"

    import matplotlib

    matplotlib.use("Agg")
    from matplotlib import pyplot as plt, ticker
    from matplotlib.patches import Rectangle
    font = _font()
    if not font:
        return False

    rows = spec["rows"]
    tick_labels, values, colors = zip(*rows)
    signed = spec["signed"]
    span = max(max(abs(value) for value in values), .01)
    width = 10.5
    titles = _lines(spec["title"], font, 16, width - .7, bold=True)
    subtitles = _wrap_header([spec["subtitle"], *spec.get("bench_lines", [])], font, width - .7)
    notes = _lines(spec["note"], font, 9.3, width - .7)
    legend = []
    if signed:
        labels = ("偏离上升", "偏离下降") if action == "changes" else ("超配", "低配")
        legend = [(color, label) for color, label in zip((BLUE, ORANGE), labels) if color in colors]
    header = .34 + .34*len(titles) + .25*len(subtitles) + (.34 if legend else 0)
    footer = .77 + .21*len(notes)
    height = header + footer + max(1.6, len(rows) * .34)
    with plt.rc_context({"text.parse_math": False, "font.family": font, "axes.unicode_minus": False, "font.size": 10,
                         "text.color": INK, "axes.labelcolor": INK, "xtick.color": MUTED,
                         "ytick.color": INK, "figure.facecolor": "white", "axes.facecolor": "white"}):
        fig, ax = plt.subplots(figsize=(width, height))
        try:
            fig.subplots_adjust(left=.149, right=.96, top=1 - header/height, bottom=footer/height)
            y = .29
            for title in titles:
                fig.text(.034, 1-y/height, title, fontsize=16, weight="bold", va="center")
                y += .34
            for subtitle in subtitles:
                fig.text(.034, 1-y/height, subtitle, fontsize=10.5, color=MUTED, va="center")
                y += .25
            for i, (color, label) in enumerate(legend):
                x = .034 + i*.13
                fig.add_artist(Rectangle((x, 1-(y+.13)/height), .135/width, .135/height,
                                         transform=fig.transFigure, facecolor=color))
                fig.text(x+.02, 1-(y+.0625)/height, label, color=MUTED, fontsize=9.5, va="center")
            bar_height = .56 * min(1, len(rows)*.34/1.6)
            ax.barh(tick_labels, values, color=colors, height=bar_height, zorder=3)
            ax.set_ylim(-.5, len(rows)-.5)
            ax.grid(axis="x", color="#e3e9ef", zorder=0)
            ax.tick_params(axis="y", length=0, pad=7)
            ax.set_xlim(-1.28*span if signed else 0, 1.28*span)
            if signed:
                ax.axvline(0, color=MUTED, linewidth=.85, zorder=2)
            else:
                ax.xaxis.set_major_formatter(ticker.FuncFormatter(lambda v, _: f"{v:g}%"))
            ax.set_xlabel(spec["xlabel"], labelpad=8)
            for side in ("left", "right", "top"):
                ax.spines[side].set_visible(False)
            ax.spines["bottom"].set_color("#d0dbe6")
            for i, value in enumerate(values):
                left = value < 0
                gap = (-1 if left else 1)*span*.026
                value_label = _format(value, signed)
                ax.text(value + gap, i, value_label, va="center",
                        ha="right" if left else "left", color=INK)
            for i, note in enumerate(reversed(notes)):
                fig.text(.034, (.21+.21*i)/height, note, fontsize=9.3, color=MUTED, va="center")
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            fig.savefig(path, dpi=170)
        finally:
            plt.close(fig)
    return True
