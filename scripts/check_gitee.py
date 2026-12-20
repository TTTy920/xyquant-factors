"""Compare the two public Git installation URLs without credentials or writes."""
import os
import subprocess
import time

GITHUB = "https://github.com/TTTy920/xyquant-factors.git"
GITEE = "https://gitee.com/xyquant/xyquant.git"


def refs(url):
    data = subprocess.check_output(
        ["git", "-c", "credential.helper=", "ls-remote", "--symref", url, "HEAD", "refs/tags/*"],
        text=True, timeout=30, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    result = {}
    for line in data.splitlines():
        value, name = line.split("\t")
        if value.startswith("ref: "):
            result["branch"] = value[5:]
        else:
            result[name] = value
    if not result.get("branch") or not result.get("HEAD"):
        raise ValueError(f"No default branch returned by {url}")
    return result


def check(attempts=6, delay=20):
    for i in range(attempts):
        try:
            github, gitee = refs(GITHUB), refs(GITEE)
            for name, remote in (("GitHub", github), ("Gitee", gitee)):
                print(f"{name} {remote['branch']} {remote['HEAD']}", flush=True)
            if github["branch"] == gitee["branch"] and github["HEAD"] == gitee["HEAD"]:
                missing = [k for k, value in github.items() if value != gitee.get(k)]
                if not missing:
                    print("Default branches, install commits and version tags match.")
                    return
                if i == attempts - 1:
                    print("::warning::Installation commits match. Check Gitee tags " + ", ".join(missing))
                    return
                print("Waiting for Gitee tags " + ", ".join(missing))
            else:
                print("Gitee default branch or installation commit differs.")
        except (subprocess.SubprocessError, ValueError) as exc:
            print(f"Could not verify remote refs ({exc})", flush=True)
        if i + 1 < attempts:
            time.sleep(delay)
    raise SystemExit("Could not confirm Gitee matches the GitHub installation source.")


if __name__ == "__main__":
    check()
