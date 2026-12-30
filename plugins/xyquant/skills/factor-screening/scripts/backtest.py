"""Validate a pinned local historical cache and write the portfolio ledger."""
import argparse
import csv
import hashlib
from io import StringIO
import json
from math import isfinite, sqrt
from pathlib import Path
import os
from statistics import mean, stdev
import sys
import tempfile
import time

_PLUGIN_ROOT = str(Path(__file__).resolve().parents[3])
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)
from shared.data_preflight import preflight_factor_operation
from shared.execution_status import (
    STATUS_SUCCESS,
    attach_execution_status,
    evaluate_execution_status,
    new_run_id,
    snapshot_output_dir,
    verify_run_artifacts,
)

from backtest_engine import SHANGHAI, VERSION, run
from datetime import datetime
from screen_engine import require
from screen_io import iso_date


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"JSON 重复字段 {key}")
        result[key] = value
    return result


def read_json(raw):
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique)


def read_csv(raw, columns, optional=()):
    reader = csv.DictReader(StringIO(raw.decode("utf-8-sig"), newline=""))
    require(reader.fieldnames is not None and len(reader.fieldnames) == len(set(reader.fieldnames))
            and set(columns) <= set(reader.fieldnames) <= set(columns) | set(optional),
            f"CSV 表头必须包含 {', '.join(columns)}")
    for row in reader:
        require(None not in row and all(value is not None for value in row.values()), "CSV 行字段数错误")
        yield row


def pin(raw):
    return hashlib.sha256(raw).hexdigest()


def cache_input(root, entry, key):
    require(isinstance(entry["source"], str) and entry["source"].strip() and
            isinstance(entry["version"], str) and entry["version"].strip(), f"{key} 缺来源或版本")
    name = entry["file"]
    require(Path(name).name == name and name.lower().endswith(".csv"), f"{key} 只能读取缓存目录内 CSV")
    path = root / name
    require(path.resolve().parent == root.resolve() and not path.is_symlink(), f"{key} 缓存文件越界")
    raw = path.read_bytes()
    require(pin(raw) == entry["sha256"], f"{key} SHA-256 不匹配")
    return raw


def number(value):
    if value == "":
        return None
    n = float(value)
    require(isfinite(n), "缓存数值必须有限，缺失请留空")
    return n


def timestamp(value):
    ts = datetime.fromisoformat(value)
    require(ts.utcoffset() is not None, "时间戳需带明确时区")
    return ts.astimezone(SHANGHAI)


def flag(value):
    require(value in {"0", "1"}, "交易状态必须为 0 或 1")
    return value == "1"


def stock(value):
    from screen_engine import codes
    code, = codes([value])
    require(value == code, "缓存须使用规范股票代码")
    return code


def insert(mapping, key, value):
    require(key not in mapping, f"缓存重复键 {key}")
    mapping[key] = value


def open_cache(manifest_file, rule, config, *, development=False):
    raw = manifest_file.read_bytes()
    manifest = read_json(raw)
    require(manifest["schema"] == VERSION and manifest["origin"] in {"authorized_mcp", "customer", "development"},
            "历史缓存版本或来源类型无效")
    require(manifest["origin"] != "development" or development, "开发复验缓存需显式使用 --development")
    require(manifest["coverage"]["complete"] is True and
            iso_date(manifest["coverage"]["start"]) <= iso_date(config["start"]) <=
            iso_date(config["end"]) <= iso_date(manifest["coverage"]["end"]), "缓存声明没有覆盖请求全期")
    docs = manifest["documents"]
    required = {"calendar", "market", "factors", "universe"}
    if config.get("benchmark") and "benchmark" in docs:
        required.add("benchmark")
    if rule.get("industry") in {"snapshot", "mcp-sw1", "mcp-zx1"} or (
        rule.get("industry", "auto") == "auto" and "industry" in docs
    ):
        required.add("industry")
    require(required <= set(docs), "缓存缺必需数据文件")
    values = {key: cache_input(manifest_file.parent, docs[key], key) for key in required}
    calendar = [iso_date(r["date"]) for r in read_csv(values["calendar"], ["date"])]
    market, factors, universe, industry = {}, {}, {}, {}
    price = config.get("price", "close")
    basis = docs["market"]["adjustment_basis"]
    require(isinstance(basis, str) and basis.strip() and docs["market"]["trade_status_scope"] in
            {"side_specific", "suspension_only"}, "须声明复权及双向交易状态口径")
    require(price in docs["market"]["verified_prices"] and "close" in docs["market"]["verified_prices"],
            f"缓存无已核实的 {price} 成交价或收盘估值价")
    for r in read_csv(values["market"], ["date", "code", "close", "open", "vwap", "buy", "sell", "settlement"],
                      ["delisted", "buy_reason", "sell_reason"]):
        day, code = iso_date(r["date"]), stock(r["code"])
        row = {k: number(r[k]) for k in ("close", "open", "vwap", "settlement")}
        row.update(buy=flag(r["buy"]), sell=flag(r["sell"]), delisted=flag(r.get("delisted", "0")),
                   buy_reason=r.get("buy_reason"), sell_reason=r.get("sell_reason"))
        require(not row["delisted"] or (not row["buy"] and not row["sell"]), f"{day} {code} 退市仍标可交易")
        require(row["settlement"] is None or
                (row["settlement"] >= 0 and not row["buy"] and not row["sell"]), "结算记录与交易状态冲突")
        insert(market.setdefault(day, {}), code, row)
    cutoff = config.get("signal_cutoff", "16:00")
    hhmm = datetime.strptime(cutoff, "%H:%M").time()
    require(hhmm.hour >= 15, "信号时点必须在收盘后")
    for r in read_csv(values["factors"], ["date", "code", "factor", "value", "observation_date", "available_at"]):
        day = iso_date(r["date"])
        available = timestamp(r["available_at"])
        require(iso_date(r["observation_date"]) <= available.date() <= day and
                available <= datetime.combine(day, hhmm, SHANGHAI),
                f"{day} {r['factor']} 在信号时点不可得")
        insert(factors.setdefault(day, {}).setdefault(r["factor"], {}), stock(r["code"]), number(r["value"]))
    pool = rule["pool"]
    contract = docs["universe"]
    require(contract["pool_type"] == pool["type"] and contract.get("pool_name") == pool.get("name") and
            contract["effective_history"] is True, "股票池缓存与规则或历史生效契约不匹配")
    for r in read_csv(values["universe"], ["date", "code", "effective_date", "available_at"]):
        day = iso_date(r["date"])
        require(iso_date(r["effective_date"]) <= day and
                timestamp(r["available_at"]) <= datetime.combine(day, hhmm, SHANGHAI), f"{day} 成分使用未来快照")
        insert(universe.setdefault(day, {}), stock(r["code"]), None)
    if "industry" in required:
        require(docs["industry"]["kind"] == rule.get("industry", "auto"), "行业口径与规则不匹配")
        for r in read_csv(values["industry"], ["date", "code", "label", "effective_date", "available_at"]):
            day = iso_date(r["date"])
            require(iso_date(r["effective_date"]) <= day and
                    timestamp(r["available_at"]) <= datetime.combine(day, hhmm, SHANGHAI), f"{day} 使用未来行业标签")
            insert(industry.setdefault(day, {}), stock(r["code"]), r["label"] or "未知")
    benchmark = None
    if "benchmark" in required:
        require(docs["benchmark"]["name"] == config["benchmark"] and docs["benchmark"]["basis"],
                "基准标识或指数净值口径不符")
        benchmark = {}
        for r in read_csv(values["benchmark"], ["date", "level"]):
            insert(benchmark, iso_date(r["date"]), number(r["level"]))
    return (calendar, market, factors, {day: list(rows) for day, rows in universe.items()}, benchmark, industry), manifest, pin(raw)


def performance(daily, recent):
    def summarize(rows, previous, period):
        returns = [r["daily_return"] for r in rows if r["daily_return"] is not None]
        turnover = [r["turnover"] for r in rows if r["turnover"] is not None]
        vol = stdev(returns) if len(returns) > 1 else 0
        total = rows[-1]["nav"] / previous["nav"] - 1 if previous["nav"] else None
        initial = peak = previous["nav"]
        drawdown = 0.0
        for row in rows:
            peak = max(peak, row["nav"])
            if peak:
                drawdown = min(drawdown, row["nav"] / peak - 1)
        ref = previous["benchmark"]
        index_ret = rows[-1]["benchmark"] / ref - 1 if ref else None
        excess = []
        for row in rows:
            if ref:
                if row["daily_return"] is not None:
                    excess.append(row["daily_return"] - (row["benchmark"] / ref - 1))
                ref = row["benchmark"]
        tracking = stdev(excess) if len(excess) > 1 else 0
        return dict(period=period, start=rows[0]["date"], end=rows[-1]["date"], sessions=len(rows),
                    total_return=total, annualized=(rows[-1]["nav"]/initial)**(252/len(rows))-1 if initial else None,
                    sharpe=mean(returns)/vol*sqrt(252) if vol else None, max_drawdown=drawdown if peak else None,
                    average_turnover=mean(turnover) if turnover else None, fees=sum(r["fees"] for r in rows),
                    benchmark_return=index_ret, excess_return=total-index_ret if total is not None and index_ret is not None else None,
                    relative_return=(1+total)/(1+index_ret)-1 if total is not None and index_ret is not None else None,
                    ir=mean(excess)/tracking*sqrt(252) if tracking else None)

    baseline = dict(nav=1, benchmark=daily[0]["benchmark"])
    output = [summarize(daily, baseline, "full")]
    start = max(0, len(daily)-recent)
    output.append(summarize(daily[start:], daily[start-1] if start else baseline, f"recent_{recent}"))
    for width in (4, 7):
        from itertools import groupby
        before = baseline
        for label, group in groupby(daily, lambda row: str(row["date"])[:width]):
            rows = list(group)
            output.append(summarize(rows, before, label))
            before = rows[-1]
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("rules", "config", "out"):
        parser.add_argument("--" + key, required=True, type=Path)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--cache", type=Path)
    source.add_argument("--observation-project", type=Path)
    parser.add_argument("--market-project", type=Path)
    parser.add_argument("--factor-receipts", type=Path)
    parser.add_argument("--snapshots", type=Path)
    parser.add_argument("--development", action="store_true")
    args = parser.parse_args()
    run_id = new_run_id("backtest")
    started_ns = time.time_ns()
    before = snapshot_output_dir(args.out)
    try:
        require(not args.out.exists(), "输出目录已经存在")
        rule = read_json(args.rules.read_bytes())
        config = read_json(args.config.read_bytes())
        require(set(config) <= {"start", "end", "frequency", "every_n", "delay", "price", "capital",
                                "buy_bps", "sell_bps", "benchmark", "ties", "recent", "signal_cutoff"},
                "配置存在未知字段")
        recent = config.get("recent", 63)
        require(type(recent) is int and recent > 0, "近期交易日数须为正整数")
        if args.cache:
            require(not args.factor_receipts and not args.snapshots and not args.market_project,
                    "严格时点缓存不混用观察模式参数")
            inputs, manifest, digest = open_cache(args.cache, rule, config, development=args.development)
        else:
            require(not args.development and args.factor_receipts, "观察模式需要无凭据的授权因子任务清单")
            from backtest_observation import open_observation
            inputs, manifest, digest = open_observation(
                args.observation_project, config, rule, args.factor_receipts, args.snapshots, args.market_project
            )
        ledger = run(rule, config, *inputs)
        ledger["performance"] = performance(ledger["daily"], recent)
        from backtest_report import publish
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=args.out.parent) as directory:
            work = Path(directory) / "result"
            work.mkdir()
            publish(work, ledger, rule, config, manifest, digest)
            os.rename(work, args.out)
        art = verify_run_artifacts(
            args.out,
            required_files=("metadata.json", "rules.json", "signals.json", "daily.csv", "performance.csv", "report.md", "report.html"),
            before_snapshot=before,
            started_at_ns=started_ns,
        )
        cov = manifest.get("coverage") or {}
        cache_reuse = {
            "schema_version": "xyquant-rc15-cache-v1",
            "decision": "hit",
            "status": "hit",
            "reused": True,
            "hit": True,
            "verified_sha256": True,
            "content_verified": True,
            "fast_scan_only": False,
            "covered_start": cov.get("start") or config.get("start"),
            "covered_end": cov.get("end") or config.get("end"),
            "hits": [{
                "cache_kind": "market_bundle" if args.observation_project else "other",
                "resource": "backtest_cache",
                "fingerprint": digest,
                "data_version": manifest.get("origin"),
                "scope_verified": True,
                "reused": True,
            }],
            "misses": [],
            "warnings": [],
        }
        preflight = preflight_factor_operation(
            "backtest",
            project=args.observation_project or args.cache.parent,
            start=config.get("start"),
            end=config.get("end"),
            as_of=config.get("end"),
            cache_reuse=cache_reuse,
        )
        exec_status = evaluate_execution_status(
            entry="stock-selection",
            operation="backtest",
            exit_code=0,
            status=STATUS_SUCCESS,
            legacy_status="success",
            artifacts=art,
            require_artifacts=True,
            preflight=preflight,
            cache_reuse=cache_reuse,
            run_id=run_id,
        )
    except (ValueError, OSError, KeyError, TypeError, ArithmeticError) as exc:
        err_msg = str(exc)
        exec_status = evaluate_execution_status(
            entry="stock-selection",
            operation="backtest",
            exit_code=2,
            legacy_status="error",
            error_message=err_msg,
            run_id=run_id,
        )
        print(json.dumps(attach_execution_status(dict(status="error", message=err_msg), exec_status), ensure_ascii=True))
        return 2
    except Exception as exc:
        from screen_engine import SynthesisError
        from screen_io import download
        from xyquant_catalog import CatalogError
        from zipfile import BadZipFile
        if isinstance(exc, (SynthesisError, CatalogError, download.DownloadError, BadZipFile)):
            err_msg = str(exc)
            exec_status = evaluate_execution_status(
                entry="stock-selection",
                operation="backtest",
                exit_code=2,
                legacy_status="error",
                error_code=getattr(exc, "code", None),
                error_message=err_msg,
                run_id=run_id,
            )
            print(json.dumps(attach_execution_status(dict(status="error", message=err_msg), exec_status), ensure_ascii=True))
            return 2
        raise
    print(json.dumps(attach_execution_status(dict(status="success", output=str(args.out)), exec_status), ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
