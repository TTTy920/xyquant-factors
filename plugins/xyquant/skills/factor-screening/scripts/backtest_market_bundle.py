"""Save an authorized RankIC market bundle and install its checked flat datasets."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import time
import urllib.request  # Keep the RC13 transport hook available to isolated hosts.
from zipfile import BadZipFile, ZipFile

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from screen_io import download
from screen_engine import SynthesisError, require
from mcp_receive import MAX_JOB_BYTES, receive_job
from xyquant_data import DataPathError, data_path
from xyquant_catalog import CatalogError
import xyquant_resume as resume
from xyquant_dataset_download import RECEIPT, manifest_value, valid_expiry, verify_source
from xyquant_flat import Dataset, SPECS

DATASETS = {"adjusted-prices", "trading-calendar", "listed-history"}
LIMIT = 1024**3
RETRY = "保留任务编号，从同一就绪任务重新获取下载授权，再运行 save 或 receive。"


def transfer(raw_job, target, job_id, *, cache=None):
    require(raw_job["id"] == job_id, "任务编号不匹配")
    cache = target.parent if cache is None else cache
    key = resume.checkpoint_key(raw_job, "rankic")
    with download.file_lock(cache / ".xyquant-bundle.lock", deadline=time.time() + 30):
        active, superseded = resume.stage_folder(cache, key)
        try:
            part = resume.fetch(raw_job, download.ORIGIN, download.RefuseRedirect, active, "rankic")
            os.rename(part, target)
        finally:
            resume.cleanup_stage(active, cache)
    return superseded


def install(bundle, output, job):
    manifest_sha = job["manifest_sha256"]
    with ZipFile(bundle) as archive:
        members = archive.infolist()
        names = [m.filename for m in members]
        require(len(names) == len(set(names)) and sum(f.file_size for f in members) <= LIMIT and
                all(not stat.S_ISLNK(f.external_attr >> 16) for f in members), "市场包成员重复、超限或包含链接")
        manifests = [m for m in members if m.filename.endswith(".json") and m.file_size <= 1024**2 and
                     hashlib.sha256(archive.read(m)).hexdigest() == manifest_sha]
        require(len(manifests) == 1, "市场包总清单缺失或 SHA-256 不符")
        manifest = manifest_value(archive.read(manifests[0]), manifest_sha, job=job)
        receipt = json.dumps({"manifest": manifest, "manifest_sha256": manifest_sha,
                              "job_expires_at": job["expires_at"]},
                             ensure_ascii=False, allow_nan=False)
        for dataset in sorted(DATASETS):
            folder = output / "xyquant-data" / "inputs" / "datasets" / dataset
            folder.mkdir(parents=True)
            for filename in ("manifest.json", SPECS[dataset][1]):
                suffix = f"{dataset}/{filename}"
                hits = [name for name in names if name == suffix or name.endswith("/" + suffix)]
                require(len(hits) == 1, f"市场包缺少或重复 {suffix}")
                with archive.open(hits[0]) as stream, (folder / filename).open("xb") as sink:
                    shutil.copyfileobj(stream, sink)
            (folder / RECEIPT).write_text(receipt, encoding="utf-8")
            (folder / RECEIPT).chmod(0o600)
            Dataset(output, dataset).file(verify=True)


def save(project, raw, requested_job=None):
    try:
        require(0 < len(raw) <= MAX_JOB_BYTES, "任务描述长度无效")
        job = json.loads(raw)
        jid = download.check_id(job["id"])
        require(requested_job in (None, jid) and job["status"] == "ready" and
                isinstance(job["data_version"], str) and bool(job["data_version"]) and
                job["tool"] == "query_rankic_data" and set(job["dataset_ids"]) == DATASETS and
                valid_expiry(job.get("expires_at")) and type(job["bytes"]) is int and 0 < job["bytes"] <= LIMIT and
                all(download.HASH.fullmatch(job[k]) for k in ("sha256", "manifest_sha256")),
                "需要三数据集的 RankIC 市场包就绪任务")
        resume.validate(job, download.ORIGIN)
        folder = data_path(project, ("mcp-cache", "backtest-market", jid), create=True)
        output = folder / "market-project"
        with download.file_lock(folder / ".xyquant.lock", deadline=time.time() + 30):
            provenance = dict(tool=job["tool"], job=jid, version=job["data_version"],
                              bytes=job["bytes"], sha256=job["sha256"], manifest_sha256=job["manifest_sha256"])
            if output.exists():
                download.regular(output, directory=True)
                evidence = output / "market-receipt.json"
                require(download.regular(evidence) and json.loads(evidence.read_bytes()) == provenance,
                        "已有市场缓存来自不同任务或版本")
                for name in DATASETS:
                    require(verify_source(output, name)['snapshot_id'] == job['snapshot_id'], "市场包快照已变化")
                    Dataset(output, name).file(verify=True)
            else:
                with tempfile.TemporaryDirectory(prefix="xyq-", dir=project) as directory:
                    work = Path(directory)
                    bundle = work / "market.zip"
                    superseded = transfer(job, bundle, jid, cache=folder.parent)
                    stage = work / "market"
                    install(bundle, stage, job)
                    (stage / "market-receipt.json").write_text(json.dumps(provenance), encoding="utf-8")
                    os.rename(stage, output)
                if superseded:
                    with download.file_lock(folder.parent / ".xyquant-bundle.lock", deadline=time.time() + 30):
                        resume.drop_superseded(folder.parent, superseded)
        return dict(status="ready", market_project=str(output), **provenance)
    except resume.BundleError as exc:
        return dict(status="failed", code=exc.code, message=str(exc))
    except download.DownloadError as exc:
        code = exc.code if exc.code == "busy" else "market_bundle_invalid"
        return dict(status="failed", code=code, message=str(exc), retry=RETRY)
    except (KeyError, TypeError, ValueError, OSError, BadZipFile, SynthesisError, CatalogError,
            DataPathError) as exc:
        reason = str(exc) if isinstance(exc, (SynthesisError, CatalogError, DataPathError, download.DownloadError)) else type(exc).__name__
        return dict(status="failed", code="market_bundle_invalid", message=reason, retry=RETRY)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("save", "receive"))
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--job")
    parser.add_argument("--wait-seconds", type=int, default=120, choices=range(15, 241), metavar="15..240")
    args = parser.parse_args()
    if not args.project.is_absolute() or not args.project.is_dir():
        parser.error("Use an existing absolute project directory")
    if args.action == "receive":
        download.check_id(args.job)
        result = receive_job(args.job, args.wait_seconds, lambda raw: save(args.project, raw, args.job))
    else:
        result = save(args.project, sys.stdin.buffer.read(MAX_JOB_BYTES + 1), args.job)
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result["status"] == "ready" else 2


if __name__ == "__main__":
    raise SystemExit(main())
