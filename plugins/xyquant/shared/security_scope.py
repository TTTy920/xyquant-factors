"""Shared code-scope convention for the three local candidate producers."""
from __future__ import annotations

from functools import lru_cache
import re

SCOPES = ("ordinary_a", "authorized_a_cdr")
DEFAULT = "authorized_a_cdr"
RULE_VERSION = "cn-a-code-scope-v1"
_A_CODE = re.compile(r"(?:6[0-9]{5}\.SH|(?:00|30)[0-9]{4}\.SZ|(?:43|83|87|88|92)[0-9]{4}\.BJ)")


def resolve_scope(config):
    name = config.get("security_scope", DEFAULT)
    if name not in SCOPES:
        raise ValueError("security_scope 须为 ordinary_a 或 authorized_a_cdr")
    return name


@lru_cache(maxsize=16384)
def contains(code, name):
    return isinstance(code, str) and _A_CODE.fullmatch(code) is not None and not (
        name == "ordinary_a" and code.startswith("689") and code.endswith(".SH")
    )


def check_upstream(meta, name, explicit):
    declared = meta.get("security_scope")
    if declared is None and not explicit:
        return "legacy_undeclared"
    if not isinstance(declared, dict) or declared.get("id") != name or declared.get("rule_version") != RULE_VERSION:
        raise ValueError("上游候选证券范围或规则版本不一致；不能混接，请按同一明确范围重跑")
    return "verified"


def description(name, explicit, excluded):
    return {"id": name, "rule_version": RULE_VERSION, "source": "explicit_config" if explicit else "compatibility_default",
            "code_rule": "沪 6、深 00/30、北 43/83/87/88/92；ordinary_a 额外排除 689*.SH",
            "coverage_limit": "代码前缀约定，非全面证券类型核验；不增加任何未授权数据或修改源指数名单",
            "excluded_rows": excluded}


def filter_frame(frame, name):
    keep = frame["stock_code"].isin({c for c in frame["stock_code"].unique() if contains(c, name)})
    return frame.loc[keep], int((~keep).sum())