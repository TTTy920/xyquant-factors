"""Import verified historic MCP exports using a separate provider availability receipt."""
import argparse
import csv
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
from uuid import uuid4

import pyarrow.parquet as pq

from backtest import pin, read_csv, read_json, timestamp
from screen_engine import require, validate
from screen_io import iso_date

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "factor-rankic/scripts"))
from rankic_mcp import factor_input
from rankic_engine import is_a_share, normalize_code


def requests(rule, start, end):
    _, names = validate(dict(rule, date=start))
    require(iso_date(start) <= iso_date(end), "因子导出日期反序")
    return [dict(factors=[name], start=start, end=end, request_id=str(uuid4())) for name in names]


def imports(args):
    plan = read_json(args.jobs.read_bytes())
    require(isinstance(plan, list) and plan, "缺少已校验的单因子批量任务")
    availability = {}
    for row in read_csv(args.availability.read_bytes(),
                        ["date", "factor", "observation_date", "available_at"]):
        key = (iso_date(row["observation_date"]), row["factor"])
        timestamp(row["available_at"])
        availability.setdefault(key, []).append((iso_date(row["date"]), row["available_at"]))
    jobs, seen = [], set()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.out.parent) as scratch:
        tmp = Path(scratch) / "factors.csv"
        with tmp.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["date", "code", "factor", "value", "observation_date", "available_at"])
            for item in plan:
                require(not item.get("codes"), "回测批量因子只接收授权全截面")
                start, end = iso_date(item["start"]), iso_date(item["end"])
                params = SimpleNamespace(factor_name=item["factor"], start=str(start), end=str(end), codes=[])
                with factor_input(args.project, params, item["job"], item["sha256"], Path(scratch)) as (path, _, receipt):
                    parquet = pq.ParquetFile(path)
                    require({"date", "stock_cd", "alpha"} <= set(parquet.schema_arrow.names), "MCP 因子列不匹配")
                    for batch in parquet.iter_batches(columns=["date", "stock_cd", "alpha"]):
                        for raw_day, raw_code, value in zip(*(column.to_pylist() for column in batch.columns)):
                            day = iso_date(str(raw_day)[:10])
                            require(start <= day <= end, "因子行超出已校验的导出日期")
                            code = normalize_code(raw_code)
                            if not is_a_share(code):
                                continue
                            for signal, available in availability.get((day, params.factor_name), []):
                                key = (signal, params.factor_name, code)
                                require(key not in seen, "同一信号日、因子及股票有重复导出行")
                                seen.add(key)
                                writer.writerow([signal, code, params.factor_name, value, day, available])
                    jobs.append(receipt)
        require(seen, "因子任务没有匹配的供应商可得时间记录")
        import shutil
        with args.out.open("xb") as output, tmp.open("rb") as source:
            shutil.copyfileobj(source, output)
    return dict(file=args.out.name, sha256=pin(args.out.read_bytes()), source="XYQuant authenticated MCP export",
                version=args.version, availability_sha256=pin(args.availability.read_bytes()), jobs=jobs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan")
    plan.add_argument("--rules", required=True, type=Path)
    for key in ("start", "end"):
        plan.add_argument("--" + key, required=True)
    fetch = sub.add_parser("import")
    for key in ("project", "jobs", "availability", "out"):
        fetch.add_argument("--" + key, required=True, type=Path)
    fetch.add_argument("--version", required=True)
    args = parser.parse_args()
    try:
        result = requests(read_json(args.rules.read_bytes()), args.start, args.end) if args.command == "plan" else imports(args)
    except Exception as exc:
        from screen_engine import SynthesisError
        from rankic_inputs import DataContractError
        if not isinstance(exc, (ValueError, KeyError, TypeError, OSError, SynthesisError, DataContractError)):
            raise
        print(json.dumps(dict(status="error", message=str(exc)), ensure_ascii=True))
        return 2
    print(json.dumps(result, ensure_ascii=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
