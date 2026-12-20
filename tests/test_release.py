import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_gitee
import package
import publish


class ReleaseTest(unittest.TestCase):
    def test_marketplace_has_manifests_and_exact_portable_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = package.build(Path(tmp), marketplace=True)
            portable = package.build(Path(tmp))
            with zipfile.ZipFile(local) as market, zipfile.ZipFile(portable) as plugin:
                self.assertEqual(set(market.namelist()), set(package.MARKET_FILES) |
                                 {"plugins/" + name for name in plugin.namelist()})
                for name in package.MARKETS:
                    source = json.loads(market.read(name))["plugins"][0]["source"]
                    path = source if isinstance(source, str) else source["path"]
                    self.assertEqual(path, "./plugins/xyquant")
                for name in plugin.namelist():
                    self.assertEqual(market.read("plugins/" + name), plugin.read(name), name)

    def test_only_new_stable_versions_publish(self):
        tags = ["v0.3.0-rc.6", "v0.4.9", "macos-v0.3.0-rc.6"]
        self.assertEqual(publish.release_action("0.4.10", tags), "publish")
        self.assertEqual(publish.release_action("0.4.9", tags), "existing")
        self.assertEqual(publish.release_action("0.5.0-rc.1", tags), "candidate")
        with self.assertRaises(ValueError):
            publish.release_action("0.4.8", tags)

    def test_mirror_retries_and_rejects_wrong_default_or_unavailable_repo(self):
        good = {"HEAD": "123", "branch": "refs/heads/feature/direct-mcp"}
        with patch("check_gitee.refs", side_effect=[good, dict(good, HEAD="456"), good, good]):
            check_gitee.check(attempts=2, delay=0)
        with patch("check_gitee.refs", side_effect=[good, dict(good, branch="refs/heads/czx")]):
            with self.assertRaises(SystemExit):
                check_gitee.check(attempts=1)
        with patch("check_gitee.refs", side_effect=subprocess.TimeoutExpired("git", 3)):
            with self.assertRaises(SystemExit):
                check_gitee.check(attempts=1)
