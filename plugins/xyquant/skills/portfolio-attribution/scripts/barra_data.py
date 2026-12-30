"""Local stock-data queries. Fit all ten styles before selecting output columns."""
import argparse
from datetime import date
from itertools import groupby
import json
from pathlib import Path
import re
import shutil
import sys
import uuid

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from barra import regress
from data_store import DataError, FACTORS, FREQUENCIES, Store, require, schedule
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from xyquant_data import ATTRIBUTION_RESULTS, data_path
from xyquant_flat import Dataset


def fit(project, start, end, frequency, factors, limit):
    store = Store(None, flat_project=project)
    periods = schedule(store.calendar, start, end, frequency)
    require(periods, "区间内没有完整交易周期")
    if limit:
        periods = periods[:limit]
    values, checks = [], []
    for _, group in groupby(periods, key=lambda pair: pair[1].year):
        batch = list(group)
        first, last = batch[0][0], batch[-1][1]
        store.load_market(first, last, True)
        store.exposures = store.flat_panel(store.dataset("barra-exposures"), first, batch[-1][0], FACTORS)
        for t0, t1 in batch:
            try:
                x, caps, eligible = store.barra_inputs(t0)
                returns, diagnostic = regress(x, store.period_return(t0, t1), caps, eligible)
            except DataError as exc:
                raise DataError(f"{t0.date()} 至 {t1.date()} 回归失败，{exc}") from exc
            values.append({"date": t1.date().isoformat(), **returns.loc[factors].to_dict()})
            checks.append({"start": t0.date().isoformat(), "date": t1.date().isoformat(), **diagnostic})
    store.verify_unchanged()
    return pd.DataFrame(values), pd.DataFrame(checks), store.foundation


def exposure_rows(source, start, end, factors, codes, limit):
    for name in source.years(str(start.date()), str(end.date())):
        path, _ = source.file(name, verify=True)
        filters = [("date", ">=", start), ("date", "<=", end)]
        if codes:
            filters.append(("stock_code", "in", codes))
        frame = pd.read_parquet(path, filters=filters, columns=["date", "stock_code", *factors])
        source.file(name, verify=True)
        if frame.empty:
            continue
        frame = frame.sort_values(["date", "stock_code"], ignore_index=True)
        yield frame if not limit else frame.head(limit).copy()
        if limit:
            limit -= min(len(frame), limit)
            if not limit:
                break


def query(args):
    project = args.project.resolve(strict=True)
    start, end = pd.Timestamp(args.start), pd.Timestamp(args.end)
    require(start <= end, "开始日期不能晚于结束日期")
    factors = list(dict.fromkeys(args.factor or FACTORS))
    limit = args.limit if args.preview else None
    folder = None
    result = {"dataset": args.dataset, "start": str(args.start), "end": str(args.end),
              "factors": factors, "preview": args.preview}
    if not args.preview:
        parent = data_path(project, ATTRIBUTION_RESULTS, create=True)
        folder = parent / ("barra-" + uuid.uuid4().hex)
        folder.mkdir(mode=0o700)
    try:
        if args.dataset == "returns":
            require(not args.code, "回归使用全市场有效样本，不接受个股筛选")
            frequency = FREQUENCIES[args.frequency]
            frame, diagnostic, inputs = fit(project, start, end, frequency, factors, limit)
            result.update(frequency=frequency, source="local_cross_sectional_wls",
                          datasets=inputs, row_count=len(frame))
            if folder:
                frame.to_csv(folder / "factor_returns.csv", index=False, encoding="utf-8-sig")
                diagnostic.to_csv(folder / "diagnostics.csv", index=False, encoding="utf-8-sig")
                frame.to_parquet(folder / "factor_returns.parquet", index=False)
            else:
                result["rows"] = frame.to_dict(orient="records")
                result["diagnostics"] = diagnostic.to_dict(orient="records")
        else:
            codes = list(dict.fromkeys(s.upper() for s in args.code))
            require(all(re.fullmatch(r"[0-9]{6}[.](SH|SZ|BJ)", s) for s in codes), "请提供带后缀的股票代码")
            source = Dataset(project, "barra-exposures")
            result.update(source="barra-exposures", datasets=source.pin(), codes=codes, row_count=0)
            for frame in exposure_rows(source, start, end, factors, codes, limit):
                result["row_count"] += len(frame)
                if folder:
                    year = frame.date.iloc[0].year
                    frame.to_parquet(folder / f"exposures-{year}.parquet", index=False)
                else:
                    frame["date"] = frame.date.dt.strftime("%Y-%m-%d")
                    result.setdefault("rows", []).extend(json.loads(frame.to_json(orient="records", double_precision=15)))
            require(result["row_count"] > 0, "区间内没有对应股票的风格暴露记录")
        result["status"] = "ready"
        if folder:
            (folder / "metadata.json").write_text(json.dumps(result, ensure_ascii=False, indent=2,
                                                            allow_nan=False), encoding="utf-8")
            result["output_dir"] = str(folder)
        return result
    except BaseException:
        if folder:
            shutil.rmtree(folder)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", choices=("returns", "exposures"))
    parser.add_argument("--project", required=True, type=Path)
    for field in ("start", "end"):
        parser.add_argument("--" + field, type=date.fromisoformat, required=True)
    parser.add_argument("--frequency", choices=FREQUENCIES)
    parser.add_argument("--factor", action="append", choices=FACTORS)
    parser.add_argument("--code", action="append", default=[])
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if args.dataset == "returns" and not args.frequency:
        parser.error("因子收益需要指定 --frequency daily、weekly 或 monthly")
    if args.dataset == "exposures" and args.frequency:
        parser.error("暴露按原始交易日查询，无需 --frequency")
    if args.limit is not None and (not args.preview or not 1 <= args.limit <= 50):
        parser.error("--limit 仅用于预览，范围为 1 至 50")
    args.limit = args.limit or 50
    try:
        print(json.dumps(query(args), ensure_ascii=False, allow_nan=False))
    except (ValueError, OSError, KeyError, DataError) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
