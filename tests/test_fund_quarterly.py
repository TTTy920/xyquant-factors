"""Inline source validation, partial-data boundaries, and original report delivery."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT/'plugins/xyquant/skills/fund-quarterly-viewpoint-analysis'


class FundQuarterlyTests(unittest.TestCase):
    def run_code(self, code, *args, ok=True):
        command = [sys.executable, '-B', '-X', 'utf8', '-c', 'import sys;sys.path.insert(0,' + repr(str(SKILL/'scripts')) + ')\n' + code, *map(str,args)]
        r = subprocess.run(command, capture_output=True, encoding='utf-8', timeout=30)
        if ok: self.assertEqual(r.returncode, 0, r.stderr)
        else: self.assertNotEqual(r.returncode, 0)
        return r

    def test_csv_import_handles_windows_c_long_limit(self):
        self.run_code('''
from unittest.mock import patch
from data_access import set_csv_field_limit
seen=[]
def windows_csv_limit(limit):
    seen.append(limit)
    if limit>2147483647:raise OverflowError('Python int too large to convert to C long')
with patch('data_access.csv.field_size_limit',side_effect=windows_csv_limit):set_csv_field_limit()
assert 32767<seen[-1]<=2147483647
''')

    def test_receive_checks_hashes_missing_records_and_complete_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.run_code('''
import hashlib,json,copy
from mcp_import import import_page,check_scope
from data_access import LocalData
from common import digest
def canonical(v):return json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':'))
version='fund-quarterly-'+'a'*32
catalog=dict(contract='fund-quarterly-v1',version=version,periods=['2026-06-30','2026-09-30'],latest_period='2026-09-30',funds=2,source_file='synthetic.xlsx',source_sheet='Sheet')
selection=dict(dataset='records',funds=['000001.OF'],periods=['2026-06-30','2026-09-30'])
qid=hashlib.sha256(canonical(selection).encode()).hexdigest()
row=dict(code='000001.OF',name='合成样例',established=None,investment_type='混合型',manager_original='当前',fund_type='主动权益',record_id='000001.OF_2026-06-30',period='2026-06-30',raw_text='原文\\n含条件与风险。',clean_text='原文\\n含条件与风险。',data_status='有效_原文保留',cleaning_note='',entire_text=True,data_version=version,source_file='synthetic.xlsx',source_sheet='Sheet',source_cell='I2',manager_source_cell='G2',period_manager_list='甲,乙',period_managers=['甲','乙'],manager_count=2,nearest_valid_period='2026-06-30')
row['text_hash']=digest(row['clean_text'])
page=dict(delivery='inline',dataset='records',version=version,catalog=catalog,selection=selection,query_id=qid,offset=0,total=2,returned_rows=1,rows=[row],next_offset=1)
db=sys.argv[1]+'/quarterly.sqlite'
bad=copy.deepcopy(page);bad['rows'][0]['clean_text']='伪造'
try:import_page(db,bad);raise AssertionError('Accepted corrupt text')
except ValueError:pass
import_page(db,{'structuredContent':page})
try:check_scope(db,qid);raise AssertionError('Accepted incomplete page set')
except ValueError:pass
data=LocalData(db)
assert data.latest_period()=='2026-09-30'
try:data.get_record('000001.OF','2026-09-30');raise AssertionError('Missing fetch treated as missing source')
except ValueError:pass
try:data.funds();raise AssertionError('Partial cache treated as full universe')
except ValueError:pass
data.close()
page2=copy.deepcopy(page);page2.update(offset=1,next_offset=None)
r=page2['rows'][0];r.update(record_id='000001.OF_2026-09-30',period='2026-09-30',raw_text=0,clean_text='',text_hash=None,data_status='缺失_零占位',cleaning_note='0',source_cell='J2',manager_source_cell='H2')
import_page(db,page2);import_page(db,page2)
assert check_scope(db,qid)['total']==2
data=LocalData(db)
assert data.db.execute('SELECT count(*) FROM records').fetchone()[0]==2
assert data.get_record('000001.OF','2026-06-30')['period_managers']==['甲','乙']
assert data.nearest_valid_period('000001.OF','2026-09-30')=='2026-06-30'
data.close()
bad=copy.deepcopy(page);bad['version']='fund-quarterly-'+'b'*32;bad['catalog']['version']=bad['version'];bad['rows'][0]['data_version']=bad['version']
try:import_page(db,bad);raise AssertionError('Mixed data versions')
except ValueError:pass
''',tmp)

    def test_offline_import_accepts_twenty_paired_quarters(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.run_code('''
from pathlib import Path
from datetime import date
import openpyxl
from prepare_data import prepare
from fund_quarterly_layout import BASE_HEADERS
from data_access import LocalData
p=Path(sys.argv[1]);source=p/'synthetic.xlsx'
periods=[date(y,m,d) for y in range(2022,2027) for m,d in ((3,31),(6,30),(9,30),(12,31))]
w=openpyxl.Workbook();s=w.active;s.append(BASE_HEADERS+periods*2)
s.append(['000001.OF','合成样例',None,'混合型','甲','主动权益']+['甲,乙']*20+['完整观点原文']*20)
w.save(source);w.close();before=source.read_bytes()
stats=prepare(source,p/'data');assert stats['records']==20 and stats['valid_texts']==20
assert source.read_bytes()==before
d=LocalData(p/'data/quarterly-v02.sqlite');r=d.get_record('000001.OF','2026-12-31')
assert r['source_cell']=='AT2' and r['manager_source_cell']=='Z2';d.close()
''',tmp)

    def test_original_query_still_exports_offline_html_and_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.run_code('''
from pathlib import Path
import openpyxl,json
from prepare_data import prepare
from fund_quarterly_layout import BASE_HEADERS
from data_access import LocalData
from query_viewpoints import execute
p=Path(sys.argv[1]);w=openpyxl.Workbook();s=w.active
s.append(BASE_HEADERS+['2026-09-30']*2)
s.append(['000001.OF','合成样例',None,'混合型','甲','主动权益','甲','用于验证待分析状态的合成文本。'])
w.save(p/'source.xlsx');w.close();prepare(p/'source.xlsx',p/'data')
d=LocalData(p/'data/quarterly-v02.sqlite');d.setmeta('test_only','1');d.db.commit()
r=execute(d,{'kind':'single','funds':['000001.OF'],'period':'2026-09-30'});d.close()
(p/'result.json').write_text(json.dumps(r,ensure_ascii=False),encoding='utf-8')
''',tmp)
            source=Path(tmp)/'result.json'
            script=SKILL/'scripts/research_outputs.py'
            for form,out in (('html',Path(tmp)/'report.html'),('csv',Path(tmp)/'papers')):
                result=subprocess.run([sys.executable,'-B','-X','utf8',str(script),'--input',str(source),'--format',form,'--out',str(out)],capture_output=True,encoding='utf-8',timeout=30)
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertTrue(out.exists())
            html=(Path(tmp)/'report.html').read_text(encoding='utf-8')
            for name in ('观点总览','原文检索','跨期变化','观点明细','research-data'):
                self.assertIn(name,html)


if __name__ == '__main__':unittest.main()
