"""Publish a tested stable version from the live default branch, at most once."""
import json
import os
from pathlib import Path
import re
import subprocess

from package import MARKETS, plugin_version


def output(*args):
    return subprocess.check_output(args, encoding="utf-8").strip()


def release_action(version, tags):
    if "-rc." in version:
        return "candidate"
    current = tuple(map(int, version.split(".")))
    previous = [tuple(map(int, tag[1:].split("."))) for tag in tags
                if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag)]
    if previous and max(previous) > current:
        raise ValueError(f"Refusing to publish older version {version}")
    return "existing" if current in previous else "publish"


def main():
    version = plugin_version()
    tag = f"v{version}"
    sha = os.environ["GITHUB_SHA"]
    if output("git", "rev-parse", "HEAD") != sha:
        raise RuntimeError("Checkout does not match tested commit")
    if output("git", "ls-remote", "origin", "HEAD").split()[0] != sha:
        print("A newer commit is on the default branch. Skipping this run.")
        return
    action = release_action(version, output("git", "tag", "--list", "v*").splitlines())
    if action == "candidate":
        print(f"Skipping pre-release {tag}")
        return
    archives = ["xyquant-marketplace.zip", f"xyquant-{version}.zip"]
    files = [str(Path("dist") / (name + suffix)) for name in archives for suffix in ("", ".sha256")]
    if action == "existing":
        release = json.loads(output("gh", "release", "view", tag, "--json", "isDraft,isPrerelease,assets"))
        names = {asset["name"] for asset in release["assets"]}
        if release["isDraft"] or release["isPrerelease"] or not {Path(f).name for f in files} <= names:
            raise RuntimeError(f"Inspect incomplete release {tag} before retrying")
        if output("git", "diff", "--name-only", f"refs/tags/{tag}", "HEAD", "--",
                  "plugins/xyquant", "package.json", *MARKETS):
            raise RuntimeError(f"{tag} already published. Bump the plugin version for changed files.")
        print(f"Already published {tag}")
        return
    for archive in archives:
        subprocess.run(["sha256sum", "--check", archive + ".sha256"], cwd="dist", check=True)
    notes = (
        f"XYQuant {version} 正式版\n\n"
        f"- Codex、WorkBuddy、Claude Code 请下载 `{archives[0]}`，解压后选择含有 "
        "`.agents/` 和 `plugins/` 的目录添加本地插件市场，再安装 `xyquant`。\n"
        f"- 支持直接导入独立插件的客户端可使用 `{archives[1]}`。\n"
        "- 已通过 Git 添加市场的用户可在客户端刷新市场并更新插件。\n\n"
        f"[本次发布对应的提交](https://github.com/{os.environ['GITHUB_REPOSITORY']}/commit/{sha})"
    )
    subprocess.run(["gh", "release", "create", tag, "--target", sha, "--latest",
                    "--title", f"XYQuant {tag}", "--notes", notes, *files], check=True)


if __name__ == "__main__":
    main()
