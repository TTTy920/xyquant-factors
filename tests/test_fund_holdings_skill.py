import hashlib
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'plugins/xyquant/skills/fund-holdings-allocation-research'


class FundHoldingsSkillTests(unittest.TestCase):
    def test_original_code_rules_and_delivery_preserved(self):
        reference = json.loads((ROOT/'tests/fund_holdings_v204.json').read_text(encoding='utf-8'))
        self.assertEqual(len(reference), 20)
        for name, digest in reference.items():
            self.assertEqual(hashlib.sha256((SKILL/name).read_bytes()).hexdigest(), digest, name)
        self.assertIn('allocation_inputs', (SKILL/'SKILL.md').read_text(encoding='utf-8'))
        self.assertFalse(list(SKILL.rglob('*.parquet')))

    def test_original_results_match_queried_inputs_and_cleanup(self):
        process = subprocess.run([sys.executable, '-X', 'utf8', '-B', str(ROOT/'tests/fund_holdings_check.py')],
                                 capture_output=True, text=True, encoding='utf-8', timeout=120)
        self.assertEqual(process.returncode, 0, process.stdout+process.stderr)
        self.assertTrue(json.loads(process.stdout)['passed'])


if __name__ == '__main__':
    unittest.main()
