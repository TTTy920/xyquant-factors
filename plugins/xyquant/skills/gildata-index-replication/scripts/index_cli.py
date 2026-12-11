"""Expose the packaged replication engine without starting the MCP transport."""
import argparse
import json
import sys

from index_replication.core import day
from index_replication.runs import ReplicationRuns
from index_replication.service import IndexService, make_backend
from index_replication.style_indices import STYLE_INDICES


CODES = {"930939": "中证500质量成长", **{code: cfg["name"] for code, cfg in STYLE_INDICES.items()}}


def parse_args():
    parser = argparse.ArgumentParser(description="聚源指数查询、复制和偏差诊断")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("catalog", help="列出支持规则复现的指数")
    sub.add_parser("search", help="按代码或简称查询指数").add_argument("query")
    sub.add_parser("profile", help="查询指数资料和覆盖").add_argument("inner_code", type=int)
    weights = sub.add_parser("weights", help="读取指定日期的官方权重快照")
    weights.add_argument("inner_code", type=int)
    weights.add_argument("snapshot_date", type=day)
    sub.add_parser("status", help="获取后台任务状态").add_argument("run_id")
    for command, help_text in (("start", "后台运行两类指数复制"), ("result", "读取运行报告及底稿路径"),
                               ("holdings", "查询某次调样的规则持仓"), ("diagnose", "查询某次调样的样本偏差")):
        action = sub.add_parser(command, help=help_text)
        action.add_argument("index_code", choices=CODES)
        action.add_argument("--start", required=True, type=day)
        action.add_argument("--end", required=True, type=day)
        if command in ("holdings", "diagnose"):
            action.add_argument("effective_date", type=day)
            action.add_argument("--definition", choices=("reference", "literal"), default="reference")
        if command == "diagnose":
            action.add_argument("--all", action="store_true", help="显示整个候选池")
    return parser.parse_args()


def execute(args):
    if args.command == "catalog":
        return [{"index_code": code, "name": name} for code, name in CODES.items()]
    if args.command in ("search", "profile", "weights"):
        service = IndexService(make_backend())
        if args.command == "search":
            return service.search_indices(args.query, "local")
        if args.command == "profile":
            return service.get_index_profile(args.inner_code, "local")
        return service.get_index_weights(args.inner_code, args.snapshot_date, "local")
    runs = ReplicationRuns()
    if args.command == "status":
        state = runs.get(args.run_id)
        return {key: value for key, value in state.items() if key != "summary"}
    if args.command == "start":
        return runs.start(args.index_code, args.start, args.end, "local")
    if args.command == "result":
        return runs.result(args.index_code, args.start, args.end)
    return runs.detail(args.effective_date, args.definition, args.start, args.end,
                       diagnostic=args.command == "diagnose", official_only=not getattr(args, "all", False),
                       index_code=args.index_code)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        print(json.dumps(execute(parse_args()), ensure_ascii=False, indent=2, allow_nan=False))
    except ValueError as exc:
        sys.exit(str(exc))
