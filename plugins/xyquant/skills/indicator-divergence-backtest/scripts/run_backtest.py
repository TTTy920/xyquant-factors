"""Run an indicator-divergence study using uploaded indicators and server-side market data."""

import argparse
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd

from engine import evaluate
from reports import export_reports
from signals import build_signals, load_catalog
from uploads import UploadSpec, build_uploaded_signals


DEFAULT_PAIR = ("financing", "turnover")
DEFAULT_START = "2014-12-31"
WINDOWS = (1, 3, 5, 10, 20, 40, 60, 120)
UPLOAD_FIELDS = ("file", "frequency", "name", "date_column", "value_column",
                 "available_column", "sheet", "lag_days", "aggregation")


def read_prices(data_dir, filename, price_columns):
    columns = ["date", "code", *price_columns]
    rows = pd.read_csv(data_dir / filename, usecols=columns, dtype={"code": str}, encoding="utf-8-sig")
    rows["date"] = pd.to_datetime(rows["date"], format="%Y-%m-%d", errors="raise")
    if rows[["date", "code"]].isna().any().any() or rows.duplicated(["date", "code"]).any():
        raise ValueError(f"{filename} 的日期或指数代码缺失或重复")
    for column in price_columns:
        values = pd.to_numeric(rows[column], errors="raise")
        if (values.notna() & ((values <= 0) | ~np.isfinite(values))).any():
            raise ValueError(f"{filename} 的 {column} 包含无效行情")
        rows[column] = values
    return rows


def load_market(data_dir):
    equities = pd.concat(
        [
            read_prices(data_dir, filename, ("open", "close"))
            for filename in ("equity.csv", "equity_csi2000.csv", "equity_industry.csv")
        ],
        ignore_index=True,
    )
    daily = equities.pivot(index="date", columns="code", values=["open", "close"])
    if "399370" not in daily["close"]:
        raise ValueError("股票行情缺少国证成长指数 399370，无法确定交易日历")
    calendar = daily["close"]["399370"].dropna().index.sort_values()
    if calendar.empty or (calendar.dayofweek >= 5).any():
        raise ValueError("国证成长行情的交易日历为空或包含周末")
    bonds = read_prices(data_dir, "bonds.csv", ("close",))
    bond_prices = bonds.pivot(index="date", columns="code", values="close").reindex(calendar)
    return daily["open"].reindex(calendar), daily["close"].reindex(calendar), bond_prices


def run_backtest(data_dir, output_dir, a_id=None, b_id=None, frequency=None, sma=None,
                 start=DEFAULT_START, end=None, windows=WINDOWS, *, a_upload=None, b_upload=None):
    """Return the paths to the generated reports and structured results."""
    data_dir, output_dir = Path(data_dir), Path(output_dir)
    if (a_upload is None) != (b_upload is None):
        raise ValueError("请上传两条指标序列")
    if a_upload is not None and (a_id or b_id):
        raise ValueError("上传回测请只指定两份上传序列及各自的列映射")
    if bool(a_id) != bool(b_id):
        raise ValueError("请同时指定指标 A 和指标 B")
    a_id, b_id = (a_id, b_id) if a_id else DEFAULT_PAIR
    if a_id == b_id:
        raise ValueError("请选两个不同的指标")
    if not windows or len(set(windows)) != len(windows) or any(n < 1 for n in windows):
        raise ValueError("收益窗口须为不重复的正整数交易日数")
    start_date = pd.to_datetime(start, format="%Y-%m-%d")
    market = load_market(data_dir)
    market_end = market[0].index[-1]
    end_date = min(pd.to_datetime(end, format="%Y-%m-%d"), market_end) if end else market_end
    if end_date < start_date:
        raise ValueError("截止日早于开始日，或行情未覆盖指定区间")
    market = tuple(frame.loc[:end_date] for frame in market)
    calendar = market[0].index
    if a_upload is None:
        signals, metadata = build_signals(data_dir, a_id, b_id, frequency, sma, calendar=calendar)
    else:
        signals, metadata = build_uploaded_signals(
            a_upload, b_upload, frequency=frequency, sma=sma, calendar=calendar,
        )
    if not signals["available_at"].notna().any():
        raise ValueError("两项指标没有可用于确认信号的共同均线样本")
    result = evaluate(signals, market, start_date, end_date, sorted(windows), frequency=metadata["frequency"])
    for name in ("market.json", "catalog.json"):
        path = data_dir / name
        if path.is_file():
            metadata["data_version"] = json.loads(path.read_text(encoding="utf-8-sig")).get("data_version")
            break
    output_dir.mkdir(parents=True, exist_ok=True)
    dashboard, workbook = export_reports(result, metadata, output_dir)
    json_path = output_dir / "result.json"
    payload = {"metadata": metadata, **result}
    json_path.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    return {"dashboard": str(dashboard), "workbook": str(workbook), "result": str(json_path)}


def add_upload_arguments(parser, prefix):
    parser.add_argument(f"--{prefix}-file", type=Path, help="上传的 CSV 或 XLSX 文件")
    parser.add_argument(f"--{prefix}-frequency", choices=("daily", "weekly", "monthly"), help="指标原始频率")
    parser.add_argument(f"--{prefix}-name", help="指标显示名称")
    parser.add_argument(f"--{prefix}-date-column", help="观察日期列名")
    parser.add_argument(f"--{prefix}-value-column", help="指标数值列名")
    parser.add_argument(f"--{prefix}-available-column", help="数据可用时间列名")
    parser.add_argument(f"--{prefix}-sheet", help="XLSX 工作表名")
    parser.add_argument(f"--{prefix}-lag-days", type=int, help="缺少可用时间列时的发布滞后自然日数")
    parser.add_argument(f"--{prefix}-aggregation", choices=("last", "sum", "mean"), help="降频聚合方式")


def upload_specs(args):
    parameters = [
        {field: getattr(args, f"{prefix}_{field}") for field in UPLOAD_FIELDS}
        for prefix in ("a", "b")
    ]
    if all(value is None for item in parameters for value in item.values()):
        return None, None
    if any(item["file"] is None or item["frequency"] is None for item in parameters):
        raise ValueError("请同时提供指标 A、B 的上传文件和原始频率")
    return tuple(
        UploadSpec(path=item.pop("file"), **{key: value for key, value in item.items() if value is not None})
        for item in parameters
    )


def main():
    parser = argparse.ArgumentParser(description="指标背离有效性观察与回测")
    actions = parser.add_subparsers(dest="action", required=True)
    list_command = actions.add_parser("list", help="列出随包的内置演示指标")
    run_command = actions.add_parser("run", help="运行一次背离回测")
    default_dir = os.getenv("DIV_BACKTEST_DATA_DIR") or Path(__file__).resolve().parents[2] / "private-data"
    for command in (list_command, run_command):
        command.add_argument("--data-dir", type=Path, default=default_dir)
    run_command.add_argument("--a-id", help="内置演示的指标 A")
    run_command.add_argument("--b-id", help="内置演示的指标 B")
    for prefix in ("a", "b"):
        add_upload_arguments(run_command, prefix)
    run_command.add_argument("--frequency", choices=("daily", "weekly", "monthly"), help="回测分析频率")
    run_command.add_argument("--sma", type=int)
    run_command.add_argument("--start", default=DEFAULT_START)
    run_command.add_argument("--end")
    run_command.add_argument("--windows", nargs="+", type=int, default=WINDOWS)
    run_command.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "list":
            catalog = load_catalog(args.data_dir)
            keys = ("id", "name", "frequency", "unit", "aggregation")
            output = [{key: item[key] for key in keys if key in item} for item in catalog.values()]
        else:
            a_upload, b_upload = upload_specs(args)
            output = run_backtest(
                args.data_dir, args.output_dir, args.a_id, args.b_id, args.frequency,
                args.sma, args.start, args.end, args.windows,
                a_upload=a_upload, b_upload=b_upload,
            )
    except (OSError, ValueError) as error:
        parser.exit(2, f"{error}\n")
    print(json.dumps(output, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
