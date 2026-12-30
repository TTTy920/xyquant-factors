"""Closed rule vocabulary; no Python expressions or remote interpretation."""
from __future__ import annotations

import math
import operator
import re

import numpy as np
import pandas as pd

IDENT = r"[A-Za-z][A-Za-z0-9_]{0,63}"
NUM = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
OPS = {"gt": operator.gt, "ge": operator.ge, "lt": operator.lt, "le": operator.le}
CN = {"大于": "gt", "不低于": "ge", "小于": "lt", "不高于": "le"}


def validate(rule):
    if not isinstance(rule, dict) or len(rule) != 1 or next(iter(rule), None) not in {"all", "any"}:
        raise ValueError("规则必须只含 all 或 any")
    terms = next(iter(rule.values()))
    if not isinstance(terms, list) or not 1 <= len(terms) <= 20:
        raise ValueError("规则必须包含 1–20 个条件")
    for t in terms:
        if (not isinstance(t, dict) or not re.fullmatch(IDENT, str(t.get("factor", "")))
                or t.get("op") not in OPS or type(t.get("value")) not in {int, float}
                or not math.isfinite(t["value"])):
            raise ValueError("因子名、运算符或数值无效")
        kind = t.get("kind")
        keys = {"factor", "kind", "op", "value"}
        if kind in {"delta", "pct_change", "zscore", "rank_delta"}:
            keys.add("lookback")
            if type(t.get("lookback")) is not int or not (2 if kind == "zscore" else 1) <= t["lookback"] <= 250:
                raise ValueError("历史窗口无效")
            if kind == "rank_delta" and not -1 <= t["value"] <= 1:
                raise ValueError("分位变化阈值必须在 [-1,1]")
        elif kind == "percentile":
            if not 0 <= t["value"] <= 1:
                raise ValueError("分位阈值必须在 [0,1]")
        elif kind != "threshold":
            raise ValueError("不支持的条件类型")
        if set(t) != keys:
            raise ValueError("规则中含未支持字段")
    return rule


def parse(text):
    if not isinstance(text, str):
        raise ValueError("自然语言条件必须为文本")
    text = text.strip().removesuffix("。")
    if "且" in text and "或" in text:
        raise ValueError("不可混用 且/或；请确认单一组合规则")
    mode = "any" if "或" in text else "all"
    terms = []
    ops = "|".join(CN)
    for clause in re.split(r"[且或]", text):
        clause = clause.strip()
        if m := re.fullmatch(rf"({IDENT})\s*分位较\s*(\d+)\s*交易日前\s*(上升|下降)\s*至少\s*({NUM})\s*个百分点", clause):
            f, n, direction, v = m.groups()
            v = float(v)
            if v < 0:
                raise ValueError("异动幅度不能为负")
            terms.append(dict(factor=f, kind="rank_delta", lookback=int(n), op="ge" if direction == "上升" else "le",
                              value=v / 100 * (1 if direction == "上升" else -1)))
        elif m := re.fullmatch(rf"({IDENT})\s*较\s*(\d+)\s*交易日前\s*(上升|下降)\s*至少\s*({NUM})\s*(%)?", clause):
            f, n, direction, v, percent = m.groups()
            v = float(v)
            if v < 0:
                raise ValueError("异动幅度不能为负")
            terms.append(dict(factor=f, kind="pct_change" if percent else "delta", lookback=int(n),
                              op="ge" if direction == "上升" else "le",
                              value=v / (100 if percent else 1) * (1 if direction == "上升" else -1)))
        elif m := re.fullmatch(rf"({IDENT})\s*过去\s*(\d+)\s*交易日\s*Z值\s*({ops})\s*({NUM})", clause):
            f, n, op, v = m.groups()
            terms.append(dict(factor=f, kind="zscore", lookback=int(n), op=CN[op], value=float(v)))
        elif m := re.fullmatch(rf"({IDENT})\s*位于\s*(最高|最低)\s*({NUM})\s*%", clause):
            f, direction, v = m.groups()
            v = float(v) / 100
            if not 0 < v <= 1:
                raise ValueError("百分比必须大于 0、不超过 100")
            terms.append(dict(factor=f, kind="percentile", op="gt" if direction == "最高" and v < 1 else
                              "ge" if direction == "最高" else "le", value=1-v if direction == "最高" else v))
        elif m := re.fullmatch(rf"({IDENT})\s*({ops})\s*({NUM})", clause):
            f, op, v = m.groups()
            terms.append(dict(factor=f, kind="threshold", op=CN[op], value=float(v)))
        else:
            raise ValueError("无法无歧义解析规则；请改用受限句式或 JSON")
    return validate({mode: terms})


def evaluate(rule, panels, pool):
    """Aligned (session × stock) panels. Undefined terms are never converted to false."""
    mode, terms = next(iter(validate(rule).items()))
    known = pool.copy()
    choice = pd.DataFrame(mode == "all", index=pool.index, columns=pool.columns)
    missing = []
    for t in terms:
        x = panels[t["factor"]]
        kind = t["kind"]
        if kind in {"percentile", "rank_delta"}:
            x = x.where(pool).rank(axis=1, method="average", pct=True)
            if kind == "rank_delta":
                x = x - x.shift(t["lookback"])
        elif kind == "delta":
            x = x - x.shift(t["lookback"])
        elif kind == "pct_change":
            prev = x.shift(t["lookback"])
            x = x / prev.where(prev > 0) - 1
        elif kind == "zscore":
            past = x.shift(1).rolling(t["lookback"], min_periods=t["lookback"])
            sd = past.std(ddof=0)
            x = (x - past.mean()) / sd.where(sd > 0)
        finite = np.isfinite(x)
        missing.append((pool & ~finite).sum(axis=1))
        known &= finite
        passes = OPS[t["op"]](x, t["value"])
        choice = (choice & passes) if mode == "all" else (choice | passes)
    return choice & known, known, missing
