"""XYQuant 智能多因子选股。先 plan，安全交接导出任务，再 run 或 replay。"""

import argparse
import csv
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time
from uuid import uuid4

_PLUGIN_ROOT = str(Path(__file__).resolve().parents[3])
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)
from shared.data_preflight import preflight_factor_operation
from shared.execution_status import (
    STATUS_INSUFFICIENT_DATA,
    STATUS_NO_RESULT,
    STATUS_PARTIAL_SUCCESS,
    STATUS_SUCCESS,
    attach_execution_status,
    evaluate_execution_status,
    make_gap,
    new_run_id,
    verify_run_artifacts,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from screen_engine import (
    SynthesisError,
    calculate,
    iso_date,
    require,
    resolve,
    target_day,
    validate,
    private_pool,
)
from screen_snapshots import from_mcp
from screen_io import (
    MARKER,
    MAX_JOB_BYTES,
    RESULTS,
    data_path,
    download,
    industries,
    load_panels,
    plan,
    read_input,
    receive_job,
    save,
    today,
)

VERSION = "screen-v2"


def stable(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(stable(value).encode()).hexdigest()


def describe(count):
    return " / ".join(str(count[k]) for k in ("before", "missing", "failed", "passed"))


def report(meta):
    result, rule = meta["result"], meta["rules"]
    industry = meta["industry"]
    pool = rule["pool"]
    pool_name = {"authorized": "授权 A 股", "custom": "自选股", "index": pool.get("name")}[pool["type"]]
    requested = "最新共同日" if rule["date"] == "latest" else rule["date"]
    lines = [
        "# 多因子选股报告",
        "",
        f"请求 {requested}，选股日 {meta['day']}，相对运行基准日 {meta['as_of']} 滞后 {meta['lag_days']} 个自然日。",
        f"股票池 {pool_name}，共 {result['universe']} 只。授权导出不保证覆盖全部在市 A 股。",
        f"过滤前共同有效 {result['common']} 只，最低要求 {result['minimum']} 只。"
        f"条件通过 {result['filtered']} 只，其中打分缺失 {result['missing_score']} 只，满足条件且数据齐全 {result['eligible']} 只。",
        f"请求前 {result['top']}，确定入选 {len(result['candidates'])} 只，边界待定 {len(result['boundary'])} 只，剩余名额 {result['remaining_slots']}。"
        + (result["reason"] or ("不足所求数量，不补足。" if result["status"] == "partial_success" else "")),
    ]
    if meta.get("legacy_digest"):
        lines.append("本地重放旧版已保存任务，沿用原任务范围，按新版规则重算名次及待定组，未发起新请求。")
    elif private_pool(rule):
        lines.append(
            f"本地自选 {len(pool['codes'])} 只，与同日授权导出交集 {result['universe']} 只。未出现在导出中的代码不计入分母，未上传自选名单。"
        )
    if "mcp_version" in meta["context"]:
        lines.append(f"快照来自 query_index_allocation_data，版本 {meta['context']['mcp_version']}。")
    if "index" in meta["context"]:
        snap = meta["context"]["index"]
        lines.append(
            f"指数快照 {snap['date']}，来源 {snap['source']}，共 {result['universe']} 只，打分因子共同覆盖 {result['common']} 只。需确认期间成份变化。"
        )
    if result["minimum"] < 20:
        lines.append("本次降低了共同样本门槛，小样本的分位和排序可能不稳定。")
    if result["common"] < result["minimum"]:
        lines.append("即使部分股票数据齐全，样本未达到门槛，本次也不打分。")
    lines += [
        "",
        "## 筛选记录",
        "各项计数依次为进入、缺失、未达标、通过。独立从原池起算，逐步按规则顺序取交集。",
        "",
    ]
    for i, row in enumerate(result["conditions"], 1):
        c = row["condition"]
        lines.append(
            f"- {i}. {c['id']} {c.get('unit', '原始分位')} {c['op']} {c['value']}，有效分母 {row['denominator']}。"
            f"独立 {describe(row['independent'])}，逐步 {describe(row['step'])}。"
        )
    lines += ["", "## 打分与候选", "按共同池平均并列秩计算方向分，常量给 50 分。"]
    for n, w in result["weights"].items():
        lines.append(
            f"- {n}，{'大值优先' if result['directions'][n] == 'descending' else '小值优先'}，"
            f"归一权重 {w}，有效 {result['valid'][n]} 只" + ("，常量" if n in result["constants"] else "")
        )
    lines += [
        "",
        "精确同分共享竞争名次，如 1、1、3。股票代码仅决定同分展示顺序。",
        "",
        "|名次|股票|行业|总分|分项（原值 / 方向分 / 加权贡献）|",
        "|---:|---|---|---:|---|",
    ]
    for row in result["candidates"]:
        parts = "；".join(
            f"{n} {x['value']} / {x['points']:.6f} / {x['contribution']:.6f}"
            for n, x in row["contributions"].items()
        )
        lines.append(f"|{row['position']}|{row['code']}|{row['industry']}|{row['score']:.6f}|{parts}|")
    lines += ["", "## 边界同分"]
    if result["boundary"]:
        lines.append(
            f"并列第 {result['boundary'][0]['rank']} 名，共 {len(result['boundary'])} 只待定，剩余名额 {result['remaining_slots']}。"
            "整组不计入确定名单或行业集中度，贡献见 boundary.csv。"
            + "、".join(x["code"] for x in result["boundary"])
        )
    else:
        lines.append("没有跨界同分。")
    lines += [
        "",
        "## 行业集中度与风险",
        f"行业依据 {industry.get('source', industry.get('status', '未知'))} {industry.get('date', '')}。"
        "按入选只数计算，未知单列，历史标签可能滞后。",
    ]
    n = len(result["candidates"])
    if not n:
        lines.append("没有确定入选股票，不计算入选行业占比。")
    if "coverage" in industry and n:
        lines.append(
            f"行业标签覆盖股票池 {industry['coverage']}/{result['universe']} 只，"
            f"入选覆盖 {n - result['concentration'].get('未知', 0)}/{n} 只。"
        )
    for key, count in sorted(result["concentration"].items(), key=lambda pair: (-pair[1], pair[0])):
        lines.append(f"- {key} {count}/{n}（{count / n:.2%}）")
    lines += [
        "",
        "未核实停复牌、ST、涨跌停、流动性、上市状态和实际可交易性。"
        "本结果仅为规则筛选，不代表收益预测或交易指令。",
    ]
    return "\n".join(lines) + "\n"


def safe_cell(v):
    if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
        return "'" + v
    return v


def write_csv(path, rows, result):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        header = ["名次", "代码", "行业", "得分", "打分分母", "边界同分", "入选", "状态", "剩余名额"]
        for name in result["weights"]:
            header.extend([name + "_" + key for key in ("原值", "方向分", "贡献")])
        for i in range(len(result["conditions"])):
            header.extend([f"条件{i + 1}_{key}" for key in ("原值", "原始分位", "有效分母")])
        writer.writerow(header)
        for row in rows:
            line = [
                row["position"],
                row["code"],
                row["industry"],
                row["score"],
                result["common"],
                row["boundary"],
                not row["boundary"],
                "待定" if row["boundary"] else "确定入选",
                result["remaining_slots"],
            ]
            for item in row["contributions"].values():
                line.extend([item["value"], item["points"], item["contribution"]])
            for cond, audit in zip(row["conditions"], result["conditions"]):
                line.extend([cond["value"], cond["percentile"], audit["denominator"]])
            writer.writerow(map(safe_cell, line))


def publish(project, meta):
    root = data_path(project, RESULTS, create=True)
    target = root / str(uuid4())
    tmp = Path(tempfile.mkdtemp(dir=root))
    try:
        for key, obj in [("rules", meta["rules"]), ("metadata", meta)]:
            (tmp / (key + ".json")).write_text(stable(obj) + "\n", encoding="utf-8")
        (tmp / "report.md").write_text(report(meta), encoding="utf-8")
        for name in ("candidates", "boundary"):
            write_csv(tmp / (name + ".csv"), meta["result"][name], meta["result"])
        tmp.rename(target)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp)
    return target


def verify_legacy(meta, frozen):
    """Rebuild the old serialization solely for checking an existing local v1 receipt."""
    result = dict(meta["result"])
    result.pop("remaining_slots")
    items = []
    for i, row in enumerate(result["candidates"] + result["boundary"], 1):
        item = dict(row, position=i)
        item.pop("rank")
        items.append(item)
    result["candidates"] = items[: result["top"]]
    result["boundary"] = [row for row in items if row["boundary"]]
    if result["boundary"]:
        result.update(status="success", reason=None)
    result["concentration"] = {}
    for row in result["candidates"]:
        key = row["industry"]
        result["concentration"][key] = result["concentration"].get(key, 0) + 1
    old = dict(meta, version="screen-v1", result=result)
    require(digest(old) == frozen["sha256"], "旧版输入、任务或结果已变化，拒绝重放")


def execute(project, rule, context, jobs, as_of, frozen=None):
    _, names, day, pool = resolve(rule, context, as_of)
    legacy = frozen is not None and frozen["version"] == "screen-v1"
    migrated = frozen is not None and "legacy_digest" in frozen
    private = private_pool(rule) and not (legacy or migrated)
    for _item in (jobs if isinstance(jobs, list) else []):
        if isinstance(_item, dict) and isinstance(_item.get("job"), str) and isinstance(_item.get("sha256"), str):
            require(download.HASH.fullmatch(_item["sha256"]), "任务 SHA-256 格式错误")
            _folder = download.job_folder(project, _item["job"], False)
            if not download.regular(_folder / MARKER):
                if download.regular(_folder / ".xyquant-state.json"):
                    require(
                        False,
                        "本地缓存存在但缺少同日选股范围标记（.xyquant-screen-scope.json）；"
                        "多日或非同日范围缓存不可直接复用于单日选股，请使用同日范围导出任务",
                    )
                require(False, "未找到该任务的本地缓存")
    panels, pins, non_a = load_panels(project, jobs, names, [] if private else pool, day, private=private)
    if rule["date"] == "latest":
        require(all(panels.values()), "共同日期核查与实际导出不符，存在空截面，请复核可用日")
    labels, industry = industries(project, rule, context, day)
    result = calculate(rule, panels, pool, labels, legacy_scope=legacy or migrated)
    if "mcp_version" in context:
        universe = set(pool) if pool else set().union(*(set(panel) for panel in panels.values()))
        if private:
            universe &= set().union(*(set(panel) for panel in panels.values()))
        industry["coverage"] = len(universe & set(labels))
    meta = dict(
        version=VERSION,
        rules=rule,
        context=context,
        jobs=jobs,
        pins=pins,
        non_a=non_a,
        day=str(day),
        as_of=str(as_of),
        lag_days=(as_of - day).days,
        industry=industry,
        result=result,
    )
    if legacy or migrated:
        old_digest = frozen["sha256"] if legacy else frozen["legacy_digest"]
        verify_legacy(meta, {"sha256": old_digest})
        meta["legacy_digest"] = old_digest
    meta["sha256"] = digest(meta)
    if frozen is not None and not legacy:
        require(meta == frozen, "规则、行业、任务、输入或结果已变化，不能称为原样重放")
    target = publish(project, meta)
    return dict(
        status=result["status"],
        reason=result["reason"],
        day=str(day),
        count=len(result["candidates"]),
        boundary_count=len(result["boundary"]),
        remaining_slots=result["remaining_slots"],
        output=str(target),
        sha256=meta["sha256"],
    )


def run(args):
    project = args.project
    require(
        project.is_absolute() and project.is_dir() and ".." not in project.parts, "请提供已存在项目的绝对路径"
    )
    for parent in (*reversed(project.parents), project):
        download.regular(parent, directory=True)
    if args.action in ("save", "receive"):
        download.check_id(args.job)
        if args.action == "save":
            return save(project, args.job, sys.stdin.buffer.read(MAX_JOB_BYTES + 1))
        return receive_job(args.job, args.wait_seconds, lambda raw: save(project, args.job, raw))
    if args.action == "replay":
        frozen = read_input(project, args.metadata, RESULTS)
        as_of = iso_date(frozen["as_of"])
        original = {key: value for key, value in frozen.items() if key != "sha256"}
        require(
            as_of <= today() and digest(original) == frozen["sha256"] == args.sha256,
            "重放日期或外部固定摘要不符",
        )
        require(frozen["version"] in ("screen-v1", VERSION), "不支持的重放版本")
        return execute(project, frozen["rules"], frozen["context"], frozen["jobs"], as_of, frozen)
    rule = read_input(project, args.rules)
    context = read_input(project, args.context) if args.context else {}
    as_of = today()
    require("mcp_version" not in context, "MCP 版本必须取自快照分页")
    if args.snapshots:
        day = target_day(rule, context, as_of, validate(rule)[1])
        context = from_mcp(rule, context, day, read_input(project, args.snapshots))
    if args.action == "plan":
        _, names, day, pool = resolve(rule, context, as_of)
        remote = [] if private_pool(rule) else pool
        return dict(
            status="planned",
            date=str(day),
            lag_days=(as_of - day).days,
            requests=plan(names, remote, day),
            scope="targeted" if remote else "authorized",
            notice="仅允许授权同日全截面，预览、导出、行业均不得发送自选名单。权限或限额不足请停止。"
            if private_pool(rule)
            else None,
        )
    return execute(project, rule, context, read_input(project, args.jobs), as_of)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("plan", "save", "receive", "run", "replay"):
        p = sub.add_parser(action)
        p.add_argument("--project", required=True, type=Path)
        if action in ("save", "receive"):
            p.add_argument("--job", required=True)
            if action == "receive":
                p.add_argument(
                    "--wait-seconds", type=int, default=120, choices=range(15, 241), metavar="15..240"
                )
        elif action == "replay":
            p.add_argument("--metadata", required=True, type=Path)
            p.add_argument("--sha256", required=True)
        else:
            p.add_argument("--rules", type=Path, required=True)
            p.add_argument("--context", type=Path)
            p.add_argument("--snapshots", type=Path, help="query_index_allocation_data inline JSON pages")
            if action == "run":
                p.add_argument("--jobs", type=Path, required=True)
    parsed = parser.parse_args()
    run_id = new_run_id("screen")
    started_ns = time.time_ns()
    action = parsed.action
    try:
        output = run(parsed)
    except SynthesisError as e:
        output = dict(status="error", message=str(e))
    except download.DownloadError as e:
        output = dict(
            status="error", code=e.code, message=str(e) + " 请检查授权与任务限额，禁止自动改为上传客户名单。"
        )
    except Exception:
        output = dict(
            status="error", message="输入文件、路径、数据格式或缓存不可用，请核对项目目录、清单及任务"
        )
    exit_code = 0 if output["status"] in ("success", "partial_success", "ready", "planned") else 2
    art = None
    require_artifacts = False
    cache_reuse = None
    preflight = None
    gaps = []
    status_override = None
    reason_code = None
    message = None
    if output["status"] in ("success", "partial_success", "no_result") and output.get("output"):
        out_dir = Path(output["output"])
        art = verify_run_artifacts(
            out_dir,
            required_files=("metadata.json", "rules.json", "report.md", "candidates.csv", "boundary.csv"),
            started_at_ns=started_ns,
            project_root=parsed.project,
        )
        require_artifacts = True
        try:
            meta_obj = json.loads((out_dir / "metadata.json").read_text(encoding="utf-8"))
        except Exception:
            meta_obj = {}
        pins = meta_obj.get("pins") or []
        hits = [
            {
                "cache_kind": "factor_export",
                "resource": f"mcp-factor-export:{','.join(p.get('factors') or ())}",
                "fingerprint": p.get("sha256"),
                "data_version": None,
                "scope_verified": True,
                "reused": True,
            }
            for p in pins
            if isinstance(p, dict)
        ]
        covered_factors = sorted({f for p in pins if isinstance(p, dict) for f in (p.get("factors") or ())})
        day_str = output.get("day") or meta_obj.get("day")
        cache_reuse = {
            "schema_version": "xyquant-rc15-cache-v1",
            "decision": "hit" if hits else "bypassed",
            "status": "hit" if hits else "bypassed",
            "reused": bool(hits),
            "hit": bool(hits),
            "verified_sha256": all(bool(h.get("fingerprint")) for h in hits) if hits else False,
            "content_verified": bool(hits),
            "fast_scan_only": False,
            "covered_factors": covered_factors,
            "covered_start": day_str,
            "covered_end": day_str,
            "hits": hits,
            "misses": [],
            "warnings": [],
        }
        if output["status"] == "success":
            status_override = STATUS_SUCCESS
        elif output["status"] == "partial_success":
            status_override = STATUS_PARTIAL_SUCCESS
            reason_code = "partial_candidates"
            message = output.get("reason") or "确定入选少于请求数量或存在边界同分"
        elif output.get("reason") == "共同有效池不足":
            status_override = STATUS_INSUFFICIENT_DATA
            reason_code = "insufficient_common_sample"
            message = "共同有效池不足，未进行打分选股"
            gaps.append(
                make_gap(
                    kind="insufficient_sample",
                    resource="factor-screening:common_pool",
                    message=message,
                    gap_id="screen:insufficient_common_sample",
                )
            )
        else:
            status_override = STATUS_NO_RESULT
            reason_code = "no_selected_rows"
            message = output.get("reason") or "没有同时达标且可打分的股票"
        preflight = preflight_factor_operation(
            "factor-screening",
            project=parsed.project,
            start=day_str,
            end=day_str,
            as_of=meta_obj.get("as_of") or day_str,
            required_factors=covered_factors,
            cache_reuse=cache_reuse,
        )
    elif output["status"] == "error":
        err_msg = str(output.get("message") or "")
        if "范围标记" in err_msg or "范围、日期或哈希不符" in err_msg or "定向请求代码" in err_msg:
            status_override = STATUS_INSUFFICIENT_DATA
            reason_code = "missing_scope"
            message = err_msg
            gaps.append(
                make_gap(
                    kind="missing_scope",
                    resource="factor-screening:mcp_cache",
                    message=err_msg,
                    gap_id="screen:scope_mismatch",
                )
            )
            cache_reuse = {
                "schema_version": "xyquant-rc15-cache-v1",
                "decision": "rejected",
                "reused": False,
                "verified_sha256": False,
                "hits": [],
                "misses": [{
                    "cache_kind": "factor_export",
                    "resource": "mcp-factor-export",
                    "reason": "scope_mismatch",
                    "authorization_required": False,
                }],
                "warnings": [],
            }
            preflight = {
                "schema_version": "xyquant-rc15-preflight-v1",
                "status": STATUS_INSUFFICIENT_DATA,
                "ready": False,
                "authorization_state": "unknown",
                "checked_resources": ["mcp_factor_export"],
                "gaps": gaps,
                "warnings": [],
            }

    exec_status = evaluate_execution_status(
        entry="stock-selection",
        operation=f"screen:{action}",
        exit_code=exit_code,
        status=status_override,
        legacy_status=output.get("status"),
        artifacts=art,
        require_artifacts=require_artifacts,
        preflight=preflight,
        cache_reuse=cache_reuse,
        gaps=gaps,
        error_code=output.get("code"),
        error_message=output.get("message") if output.get("status") == "error" else None,
        reason_code=reason_code,
        message=message,
        run_id=run_id,
    )
    print(json.dumps(attach_execution_status(output, exec_status), ensure_ascii=True, allow_nan=False))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
