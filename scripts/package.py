"""Build the portable plugin and local marketplace from tracked files only."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "xyquant"
MARKETS = (".agents/plugins/marketplace.json", ".claude-plugin/marketplace.json",
           ".codebuddy-plugin/marketplace.json")
MARKET_FILES = (*MARKETS, "package.json", "LICENSE", "README.md")


def plugin_version():
    manifest = json.loads((PLUGIN / "plugin.json").read_bytes())
    version = manifest["version"]
    number = r"(?:0|[1-9][0-9]*)"
    if manifest["name"] != "xyquant" or not re.fullmatch(rf"{number}\.{number}\.{number}(?:-rc\.{number})?", version):
        raise ValueError("Expected xyquant with an X.Y.Z or X.Y.Z-rc.N version")
    for path in (ROOT / "package.json", PLUGIN / "package.json",
                 *(PLUGIN / host / "plugin.json" for host in (".codex-plugin", ".codebuddy-plugin", ".claude-plugin"))):
        meta = json.loads(path.read_bytes())
        if (meta["name"], meta["version"]) != ("xyquant", version):
            raise ValueError(f"Inconsistent plugin version or name in {path}")
    for name in MARKETS:
        entry, = json.loads((ROOT / name).read_bytes())["plugins"]
        if entry["name"] != "xyquant" or (name != MARKETS[0] and entry["version"] != version):
            raise ValueError(f"Inconsistent marketplace entry in {name}")
    return version


def build(out, *, marketplace=False):
    version = plugin_version()
    extra = MARKET_FILES if marketplace else ()
    files = subprocess.check_output(["git", "ls-files", "-z", "--", "plugins/xyquant", *extra], cwd=ROOT)
    sources = sorted(ROOT / name.decode("utf-8") for name in files.split(b"\0") if name)
    if PLUGIN / "plugin.json" not in sources or any(ROOT / name not in sources for name in extra):
        raise RuntimeError("Missing tracked plugin or marketplace files")
    out.mkdir(parents=True, exist_ok=True)
    target = out / ("xyquant-marketplace.zip" if marketplace else f"xyquant-{version}.zip")
    with zipfile.ZipFile(target, "w") as archive:
        for path in sources:
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"Expected a regular file: {path.relative_to(ROOT)}")
            name = path.relative_to(ROOT if marketplace else PLUGIN.parent).as_posix()
            record = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            record.create_system = 3
            record.external_attr = 0o100644 << 16
            archive.writestr(record, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
    checksum = hashlib.sha256(target.read_bytes()).hexdigest()
    target.with_suffix(".zip.sha256").write_bytes(f"{checksum}  {target.name}\n".encode("ascii"))
    return target


if __name__ == "__main__":
    print(build(ROOT / "dist"))
    print(build(ROOT / "dist", marketplace=True))
