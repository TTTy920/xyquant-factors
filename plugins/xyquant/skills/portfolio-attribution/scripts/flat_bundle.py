"""Install one authorized xyquant-flat-data-v1 attribution input without replacing user data."""
import hashlib
import json
import math
import os
import time
from pathlib import Path
import re
import shutil
import stat
import tempfile
from zipfile import ZipFile

from xyquant_resume import BundleError, RENEW
from xyquant_catalog import checksum, measure, require, unique_object, MAX_JSON_BYTES
from xyquant_data import check_kind, data_path
from xyquant_flat import Dataset, SPECS, BASE
from xyquant_dataset_download import RECEIPT, manifest_value

CONTRACT = "xyquant-flat-data-v1"
NAMES = {"trading-calendar", "industry-classification", "attribution-market", "barra-exposures"}


def has_flat_fields(job):
    # Distinguish flat-bundle tasks from legacy public table jobs by trusted
    # task type and bundle contract. A legacy public table job that only adds
    # a non-flat snapshot_id stays on the public path, while any flat_inputs
    # scope or flat contract/snapshot residue must never degrade to legacy.
    rows = job.get("rows")
    datasets = job.get("datasets")
    flat_scope = (datasets == ["flat_inputs"]
                  or datasets == "flat_inputs"
                  or (isinstance(datasets, list) and "flat_inputs" in datasets))
    return (flat_scope
            or bool({"dataset_ids", "bundle_group", "server_contract"} & job.keys())
            or (isinstance(rows, dict) and set(rows) == {"files"})
            or str(job.get("snapshot_id", "")).startswith("flat-")
            or str(job.get("data_version", "")).startswith("flat-")
            or str(job.get("filename", "")).startswith("datasets-")
            or ("manifest_sha256" in job and "datasets" not in job))


def identify(job):
    ids = job.get("dataset_ids")
    require(job.get("tool") == "query_stock_data" and isinstance(ids, list) and len(ids) == 1
            and isinstance(ids[0], str) and ids[0] in NAMES, "需要单个归因基础数据集的授权任务")
    name = ids[0]
    group = name.replace("-", "_")
    require(job.get("datasets") == ["flat_inputs"]
            and job.get("server_contract") == CONTRACT and job.get("bundle_group") == group
            and job.get("filename") == f"datasets-{group}.zip"
            and isinstance(job.get("data_version"), str)
            and re.fullmatch("flat-[0-9a-f]{32}", job["data_version"])
            and isinstance(job.get("snapshot_id"), str)
            and re.fullmatch("flat-cache-[0-9a-f]{32}", job["snapshot_id"]),
            "扁平包任务契约、快照或版本不符")
    rows = job.get("rows")
    require(isinstance(rows, dict) and set(rows) == {"files"} and type(rows["files"]) is int
            and 2 <= rows["files"] <= (2 if SPECS[name][1] else 101), "扁平包文件数无效")
    expiry = job.get("expires_at")
    require(type(expiry) in (int, float) and 0 < expiry < math.inf, "任务期限无效")
    if expiry <= time.time():
        raise BundleError("grant_expired", RENEW)
    checksum(job.get("manifest_sha256"))
    return name


def content_version(group, manifest_sha):
    # Mirror flat_data_snapshot.source() for the v1 content version.
    name = group.replace("_", "-")
    version_fields = {"group": group, "manifests": {name: manifest_sha}}
    encoded = (json.dumps(version_fields, sort_keys=True, separators=(",", ":")) + "\n").encode()
    return "flat-" + hashlib.sha256(encoded).hexdigest()[:32]


def check_existing(project, name, job):
    """Reject provably conflicting local datasets before downloading a new job_id."""
    dest = data_path(project, BASE) / name
    if not check_kind(dest, directory=True):
        return
    manifest = data_path(project, (*BASE, name), dest / "manifest.json", directory=False)
    require(content_version(job["bundle_group"], measure(manifest)["sha256"]) == job["data_version"],
            "已有本地数据集与本次授权清单不同，请在独立项目安装")


def refresh_receipt(project, name, stage, expected):
    # The fully verified staging tree authorizes only these exact bytes.
    # Never rewrite user files or attach a server receipt to an offline dataset.
    dest = data_path(project, (*BASE, name))
    if not check_kind(dest / RECEIPT, directory=False):
        return
    for path in stage.iterdir():
        if path.name == RECEIPT:
            continue
        current = data_path(project, (*BASE, name), dest / path.name, directory=False)
        require(measure(current) == measure(path), "已有本地文件与授权清单不同")
    require(measure(dest / "manifest.json")["sha256"] == expected, "已有清单已变化")
    os.replace(stage / RECEIPT, dest / RECEIPT)


def check_tree(project, name, expected):
    dataset = Dataset(project, name)
    require(dataset.digest == expected, "已有本地数据集与本次授权清单不同，请在独立项目安装")
    for key in dataset.files:
        dataset.file(key, verify=True)
    return dataset


def unpack(source, stage, job, name):
    with ZipFile(source) as z:
        items = z.infolist()
        names = {m.filename for m in items}
        index = "dataset-bundle.json"
        require(index in names and len(items) == len(names) and len(items) <= 1002
                and sum(m.file_size for m in items) <= 2 * 1024**3
                and all(stat.S_IFMT(m.external_attr >> 16) in (0, stat.S_IFREG) and not m.is_dir()
                        and not m.flag_bits & 1 for m in items), "扁平包成员无效")
        require(z.getinfo(index).file_size <= MAX_JSON_BYTES, "总清单过大")
        raw = z.read(index)
        require(hashlib.sha256(raw).hexdigest() == job["manifest_sha256"], "总清单 SHA-256 不符")
        meta = json.loads(raw, object_pairs_hook=unique_object)
        require(isinstance(meta, dict) and meta.get("origin") == "xyquant_server"
                and type(meta.get("schema_version")) is int and meta["schema_version"] == 1
                and meta.get("server_contract") == CONTRACT and meta.get("dataset_ids") == [name]
                and meta.get("bundle_group") == name.replace("-", "_")
                and meta.get("data_version") == job["data_version"]
                and meta.get("snapshot_id") == job["snapshot_id"],
                "总清单来源、版本或数据集不符")
        children, files = meta.get("dataset_manifests"), meta.get("files")
        require(isinstance(children, dict) and set(children) == {name} and isinstance(files, dict)
                and len(files) == job["rows"]["files"] and names == {index, *files}, "扁平包清单与成员不一致")
        expected = checksum(children[name])
        require(job["data_version"] == content_version(job["bundle_group"], expected),
                "扁平包版本与子清单不一致")
        prefix = f"datasets/{name}/"
        directory = data_path(stage, (*BASE, name), create=True)
        single = SPECS[name][1]
        for path, spec in files.items():
            leaf = path.removeprefix(prefix)
            require(path.startswith(prefix) and (leaf == "manifest.json" or
                    (leaf == single if single else re.fullmatch("[0-9]{4}[.]parquet", leaf))),
                    "扁平包文件路径不符合数据集契约")
            require(isinstance(spec, dict) and type(spec.get("bytes")) is int
                    and z.getinfo(path).file_size == spec["bytes"]
                    and (leaf != "manifest.json" or spec["bytes"] <= MAX_JSON_BYTES), "成员长度不符")
            target = directory / leaf
            with z.open(path) as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst, length=1024**2)
            require(measure(target) == spec, "扁平包成员摘要不符")
        manifest_value(raw, job["manifest_sha256"], job=job)
        receipt = directory / RECEIPT
        receipt.write_text(json.dumps({"manifest": meta, "manifest_sha256": job["manifest_sha256"],
                                       "job_expires_at": job["expires_at"]},
                                      ensure_ascii=False, allow_nan=False), encoding="utf-8")
        receipt.chmod(0o600)
        dataset = check_tree(stage, name, expected)
        require(set(files) == {prefix+"manifest.json", *(prefix+k for k in dataset.files)}
                and all(files[prefix+k] == sig for k, sig in dataset.files.items()),
                "总清单与子清单的文件集合或摘要不符")
        return directory, expected


def install(source, project, folder, job, name, publish_zip):
    # Caller holds the per-job and per-dataset locks. Only a fully checked
    # directory can appear at inputs/datasets/<name>. Stage directly under
    # <project>/xyquant-data so same-volume atomic rename stays well below
    # Windows MAX_PATH (260) on deep or Chinese/space project paths.
    stage_root = data_path(project, (), create=True)
    with tempfile.TemporaryDirectory(dir=stage_root, prefix=".f") as tmp:
        stage, expected = unpack(source, Path(tmp), job, name)
        dest = data_path(project, BASE, create=True) / name
        existing = check_kind(dest, directory=True)
        if existing:
            refresh_receipt(project, name, stage, expected)
            check_tree(project, name, expected)
        publish_zip()
        if not existing:
            os.rename(stage, dest)
        dataset = check_tree(project, name, expected)
        return {"status":"ready", "dataset_ids":[name], "data_version":job["data_version"],
                "manifest_sha256":job["manifest_sha256"], "dataset_manifest_sha256":expected,
                "output_dir":str(dest), "files":{k:str(dest/k) for k in ["manifest.json", *dataset.files]}}
