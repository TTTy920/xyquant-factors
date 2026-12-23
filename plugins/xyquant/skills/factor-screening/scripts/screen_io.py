"""Verified local sources. No MCP credentials are persisted."""

from datetime import datetime, timedelta, timezone
import hashlib
from io import BytesIO
import json
from pathlib import Path
import sys
import time

from screen_engine import codes, fields, ids, iso_date, label, require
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
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from xyquant_data import data_path
from xyquant_flat import Dataset

MARKER = ".xyquant-screen-scope.json"
INPUTS = ("inputs", "factor-screening")
RESULTS = ("results", "factor-screening")


def today():
    return datetime.now(timezone(timedelta(hours=8))).date()


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "JSON 有重复键")
    return obj


def load_json(raw):
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique)


def read_input(project, path, parts=INPUTS):
    limit = 256 if parts == RESULTS else 8
    return load_json(read_local(data_path(project, parts, path, directory=False), limit * 1024**2))


def save(project, job_id, raw):
    require(0 < len(raw) <= MAX_JOB_BYTES, "任务描述大小无效")
    job = load_json(raw)
    jid, filename, size, digest, grant = download.checked_job(job)
    require(size <= MAX_ARCHIVE_BYTES, "单日文件超过 32 MiB，请按因子拆分或停止，不能自行上传名单")
    require(
        job_id == jid and grant["expires_at"] > time.time(),
        "任务编号或票据时效无效",
    )
    sel = job.get("selection")
    require(
        isinstance(sel, dict) and sel.get("start") == sel.get("end") and isinstance(sel.get("codes"), list),
        "需要明确的同日任务范围",
    )
    day = iso_date(sel.get("start"))
    names = ids(sel.get("factors"))
    pool = codes(sel["codes"]) if sel["codes"] else []
    require(
        day <= today() and len(pool) <= 1000 and (len(names) == 1 or filename.endswith(".zip")),
        "导出超限、未来日期或多因子缺少 ZIP",
    )
    marker = scope(jid, digest, day, names, pool)
    download.save(project, job)
    download.store(download.job_folder(project, jid, False), marker, filename=MARKER)
    return {"status": "ready", "job": jid, "sha256": digest, "bytes": size, "date": day.isoformat()}


def chunks(values, size):
    return [values[i : i + size] for i in range(0, len(values), size)] or [[]]


def plan(names, pool, day):
    return [
        dict(factors=f, codes=c, start=str(day), end=str(day))
        for f in chunks(names, 10)
        for c in chunks(pool, 1000)
    ]


def load_panels(project, jobs, names, pool, day, *, private=False):
    if private:
        require(not pool, "私有自选池不得定向请求代码")
        require(jobs, "缺少同日授权全截面任务。请核对权限与限额，不能改为上传自选名单")
    require(isinstance(jobs, list) and 1 <= len(jobs) <= 400, "请提供 1–400 个已校验任务")
    expected = set(pool) if pool else {None}
    seen = {n: set() for n in names}
    panels = {n: {} for n in names}
    pins, skipped = [], dict.fromkeys(names, 0)
    for item in jobs:
        fields(item, ["job", "sha256"])
        jid, digest = item["job"], item["sha256"]
        require(download.HASH.fullmatch(digest), "任务 SHA-256 格式错误")
        folder = download.job_folder(project, jid, False)
        marker = load_json(read_local(folder / MARKER, MAX_JOB_BYTES))
        subset = ids(marker["factors"])
        requested = codes(marker["codes"]) if marker["codes"] else []
        if private:
            require(
                not requested,
                "自选股默认只接受同日授权全截面 codes=[]。请核对权限和限额，禁止回退上传自选名单",
            )
        keys = set(requested) if requested else {None}
        require(
            marker == scope(jid, digest, day, subset, requested)
            and len(requested) <= 1000
            and keys <= expected
            and all(n in seen and not seen[n] & keys for n in subset),
            "任务范围、日期或哈希不符，或者分片重叠",
        )
        state = load_json(read_local(folder / ".xyquant-state.json", 4096))
        require(
            state.get("status") == "ready" and state.get("job_id") == jid and state.get("sha256") == digest,
            "缓存状态不匹配",
        )
        path = download.state_target(folder, state)
        data = read_local(path, MAX_ARCHIVE_BYTES)
        require(
            len(data) == state["total"] and hashlib.sha256(data).hexdigest() == digest, "缓存文件校验失败"
        )
        if path.suffix == ".parquet":
            require(len(subset) == 1, "多因子必须提供 ZIP")
            n = subset[0]
            parts, bad = {}, {}
            parts[n], bad[n] = panel_rows(BytesIO(data), day, set(requested))
        else:
            parts, bad = read_export(data, subset, day, requested)
        for n in subset:
            seen[n].update(keys)
            panels[n].update(parts[n])
            skipped[n] += bad[n]
        pins.append(marker)
    require(all(v == expected for v in seen.values()), "股票或因子分片不完整")
    return panels, pins, skipped


def industries(project, rule, context, day):
    mode = rule.get("industry", "auto")
    if mode in ("snapshot", "mcp-sw1", "mcp-zx1"):
        snap = context["industry"]
        return snap["labels"], dict(source=snap["source"], date=snap["date"])
    if mode == "off":
        return {}, {"status": "未启用"}
    base = data_path(project, ("inputs", "datasets", "industry-classification"))
    if not (base / "manifest.json").exists():
        return {}, {"status": "无本地行业表"}
    ds = Dataset(project, "industry-classification")
    path, sig = ds.file(verify=True)
    data = read_local(path, 64 * 1024**2)
    require(hashlib.sha256(data).hexdigest() == sig["sha256"], "行业文件变化")
    table = pq.read_table(BytesIO(data), columns=["date", "stock_code", "industry"], use_threads=False)
    dates = [str(v)[:10] for v in table["date"].to_pylist()]
    stamp = max((s for s in set(dates) if s <= str(day)), default=None)
    if stamp is None:
        return {}, {**ds.pin(), "status": "无可用历史行业截面"}
    require(ds.start <= stamp <= ds.end and iso_date(stamp) <= day, "行业日期超出清单")
    labels = {}
    for d, k, v in zip(dates, table["stock_code"].to_pylist(), table["industry"].to_pylist()):
        if d == stamp and v:
            require(k not in labels, "行业截面键重复")
            labels[k] = label(v)
    return labels, {**ds.pin(), "date": stamp, "source": "本地月末行业"}
