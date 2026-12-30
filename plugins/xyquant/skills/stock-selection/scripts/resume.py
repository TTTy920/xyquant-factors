"""Apply business parameters from one explicitly named prior operation."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import tempfile

from entry import ALIASES, arguments, checked_path, invoke, read_object
from shared.entry_context import resolve_context


SCHEMA = "stock-selection-context-v1"
CHANGE = frozenset("start end as_of mode lookback_start rules".split())
SCORING = frozenset("score conditions top minimum".split())
BACKTEST = frozenset("start end frequency every_n delay price capital buy_bps sell_bps ties recent signal_cutoff".split())
ALLOWED = {
    "score": frozenset("date factor direction weight weighting override_direction min_stocks min_ic_periods plan_weights".split()),
    "change": CHANGE,
    "combine": CHANGE | SCORING,
    "backtest": BACKTEST,
    "selection-to-strategy": frozenset("start end top frequency delay ties capital buy_bps sell_bps minimum scoring_mode".split()),
}
CONFIG_ROUTES = {"change", "combine", "backtest"}
LIST_FLAGS = {"factor", "direction", "weight", "override_direction"}
RECORD_FIELDS = {
    "rules": ({"id", "factor", "window", "periods", "metric", "op", "value"}, set()),
    "score": ({"id", "direction"}, {"weight", "override"}),
    "conditions": ({"id", "kind", "op", "value"}, {"unit"}),
}
ECHO_VALUES = {"date", "start", "end", "as_of", "lookback_start", "mode", "frequency", "delay", "top",
               "min_stocks", "minimum", "capital", "buy_bps", "sell_bps", "plan_weights"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_values(values, *, explicit):
    safe = {}
    for key, value in values.items():
        if key in RECORD_FIELDS and value is not None:
            required, optional = RECORD_FIELDS[key]
            require(isinstance(value, list) and all(isinstance(r, dict) for r in value), "规则参数须为对象数组")
            if explicit:
                require(all(r.keys() <= required | optional for r in value), "规则含未知字段、路径、私有名单或权限字段")
            value = [{k: v for k, v in r.items() if k in required or k in optional} for r in value]
            require(all(required <= r.keys() and all(type(v) in (str, int, float) for v in r.values()) for r in value),
                    "规则缺字段或含非标量业务参数")
        elif key in LIST_FLAGS and value is not None:
            require(isinstance(value, list) and all(type(v) is str for v in value), "重复参数必须为字符串数组")
        else:
            require(type(value) in (str, bool, int, float, type(None)), "业务参数须为标量")
            if key == "plan_weights":
                require(type(value) in (bool, type(None)), "plan_weights 须为布尔值或 null")
        safe[key] = value
    return safe


def single(args, name, default=None):
    matches = arguments(args, name)
    require(len(matches) <= 1 and all(v for _, v in matches), "选项重复或缺值")
    return matches[0][1] if matches else default


def echo(effective, inherited, overridden, cli_keys=()):
    values = {k: v for k, v in effective.items() if k in ECHO_VALUES
              and (type(v) is not str or re.fullmatch(r"(?:\d{4}-\d{2}-\d{2}|daily|snapshot|weekly|biweekly|monthly|quarterly|every_n)", v))}
    print(json.dumps({"entry_context": {"inherited": sorted(inherited), "overridden": sorted(overridden),
                                       "explicit_cli": sorted(cli_keys), "effective_values": values}},
                     ensure_ascii=True), file=sys.stderr, flush=True)


def resume(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--previous", required=True)
    parser.add_argument("--overrides")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    require(bool(command), "续跑须显式指定本次操作及输入参数")
    route = ALIASES.get(command[0], command[0])
    allowed = ALLOWED.get(route)
    require(allowed is not None, "该操作请直接指定本次配置或使用原重放命令")
    previous = read_object(args.previous)
    require(previous.get("schema") == SCHEMA and previous.get("route") == route
            and isinstance(previous.get("parameters"), dict), "前次任务版本或操作不匹配")
    overrides = read_object(args.overrides) if args.overrides else {}
    require(overrides.keys() <= allowed, "显式覆盖含未知、权限、票据或私有名单字段")
    prior = validate_values({k: v for k, v in previous["parameters"].items() if k in allowed}, explicit=False)
    explicit = validate_values(overrides, explicit=True)
    effective = resolve_context(prior, explicit, allowed_keys=allowed)
    tail = command[1:]
    if route in CONFIG_ROUTES:
        path = single(tail, "--config")
        require(path is not None, "续跑须重新指定本次配置和证据")
        root = None
        if route == "backtest":
            config_path = checked_path(path)
            scratch = checked_path(tempfile.gettempdir())
        else:
            root = checked_path(single(tail, "--project", "."))
            config_path = checked_path(root / path, root=root)
            out = single(tail, "--out")
            require(out is not None, "续跑须指定新输出")
            working = single(tail, "--scratch")
            scratch = checked_path(root / working if working else (root / out).parent, root=root)
        config_values = {k: v for k, v in effective.items() if route != "combine" or k in CHANGE}
        body = {**read_object(config_path), **config_values}
        with tempfile.TemporaryDirectory(prefix="selection-context-", dir=scratch) as folder:
            replacements = {"--config": body}
            if route == "combine" and SCORING & effective.keys():
                scoring = single(tail, "--scoring")
                require(scoring is not None, "续跑须指定本次打分配置")
                scoring_path = checked_path(root / scoring, root=root)
                replacements["--scoring"] = {**read_object(scoring_path),
                                              **{k: v for k, v in effective.items() if k in SCORING}}
            for flag, payload in replacements.items():
                staged = Path(folder) / (flag[2:] + ".json")
                staged.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False), encoding="utf-8")
                index, _ = arguments(tail, flag)[0]
                width = 1 if tail[index].startswith(flag + "=") else 2
                tail[index:index + width] = [flag, str(staged)]
            echo(effective, effective.keys() - explicit.keys(), explicit.keys())
            return invoke(route, tail)

    additions, cli_keys = [], set()
    for key, value in effective.items():
        flag = "--" + key.replace("_", "-")
        matches = arguments(tail, flag)
        if matches:
            require(key in LIST_FLAGS or len(matches) == 1, "本次标量选项重复")
            cli_keys.add(key)
            continue
        require(not any(flag.startswith(t.split("=", 1)[0]) for t in tail if t.startswith("--") and t != "--"),
                "续跑请使用完整选项名，避免与继承参数冲突")
        if value is None:
            continue
        if key == "plan_weights":
            if value:
                additions.append(flag)
            continue
        require(key in LIST_FLAGS or type(value) is not bool, "该命令参数需要明确的数字或文本")
        for item in value if key in LIST_FLAGS else [value]:
            additions.append(f"{flag}={item}")
    require("--" not in tail, "续跑参数不能另外包含 -- 分隔符")
    echo({k: v for k, v in effective.items() if k not in cli_keys},
         effective.keys() - explicit.keys() - cli_keys, explicit.keys() - cli_keys, cli_keys)
    return invoke(route, [*tail, *additions])
