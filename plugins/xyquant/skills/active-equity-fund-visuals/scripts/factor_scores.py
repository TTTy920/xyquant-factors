"""Add eligible raw factor scores to an existing local portrait."""
import argparse
from contextlib import closing
from datetime import date
import json
from pathlib import Path
import time

from openpyxl import load_workbook

from query_payload import NeedData, Reader, TOOL, file_lock

FACTORS = ("选股Alpha", "份额因子", "机构占比", "自购占比", "复制截距", "顺逆交易", "下行捕获率", "平均回撤面积")


def snapshot(workbook, window):
    """Keep a single scoring date for all funds, including funds with zero weight."""
    latest, funds = "", {}
    with closing(load_workbook(workbook, read_only=True, data_only=True)) as book:
        rows = book["最新因子得分"].values
        header = next(rows, ())
        fields = [header.index(name) for name in ("调仓日期", "基金代码", "因子回看期", *FACTORS)]
        for row in rows:
            if not any(row):
                continue
            day, code, period, *scores = (row[i] for i in fields)
            day = date.fromisoformat(str(day)[:10]).isoformat()
            if not window["start"] <= day <= window["end"] or day < latest:
                continue
            if day != latest:
                latest, funds = day, {}
            if period not in (3, "3"):
                continue
            if code in funds:
                raise ValueError(f"同一评分日和回看期的基金代码重复，需核对底稿 {code}")
            funds[code] = scores
    return latest, funds


def eligible_scores(data, workbook, reader):
    day, funds = snapshot(workbook, data["window"])
    code = data["fund"]["fund_code"]
    if code not in funds:
        return []
    year = int(day[:4])
    group = next((r.get("peer_group") for r in data["annual"] if r["year"] == year), None)
    if not group:
        return []
    rows = reader.query(dataset="peer_members", fund=code, year=year)["rows"]
    peers = {r["fund_code"] for r in rows if r["year"] == year and r["peer_group"] == group}
    if code not in peers:
        raise ValueError("评分同类名单与画像分类不一致，请刷新画像数据。")

    result = []
    covered = peers.intersection(funds)
    for i, factor in enumerate(FACTORS):
        score = funds[code][i]
        if score is None:
            continue
        values = [funds[c][i] for c in covered if funds[c][i] is not None]
        # Match the portrait's strict outrank rule. Ties stay in the denominator.
        if sum(x < score for x in values) / len(values) >= 0.5:
            result.append(dict(date=day, factor=factor, lookback=3, score=score))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("payload", type=Path)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--workbook", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        data = json.loads(args.payload.read_text(encoding="utf-8-sig"))
        reader = Reader(args.project, TOOL)
        with file_lock(reader.lock, deadline=time.time()+30):
            scores = eligible_scores(data, args.workbook, reader)
        data.pop("factor_scores", None)
        if scores:
            data["factor_scores"] = scores
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        print(json.dumps({"ok": True, "payload": str(args.output.resolve()), "scores": len(scores)}))
        return 0
    except NeedData as need:
        print(json.dumps(need.payload))
        return 3
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
