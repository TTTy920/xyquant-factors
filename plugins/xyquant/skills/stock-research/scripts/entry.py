"""个股研究入口。旧命令的标准输入、输出和退出码由原脚本处理。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import stat
import subprocess
import sys

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parent
PLUGIN = SCRIPTS.parents[2]
SIMILARITY = SCRIPTS.parents[1] / "stock-similarity" / "scripts"
for _entry_path in (str(PLUGIN), str(SCRIPTS)):
    if _entry_path not in sys.path:
        sys.path.insert(0, _entry_path)

from shared.entry_context import resolve_context
from shared.execution_status import attach_execution_status, evaluate_execution_status, new_run_id


LEGACY = {
    "stock-research": SCRIPTS / "research.py",
    "stock-holding-diagnosis": SCRIPTS / "diagnosis.py",
    "stock-similarity": SIMILARITY / "similarity.py",
}
RESEARCH = {"profile", "research", "full", "trace"}
SIMILAR = {"daily", "history"}
CONTEXT = {
    "profile": {"as_of"},
    "research": {"as_of", "strategy"},
    "full": {"as_of", "strategy"},
    "trace": {"as_of", "strategy"},
    "diagnosis": {"stock", "as_of", "strategy"},
    "daily": {"expect_date"},
    "history": {"expect_start", "expect_end"},
    "compare": {"date"},
}


class EntryError(ValueError):
    pass


def invoke(script, arguments):
    return subprocess.run([sys.executable, "-B", str(script), *arguments], check=False).returncode


def check(ok, message):
    if not ok:
        raise EntryError(message)


def regular(path, *, directory=False):
    check(not str(path).startswith(("\\\\", "//")) and ".." not in path.parts,
          "路径须位于本地磁盘且不含上级分段")
    for parent in (*reversed(path.parents), path):
        check(not parent.is_reserved() and ":" not in parent.name, "拒绝特殊文件路径")
        item = parent.lstat()
        check(not stat.S_ISLNK(item.st_mode) and not getattr(item, "st_file_attributes", 0) & 0x400,
              "禁止使用符号链接或重解析路径")
        if parent != path or directory:
            check(stat.S_ISDIR(item.st_mode), "项目或输入父路径必须是目录")
        else:
            check(stat.S_ISREG(item.st_mode) and item.st_nlink == 1, "参数快照必须为普通单链接文件")
    return path


def snapshot(name):
    def unique(pairs):
        result = dict(pairs)
        check(len(pairs) == len(result), "参数快照含重复字段")
        return result

    if name is None:
        return {}
    path = regular(Path(name).absolute())
    check(path.stat().st_size <= 1024 * 1024, "参数快照超过 1 MiB")
    data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    check(isinstance(data, dict), "参数快照须为 JSON 对象")
    return data


def context_arguments(route, previous, overrides, explicit):
    allowed = CONTEXT[route]
    check(overrides.keys() <= allowed, "覆盖 JSON 只接受本操作允许的业务字段")
    cli, forwarded = {}, []
    remaining = iter(explicit)
    for argument in remaining:
        flag, sep, value = argument.partition("=")
        key = flag[2:].replace("-", "_") if flag.startswith("--") else ""
        if key not in allowed:
            forwarded.append(argument)
            continue
        value = value if sep else next(remaining, None)
        check(bool(value) and not value.startswith("--"), "业务参数缺值")
        if key == "strategy":
            cli.setdefault(key, []).append(value)
        else:
            check(key not in cli or cli[key] == value, "本轮 CLI 提供了冲突的参数")
            cli[key] = value
    merged = resolve_context(previous, {**overrides, **cli}, allowed_keys=allowed)
    for key, value in sorted(merged.items()):
        if key == "strategy":
            check(value is None or (type(value) is list and all(
                type(item) is str and item in ("300增强", "xgb500增强", "xgb1000增强", "xgb2000增强")
                for item in value)), "strategy 须为预置策略数组或 null")
        elif key == "stock":
            check(value is None or (type(value) is str and stock_format(value)), "stock 须为单个股票代码或 null")
        else:
            check(value is None or (type(value) is str and iso_day(value)), "日期须为 YYYY-MM-DD 或 null")
        if value is not None:
            values = value if key == "strategy" else [value]
            forwarded.extend(f"--{key.replace('_', '-')}={item}" for item in values)
    fields = sorted(overrides.keys() | cli.keys())
    print(json.dumps({"route": route, "parameters": merged, "overridden": fields},
                     ensure_ascii=False), file=sys.stderr)
    return forwarded


def iso_day(value):
    from datetime import date

    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def stock_format(value):
    import re

    return re.fullmatch(r"[0-9]{6}(?:\.(?:SH|SZ|BJ))?", value, re.IGNORECASE) is not None


def one(parser, *names, **kwargs):
    class One(argparse.Action):
        def __call__(self, parser, namespace, values, option_string=None):
            current = getattr(namespace, self.dest)
            if current is not None and current != values:
                parser.error(f"{option_string} 的重复值冲突")
            setattr(namespace, self.dest, values)

    parser.add_argument(*names, action=One, **kwargs)


def research(route, arguments):
    if not arguments or arguments[0].startswith("-"):
        arguments = ["run", *arguments]
    action, *options = arguments
    check(action in {"plan", "run"}, "研究操作仅支持 plan 或 run，数据交接见 stock-research 别名")
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    guarded = ("--project", "--request", "--mode", "--screen-metadata", "--screen-sha256", "--as-of",
               "--factor-date", "--factor-job", "--factor-sha256", "--attribution-version", "--manifest-sha256")
    for option in guarded:
        one(parser, option)
    for option in ("--context", "--snapshots", "--jobs", "--financing", "--diagnosis-context", "--strategy"):
        parser.add_argument(option, action="append")
    parser.add_argument("--context-stdin", action="store_true")
    parser.add_argument("-h", "--help", action="store_true")
    args, unknown = parser.parse_known_args(options)
    check(not unknown, "发现无法识别的研究参数；请使用完整选项名")
    if args.help or args.project is None or args.request is None:
        return invoke(LEGACY["stock-research"], arguments)

    from research_engine import ANALYSIS_MODES, ResearchError, validate_request
    from research_io import ensure_project_root, read_managed_json

    try:
        project = ensure_project_root(Path(args.project))
        raw = read_managed_json(project, Path(args.request))
    except ResearchError as exc:
        raise EntryError(str(exc)) from exc
    check(isinstance(raw, dict), "研究请求须为 JSON 对象")
    explicit_mode = raw.get("analysis_mode")
    if raw.get("mode") in ANALYSIS_MODES:
        check(explicit_mode in (None, raw["mode"]), "研究请求模式冲突")
        explicit_mode = raw["mode"]
    mode = {"research": "full", "full": "full", "diagnosis": "diagnosis", "profile": "profile"}.get(route)
    if route == "trace":
        mode = args.mode or explicit_mode or "profile"
        check(mode in {"profile", "full"}, "原榜追溯可使用画像或完整研究模式")
    check(args.mode in (None, mode) and explicit_mode in (None, mode),
          "入口、请求或 --mode 指定的分析模式冲突")
    check(bool(args.screen_metadata) == bool(args.screen_sha256), "追溯必须同时提供榜单及其摘要")
    check(route != "trace" or bool(args.screen_metadata), "追溯必须显式提供榜单及其摘要")
    try:
        validate_request(raw, has_screen_trace=bool(args.screen_metadata), mode_override=mode)
    except ResearchError as exc:
        raise EntryError(str(exc)) from exc
    paths_with_conflicts = ("context", "snapshots", "jobs", "financing", "diagnosis_context")
    check(not any(len(set(getattr(args, key) or [])) > 1 for key in paths_with_conflicts),
          "同一种输入传入了不同文件")
    check(not (args.context_stdin and args.diagnosis_context), "诊断上下文文件与 stdin 输入冲突")
    factor_pins = (args.factor_job, args.factor_sha256, args.factor_date)
    if mode == "profile":
        check(not any((*factor_pins, args.strategy, args.attribution_version, args.manifest_sha256,
                       args.diagnosis_context, args.context_stdin)),
              "画像与诊断参数冲突；需要同时研究时请选择完整研究")
    check(not any(factor_pins) or all(factor_pins), "诊断因子任务、摘要与截面日必须一起提供")
    check(bool(args.attribution_version) == bool(args.manifest_sha256), "归因版本与清单摘要必须一起提供")
    if args.factor_date is not None:
        check(iso_day(args.factor_date), "诊断因子日期须为 YYYY-MM-DD")
        check(args.as_of is None or (iso_day(args.as_of) and args.factor_date <= args.as_of),
              "诊断因子日期不能晚于基准日")
    return invoke(LEGACY["stock-research"], [*arguments, "--mode", mode])


def diagnosis(arguments):
    if (arguments and arguments[0] == "plan") or any(
        option.partition("=")[0] == "--request" for option in arguments
    ):
        return research("diagnosis", arguments)
    if arguments and arguments[0] in {"run", "diagnosis"}:
        arguments = arguments[1:]
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    for option in ("--project", "--stock", "--as-of", "--factor-job", "--factor-sha256", "--factor-date",
                   "--attribution-version", "--manifest-sha256"):
        one(parser, option)
    parser.add_argument("--strategy", action="append")
    parser.add_argument("-h", "--help", action="store_true")
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--news-stdin", action="store_true")
    inputs.add_argument("--context-stdin", action="store_true")
    args = parser.parse_args(arguments)
    if not args.help:
        pins = (args.factor_job, args.factor_sha256, args.factor_date)
        check(not any(pins) or all(pins), "诊断因子任务、摘要与截面日必须一起提供")
        check(bool(args.attribution_version) == bool(args.manifest_sha256), "归因版本与清单摘要必须一起提供")
    return invoke(LEGACY["stock-holding-diagnosis"], arguments)


def dispatch(route, arguments):
    if route in LEGACY:
        return invoke(LEGACY[route], arguments)
    if route in {"plan", "run", "save", "receive"}:
        return invoke(LEGACY["stock-research"], [route, *arguments])
    if route in RESEARCH:
        return research(route, arguments)
    if route == "diagnosis":
        return diagnosis(arguments)
    if route in SIMILAR or route == "compare":
        if str(SIMILARITY) not in sys.path:
            sys.path.insert(0, str(SIMILARITY))
        from peer_view import compare, similarity
        return compare(arguments) if route == "compare" else similarity(route, arguments)
    print("用法：entry.py profile|diagnosis|research|trace|daily|history|compare|context [参数]")
    return 0 if route in {"-h", "--help"} else 2


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        return dispatch("--help", [])
    route, *arguments = args
    try:
        if route == "context":
            parser = argparse.ArgumentParser(prog="entry.py context", allow_abbrev=False)
            parser.add_argument("route", choices=sorted(CONTEXT))
            one(parser, "--previous")
            one(parser, "--overrides")
            separator = arguments.index("--") if "--" in arguments else len(arguments)
            options = parser.parse_args(arguments[:separator])
            route = options.route
            arguments = context_arguments(route, snapshot(options.previous), snapshot(options.overrides),
                                          arguments[separator + 1:])
        return dispatch(route, arguments)
    except (OSError, TypeError, ValueError) as error:
        # Unexpected path/parser errors can carry local input values.
        message = str(error) if isinstance(error, EntryError) else "输入、版本、日期或本地数据校验失败"
    except (KeyError, AttributeError):
        message = "输入配置或报告结构不完整"
    exec_status = evaluate_execution_status(
        entry="stock-research",
        operation=route,
        exit_code=2,
        legacy_status="error",
        error_message=message,
        run_id=new_run_id("research"),
    )
    print(
        json.dumps(
            attach_execution_status({"status": "error", "message": message}, exec_status),
            ensure_ascii=False,
            allow_nan=False,
        ),
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    # Sibling modules share the same entry types even when launched as a script.
    sys.modules["entry"] = sys.modules[__name__]
    raise SystemExit(main())
