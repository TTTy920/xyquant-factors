#!/usr/bin/env python3
"""Dispatch stock-selection operations to the retained local engines."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import stat
import subprocess
import sys

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parent
SKILLS = Path(__file__).resolve().parents[2]
for _entry_path in (str(SKILLS.parent), str(SCRIPTS)):
    if _entry_path not in sys.path:
        sys.path.insert(0, _entry_path)

from shared.candidate_evidence import COMBINED_RANKING_SCHEMA
from shared.execution_status import attach_execution_status, evaluate_execution_status, new_run_id

COMMANDS = {
    "score": "factor-synthesis/scripts/synthesis.py",
    "screen": "factor-screening/scripts/screen.py",
    "change": "factor-change/scripts/factor_change.py",
    "backtest": "factor-screening/scripts/backtest.py",
    "selection": "factor-selection/scripts/selection.py",
    "selection-to-strategy": "factor-selection/scripts/selection_to_strategy.py",
    "combine": "stock-selection/scripts/combine.py",
}
QUANT_LAB_SCRIPT = "quant-lab/scripts/quant_lab.py"
QUANT_LAB_COMMANDS = {
    "learn": "learn",
    "diagnose": "diagnose",
    "optimize": "optimize",
    "freeze": "freeze",
    "evaluate": "evaluate",
    "screen-frozen": "screen",
}
ALIASES = {
    "factor-synthesis": "score", "synthesis": "score", "synthesis.py": "score",
    "factor-screening": "screen", "screen.py": "screen", "rank": "screen",
    "factor-change": "change", "factor_change": "change", "factor_change.py": "change",
    "backtest.py": "backtest", "factor-selection": "selection", "selection.py": "selection",
    "selection_to_strategy": "selection-to-strategy", "selection_to_strategy.py": "selection-to-strategy",
    "learn-preference": "learn", "preference-learn": "learn", "list-learn": "learn",
    "strategy-diagnose": "diagnose", "strategy-optimize": "optimize",
    "strategy-freeze": "freeze", "evaluate-frozen": "evaluate", "strategy-evaluate": "evaluate",
    "frozen-screen": "screen-frozen",
}
HANDOFF_GUIDANCE = {
    "hypothesis": "历史条件验证、对比研究与增量研究请使用 quant-lab（投资想法验证）。",
    "rankic": "因子 RankIC 与因子有效性评价请使用 factor-research。",
    "factor-rankic": "因子 RankIC 与因子有效性评价请使用 factor-research。",
    "factor-lab": "批量因子评价与分组研究请使用 factor-research。",
    "conditional-return": "技术信号与触发后条件收益观察请使用 stock-timing。",
    "stock-timing": "技术信号与触发后条件收益观察请使用 stock-timing。",
}
SINGLETON_EVIDENCE = {
    "--date", "--start", "--end", "--eval-start", "--eval-end", "--project", "--config",
    "--rules", "--scoring", "--context", "--jobs", "--job", "--sha256", "--snapshots", "--pool",
    "--codes", "--cache", "--observation-project", "--market-project", "--factor-receipts",
    "--downstream-rules", "--rolling-manifest", "--metadata",
    "--plan", "--experiment", "--parent", "--inputs", "--out",
}
ROUTE_ALLOWED_PREFIX_EXEMPTIONS = {
    "score": frozenset({"--factor"}),
}
QUANT_LAB_VALUE_OPTIONS = ("--project", "--plan", "--experiment", "--parent", "--inputs", "--out")
TARGET_EVENT_MESSAGE = (
    "stock-selection 仅支持明确请求的历史名单偏好学习（profile / recommendations），"
    "不开放未来收益事件（target_event）或牛股挖掘。"
)


class DuplicateKeyError(ValueError):
    """Raised when a JSON object or nested object contains duplicate keys."""


class _StrictParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("参数格式错误，请使用完整选项名并核对参数值")


class _SingleOption(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        seen = getattr(namespace, "_seen_options", None)
        if seen is None:
            seen = {}
            setattr(namespace, "_seen_options", seen)
        if values == "":
            raise ValueError(f"参数不能为空：{option_string}")
        if self.dest in seen:
            if seen[self.dest] != values:
                raise ValueError(f"本次参数冲突：{option_string}")
            raise ValueError(f"本次参数重复：{option_string}")
        seen[self.dest] = values
        setattr(namespace, self.dest, values)


class _SingleFlag(argparse.Action):
    def __init__(self, option_strings, dest, **kwargs):
        super().__init__(option_strings, dest, nargs=0, default=False, **kwargs)

    def __call__(self, parser, namespace, values, option_string=None):
        seen = getattr(namespace, "_seen_flags", None)
        if seen is None:
            seen = set()
            setattr(namespace, "_seen_flags", seen)
        if self.dest in seen:
            raise ValueError(f"本次参数重复：{option_string}")
        seen.add(self.dest)
        setattr(namespace, self.dest, True)


def checked_path(value, *, root=None):
    path = Path(value).absolute()
    if ".." in path.parts or (root is not None and not path.is_relative_to(root)):
        raise ValueError("路径越出项目或含 ..")
    for node in (path, *path.parents):
        if node.is_reserved() or node.name.endswith((" ", ".")) or any(c in node.name for c in ':*?"<>|'):
            raise ValueError("拒绝特殊路径")
        try:
            info = node.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
                or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1)):
            raise ValueError("拒绝符号链接、重解析点和硬链接")
    return path


def read_object(path):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise DuplicateKeyError("JSON 含重复键")
        return result

    with checked_path(path).open("rb") as stream:
        raw = stream.read(8 * 1024**2 + 1)
    if len(raw) > 8 * 1024**2:
        raise ValueError("JSON 大于 8 MiB")
    obj = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique)
    if not isinstance(obj, dict):
        raise ValueError("需要 JSON 对象")
    return obj


def arguments(args, name):
    matches = []
    for index, token in enumerate(args):
        if token == "--":
            break
        if token == name:
            following = args[index + 1:index + 2]
            matches.append((index, following[0] if following and not following[0].startswith("--") else None))
        elif token.startswith(name + "="):
            matches.append((index, token.split("=", 1)[1]))
    return matches


def reject_abbreviated_singletons(route, args):
    exempt = ROUTE_ALLOWED_PREFIX_EXEMPTIONS.get(route, frozenset())
    for token in args:
        if token == "--":
            break
        if not token.startswith("--") or len(token) < 3:
            continue
        opt = token.split("=", 1)[0]
        if opt in SINGLETON_EVIDENCE or opt in exempt or opt == "--help":
            continue
        if any(flag.startswith(opt) for flag in SINGLETON_EVIDENCE):
            raise ValueError(f"请使用完整选项名，不支持参数缩写：{opt}")


def parse_quant_lab_args(args):
    parser = _StrictParser(add_help=False, allow_abbrev=False)
    for option in QUANT_LAB_VALUE_OPTIONS:
        parser.add_argument(option, action=_SingleOption)
    parser.add_argument("--include-securities", action=_SingleFlag)
    parser.add_argument("-h", "--help", action=_SingleFlag)
    parsed, unknown = parser.parse_known_args(args)
    if unknown:
        raise ValueError(f"不支持参数缩写或未识别参数：{unknown[0]}")
    return parsed


def _contains_forbidden_pattern_mode(obj):
    if isinstance(obj, dict):
        op = obj.get("operation")
        spec = obj.get("spec")
        if isinstance(op, str) and op.strip().lower() == "patterns":
            mode = spec.get("mode") if isinstance(spec, dict) else None
            if isinstance(mode, str) and mode.strip().lower() == "target_event":
                return True
        mode = obj.get("mode")
        if isinstance(mode, str) and mode.strip().lower() == "target_event":
            return True
        return any(_contains_forbidden_pattern_mode(value) for value in obj.values())
    if isinstance(obj, list):
        return any(_contains_forbidden_pattern_mode(item) for item in obj)
    return False


def _read_checked_json_if_present(base, value):
    path = checked_path(base / value, root=base) if base is not None else checked_path(value)
    try:
        return read_object(path)
    except FileNotFoundError:
        return None


def reject_combined_ranking(args, flags, guidance):
    for flag in flags:
        for _, value in arguments(args, flag):
            if value is None:
                continue
            try:
                path = checked_path(value)
                if path.is_dir():
                    path = path / "metadata.json"
                elif path.name == "ranking.jsonl":
                    path = path.with_name("metadata.json")
                schema = read_object(path).get("schema")
            except DuplicateKeyError:
                raise
            except (OSError, ValueError, RecursionError):
                continue  # The retained commands diagnose their own input formats.
            if schema == COMBINED_RANKING_SCHEMA:
                raise ValueError(f"组合观察排名不能直接作策略回测输入。{guidance}")


def reject_hidden_ml_or_bull_mining(route, args, *, parsed=None):
    if route not in QUANT_LAB_COMMANDS:
        return
    if parsed is None:
        parsed = parse_quant_lab_args(args)
    if parsed.help:
        return
    base = checked_path(parsed.project) if parsed.project is not None else None
    if parsed.plan is not None:
        plan = _read_checked_json_if_present(base, parsed.plan)
        if plan is not None and _contains_forbidden_pattern_mode(plan):
            raise ValueError(TARGET_EVENT_MESSAGE)
    if parsed.inputs is not None:
        _read_checked_json_if_present(base, parsed.inputs)


def resolve_route(requested):
    if not isinstance(requested, str) or not requested:
        raise ValueError("入口或权限请求未识别；请使用 --help 查看操作")
    lowered = requested.lower()
    if requested != lowered:
        if lowered in HANDOFF_GUIDANCE:
            raise ValueError(HANDOFF_GUIDANCE[lowered])
        if (lowered == "resume" or lowered in COMMANDS
                or lowered in QUANT_LAB_COMMANDS or lowered in ALIASES):
            raise ValueError(f"命令与别名区分大小写，请使用小写显式名称：{lowered}")
        raise ValueError("入口或权限请求未识别；请使用 --help 查看操作")
    if requested in HANDOFF_GUIDANCE:
        raise ValueError(HANDOFF_GUIDANCE[requested])
    route = ALIASES.get(requested, requested)
    if route in COMMANDS and route in QUANT_LAB_COMMANDS:
        raise ValueError(f"入口路由配置冲突：{route}")
    if route not in COMMANDS and route not in QUANT_LAB_COMMANDS:
        raise ValueError("入口或权限请求未识别；请使用 --help 查看操作")
    return route


def invoke(route, args):
    if route in QUANT_LAB_COMMANDS:
        parsed = parse_quant_lab_args(args)
        reject_hidden_ml_or_bull_mining(route, args, parsed=parsed)
        if not parsed.help:
            for required in ("project", "plan", "experiment", "out"):
                if getattr(parsed, required) is None:
                    raise ValueError(f"缺少必需参数：--{required}")
        script = checked_path(SKILLS / QUANT_LAB_SCRIPT, root=SKILLS)
        return subprocess.run(
            [sys.executable, "-B", str(script), QUANT_LAB_COMMANDS[route], *args],
            check=False,
        ).returncode
    reject_abbreviated_singletons(route, args)
    for flag in SINGLETON_EVIDENCE:
        matches = arguments(args, flag)
        if len({v for _, v in matches}) > 1:
            raise ValueError(f"本次参数冲突：{flag}")
        if len(matches) > 1:
            raise ValueError(f"本次参数重复：{flag}")
    if route == "selection-to-strategy":
        if arguments(args, "--downstream-rules") and arguments(args, "--rolling-manifest"):
            raise ValueError("固定规则和滚动清单只能选一项")
        reject_combined_ranking(args, ("--downstream-rules", "--rolling-manifest"), "请提供已校验的冻结规则或滚动清单。")
    elif route == "backtest":
        reject_combined_ranking(args, ("--rules", "--config", "--cache"), "请提供独立的静态规则和历史数据证据。")
    script = checked_path(SKILLS / COMMANDS[route], root=SKILLS)
    return subprocess.run([sys.executable, "-B", str(script), *args], check=False).returncode


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print(
            "用法: entry.py {score,screen,change,rank,backtest,selection,selection-to-strategy,"
            "combine,resume,learn,diagnose,optimize,freeze,evaluate,screen-frozen} [参数]"
        )
        print("旧命令参数原样传给对应脚本；历史名单偏好学习与显式策略诊断/优化单次转发至 quant-lab CLI；子命令 --help 可查看参数。")
        return 0 if args else 2
    requested = args.pop(0)
    try:
        if requested == "resume":
            from resume import resume
            return resume(args)
        route = resolve_route(requested)
        return invoke(route, args)
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        # These operations raise fixed contract errors; JSON decoder errors do not include values.
        err_msg = str(exc)
        exec_status = evaluate_execution_status(
            entry="stock-selection",
            operation=requested,
            exit_code=2,
            legacy_status="error",
            error_message=err_msg,
            run_id=new_run_id("selection"),
        )
        print(
            json.dumps(
                attach_execution_status({"status": "error", "message": err_msg}, exec_status),
                ensure_ascii=True,
                allow_nan=False,
            ),
            file=sys.stderr,
        )
    except OSError:
        err_msg = "无法读取输入或启动本地程序"
        exec_status = evaluate_execution_status(
            entry="stock-selection",
            operation=requested,
            exit_code=2,
            legacy_status="error",
            error_code="local_io",
            error_message=err_msg,
            run_id=new_run_id("selection"),
        )
        print(
            json.dumps(
                attach_execution_status({"status": "error", "message": err_msg}, exec_status),
                ensure_ascii=True,
                allow_nan=False,
            ),
            file=sys.stderr,
        )
    return 2


if __name__ == "__main__":
    sys.modules["entry"] = sys.modules[__name__]
    raise SystemExit(main())
