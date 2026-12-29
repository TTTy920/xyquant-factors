"""Fetch only the authorized scoring workbook, reusing the plugin's file checks."""
import argparse
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "fund-portfolio-characteristics" / "scripts"))
from mcp_inputs import manifest, download
from mcp_receive import MAX_JOB_BYTES, receive_job
from xyquant_data import data_path
from xyquant_download import file_lock, matches


def prepare(project, raw, version):
    if len(raw) > MAX_JOB_BYTES:
        raise ValueError("评分文件目录过大。")
    value = json.loads(raw)
    catalog = manifest(value)
    if version is not None and catalog["version"] != version:
        raise ValueError("评分底稿版本已变化，请重新读取目录。")
    item = next(f for f in value["files"] if f["key"] == "workbook")
    folder = data_path(project, ("inputs", "active-equity", "scores"), create=True)
    target = folder / item["name"]
    with file_lock(folder / ".lock"):
        if not matches(target, item["bytes"], item["sha256"]):
            if version is None:
                return {"status": "download_required", "version": catalog["version"]}
            with tempfile.TemporaryDirectory(dir=folder) as temp:
                staged = Path(temp) / target.name
                download(item, version, staged)
                staged.replace(target)
    return {"status": "ready", "workbook": str(target), "version": catalog["version"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--version", help="下载时传入本次 catalog 版本，省略则只检查缓存")
    parser.add_argument("--receive", action="store_true")
    args = parser.parse_args()
    try:
        if args.receive:
            result = receive_job("fund-portfolio-input", 120, lambda raw: prepare(args.project, raw, args.version))
        else:
            result = prepare(args.project, sys.stdin.buffer.read(MAX_JOB_BYTES + 1), args.version)
        print(json.dumps(result))
        return 0 if result["status"] in ("ready", "download_required") else 2
    except Exception as error:
        print(json.dumps({"status": "error", "error": str(error)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
