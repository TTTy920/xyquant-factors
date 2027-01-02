"""离线单文件回测。输入只读，逐日明细与回测结果写入指定目录。"""
from pathlib import Path
from io import BytesIO
from datetime import datetime
import argparse
import json
import math
import sys
import numpy as np
import pandas as pd
from backtest import AllocationBackTester
from market_v2 import calculate, clean, verify, NAME
from server_source import snapshot, FILENAME
from mcp_source import DrpTables, read_mcp

BOND = "CBA00101.CS"
EQUITY = "万得全A"
BASE = "股债各半基准"
FIELDS = {"ann_ret": "年化收益率", "ann_vol": "年化波动率", "sharpe": "收益风险比",
          "max_dd": "最大回撤", "calmar": "卡玛比率", "ann_turnover": "年均双边换手"}


def load_bond(path):
    if isinstance(path, DrpTables):
        if BOND not in path.prices:
            return None
        series = clean(path.prices[[BOND]])[BOND].dropna()
        if series.empty:
            raise ValueError("计算页 CBA00101.CS 列没有有效点位，请刷新并保存 Wind 数据")
        return series
    with pd.ExcelFile(path, engine="openpyxl") as book:
        # 优先按代码找计算页的 Wind 点位，忽略无日期的预填公式行。
        if "计算" in book.sheet_names:
            headers = next(book.book["计算"].iter_rows(min_row=4, max_row=4, values_only=True))
            cols = [i for i, v in enumerate(headers) if str(v).strip().upper() == BOND]
            if len(cols) > 1:
                raise ValueError("计算页存在多个 CBA00101.CS 列，请检查表头")
            if cols:
                raw = book.parse("计算", header=3, usecols=[0, cols[0]], index_col=0)
                raw.columns = [BOND]
                series = clean(raw)[BOND].dropna()
                if series.empty:
                    raise ValueError("计算页 CBA00101.CS 列没有有效点位，请刷新并保存 Wind 数据")
                print(f"债券来源 计算页第 {cols[0]+1} 列 {BOND}，按 A 列交易日对齐")
                return series
        if "债券指数" not in book.sheet_names:
            return None
        raw = book.parse("债券指数", usecols="A:B", index_col=0)
        print("债券来源 债券指数页 CBA00101.CS（旧版）")
    if raw.columns.tolist() != [BOND]:
        raise ValueError("债券指数页 B1 应为 CBA00101.CS")
    return clean(raw)[BOND].dropna()


def simulate(prices, w, cost):
    if w.index[0] != prices.index[0] or not w.between(0, 1).all():
        raise ValueError("首日未建仓或权重缺失、越界")
    weights = pd.DataFrame({EQUITY: w, BOND: 1 - w})
    bt = AllocationBackTester(prices=prices, weights_monthly=weights, cost=cost,
                              freq=250, rf=0, start_date=prices.index[0], end_date=prices.index[-1])
    nav = bt.run_backtest()
    stats, _ = bt.summary()
    # 用各资产相对上次调仓价的涨幅独立重建持仓，交叉校验自然漂移、交易费和净值。
    rel = prices / prices.loc[w.index].reindex(prices.index).ffill()
    target = w.reindex(prices.index).ffill()
    stock = target * rel[EQUITY]
    post = stock / (stock + (1 - target) * rel[BOND])
    before = post.shift().fillna(w.iloc[0])
    ret = prices.pct_change(fill_method=None).fillna(0)
    gross = 1 + before * ret[EQUITY] + (1 - before) * ret[BOND]
    drift = before * (1 + ret[EQUITY]) / gross
    turn = 2 * (w - drift.loc[w.index]).abs()
    check = (gross * (1 - cost * turn.reindex(nav.index, fill_value=0))).cumprod()
    np.testing.assert_allclose(bt.turnover.loc[w.index], turn, atol=1e-10, rtol=0)
    np.testing.assert_allclose(nav, check, atol=1e-10, rtol=0)
    return nav, stats[list(FIELDS)].rename(index=FIELDS), bt.turnover.loc[w.index]


def percentage(value):
    """小数或带百分号的比例。无符号的大于 1 的数按百分数读。"""
    s = str(value).lstrip("\ufeff").strip().replace("％", "%")
    x = float(s[:-1] if s.endswith("%") else s)
    if s.endswith("%") or x > 1:
        x /= 100
    if not math.isfinite(x) or not 0 <= x <= 1:
        raise ValueError("仓位请填 0 至 100% 之间的数，例如 20% 或 0.2")
    return x


def bounds(lo=None, hi=None, center=None):
    if center is None:
        lo = 0.0 if lo is None else lo
        hi = 1.0 if hi is None else hi
    else:
        if lo is None and hi is None:
            hi = min(1, 2 * center)
        if lo is None:
            lo = 2 * center - hi
        if hi is None:
            hi = 2 * center - lo
        if abs(lo + hi - 2 * center) > 1e-10:
            raise ValueError("权益中枢必须等于上下限的平均值")
    if not (-1e-12 <= lo <= hi <= 1 + 1e-12):
        raise ValueError("请检查仓位参数，需满足 0% ≤ 下限 ≤ 上限 ≤ 100%")
    return max(0.0, lo), min(1.0, hi)


def backtest(signal, bond, start, cost, lo=0., hi=1., benchmark=0.5):
    start = pd.Timestamp(start)
    finish = min(signal.index[-1], bond.index[-1])
    if start < signal.index[0] or start >= finish:
        raise ValueError("起点必须在信号与股债点位覆盖期内，且早于截止日")
    first = signal.index.asof(start)
    if first.to_period("M") != start.to_period("M"):
        raise ValueError("起始月无有效交易日")
    prices = signal.loc[first:finish, [EQUITY]].join(bond, how="left")
    bad = (~np.isfinite(prices) | (prices <= 0)).any(axis=1)
    if bad.any():
        raise ValueError(f"股债点位缺失或异常，首个异常日 {prices.index[bad][0].date()}，不自动补价")
    if len(prices) < 3:
        raise ValueError("回测区间太短")
    if prices.index[-1] < signal.index[-1]:
        print("注意：债券数据较短，回测已截到", prices.index[-1].date(), "信号截至", signal.index[-1].date())
    # 基日按用户指定日期或前一交易日初始化。末日只估值，不为下一期换仓。
    dates = prices.groupby(prices.index.to_period("M")).tail(1).index[:-1].union(prices.index[:1])
    prev = signal.index.get_indexer(dates) - 1
    if (prev < 0).any():
        raise ValueError("基日缺前一个交易日信号，请延后起点")
    lo, hi = bounds(lo, hi)
    score = signal[NAME].iloc[prev].set_axis(dates)
    w = lo + (hi - lo) * score
    base = BASE if benchmark == .5 else f"股票{benchmark*100:.6g}%基准"
    trades = pd.DataFrame({"信号日": signal.index[prev].strftime("%Y-%m-%d"),
                           "调仓所用分位数": score,
                           "股票目标权重": w, "债券目标权重": 1 - w}, index=dates)
    trades.index.name = "调仓日"
    paths, stats = {}, {}
    for name, weights in [(NAME, w), (base, pd.Series(benchmark, index=dates))]:
        paths[name], stats[name], trades[name+"双边换手"] = simulate(prices, weights, cost)
    nav = pd.DataFrame(paths).rename_axis("日期")
    summary = pd.DataFrame(stats).rename_axis("指标")
    ends = nav.groupby(nav.index.year).tail(1)
    annual = ends / ends.shift().fillna(1) - 1
    annual = annual.loc[annual.index > first]
    annual.index = annual.index.year.rename("年份")
    np.testing.assert_allclose((1 + annual).prod(), nav.iloc[-1], atol=1e-10, rtol=0)
    return nav, summary, annual, trades


def calculate_report():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", nargs="?", type=Path, help="可选的本地工作簿或目录，使用 MCP 时省略")
    ap.add_argument("--start", default="2013-12-31")
    ap.add_argument("--end", help="最后一个允许使用的日期，含当日")
    ap.add_argument("--out", type=Path, help="技能目录外的结果路径")
    ap.add_argument("--cost", type=float, default=0.001, help="乘以双边换手的费率")
    ap.add_argument("--check", action="store_true", help="核对画图页")
    ap.add_argument("--mcp-input", choices=["stdin", "receive"], help="读取 XYQuant MCP 授权的历史数值")
    ap.add_argument("--mcp-update", action="store_true", help="从标准输入读取三组 MCP 查询结果，核对重叠日后追加发布信号和点位")
    ap.add_argument("--signal-only", action="store_true")
    ap.add_argument("--equity-min", type=percentage, help="权益下限，如 5%%")
    ap.add_argument("--equity-max", type=percentage, help="权益上限，如 20%%")
    ap.add_argument("--equity-center", type=percentage, help="分位数为 50%% 时的权益仓位")
    ap.add_argument("--benchmark", choices=["50", "center"], default="50", help="基准固定股债各半或跟随中枢")
    ap.add_argument("--ask", action="store_true", help="交互输入权益中枢、仓位上限和基准")
    args = ap.parse_args()
    if args.mcp_input and args.source is not None:
        ap.error("请选择本地工作簿或 MCP 数据中的一种")
    if args.mcp_input == "stdin" and args.ask:
        ap.error("MCP 标准输入取数时请直接指定仓位参数")
    if args.mcp_update and args.ask:
        ap.error("MCP 增量模式使用标准输入，请直接指定仓位参数")
    if not args.signal_only:
        package = Path(__file__).resolve().parents[1]
        if args.out is None:
            parent = Path.cwd()
            if parent.is_relative_to(package):
                parent = Path.home()
            args.out = parent / ("股债性价比2.0结果_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
        if args.out.resolve().is_relative_to(package):
            ap.error("请将 --out 设在技能目录外，避免将结果或嵌入行情的 HTML 打入技能包")
    try:
        if args.ask and not args.signal_only:
            print("输入比例，如 10% 或 0.1。两项都留空沿用原 0%–100% 区间。")
            for key, label in [("equity_center", "权益中枢"), ("equity_max", "仓位上限")]:
                if getattr(args, key) is None:
                    answer = input(label + "（可留空） ").lstrip("\ufeff").strip()
                    if answer:
                        setattr(args, key, percentage(answer))
            if input("基准跟随权益中枢？[y/N] ").strip().lower() in ("y","yes","是"):
                args.benchmark = "center"
        lo, hi = bounds(args.equity_min, args.equity_max, args.equity_center)
    except ValueError as e:
        ap.error(str(e))
    mid = (lo + hi) / 2
    benchmark = mid if args.benchmark == "center" else .5
    if not 0 <= args.cost < 0.5:
        ap.error("交易费率必须在 [0,0.5) 内")
    try:
        if args.mcp_input:
            filename, raw = FILENAME, read_mcp(args.mcp_input)
        else:
            filename, raw = snapshot(args.source)
    except (OSError, ValueError) as error:
        ap.error(str(error))
    print("本次市场观察工作簿", filename)
    def source_view():
        return raw if isinstance(raw, DrpTables) else BytesIO(raw)
    sig = calculate(source_view(), args.end)
    print(f"独立计算 {len(sig)} 日，截止 {sig.index[-1].date()}，分位数 {sig[NAME].iloc[-1]:.2%}")
    if args.check:
        check_source = source_view()
        check_source.name = filename
        verify(sig, check_source, "画图")
    if args.signal_only and not args.mcp_update:
        return
    bond = load_bond(source_view())
    if bond is None or bond.empty:
        ap.error("源表缺少债券点位，未生成回测。请确认计算页含 CBA00101.CS 列，或使用 --signal-only 查看信号。")
    workbook_end = sig.index[-1]
    if args.mcp_update:
        from mcp_update import extend
        pages = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
        sig, bond = extend(sig, bond, pages, args.end)
    if args.end and sig.index[-1] < pd.Timestamp(args.end):
        print("指定截止日无有效信号，最后可用日为", sig.index[-1].date())
    if args.signal_only:
        return
    print(f"权益区间 {lo:.2%} 至 {hi:.2%}，中枢 {mid:.2%}，基准权益 {benchmark:.2%}")
    nav, stats, annual, trades = backtest(sig, bond, args.start, args.cost, lo, hi, benchmark)
    sheets = {}
    for title, frame in [("净值", nav), ("全样本业绩表现", stats), ("分年度收益", annual)]:
        rows = frame.reset_index()
        if title == "净值":
            rows["日期"] = rows["日期"].dt.strftime("%Y-%m-%d")
        sheets[title] = [rows.columns.tolist()] + json.loads(rows.to_json(orient="values", double_precision=15))
    prices = sig.loc[nav.index,[EQUITY]].join(bond)
    tail = sig.loc[sig.index > nav.index[-1], [NAME, EQUITY]]
    inputs = dict(lo=lo, hi=hi, benchmark=args.benchmark, cost=args.cost,
                  workbookEnd=workbook_end.strftime("%Y-%m-%d"), mcpUpdate=args.mcp_update,
                  signalTail=[[d.strftime("%Y-%m-%d"), float(q), float(x)] for d,q,x in tail.itertuples()],
                  dates=nav.index.strftime("%Y-%m-%d").tolist(),
                  scores=sig.loc[nav.index, NAME].astype(float).tolist(),
                  prices=prices.values.tolist(),
                  schedule=[[int(nav.index.get_loc(d)),float(q)] for d,q in trades["调仓所用分位数"].items()])
    print(f"回测 {nav.index[0].date()} 至 {nav.index[-1].date()}，{len(nav)} 个交易日，费率 {args.cost:.3%}")
    print(stats.to_string())
    print("净值、双边换手和年度复利校验通过")
    return args.out, sheets, inputs


def main():
    result = calculate_report()
    if result is not None:
        from report import publish
        return publish(*result)


if __name__ == "__main__":
    main()
