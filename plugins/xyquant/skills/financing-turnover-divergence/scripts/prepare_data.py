import argparse
import hashlib
import json
import os
import re
import stat
import tempfile
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from backtest_build.calculations import backtest
from backtest_build.sources import SMA_WINDOW, load_sources


def iso_date(value):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise argparse.ArgumentTypeError("截止日期须为 YYYY-MM-DD")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as error:
        raise argparse.ArgumentTypeError("截止日期无效") from error


def encode(value):
    if isinstance(value, dict):
        return {key: encode(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [encode(item) for item in value]
    if pd.isna(value):
        return None
    if isinstance(value, pd.Timestamp):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, np.generic):
        return value.item()
    return value


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def build_snapshot(inputs, cutoff):
    sources = load_sources(inputs, cutoff)
    panel, detail = backtest(sources)
    cutoff = sources.cutoff.date().isoformat()
    body = encode({
        "schema_version": 1,
        "source_cutoff": cutoff,
        "signal": {
            "id": "financing_turnover",
            "label": "融资余额与沪深两市成交额",
            "frequency": "daily",
            "moving_average_days": SMA_WINDOW,
            "financing": "A 股融资余额（人民币元）",
            "turnover": "沪深两市成交额（人民币元）",
            "confirmation": "下一 A 股交易日确认",
            "rule": "逐日比较两项指标各自的 20 日简单移动均线。方向相反时为背离，同方向连续背离只识别首次。",
            "sources": {
                "financing": "https://data.eastmoney.com/rzrq/",
                "turnover_sh": "https://www.csindex.com.cn/",
                "turnover_sz": "https://www.cnindex.com.cn/",
                "stock_indices": "https://www.csindex.com.cn/",
                "style_indices": "https://www.cnindex.com.cn/",
                "bond_indices": "https://yield.chinabond.com.cn/cbweb-mn/indices/single_index_query",
                "industry_indices": "https://www.swsresearch.com/institute_sw/allIndex/releasedIndex",
            },
            "coverage": sources.coverage,
        },
        "panel": panel,
        "detail": detail,
    })
    digest = hashlib.sha256(json_bytes(body)).hexdigest()[:16]
    return {**body, "version": f"{cutoff}-{digest}"}


def write_atomic(output, payload):
    binary = json_bytes(payload)  # Complete validation and serialization before changing the current release.
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=output.parent, prefix=f".{output.name}.", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(binary)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name == "posix":
            published = output.stat() if output.exists() else None
            if published is not None and temporary.stat().st_gid != published.st_gid:
                os.chown(temporary, -1, published.st_gid)
            os.chmod(temporary, stat.S_IMODE(published.st_mode) if published is not None else 0o640)
        os.replace(temporary, output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description="将五份内部行情 CSV 编译成远程 MCP 的版本化数据快照。")
    parser.add_argument("--inputs", type=Path, required=True, help="原始 CSV 输入目录")
    parser.add_argument("--output", type=Path, required=True, help="快照 JSON 目标路径")
    parser.add_argument("--cutoff", type=iso_date, help="明确指定可用交易日，默认选信号和基准行情均齐的最近交易日")
    args = parser.parse_args()
    try:
        if args.output.resolve() in {
            (args.inputs / name).resolve()
            for name in ("signals.csv", "equity.csv", "equity_industry.csv", "equity_csi2000.csv", "bonds.csv")
        }:
            raise ValueError("快照文件不能覆盖原始 CSV")
        snapshot = build_snapshot(args.inputs, args.cutoff)
        write_atomic(args.output, snapshot)
    except (ValueError, OSError) as error:
        parser.exit(1, f"快照生成失败：{error}\n")
    print(json.dumps({
        "version": snapshot["version"],
        "source_cutoff": snapshot["source_cutoff"],
        "coverage": snapshot["signal"]["coverage"],
        "events": len(snapshot["detail"]["episodes"]),
        "output": str(args.output),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
