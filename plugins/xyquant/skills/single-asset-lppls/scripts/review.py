"""Full-history, close-of-day LPPLS for a single daily asset."""
import argparse
import base64
from concurrent.futures import ProcessPoolExecutor
import hashlib
from importlib.metadata import version
from io import BytesIO
import os
import platform
import re
import sys
import tempfile
from html import escape
from pathlib import Path

if __name__ == "__main__":
    for env in ("MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"):
        os.environ[env] = "1"

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import PercentFormatter
import numpy as np
import pandas as pd
from tqdm import tqdm
from LPPLS import LPPLS

WINDOW = 250
SIDES = {"正向": "pos_conf", "负向": "neg_conf"}
COLORS = ["#b33c32", "#19706b"]


def load_prices(path, sheet, header, date_col, price_col):
    if path.suffix.lower() == ".xlsx":
        frame = pd.read_excel(path, sheet_name=sheet, header=header - 1)
    else:
        frame = pd.read_csv(path, header=header - 1, encoding="utf-8-sig")
    if not price_col and len(frame.columns) != 2:
        raise ValueError("多列表请输入 --price-col。")
    dates = frame[date_col or frame.columns[0]]
    raw = frame[price_col or frame.columns[1]]
    keep = raw.notna()
    dates = dates[keep]
    if pd.api.types.is_numeric_dtype(dates):
        dates = dates.astype("Int64").astype(str)
        if not dates.str.fullmatch(r"\d{8}").fillna(False).all():
            raise ValueError("数字日期须使用 YYYYMMDD，或先转换为日期。")
    dates = pd.to_datetime(dates, errors="raise").dt.normalize()
    prices = pd.Series(pd.to_numeric(raw[keep], errors="raise").to_numpy(dtype=float),
                       index=pd.DatetimeIndex(dates, name="日期"), name="收盘价").sort_index()
    if prices.index.hasnans or prices.index.has_duplicates:
        raise ValueError("有效价格须有唯一交易日期。")
    if len(prices) < WINDOW or not np.isfinite(prices).all() or (prices <= 0).any():
        raise ValueError("至少需要 250 个有限、严格为正的日收盘价。")
    return prices


WEEKLY_BASE = "【收盘价】宽基指数收盘价.xlsx"
WEEKLY_TAIL = "【收盘价】LPPLS测试数据.xlsx"


def weekly_wind_prices(input_file, base_override=None):
    """Read the original price precision and append only dates beyond the base."""
    base = base_override or input_file.with_name(WEEKLY_BASE)
    tail = input_file.with_name(WEEKLY_TAIL) if input_file == base else input_file

    def read_index(path, sheet, name_row, code_row):
        header = pd.read_excel(path, sheet_name=sheet, header=None, nrows=2)
        matches = [i for i in header.columns if header.iat[name_row, i] == "万得全A"
                   and header.iat[code_row, i] == "881001.WI"]
        if len(matches) != 1:
            raise ValueError(f"{path} 的 {sheet} 无法唯一定位万得全A（881001.WI）")
        frame = pd.read_excel(path, sheet_name=sheet, header=None, skiprows=2,
                              usecols=[0, matches[0]]).dropna(subset=[matches[0]])
        dates = pd.to_datetime(frame.iloc[:, 0], errors="raise").dt.normalize()
        series = pd.Series(pd.to_numeric(frame.iloc[:, 1], errors="raise").to_numpy(dtype=float),
                           index=pd.DatetimeIndex(dates, name="日期"), name="收盘价").sort_index()
        if (series.empty or series.index.has_duplicates or series.index.hasnans
                or not np.isfinite(series).all() or (series <= 0).any()):
            raise ValueError(f"{path} 的万得全A日期或价格异常")
        return series

    prices = read_index(base, "Sheet1", 1, 0)
    through = prices.index[-1]
    source = f"万得全A（881001.WI）周报口径。历史收盘价取自《{base.name}》截至 {through:%Y-%m-%d}。"
    if tail.exists() or input_file != base:
        supplement = read_index(tail, "指数价格", 0, 1)
        extra = supplement.loc[supplement.index > through]
        if len(extra):
            prices = pd.concat([prices, extra])
            source += f"《{tail.name}》追加 {extra.index[0]:%Y-%m-%d} 至 {extra.index[-1]:%Y-%m-%d} 共 {len(extra)} 日。"
    if len(prices) < WINDOW:
        raise ValueError("周报口径至少需要 250 个有效交易日")
    return prices, source


def verify_weekly_wind(scores):
    # Confirm the agreed historical observations before publishing any output.
    reference = {"2026-11-26": 2/17, "2026-11-27": 5/24, "2026-11-30": 1/3,
                 "2026-12-01": 2/11, "2026-12-02": 3/15, "2026-12-03": 2/16,
                 "2026-12-04": 1/9}
    for date, negative in reference.items():
        day = pd.Timestamp(date)
        if scores.index[0] <= day <= scores.index[-1] and (
                day not in scores.index or not np.allclose(scores.loc[day, ["pos_conf", "neg_conf"]],
                                                            [0, negative], atol=1e-12, rtol=0)):
            raise ValueError(f"{date} 与宽基周报核验值不符，请检查输入底稿、窗口及运行环境")


def calculate(prices, endpoints=None, *, progress=True):
    obs = np.array([[t.toordinal() for t in prices.index], np.log(prices.to_numpy())])
    model = LPPLS(obs)
    rows = []
    if endpoints is None:
        endpoints = range(WINDOW - 1, len(prices))
    for i in tqdm(endpoints, desc="LPPLS", disable=not progress):
        if i < WINDOW - 1 or i >= len(prices):
            raise ValueError("拟合端点缺少完整窗口")
        sample = obs[:, i + 1 - WINDOW:i + 1]
        fits = model._func_compute_nested_fits((sample, WINDOW, i, 10, 1, 5, 25))
        if all(f["tc"] == 0 for f in fits["res"]):
            raise RuntimeError(f"{prices.index[i]:%Y-%m-%d} 的全部子窗口拟合失败")
        row = model.compute_indicators([fits]).iloc[0]
        rows.append((prices.index[i], row.pos_conf, row.neg_conf))
    return pd.DataFrame(rows, columns=["日期", *SIDES.values()]).set_index("日期")


def _calculate_batch(task):
    prices, endpoints = task
    return calculate(prices, endpoints, progress=False)


def fit_history(prices, endpoints, workers):
    if workers == 1 or len(endpoints) < 32:
        return calculate(prices, endpoints)
    # Give each process several batches, amortizing Numba startup and IPC.
    count = min(workers, max(2, len(endpoints) // 24))
    size = max(8, min(32, len(endpoints) // (count * 3)))
    tasks = [(prices, endpoints[i:i+size]) for i in range(0, len(endpoints), size)]
    with ProcessPoolExecutor(count) as pool, tqdm(total=len(endpoints), desc="LPPLS") as bar:
        batches = []
        for scores in pool.map(_calculate_batch, tasks):
            batches.append(scores)
            bar.update(len(scores))
    return pd.concat(batches)


def window_keys(prices):
    # Hash unrounded prices and dates in each complete trading window.
    points = np.empty((len(prices), 2), dtype="<i8")
    points[:, 0] = [date.toordinal() for date in prices.index]
    points[:, 1] = prices.to_numpy(dtype="<f8").view("<i8")
    return np.array([hashlib.sha256(points[i:i+WINDOW]).hexdigest()
                     for i in range(len(prices)-WINDOW+1)])


def runtime_key():
    sources = [Path(__file__), Path(__file__).with_name("LPPLS.py")]
    digest = hashlib.sha256()
    for path in sources:
        digest.update(path.read_bytes())
    versions = [version(pkg) for pkg in ("numpy", "scipy", "pandas", "numba", "llvmlite")]
    digest.update(repr((sys.version, platform.platform(), platform.processor(), sys.executable,
                        versions)).encode())
    return digest.hexdigest()


def cached_history(prices, cache, workers, validate=None):
    keys = window_keys(prices)
    runtime = runtime_key()
    history = pd.DataFrame(index=prices.index[WINDOW-1:], columns=list(SIDES.values()), dtype=float)
    if cache.exists():
        with np.load(cache, allow_pickle=False) as archive:
            if archive["runtime"].item() == runtime:
                previous = pd.DataFrame(archive["scores"], index=archive["keys"])
                if previous.index.is_unique:
                    history.iloc[:, :] = previous.reindex(keys).to_numpy()
    missing = np.flatnonzero(~((history >= 0) & (history <= 1)).all(axis=1)) + WINDOW - 1
    print(f"共 {len(keys)} 日，复用 {len(keys)-len(missing)} 日，拟合 {len(missing)} 日。", flush=True)
    if len(missing):
        fresh = fit_history(prices, missing, workers)
        history.loc[fresh.index] = fresh
    if not history.apply(lambda s: s.between(0, 1).all()).all():
        raise ValueError("置信度覆盖或值域异常")
    if validate:
        validate(history)
    if len(missing):
        cache.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=cache.parent, delete=False) as tmp:
            temp_path = Path(tmp.name)
        try:
            with temp_path.open("wb") as f:
                np.savez_compressed(f, runtime=runtime, keys=keys, scores=history.to_numpy())
            os.replace(temp_path, cache)
        finally:
            temp_path.unlink(missing_ok=True)
    return history


def episodes(data, threshold):
    rows = []
    price = data["收盘价"]
    for side, col in SIDES.items():
        active = data[col] > threshold
        for _, block in data[active].groupby(active.ne(active.shift()).cumsum()[active]):
            start, end = block.index[[0, -1]]
            peak = block[col].idxmax()
            row = [side, start, end, len(block), peak, block.loc[peak, col]]
            i = price.index.get_loc(start)
            for h in (5, 20, 60):
                row.append(price.iloc[i+h]/price.iloc[i]-1 if i+h < len(price) else np.nan)
            rows.append(row)
    return pd.DataFrame(rows, columns=["方向", "起日", "末日", "天数", "峰值日", "峰值",
                                       "起日后5日", "起日后20日", "起日后60日"]).sort_values("起日")


def plot(data, out, title, threshold, episode=None):
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "Noto Sans CJK SC", "DejaVu Sans"]
    fig, axes = plt.subplots(3, 1, sharex=True, figsize=(12, 6.8),
                             gridspec_kw={"height_ratios": [2, 1, 1]}, constrained_layout=True)
    axes[0].plot(data.index, data["收盘价"], color="#203e60", lw=1)
    if episode:
        start, end, peak = episode
        axes[0].axvspan(start, end, color="#e7b249", alpha=.24)
        axes[0].axvline(peak, color="#805b1a", ls="--", lw=1.2)
    axes[0].set_yscale("log")
    axes[0].set_ylabel("收盘价（对数轴）")
    axes[0].set_title(title, loc="left", fontsize=14)
    for ax, (side, col), color in zip(axes[1:], SIDES.items(), COLORS):
        ax.fill_between(data.index, 0, data[col].to_numpy(dtype=float), color=color)
        ax.axhline(threshold, lw=.8, ls="--", color="#51565d")
        ax.set_ylim(0, max(.25, threshold*1.1, data[list(SIDES.values())].max().max()*1.06))
        ax.yaxis.set_major_formatter(PercentFormatter(1, decimals=0))
        ax.set_ylabel(side+"置信度")
    for ax in axes:
        ax.grid(axis="y", alpha=.16)
        ax.spines[["top", "right"]].set_visible(False)
    fig.savefig(out, dpi=145)
    plt.close(fig)


def embedded_plot(png, label):
    payload = base64.b64encode(png).decode("ascii")
    return f'<img class="fallback" alt="{escape(label, quote=True)}" src="data:image/png;base64,{payload}">'


def deliver(prices, scores, name, out, threshold, source):
    if not scores.index.equals(prices.index[WINDOW-1:]) or not scores.apply(
            lambda s: s.between(0, 1).all()).all():
        raise ValueError("置信度日期覆盖或值域异常")
    out.mkdir(parents=True, exist_ok=True)
    data = prices.to_frame().join(scores)
    events = episodes(data, threshold)
    data.to_csv(out/"逐日结果.csv", encoding="utf-8-sig")
    events.to_csv(out/"信号区间.csv", index=False, encoding="utf-8-sig")
    recent = data.tail(250)
    for frame, label in [(data, "全历史"), (recent, "最近250个交易日")]:
        file = out/(label+".png")
        plot(frame, file, name+" · "+label, threshold)
    summaries, cases, notes = [], [], []
    for side, col in SIDES.items():
        group = events[events["方向"] == side]
        post = group["起日后20日"].dropna()
        if len(group):
            strongest = group.loc[group["峰值"].idxmax()]
            detail = f"{strongest['起日']:%Y-%m-%d} 首次触发{side}信号，连续 {strongest['天数']} 个交易日超阈值，{strongest['峰值日']:%m-%d} 达到 {strongest['峰值']:.1%}。"
            if pd.notna(strongest["起日后20日"]):
                detail += f"从首次触发日收盘算起，5 日涨跌幅为 {strongest['起日后5日']:+.2%}，20 日为 {strongest['起日后20日']:+.2%}。"
            notes.append("<p>"+detail+"</p>")
        wins = int((post.lt(0) if side == "正向" else post.gt(0)).sum())
        summaries.append([side, int((scores[col]>threshold).sum()), len(group), len(post), wins,
                          f"{post.median():+.2%}" if len(post) else "—",
                          f"{wins/len(post):.1%}" if len(post) else "—"])
        if group.empty:
            continue
        for _, r in group.nlargest(3, "峰值").iterrows():
            cases.append([side, r["起日"].date(), r["末日"].date(), r["峰值日"].date(),
                          f'{r["峰值"]:.1%}', *[f'{r[k]:+.2%}' if pd.notna(r[k]) else "—"
                          for k in ["起日后5日","起日后20日","起日后60日"]]])
    def table(rows, cols):
        return pd.DataFrame(rows, columns=cols).to_html(index=False, border=0)
    when = data.index[-1].date()
    levels = "，".join(f"{s} {scores[c].iloc[-1]:.2%}" for s,c in SIDES.items())
    highs = "，".join(f"{s} {scores[c].tail(5).max():.1%}" for s,c in SIDES.items())
    assets = Path(__file__).resolve().parents[1]/"assets"
    echarts = (assets/"echarts.min.js").read_text(encoding="utf-8")
    charts_js = (assets/"charts.js").read_text(encoding="utf-8")
    observations = data.rename_axis("日期").reset_index()
    observations["日期"] = observations["日期"].dt.strftime("%Y-%m-%d")
    options = "".join(
        f'<option data-start="{start}" data-end="{end}" data-peak="{peak}">'
        f'{side} · {start} 至 {end}（峰值 {level}）</option>'
        for side, start, end, peak, level, *_ in cases)
    static_cases = []
    for side, start, end, peak, level, *_ in cases:
        first = max(0, data.index.get_loc(pd.Timestamp(start)) - 60)
        last = data.index.get_loc(pd.Timestamp(end)) + 61
        label = f"{side} · {start} 至 {end}（峰值 {level}）"
        with BytesIO() as buf:
            plot(data.iloc[first:last], buf, label, threshold, (start, end, peak))
            static_cases.append(embedded_plot(buf.getvalue(), label))
    case_chart = (f'<label class="interactive">查看区间　<select id="case-picker">{options}</select></label>'
                  '<p>浅色底纹标出信号区间，竖线标出峰值日。两侧各展示最多 60 个交易日。</p>'
                  '<div class="chart" id="case-chart"></div>' + ''.join(static_cases)) if cases else "<p>样本期内没有超阈值区间。</p>"
    html = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>{escape(name)} · LPPLS 复盘</title>
<style>body{{max-width:1000px;margin:36px auto;padding:0 18px;color:#20364a;font:16px/1.65 'Microsoft YaHei',sans-serif}}h2{{margin-top:2em}}img{{width:100%}}table{{border-collapse:collapse;width:100%;font-size:14px}}td,th{{text-align:right;padding:8px;border-bottom:1px solid #ddd}}th{{background:#edf2f4}}</style>
<style>.chart{{height:500px;width:100%}} select{{font:inherit;max-width:100%}} .table-wrap{{overflow-x:auto}}</style>
<style>
.fallback{{display:block;height:auto;margin:12px 0}}
body:not(.live) .chart{{position:absolute;visibility:hidden;width:calc(100% - 36px);max-width:1000px}}
body:not(.live) .interactive,.live .fallback{{display:none}}
@media(max-width:600px){{body{{margin:18px auto;padding:0 12px}}h1{{font-size:24px}}h2{{font-size:20px}}.chart{{height:410px}}td,th{{white-space:nowrap}}}}
@media print{{@page{{size:A4;margin:13mm}}body{{margin:0;padding:0;font-size:11pt}}h2{{margin-top:12px;break-after:avoid}}.live .fallback{{display:block}}.chart,.interactive{{display:none!important}}.fallback{{width:92%;margin:6px auto;break-inside:avoid}}.print-start{{break-before:page}}table{{font-size:9pt}}.table-wrap{{overflow:visible}}}}
</style>
<body data-threshold="{threshold}"><h1>{escape(name)} · LPPLS 泡沫复盘</h1>
<p>{data.index[0].date()} 至 {when}，共 {len(data):,} 个有效收盘价。首个可计算日为 {scores.index[0].date()}，此后共覆盖 {len(scores):,} 日。</p>
<p>截至 {when}，收盘价 {prices.iloc[-1]:,.2f}，当日置信度为{levels}。最近五个可计算日内（样本不足时取已有日数），两侧最高值分别为{highs}。本次识别阈值为严格超过 {threshold:.1%}。</p>
<h2>全历史价格与泡沫置信度</h2>
<p class="interactive">拖动底部滑块选择日期，或点选图表查看当日收盘价及两侧置信度。</p>
<div id="history-chart" class="chart"></div>
{embedded_plot((out/"全历史.png").read_bytes(), "全历史价格与置信度")}
<h2>两类信号出现后，价格怎样变化？</h2>
<div class="table-wrap">{table(summaries,["方向","触发日数","连续区间数","满20日样本数","胜出样本数","起日后20日收益中位数","20日胜率"])}</div>
<p>同方向连续触发计为一个样本。比较首次触发日与其后第 20 个交易日的收盘价，正向泡沫后下跌计胜，负向泡沫后上涨计胜。持平计入有效样本，胜出次数记零。胜率为胜出样本数除以满 20 日的样本数。</p>
<h2 class="print-start">历史置信度最高的区间</h2>
{''.join(notes)}
<div class="table-wrap">{table(cases,["方向","首次触发","最后触发","峰值日期","峰值","起日后5日","起日后20日","起日后60日"])}</div>
<p>每个方向最多列三段，相同峰值取首次出现日。表中期限均按有效交易日计，破折号表示后续样本不足。</p>
{case_chart}
<h2 class="print-start">最近 250 个交易日</h2><div id="recent-chart" class="chart"></div>
{embedded_plot((out/"最近250个交易日.png").read_bytes(), "最近 250 个交易日价格与置信度")}
<h2>数据与模型</h2><p>{escape(source)}</p>
<p>以每日收盘可得的最近 250 个价格拟合对数价格。每个端点有 48 个嵌套窗口，长度从 250 递减到 15，步长为 5。正向描述上涨加速，负向描述下跌加速。置信度为同方向拟合中通过项目过滤条件的比例，不能解读为随后反转的概率。前 249 日只展示价格。</p></html>"""
    scripts = (f'<script type="application/json" id="observations">{observations.to_json(orient="values", double_precision=15)}</script>'
               f'<script>{echarts}</script><script>{charts_js}</script>')
    asset_label = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "资产"
    report = out / f"{asset_label}泡沫复盘_{when:%Y-%m-%d}.html"
    report.write_text(html.removesuffix("</html>")+scripts+"</body></html>", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input", type=Path)
    ap.add_argument("--sheet", default=0)
    ap.add_argument("--header", type=int, default=1, help="列标题所在行，从 1 开始")
    ap.add_argument("--date-col")
    ap.add_argument("--price-col")
    ap.add_argument("--weekly-base", type=Path, help="万得全A宽基周报历史价格底稿")
    ap.add_argument("--name", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--threshold", type=float, default=.10)
    ap.add_argument("--workers", type=int, default=min(12, max(1, (os.cpu_count() or 1)-2)))
    ap.add_argument("--cache", type=Path, help="跨输出目录复用同一资产的拟合结果")
    args = ap.parse_args()
    if not 0 <= args.threshold < 1:
        ap.error("threshold 须在 [0, 1) 内")
    if args.workers < 1 or (os.name == "nt" and args.workers > 61):
        ap.error("workers 须为正数，Windows 最多 61")
    wind = args.name.replace(" ", "").upper() in {"万得全A", "881001.WI"}
    if args.weekly_base and not wind:
        ap.error("--weekly-base 适用于万得全A")
    if wind:
        p, source = weekly_wind_prices(args.input, args.weekly_base)
    else:
        p = load_prices(args.input, args.sheet, args.header, args.date_col, args.price_col)
        source = f"价格来源为 {args.input.name}。正负向置信度均由所给价格逐日计算。"
    scores = cached_history(p, args.cache or args.out / ".lppls-cache.npz",
                            args.workers, verify_weekly_wind if wind else None)
    deliver(p, scores, args.name, args.out, args.threshold, source)


if __name__ == "__main__":
    main()
