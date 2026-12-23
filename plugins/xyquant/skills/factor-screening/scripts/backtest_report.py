"""Publish local CSV, Excel, Chinese summary and a self-contained NAV chart."""
import csv
import hashlib
import json
from html import escape
from pathlib import Path

from backtest_engine import VERSION
from openpyxl import Workbook

TABLES = {
    "daily": "date cash cash_weight equity nav daily_return drawdown turnover fees benchmark relative_nav",
    "positions": "date code quantity close value weight",
    "trades": "date signal_date code side quantity price amount fee",
    "performance": ("period start end sessions total_return annualized sharpe max_drawdown average_turnover "
                    "fees benchmark_return excess_return relative_return ir"),
}
POLICY = (
    "每日收盘按复权收盘估值。收盘后生成信号，按指定交易日延迟执行，持有期间份额固定。"
    "以实际完成的买卖金额双向扣费。目标每只占扣费后资产的 1/N，空缺席位留现金；"
    "受限卖单保留持仓，现金不足时可买订单按比例缩小，剩余订单不自动补单。"
    "份额是复权连续价格单位。模型允许小数份额，未模拟最小交易单位、冲击或排队。"
    "未提供持仓日收盘价或可成交订单选定价即失败。退市按输入明确的结算单入账。"
    "年化按 252 个交易日，夏普无风险利率为零，IR 使用组合与基准的日收益之差。"
    "换手采用双边成交额除以前一日资产，退市结算不计成交；首日基准归一为 1。"
)


def json_file(path, value):
    path.write_text(json.dumps(value, default=str, allow_nan=False, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


def chart(rows, keys, colors, title):
    tracks = [(name, [(i, r[name]) for i, r in enumerate(rows) if r[name] is not None]) for name in keys]
    values = [y for _, track in tracks for _, y in track]
    low, high = min(values), max(values)
    spread = high - low or 1
    def xy(i, y):
        return 63 + 790*i/max(1, len(rows)-1), 242 - 195*(y-low)/spread

    ticks = []
    for step in range(5):
        value = low + spread*step/4
        _, y = xy(0, value)
        ticks.append(f'<path d="M63 {y}H853" stroke="#d9e1e7"/><text x="3" y="{y+4}">{value:.3f}</text>')
    lines, labels = [], []
    for j, ((name, track), color) in enumerate(zip(tracks, colors)):
        if track:
            points = " ".join(f"{x:.2f},{y:.2f}" for x, y in (xy(i, val) for i, val in track))
            lines.append(f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="2"/>')
            labels.append(f'<text x="{63+j*170}" y="22" fill="{color}">{name}</text>')
    first, last = rows[0]["date"], rows[-1]["date"]
    return (f'<h2>{title}</h2><svg viewBox="0 0 875 280" role="img" aria-label="{title}">'
            + "".join(ticks + lines + labels)
            + f'<text x="64" y="267">{first}</text><text x="785" y="267">{last}</text></svg>')


def publish(path, ledger, rule, config, manifest, digest):
    defaults = dict(price="close", delay=1, frequency="weekly", every_n=1, ties="cash",
                    capital=1_000_000, buy_bps=0, sell_bps=0, signal_cutoff="16:00", recent=63)
    json_file(path / "rules.json", rule)
    json_file(path / "signals.json", ledger["signals"])
    scripts = Path(__file__).parent
    code = [scripts / "screen_engine.py", *sorted(scripts.glob("backtest*.py")),
            scripts.parents[1] / "factor-synthesis" / "scripts" / "synthesis_core.py"]
    code_sha256 = {file.name: hashlib.sha256(file.read_bytes()).hexdigest() for file in code}
    json_file(path / "metadata.json", dict(version=VERSION, screen_kernel="screen-v2", code_sha256=code_sha256,
              cache_sha256=digest, cache_manifest=manifest, config=defaults | config, policy=POLICY,
              benchmark_status=ledger["benchmark_status"], benchmark_missing=ledger["benchmark_missing"]))
    book = Workbook(write_only=True)
    for key, fields in TABLES.items():
        columns = fields.split()
        sheet = book.create_sheet(key)
        sheet.append(columns)
        with (path / (key + ".csv")).open("w", newline="", encoding="utf-8-sig") as out:
            writer = csv.writer(out)
            writer.writerow(columns)
            for row in ledger[key]:
                values = [row[col] for col in columns]
                writer.writerow(values)
                sheet.append(values)
    sheet = book.create_sheet("说明")
    sheet.append(["版本", VERSION])
    sheet.append(["缓存 SHA-256", digest])
    sheet.append(["口径", POLICY])
    book.save(path / "backtest.xlsx")
    s = ledger["performance"][0]
    signals = ledger["signals"]
    done = sum(row["status"] != "outside_window" for row in signals)
    skipped = len(signals) - done
    blocked = sum(bool(row.get("blocked")) for row in signals)
    short = sum(row.get("buy_scale", 1) < 1 - 1e-10 for row in signals)
    history = "历史观察模拟。" if manifest["origin"] == "historical_observation" else ""
    realized = f"{history}实测 {s['start']} 至 {s['end']}，{s['sessions']} 个交易日。"
    if ledger["benchmark_status"] == "unavailable":
        reference = (f"基准 {config['benchmark']} 缺 {len(ledger['benchmark_missing'])} 日有效净值，"
                     "基准净值及相对指标留空。")
    elif s["benchmark_return"] is None:
        reference = "未指定基准，基准净值及相对指标留空。"
    else:
        reference = (f"基准 {config['benchmark']} 收益 {s['benchmark_return']:.2%}，"
                     f"相对净值收益 {s['relative_return']:.2%}。")
    selected = (f"执行到期信号 {done} 次，窗口外成交信号 {skipped} 次，"
                f"发生交易约束 {blocked} 次，买单缩量 {short} 次。")
    total = (f"累计收益 {s['total_return']:.2%}，最大回撤 {s['max_drawdown']:.2%}，"
             f"总费用 {s['fees']:.2f}。")
    notes = " ".join(str(item) for item in manifest.get("limitations", []))
    summary = f"{realized}{total}{reference}{selected}\n\n{POLICY}\n\n来源限制 {notes or '见版本清单。'}"
    (path / "report.md").write_text("# 组合历史回测\n\n" + summary + "\n", encoding="utf-8")
    daily = ledger["daily"]
    plot = chart(daily, ("nav", "benchmark", "relative_nav"), ("#165069", "#906526", "#6a4491"), "组合与基准净值")
    plot += chart(daily, ("drawdown",), ("#a24f48",), "组合回撤")
    (path / "report.html").write_text(
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        '<title>组合历史回测</title><style>body{font:16px system-ui,sans-serif;color:#203748;max-width:960px;'
        'margin:auto;padding:28px}svg{width:100%;font:12px system-ui}p{white-space:pre-line}a{color:#165069}</style>'
        '<h1>组合历史回测</h1><p>' + escape(summary) + '</p>' + plot +
        '<p><a href="backtest.xlsx">Excel 工作簿</a> · <a href="performance.csv">分期绩效</a> · '
        '<a href="daily.csv">逐日净值</a> · <a href="positions.csv">持仓</a> · <a href="trades.csv">交易</a></p></html>',
        encoding="utf-8",
    )
