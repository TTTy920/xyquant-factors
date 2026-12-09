"""Adapt downloaded XYQuant CSVs to the original indicator-backtest input format."""

import argparse
import csv
from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time

PLUGIN = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PLUGIN / "shared"))
from xyquant_download import file_lock

FILES = ("signals.csv", "equity.csv", "equity_csi2000.csv", "equity_industry.csv", "bonds.csv")
CATALOG = Path(__file__).resolve().parents[1] / "references" / "demo-catalog.json"


def prepare(data_dir):
    directory = Path(data_dir).resolve(strict=True)
    if not directory.is_dir():
        raise ValueError("请传入 MCP 下载器返回的输入目录")
    with file_lock(directory.parent / ".xyquant-install.lock", deadline=time.time() + 30):
        specs = {}
        for name in FILES:
            raw = (directory / name).read_bytes()
            specs[name] = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        version_bytes = (json.dumps(specs, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
        version = hashlib.sha256(version_bytes).hexdigest()[:24]
        catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
        catalog["data_version"] = version
        indicators = [item["id"] for item in catalog["indicators"]]
        with (directory / "signals.csv").open(encoding="utf-8-sig", newline="") as source:
            reader = csv.DictReader(source)
            if not {"date", *indicators}.issubset(reader.fieldnames or ()):
                raise ValueError("signals.csv 缺少日期或内置演示所需的四条指标")
            rows = list(reader)
        if not rows:
            raise ValueError("signals.csv 没有指标记录")
        seen = set()
        for row in rows:
            day = row["date"]
            if date.fromisoformat(day).isoformat() != day or day in seen:
                raise ValueError("signals.csv 的日期无效或重复")
            seen.add(day)
            for identifier in indicators:
                value = row[identifier]
                if value is None:
                    raise ValueError("signals.csv 的指标列不完整")
                if value.strip() and not Decimal(value).is_finite():
                    raise ValueError("signals.csv 包含非有限指标值")
        rows.sort(key=lambda row: row["date"])
        with tempfile.TemporaryDirectory(prefix=".prepare-", dir=directory) as folder:
            staging = Path(folder)
            with (staging / "indicators.csv").open("w", encoding="utf-8", newline="") as target:
                writer = csv.writer(target, lineterminator="\n")
                writer.writerow(("indicator_id", "period_end", "available_at", "value"))
                for identifier in indicators:
                    # The handoff's demo uses these proxy times, not actual publication timestamps.
                    clock = "18:00:00" if identifier == "financing" else "15:00:00"
                    writer.writerows((identifier, row["date"], f"{row['date']}T{clock}", row[identifier]) for row in rows)
            for name, value in (("catalog.json", catalog), ("market.json", {"data_version": version})):
                (staging / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            for name in ("indicators.csv", "catalog.json", "market.json"):
                os.replace(staging / name, directory / name)
    return {"path": str(directory), "data_version": version,
            "prepared": ["catalog.json", "indicators.csv", "market.json"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = prepare(args.data_dir)
    except (OSError, ValueError, InvalidOperation) as error:
        parser.exit(2, f"{error}\n")
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
