import hashlib,json,subprocess,sys,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
SKILL=ROOT/'plugins/xyquant/skills/fund-holdings-allocation-research'

class FundHoldingsSkillTests(unittest.TestCase):
    def test_original_code_rules_and_delivery_preserved(self):
        reference=json.loads((SKILL/'references/original-files-sha256.json').read_text(encoding='utf-8'))
        for name,digest in reference['files'].items():
            raw=(SKILL/name).read_bytes()
            if name in reference['approved_changes']:
                text=raw.decode('utf-8')
                for change in reference['approved_changes'][name]:
                    self.assertEqual(text.count(change['new']),1)
                    text=text.replace(change['new'],change['old'],1)
                raw=text.encode('utf-8')
            self.assertEqual(hashlib.sha256(raw).hexdigest(),digest,name)
    def test_original_results_match_queried_inputs_and_cleanup(self):
        process=subprocess.run([sys.executable,'-X','utf8','-B',str(ROOT/'tests/fund_holdings_check.py')],capture_output=True,text=True,encoding='utf-8',timeout=120)
        self.assertEqual(process.returncode,0,process.stdout+process.stderr)
        self.assertTrue(json.loads(process.stdout)['passed'])

if __name__=='__main__':unittest.main()
