import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "plugins/xyquant/skills/xyquant-market-dashboard/scripts"


class MarketDashboardTest(unittest.TestCase):
    def test_mcp_rotations_retry_together_and_work_without_web(self):
        today = str(datetime.now(timezone(timedelta(hours=8))).date())
        good, bad = json.loads(subprocess.check_output(
            ["node", str(ROOT / "tests/dashboard_fixture.cjs"), today]
        ))
        for data, valid in ((good, True), (bad, False)):
            with self.subTest(valid=valid), tempfile.TemporaryDirectory() as tmp:
                dest = Path(tmp)
                subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(SCRIPTS / "collect.py"),
                     "--no-web", "--snapshot", tmp, "--mcp-input", "-"],
                    input=json.dumps(data).encode(), check=True, capture_output=True,
                )
                errors = json.loads((dest / "manifest.json").read_bytes())["errors"]
                self.assertEqual("style" in errors, not valid)
                style = dest / "style.json"
                self.assertEqual(style.exists(), valid)
                if valid:
                    models = json.loads(style.read_bytes())
                    self.assertEqual([m[3][1:] for m in models], [["成长", "价值"], ["大盘", "小盘"]])
                    for _, signals, holdings, _ in models:
                        self.assertEqual(signals, [["2020-01-31", "月末", 1, None],
                                                   ["2020-02-28", "月末", -1, 2]])
                        self.assertEqual(holdings, ["2020-02-28", .25, .75])
