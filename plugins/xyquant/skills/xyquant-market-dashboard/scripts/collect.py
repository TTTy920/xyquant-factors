"""Fetch independent, version-pinned snapshots. Never persist authentication or raw HTTP headers."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
from pathlib import Path

import sys
import re
import public_data as pub


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def import_market(data, today, save, errors):
    check(data.get("schema") == 1 and data["report"] == str(today), "MCP 快照日期不匹配，请重新采集")
    files = data["files"]
    expected = {"x_" + k for k in "v u eq ind f a c hc net l fin".split()}
    check(all(k in expected or re.fullmatch(r"x_b[0-9]+", k) for k in files), "unexpected file")
    for key in sorted(expected - set(files)):
        errors[key] = "missing"
    if "x_b0" not in files or "x_b" in data.get("missing", []):
        errors["x_b"] = "missing"
    for name, obj in files.items():
        check(obj.get("version") and obj.get("rows"), "invalid market result")
        check(
            all(len(x) == len(obj["columns"]) and x[0] <= str(today) for x in obj["rows"]),
            "invalid rows",
        )
        if name == "x_v":
            check(obj["columns"] == ["日期", "股债性价比2.0"], "valuation fields")
        if name == "x_u":
            check(
                set(obj["columns"])
                == {"日期", "万得全A", "中债10年期国债收益率", "美债10年期国债收益率"},
                "underlying fields",
            )
        save(name, obj)


def models(payload, today):
    strategies, style = payload["strategies"], payload["style"]
    check(
        [x["title"] for x in strategies] == ["成长价值轮动策略", "大小盘轮动策略"]
        and len(style) == 2, "strategy catalog"
    )
    for entry, table, labels in zip(strategies, style, [("成长", "价值"), ("大盘", "小盘")]):
        check(re.fullmatch(r"s_[a-zA-Z0-9_-]+", entry["id"]), "strategy id")
        fields, rows, hold, columns = table
        check(fields[:2] == ["日期", "时点"] and "合成信号" in fields[2]
              and all(label in fields[2] for label in labels), "strategy identity")
        check(len(rows) == 2 and all(len(row) == len(fields) for row in rows)
              and rows[0][0] < rows[1][0] <= str(today), "strategy signals")
        check(len(hold) == len(columns) == 3 and columns[0] == "日期"
              and set(columns[1:]) == set(labels) and hold[0] <= rows[1][0], "strategy holdings")
    return style


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--snapshot", type=Path, required=True)
    cli.add_argument("--mcp-input", required=True, help="宿主适配器生成的 JSON 路径，- 从标准输入读取")
    cli.add_argument(
        "--no-web", action="store_true", help="仅导入 MCP 数据，跳过公开行情和媒体"
    )
    args = cli.parse_args()
    now = datetime.now(pub.SH)
    today = now.date()
    folder = args.snapshot
    folder.mkdir(parents=True, exist_ok=True)
    if any(folder.iterdir()):
        cli.error("请选择新的空快照目录，避免混用数据。")
    errors = {}

    def save(key, data):
        (folder / (key + ".json")).write_text(
            json.dumps(data, ensure_ascii=False, allow_nan=False), "utf8"
        )

    def error(key, exc):
        errors[key] = type(exc).__name__
        print("缺口", key, type(exc).__name__, flush=True)

    payload = json.loads(
        sys.stdin.read() if args.mcp_input == "-" else Path(args.mcp_input).read_text("utf-8-sig")
    )
    import_market(payload, today, save, errors)
    try:
        save("style", models(payload, today))
    except (KeyError, TypeError, IndexError, ValueError) as exc:
        error("style", exc)

    def task(key):
        for attempt in range(2):
            try:
                if key in ("华尔街见闻", "财联社", "界面新闻"):
                    cutoffs = [int(now.timestamp())]
                    if key == "华尔街见闻":
                        cutoffs.extend(
                            int((now - timedelta(days=1)).replace(hour=h, minute=20).timestamp())
                            for h in (16, 20)
                        )
                    items = {}
                    for cutoff in cutoffs:
                        for ts, title, url in pub.live_news(key, cutoff):
                            when = datetime.fromtimestamp(ts, pub.SH)
                            if now - timedelta(days=4) <= when <= now:
                                items[url] = [when.strftime("%Y-%m-%d %H:%M"), title, url]
                    save(key, sorted(items.values(), reverse=True))
                else:
                    quotes = pub.yields() if key == "rates" else {key: pub.market(key)}
                    for symbol, values in quotes.items():
                        # Asia intraday observations must not be presented as closing prices.
                        cutoff = today - timedelta(days=1)
                        if symbol in pub.BROAD or symbol == "sh000922":
                            if now.hour >= 16:
                                cutoff = today
                        elif (
                            symbol in ("Au99.99", "CN10", "^N225", "hkHSTECH", "hkHSI")
                            and now.hour >= 19
                        ):
                            cutoff = today
                        elif symbol in pub.US + ["^DJI", "US10"] and now.hour < 6:
                            cutoff -= timedelta(days=1)
                        z = {str(d): v for d, v in sorted(values.items()) if d <= cutoff}
                        check(len(z) >= 6, "history")
                        save(symbol, z)
                break
            except Exception as exc:
                if getattr(exc, "code", 0) in (401, 403):
                    error(key, exc)
                    break
                if attempt:
                    error(key, exc)

    keys = [
        "rates",
        *pub.BROAD,
        "sh000922",
        "hkHSTECH",
        "sz399370",
        "sz399371",
        "hkHSI",
        "Au99.99",
        *pub.US,
        "^DJI",
        "^N225",
        "^FTSE",
        "^STOXX50E",
        "^HSI",
        "华尔街见闻",
        "财联社",
        "界面新闻",
    ]
    if args.no_web:
        keys = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(task, keys))
    save("manifest", {"report": str(today), "captured": now.isoformat(), "errors": errors})
    print(folder, "完成，缺口数", len(errors))


if __name__ == "__main__":
    main()
