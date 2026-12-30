"""Verified local I/O for stock-research V1: strict containment, credential-free MCP handoff, SW1 & financing inputs."""

from datetime import datetime, timedelta, timezone
import hashlib
from io import BytesIO
import json
from pathlib import Path
import sys
import time

import pyarrow.parquet as pq

from research_engine import (
    ResearchError,
    check_factor_id,
    check_fields,
    check_int,
    clean_label,
    iso_date,
    is_a_share,
    normalize_code,
    require,
)

SCRIPTS_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SCRIPTS_ROOT / "factor-synthesis/scripts"))
from synthesis_source import (
    MAX_ARCHIVE_BYTES,
    MAX_JOB_BYTES,
    download,
    panel_rows,
    read_export,
    read_local,
    receive_job as receive_job,
    scope,
)
sys.path.pop(0)

sys.path.insert(0, str(SCRIPTS_ROOT.parent))
from xyquant_catalog import managed_file
from xyquant_data import DataPathError, data_path
from xyquant_flat import Dataset
sys.path.pop(0)


RESEARCH_SCOPE_MARKER = ".xyquant-research-scope.json"
SCREEN_SCOPE_MARKER = ".xyquant-screen-scope.json"
DIAGNOSIS_SCOPE_MARKER = ".xyquant-diagnosis-scope.json"
DIAGNOSIS_FOUR_FACTORS = sorted(("ROE_TTM", "EP_TTM", "CloseTrend_240D_Reg", "Amount_20D_Avg"))
INPUTS = ("inputs", "stock-research")
RESULTS = ("results", "stock-research")
SCREEN_RESULTS = ("results", "factor-screening")
SHANGHAI = timezone(timedelta(hours=8))


def shanghai_today():
    return datetime.now(SHANGHAI).date()


def _unique_pairs(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "JSON 存在重复键")
    return obj


def load_json_bytes(raw):
    try:
        return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_pairs)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ResearchError("输入文件不是有效的 UTF-8 JSON") from exc


def ensure_project_root(project):
    require(
        isinstance(project, Path)
        and project.is_absolute()
        and project.is_dir()
        and ".." not in project.parts
        and not str(project).startswith(("\\\\", "//")),
        "请指定已存在本地项目的绝对路径",
    )
    for parent in (*reversed(project.parents), project):
        download.regular(parent, directory=True)
    return project


def read_managed_json(project, path, parts=INPUTS, *, limit_mib=32):
    try:
        checked = data_path(project, parts, path, directory=False)
    except DataPathError as exc:
        raise ResearchError(str(exc)) from exc
    return load_json_bytes(read_local(checked, limit_mib * 1024**2))


def save_export_job(project, job_id, raw):
    """Save one authorized full-cross-section (codes=[]) same-day MCP factor export from trusted stdin."""
    require(0 < len(raw) <= MAX_JOB_BYTES, "任务描述大小无效")
    job = load_json_bytes(raw)
    jid, filename, size, digest, grant = download.checked_job(job)
    require(size <= MAX_ARCHIVE_BYTES, "单日导出文件超过 32 MiB，请按因子拆分，禁止改为上传私有名单")
    require(job_id == jid, "任务编号不匹配")
    sel = job.get("selection")
    require(
        isinstance(sel, dict) and sel.get("start") == sel.get("end") and isinstance(sel.get("codes"), list),
        "需要明确的同日导出任务范围",
    )
    day = iso_date(sel.get("start"))
    require(day <= shanghai_today(), "导出日期不能晚于上海时间的今天")
    require(sel["codes"] == [], "stock-research 默认不上传私有名单，只接受无代码筛选（codes=[]）的同日授权全截面")
    raw_factors = sel.get("factors")
    require(isinstance(raw_factors, list) and 1 <= len(raw_factors) <= 10, "单次导出需包含 1–10 个因子")
    names = sorted(check_factor_id(name) for name in raw_factors)
    require(len({n.casefold() for n in names}) == len(names), "导出因子大小写冲突或重复")
    require(len(names) == 1 or filename.endswith(".zip"), "多因子导出须为 ZIP 文件")

    marker = scope(jid, digest, day, names, [])
    if grant["expires_at"] <= time.time():
        download.fail("grant_expired", "请为同一任务重新取得下载凭据。")
    download.save(project, job)
    download.store(download.job_folder(project, jid, False), marker, filename=RESEARCH_SCOPE_MARKER)
    return {"status": "ready", "job": jid, "sha256": digest, "bytes": size, "date": day.isoformat(), "factors": names}


def plan_requests(factor_ids, target_code, day, *, analysis_mode="profile", strategies=None):
    """Build credential-free MCP export & market observation requests (factor cross-sections always codes=[])."""
    chunks = [factor_ids[i : i + 10] for i in range(0, len(factor_ids), 10)]
    factor_exports = [
        {"factors": chunk, "codes": [], "start": str(day), "end": str(day)}
        for chunk in chunks
    ]
    plan = {"factor_exports": factor_exports}
    if analysis_mode in ("profile", "full"):
        financing_start = str(day - timedelta(days=7))
        plan["industry_snapshot"] = {
            "tool": "query_index_allocation_data",
            "datasets": ["catalog", "industry_dates", "industry"],
            "field": "sw1",
            "codes": [],
            "date_rule": f"不晚于研究日 {day} 的最新可得日期",
        }
        plan["stock_financing"] = {
            "tool": "query_market_observation",
            "dataset": "stock_financing",
            "metric": "balance_yuan",
            "codes": [target_code],
            "start": financing_start,
            "end": str(day),
        }
    if analysis_mode in ("diagnosis", "full"):
        plan["holdings"] = {
            "optional": True,
            "tool": "query_stock_data",
            "datasets": ["catalog", "attribution_bundle"],
            "strategies": list(strategies or ("300增强", "xgb500增强", "xgb1000增强", "xgb2000增强")),
            "codes": [],
            "note": "归因持仓包约百余 MB，仅在 diagnosis/full 模式按需复用或下载；缺失时按状态机优雅降级。",
        }
        plan["news"] = {
            "optional": True,
            "stock": target_code,
            "recent_window": [str(day - timedelta(days=6)), str(day)],
            "ongoing_window": [str(day - timedelta(days=29)), str(day - timedelta(days=7))],
            "note": "由宿主联网核验公司官方公告与权威财经媒体原文，无联网时显式传 status=unavailable。",
        }
    return plan


def _read_scope_marker(folder):
    for name in (RESEARCH_SCOPE_MARKER, SCREEN_SCOPE_MARKER, DIAGNOSIS_SCOPE_MARKER):
        candidate = folder / name
        if candidate.exists():
            return load_json_bytes(read_local(candidate, MAX_JOB_BYTES)), name
    if (folder / ".xyquant-state.json").exists():
        raise ResearchError(
            "本地缓存存在但缺少已核验的同日无代码筛选范围标记（多日或固定名单下载缓存不可直接复用于个股研究全截面，请先通过 research.py save 或 receive 落盘）"
        )
    raise ResearchError("缓存目录缺少已核验的范围标记（请先通过 research.py save 或 receive 落盘）")


def load_factor_panels(project, jobs, requested_ids, day, *, allow_partial=True):
    """Load verified same-day full-cross-section (codes=[]) factor exports. Never accept tampered or targeted caches."""
    if jobs is None:
        return {}, [], {}
    require(isinstance(jobs, list) and len(jobs) <= 100, "jobs.json 须为不超过 100 条任务的数组")
    requested_set = set(requested_ids)
    panels = {}
    non_a = {}
    pins = []
    seen_factors = set()

    for item in jobs:
        check_fields(item, ["job", "sha256"], [], "因子导出任务引用")
        jid, digest = item["job"], item["sha256"]
        download.check_id(jid)
        require(bool(download.HASH.fullmatch(digest)), "任务 SHA-256 格式无效")
        folder = download.job_folder(project, jid, False)
        marker, marker_name = _read_scope_marker(folder)
        if marker_name == DIAGNOSIS_SCOPE_MARKER:
            require(
                marker == {"job_id": jid, "sha256": digest, "date": day.isoformat(), "scope": "authorized_no_code_filter"},
                "诊断因子范围标记与研究日、任务或 SHA-256 不一致",
            )
            subset = list(DIAGNOSIS_FOUR_FACTORS)
            norm_marker = scope(jid, digest, day, subset, [])
        else:
            subset = marker.get("factors")
            require(isinstance(subset, list) and 1 <= len(subset) <= 10, "任务范围因子列表无效")
            subset = sorted(check_factor_id(n) for n in subset)
            require(marker.get("codes") == [], "stock-research 拒绝定向代码任务，仅接受 codes=[] 同日授权全截面")
            require(marker == scope(jid, digest, day, subset, []), "任务范围标记与研究日、因子或 SHA-256 不一致")
            norm_marker = marker

        state = load_json_bytes(read_local(folder / ".xyquant-state.json", 4096))
        require(
            state.get("status") == "ready" and state.get("job_id") == jid and state.get("sha256") == digest,
            "因子缓存状态未就绪或摘要不匹配",
        )
        path = download.state_target(folder, state)
        data = read_local(path, MAX_ARCHIVE_BYTES)
        require(
            len(data) == state["total"] and hashlib.sha256(data).hexdigest() == digest,
            "因子缓存文件字节数或 SHA-256 校验失败",
        )
        needed = [name for name in subset if name in requested_set]
        if not needed:
            continue
        for name in needed:
            require(name not in seen_factors, f"多个任务重复包含同一因子：{name}")
            seen_factors.add(name)

        if path.suffix == ".parquet":
            require(len(subset) == 1, "多因子任务必须为 ZIP 格式")
            fname = subset[0]
            part, skipped = panel_rows(BytesIO(data), day, set())
            panels[fname] = part
            non_a[fname] = skipped
        else:
            parts, skipped = read_export(data, subset, day, [])
            for name in needed:
                panels[name] = parts[name]
                non_a[name] = skipped[name]

        pins.append({**norm_marker, "marker": marker_name})

    if not allow_partial:
        missing = [n for n in requested_ids if n not in panels]
        require(not missing, "缺少已校验的同日因子导出：" + "、".join(missing))
    return panels, pins, non_a


def _collect_mcp_pages(pages, dataset, version, **filters):
    require(isinstance(pages, list) and 1 <= len(pages) <= 10000, f"MCP {dataset} 分页为空或超限")
    rows = []
    for i, page in enumerate(pages):
        require(isinstance(page, dict), f"MCP {dataset} 分页项须为对象")
        query = page.get("query")
        total = page.get("total_rows")
        limit = page.get("limit")
        batch = page.get("rows")
        require(
            page.get("dataset") == dataset
            and page.get("data_version") == version
            and page.get("delivery") == "inline"
            and page.get("operation") == "public_data_query"
            and isinstance(batch, list)
            and check_int(limit, 1, 200)
            and check_int(total, 0, 10000)
            and total == pages[0]["total_rows"]
            and limit == pages[0]["limit"]
            and page.get("offset") == len(rows)
            and page.get("returned_rows") == len(batch) <= limit
            and query == dict(dataset=dataset, data_version=version, offset=len(rows), limit=limit, **filters),
            f"MCP {dataset} 分页版本、筛选范围、偏移或行数不一致，请重新读取完整分页",
        )
        for row in batch:
            if "date" in filters:
                require(row.get("date") == filters["date"], "行业快照行日期与所选快照日不符")
        rows.extend(batch)
        if i + 1 == len(pages):
            require(len(rows) == total and page.get("next_offset") is None, f"MCP {dataset} 分页未收齐")
        else:
            require(bool(batch) and page.get("next_offset") == len(rows) < total, f"MCP {dataset} 分页中断")
    return rows


def load_mcp_sw1_snapshot(pages_bundle, research_day):
    """Consume credential-free inline query_index_allocation_data pages for SW1 industry (codes omitted)."""
    check_fields(
        pages_bundle,
        ["industry_dates", "industry"],
        ["indices", "index_dates", "constituents"],
        "MCP 行业快照",
    )
    require(isinstance(pages_bundle["industry_dates"], list) and pages_bundle["industry_dates"], "缺少 industry_dates 分页")
    version = clean_label(pages_bundle["industry_dates"][0].get("data_version"), "MCP 行业版本")

    date_rows = _collect_mcp_pages(pages_bundle["industry_dates"], "industry_dates", version)
    all_dates = [iso_date(row["date"]) for row in date_rows]
    require(len(set(all_dates)) == len(all_dates), "industry_dates 包含重复日期")
    eligible = [d for d in all_dates if d <= research_day]
    require(bool(eligible), f"找不到不晚于研究日 {research_day} 的申万一级行业快照日期")
    stamp = str(max(eligible))

    first_query = pages_bundle["industry"][0].get("query", {})
    raw_codes = first_query.get("codes")
    options = {}
    if raw_codes == []:
        options["codes"] = []
    elif raw_codes is not None:
        raise ResearchError("stock-research 默认不上传私有名单，MCP 申万一级行业分页必须省略 codes 或使用 codes=[]")

    ind_rows = _collect_mcp_pages(pages_bundle["industry"], "industry", version, date=stamp, **options)
    require(bool(ind_rows), "MCP 申万一级行业快照为空，拒绝静默降级")
    labels = {}
    discovered_securities = []
    seen = set()
    for row in ind_rows:
        require(isinstance(row, dict) and "sw1" in row, "MCP 行业分页缺少必需的 sw1（申万一级）字段，拒绝静默降级为行业未知")
        code = normalize_code(row.get("wind_code") or row.get("stock_code") or row.get("code"))
        if not is_a_share(code):
            continue
        require(code not in seen, f"MCP 行业快照包含重复股票代码：{code}")
        seen.add(code)
        sw1 = row.get("sw1")
        if sw1 not in (None, "", "0", 0):
            labels[code] = clean_label(str(sw1), "申万一级行业")
        sec_name = row.get("stock_name") or row.get("sec_name") or row.get("name")
        if isinstance(sec_name, str) and sec_name.strip():
            discovered_securities.append({
                "code": code,
                "name": " ".join(sec_name.strip().split()),
                "source": f"XYQuant MCP {version}",
            })

    if "constituents" in pages_bundle and pages_bundle["constituents"]:
        first_c = pages_bundle["constituents"][0]
        c_query = first_c.get("query", {})
        c_rows = _collect_mcp_pages(
            pages_bundle["constituents"],
            "constituents",
            version,
            date=c_query.get("date"),
            index_code=c_query.get("index_code"),
        )
        require(iso_date(c_query.get("date")) <= research_day, "快照中 constituents 日期晚于研究日")
        seen_sec = {item["code"] for item in discovered_securities}
        for row in c_rows:
            code = normalize_code(row.get("wind_code") or row.get("stock_code"))
            sec_name = row.get("sec_name") or row.get("stock_name") or row.get("name")
            if is_a_share(code) and isinstance(sec_name, str) and sec_name.strip() and code not in seen_sec:
                discovered_securities.append({
                    "code": code,
                    "name": " ".join(sec_name.strip().split()),
                    "source": f"XYQuant MCP {version} ({c_query.get('index_code')})",
                })
                seen_sec.add(code)

    meta = {
        "mode": "mcp-sw1",
        "classification": "申万一级",
        "source": "XYQuant MCP 申万一级",
        "date": stamp,
        "mcp_version": version,
        "total_a_share_rows": len(seen),
        "labeled_a_share_count": len(labels),
    }
    return labels, meta, discovered_securities


def load_industry_labels(project, mode, context, snapshots_bundle, research_day):
    """Resolve industry labels strictly according to configured source mode (never silent fallback or scheme mislabeling)."""
    if mode == "off":
        require(snapshots_bundle is None and "industry" not in context, "industry=off 时不应传入行业快照")
        return {}, {"mode": "off", "classification": "未启用", "source": "未启用", "date": None}, []

    if mode == "mcp-sw1":
        require(snapshots_bundle is not None, "industry=mcp-sw1 需要通过 --snapshots 提供 query_index_allocation_data 行业分页")
        require("industry" not in context, "industry=mcp-sw1 不与 context.industry 混用")
        return load_mcp_sw1_snapshot(snapshots_bundle, research_day)

    if mode == "snapshot":
        require(snapshots_bundle is None, "industry=snapshot 时请勿同时传 --snapshots")
        snap = context.get("industry")
        require(isinstance(snap, dict), "industry=snapshot 需要在 context.industry 中提供带日期的行业标签")
        check_fields(snap, ["source", "date", "labels"], ["classification"], "行业快照")
        stamp = iso_date(snap["date"])
        require(stamp <= research_day, f"行业快照日期 {stamp} 晚于研究日 {research_day}")
        require(isinstance(snap["labels"], dict), "context.industry.labels 须为代码到行业的映射")
        labels = {}
        for raw_code, raw_label in snap["labels"].items():
            code = normalize_code(raw_code)
            require(code == raw_code and is_a_share(code), f"行业快照键须为规范 A 股代码：{raw_code}")
            if raw_label not in (None, "", "0", 0):
                labels[code] = clean_label(str(raw_label), "行业标签")
        scheme = clean_label(snap["classification"], "行业分类体系") if snap.get("classification") else "申万一级"
        return labels, {
            "mode": "snapshot",
            "classification": scheme,
            "source": clean_label(snap["source"], "行业快照来源"),
            "date": str(stamp),
            "labeled_a_share_count": len(labels),
        }, []

    # Explicit local dataset mode
    require(snapshots_bundle is None and "industry" not in context, "industry=local 不与 MCP/context 行业快照混用")
    ds = Dataset(project, "industry-classification")
    manifest_path = managed_file(project, (*ds.parts, "manifest.json"))
    manifest_text = read_local(manifest_path, 4 * 1024**2).decode("utf-8-sig", errors="replace")
    if "中信" in manifest_text:
        local_scheme = "中信一级"
        local_source = "本地月末行业（中信一级，非申万）"
    elif "申万" in manifest_text:
        local_scheme = "申万一级"
        local_source = "本地月末行业（申万一级）"
    else:
        local_scheme = "本地行业分类"
        local_source = "本地月末行业（显式指定，非申万）"
    path, sig = ds.file(verify=True)
    data = read_local(path, 64 * 1024**2)
    require(hashlib.sha256(data).hexdigest() == sig["sha256"], "本地行业文件 SHA-256 校验失败")
    table = pq.read_table(BytesIO(data), columns=["date", "stock_code", "industry"], use_threads=False)
    dates = [str(v)[:10] for v in table["date"].to_pylist()]
    stamp = max((s for s in set(dates) if s <= str(research_day)), default=None)
    require(stamp is not None, f"本地行业表无不晚于 {research_day} 的截面")
    require(ds.start <= stamp <= ds.end and iso_date(stamp) <= research_day, "本地行业日期超出清单覆盖范围")
    labels = {}
    for d, k, v in zip(dates, table["stock_code"].to_pylist(), table["industry"].to_pylist()):
        if d == stamp and v:
            code = normalize_code(k)
            if is_a_share(code):
                require(code not in labels, "本地行业截面键重复")
                labels[code] = clean_label(str(v), "行业标签")
    return labels, {
        **ds.pin(),
        "mode": "local",
        "classification": local_scheme,
        "source": local_source,
        "date": stamp,
        "labeled_a_share_count": len(labels),
    }, []
