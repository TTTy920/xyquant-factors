#!/usr/bin/env python3
"""Run the local stock timing skill or forward an original condition study."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import stat
import subprocess
import sys
import time

sys.dont_write_bytecode = True
SKILLS = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(Path(__file__).resolve().parent), str(SKILLS.parent)]

from shared.execution_status import (
    attach_execution_status,
    evaluate_execution_status,
    new_run_id,
    snapshot_output_dir,
)

OPERATIONS = {
    "diagnose": "诊断单只股票",
    "multi-period": "对照日、周、月信号",
    "scan": "扫描最新可观察交易日",
    "combine": "择时信号与外部候选截面求交集",
    "validate": "评价历史触发后的收益",
    "conditional-return": "转发原条件收益配置",
}


def project_path(root, raw):
    if not isinstance(raw, str):
        raise ValueError("路径必须是项目内相对路径")
    path = Path(raw)
    if path.anchor or not path.parts or ".." in path.parts:
        raise ValueError("路径必须是项目内相对路径")
    node = root
    for part in path.parts:
        if (Path(part).is_reserved() or part.endswith((" ", "."))
                or any(c in ':*?"<>|' or ord(c) < 32 for c in part)):
            raise ValueError("路径含不支持的分量")
        node /= part
        try:
            info = node.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("路径不能使用符号链接或重解析点")
    if not node.resolve().is_relative_to(root):
        raise ValueError("路径越出项目范围")
    return node


def _parse_arguments(argv):
    parser = argparse.ArgumentParser(description="个股择时收盘观察。仅支持复权或归一收盘价格、离线研究。")
    commands = parser.add_subparsers(dest="operation", required=True)
    for name, description in OPERATIONS.items():
        command = commands.add_parser(name, help=description, description=description)
        command.add_argument("--project", default=".", help="本地数据项目根目录")
        command.add_argument("--config", required=True, help="项目内 JSON 文件的相对路径")
        command.add_argument("--out", required=True, help="项目内新输出目录的相对路径")
    return parser.parse_args(argv)


def main(argv=None):
    args = _parse_arguments(argv)
    run_id = new_run_id("timing")
    started_ns = time.time_ns()
    if sys.version_info < (3, 10):
        err_msg = "个股择时需要 Python 3.10 或以上版本"
        exec_status = evaluate_execution_status(
            entry="stock-timing",
            operation=args.operation,
            exit_code=2,
            legacy_status="invalid_input",
            error_code="invalid_input",
            error_message=err_msg,
            run_id=run_id,
        )
        print(json.dumps(attach_execution_status({"status": "invalid_input", "error": err_msg}, exec_status), ensure_ascii=True),
              file=sys.stderr)
        return 2
    try:
        root = Path(args.project).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("项目根必须是目录")
        config = project_path(root, args.config)
        out = project_path(root, args.out)
        if out.exists():
            raise ValueError("输出目录已存在")
        if args.operation == "conditional-return":
            original = SKILLS / "conditional-return" / "scripts" / "conditional_return.py"
            return subprocess.run(
                [sys.executable, "-E", "-s", "-B", "-X", "utf8", str(original), "run", "--project", str(root),
                 "--config", args.config, "--out", args.out],
                check=False,
            ).returncode

        from timing_run import build_timing_execution_status, run

        before = snapshot_output_dir(out)
        settings = json.loads(config.read_text(encoding="utf-8-sig"))
        result = run(args.operation, settings, root, out, project_path)
        exec_status = build_timing_execution_status(result, out, root, before, started_ns, run_id)
        brief = {key: result[key] for key in ("status", "operation", "as_of", "session", "scale")}
        payload = attach_execution_status({**brief, "report": "report.json", "html": "report.html"}, exec_status)
        print(json.dumps(payload, ensure_ascii=True, allow_nan=False))
        return 0
    except ModuleNotFoundError:
        error = "个股择时依赖或共享模块未安装"
    except (ValueError, OSError, KeyError, TypeError, IndexError, RuntimeError, OverflowError) as exc:
        message = str(exc)
        # Keep filesystem paths and parser values out of the command response.
        error = message if type(exc) is ValueError and message and "\u3400" <= message[0] <= "\u9fff" else type(exc).__name__
    exec_status = evaluate_execution_status(
        entry="stock-timing",
        operation=args.operation,
        exit_code=2,
        legacy_status="invalid_input",
        error_code="invalid_input",
        error_message=error,
        run_id=run_id,
    )
    print(
        json.dumps(
            attach_execution_status({"status": "invalid_input", "error": error}, exec_status),
            ensure_ascii=True,
            allow_nan=False,
        ),
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
