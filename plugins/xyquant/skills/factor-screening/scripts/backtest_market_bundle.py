"""Save an authorized RankIC market bundle and install its checked flat datasets."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import time
import urllib.error
import urllib.request
from zipfile import BadZipFile, ZipFile

from screen_io import download
from screen_engine import SynthesisError, require
from synthesis_source import MAX_JOB_BYTES, receive_job
from xyquant_data import DataPathError, data_path
from xyquant_catalog import CatalogError
from xyquant_dataset_download import RECEIPT, manifest_value, valid_expiry
from xyquant_flat import Dataset, SPECS

DATASETS = {"adjusted-prices", "trading-calendar", "listed-history"}
LIMIT = 1024**3
RETRY = "保留任务编号，从同一就绪任务重新获取下载授权，再运行 save 或 receive。"


def transfer(raw_job, target, job_id):
    grant = raw_job["download"]
    route = download.ORIGIN + "/factors/api/attribution-data/" + job_id
    require(grant["url"] == route and isinstance(grant["ticket"], str)
            and bool(re.fullmatch(r"[A-Za-z0-9_-]{30,128}", grant["ticket"]))
            and type(grant["expires_at"]) in (int, float) and grant["expires_at"] > time.time(),
            "请从同一个 RankIC 任务获取有效下载授权")
    request = urllib.request.Request(route, headers={"Authorization": "XYQuant-Data " + grant["ticket"],
                                                     "Accept-Encoding": "identity"})
    checksum, received = hashlib.sha256(), 0
    opener = urllib.request.build_opener(download.RefuseRedirect)
    with opener.open(request, timeout=60) as response, target.open("xb") as sink:
        require(response.status == 200, "市场包返回无效响应")
        for block in iter(lambda: response.read(1024**2), b""):
            received += len(block)
            require(received <= raw_job["bytes"], "市场包超过声明字节数")
            checksum.update(block)
            sink.write(block)
    actual = checksum.hexdigest()
    require(received == raw_job["bytes"], f"市场包提前结束，实际 {received} / {raw_job['bytes']} 字节；收到部分的 SHA-256 {actual}")
    require(actual == raw_job["sha256"], f"市场包 SHA-256 不符，实际 {actual}")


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
        receipt = json.dumps({"manifest": manifest, "manifest_sha256": manifest_sha},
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
                job["tool"] == "query_rankic_data" and set(job["dataset_ids"]) == DATASETS and
                valid_expiry(job.get("expires_at")) and type(job["bytes"]) is int and 0 < job["bytes"] <= LIMIT and
                all(download.HASH.fullmatch(job[k]) for k in ("sha256", "manifest_sha256")),
                "需要三数据集的 RankIC 市场包就绪任务")
        folder = data_path(project, ("mcp-cache", "backtest-market", jid), create=True)
        output = folder / "market-project"
        with download.file_lock(folder / ".xyquant.lock"):
            provenance = dict(tool=job["tool"], job=jid, version=job["data_version"],
                              bytes=job["bytes"], sha256=job["sha256"], manifest_sha256=job["manifest_sha256"])
            if output.exists():
                download.regular(output, directory=True)
                evidence = output / "market-receipt.json"
                require(download.regular(evidence) and json.loads(evidence.read_bytes()) == provenance,
                        "已有市场缓存来自不同任务或版本")
                for name in DATASETS:
                    Dataset(output, name).file(verify=True)
            else:
                with tempfile.TemporaryDirectory(prefix="xyq-", dir=project) as directory:
                    work = Path(directory)
                    bundle = work / "market.zip"
                    transfer(job, bundle, jid)
                    stage = work / "market"
                    install(bundle, stage, job)
                    (stage / "market-receipt.json").write_text(json.dumps(provenance), encoding="utf-8")
                    os.rename(stage, output)
        return dict(status="ready", market_project=str(output), **provenance)
    except urllib.error.HTTPError as exc:
        return dict(status="failed", code="http_error", http_status=exc.code, retry=RETRY)
    except (KeyError, TypeError, ValueError, OSError, BadZipFile, SynthesisError, CatalogError,
            DataPathError, download.DownloadError) as exc:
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
