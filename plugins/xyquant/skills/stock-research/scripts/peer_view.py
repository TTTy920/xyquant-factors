"""校验相似股路由并按原参考池读取指定同行的对照。"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from functools import wraps
import json
from pathlib import Path

from entry import check, iso_day, one, regular
from shared.data_preflight import preflight_factor_operation
from shared.execution_status import (
    STATUS_NO_RESULT,
    STATUS_SUCCESS,
    attach_execution_status,
    evaluate_execution_status,
    new_run_id,
)
from shared.factor_lab_data import sha256_file
from shared.security_scope import SCOPES, check_upstream, contains
from similarity_inputs import checked_path, code, read_json, records
from similarity_report import AUDIT, DATES, DETAIL
import similarity as engine


def similarity(route, arguments):
    parser = argparse.ArgumentParser(description="使用原相似股引擎与报告。", allow_abbrev=False)
    one(parser, "--project")
    one(parser, "--config", required=True)
    one(parser, "--output", required=True)
    parser.add_argument("--allow-observational", action="store_true")
    parser.add_argument("--private-local", action="store_true")
    selectors = {"expect_date": "start"} if route == "daily" else {
        "expect_start": "start", "expect_end": "end"}
    for name in selectors:
        one(parser, "--" + name.replace("_", "-"))
    args = parser.parse_args(arguments)
    root = regular(Path(args.project or ".").absolute(), directory=True)
    cfg = read_json(checked_path(root, args.config))
    expected_mode = "snapshot" if route == "daily" else "daily"
    check(isinstance(cfg, dict) and cfg.get("mode") == expected_mode, "入口与配置的单日/历史模式冲突")
    for field, bound in selectors.items():
        expected = getattr(args, field)
        check(expected is None or (iso_day(expected) and expected == cfg.get(bound)), "本轮日期与配置日期冲突")
    cutoff = cfg.get("as_of")
    check(isinstance(cutoff, str) and iso_day(cutoff) and cutoff <= datetime.now(
        timezone(timedelta(hours=8))).date().isoformat(), "as_of 不能晚于上海时间今天")
    pool = cfg.get("pool")
    check(isinstance(pool, dict) and (pool.get("kind") == "watchlist") == args.private_local,
          "私有自选池只能显式使用 --private-local，本地结果禁止外发或串接")
    check(args.allow_observational, "仅接受显式 --allow-observational 的观察性重建")
    original = engine.parse_rules

    @wraps(original)
    def strict_rules(data):
        rules = original(data)
        if rules["distance_scale"] == "raw_weights":
            # The old engine's complete mode refers to active dimensions.
            # Canonical entry also rejects missing/disabled configured dimensions.
            rules["min_match_features"] = len(rules["weights"])
        return rules

    forwarded = ["--project", str(root), "--config", args.config, "--output", args.output,
                 "--allow-observational"]
    if args.private_local:
        forwarded.append("--private-local")
    engine.parse_rules = strict_rules
    try:
        return engine.main(forwarded)
    finally:
        engine.parse_rules = original


def compare(arguments):
    parser = argparse.ArgumentParser(description="读取指定同行的原始相似度分数与逐因子明细。", allow_abbrev=False)
    one(parser, "--project")
    one(parser, "--bundle", required=True, help="项目内旧或新相似股结果目录")
    one(parser, "--metadata-sha256", required=True)
    one(parser, "--version", required=True)
    one(parser, "--security-scope", required=True, choices=SCOPES)
    one(parser, "--date", required=True)
    parser.add_argument("--peer", required=True, action="append", help="公开股票代码，可重复指定")
    args = parser.parse_args(arguments)
    root = regular(Path(args.project or ".").absolute(), directory=True)
    check(iso_day(args.date), "比较日期须为 YYYY-MM-DD")
    check(1 <= len(args.peer) <= 30, "每次比较须指定 1 至 30 只股票")
    peers = list(dict.fromkeys(code(value) for value in args.peer))
    metadata_path = checked_path(root, args.bundle + "/metadata.json")
    check(sha256_file(metadata_path) == args.metadata_sha256, "报告 metadata SHA256 不匹配")
    meta = read_json(metadata_path)
    check(isinstance(meta, dict) and meta.get("schema") == "xyquant-candidates-v1"
          and meta.get("schema_version") == 1 and meta.get("source") == "stock-similarity"
          and meta.get("version") == args.version == engine.VERSION,
          "报告来源或版本冲突")
    pool = meta.get("original_pool", {})
    check(meta.get("visibility") == "authorized-use-only" and isinstance(pool, dict)
          and pool.get("private") is False and pool.get("kind") in {"authorized", "index", "peers"},
          "私有报告或权限不明的报告禁止比较与交接")
    signature = meta.get("security_scope")
    check(isinstance(signature, dict) and signature.get("id") == args.security_scope, "报告证券范围冲突")
    check_upstream(meta, args.security_scope, explicit=True)
    axis = meta.get("date_axis")
    check(isinstance(axis, list) and args.date in axis, "比较日期不在已验证报告的观察日轴")
    check(meta["start"] <= args.date <= meta["end"] <= meta["as_of"], "报告日期与截止日冲突")
    check(all(contains(peer, args.security_scope) for peer in peers), "指定同行有证券超出授权证券范围")

    def rows(name, columns):
        path = checked_path(root, args.bundle + "/" + name)
        check(sha256_file(path) == meta["files"][name]["sha256"], "报告成员 SHA256 不匹配")
        return (row for row in records(path, columns) if row["date"] == args.date)

    denominators = list(rows("dates.csv", DATES))
    check(len(denominators) == 1, "原报告日分母缺失或重复")
    view = {peer: {"stock_code": peer, "status": "outside_original_pool", "factors": []} for peer in peers}
    for row in rows("audit.csv", AUDIT):
        peer = row["stock_code"]
        if peer in view:
            check(view[peer]["status"] == "outside_original_pool", "原报告同行记录重复")
            view[peer].update(original=row, status="available" if row["score"] else "unscored")
    for row in rows("features.csv", DETAIL):
        peer = row["stock_code"]
        if peer in view and "original" in view[peer]:
            view[peer]["factors"].append(row)
    # Factor-specific fit_n is authoritative when individual dimensions have missing values.
    diagnostics_path = checked_path(root, args.bundle + "/diagnostics.json")
    check(sha256_file(diagnostics_path) == meta["files"]["diagnostics.json"]["sha256"],
          "报告诊断摘要不匹配")
    daily = [day for day in read_json(diagnostics_path)["dates"] if day["date"] == args.date]
    check(len(daily) == 1, "原报告日诊断缺失或重复")
    peer_rows = list(view.values())
    cache_reuse = {
        "schema_version": "xyquant-rc15-cache-v1",
        "decision": "hit",
        "status": "hit",
        "reused": True,
        "hit": True,
        "verified_sha256": True,
        "content_verified": True,
        "fast_scan_only": False,
        "covered_start": args.date,
        "covered_end": args.date,
        "hits": [{
            "cache_kind": "other",
            "resource": "stock-similarity:bundle",
            "fingerprint": args.metadata_sha256,
            "data_version": args.version,
            "scope_verified": True,
            "reused": True,
        }],
        "misses": [],
        "warnings": [],
    }
    pf = preflight_factor_operation(
        "stock-research",
        project=root,
        start=args.date,
        end=args.date,
        as_of=meta.get("as_of") or args.date,
        cache_reuse=cache_reuse,
    )
    has_available = any(item["status"] == "available" for item in peer_rows)
    exec_status = evaluate_execution_status(
        entry="stock-research",
        operation="compare",
        exit_code=0,
        status=STATUS_SUCCESS if has_available else STATUS_NO_RESULT,
        legacy_status="success",
        preflight=pf,
        cache_reuse=cache_reuse,
        reason_code=None if has_available else "no_available_peers",
        message=None if has_available else "指定同行在原报告当日均无可用相似度得分",
        run_id=new_run_id("compare"),
    )
    payload = {
        "status": "success",
        "date": args.date,
        "target_code": meta["target_code"],
        "security_scope": signature,
        "point_in_time": meta["point_in_time"],
        "original_date_row": denominators[0],
        "original_factor_fit_n": {f: info["fit_n"] for f, info in daily[0]["features"].items()},
        "peers": peer_rows,
    }
    print(json.dumps(attach_execution_status(payload, exec_status), ensure_ascii=False, allow_nan=False))
    return 0
