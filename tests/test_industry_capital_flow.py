"""Exercise the local adapter with synthetic data and verify source fidelity/cache integrity."""
from datetime import date, timedelta
import gzip
import hashlib
import http.client
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'plugins/xyquant/skills/a-share-industry-capital-flow-monitor'
spec = importlib.util.spec_from_file_location('capital_input_transfer', SKILL/'scripts/inputs.py')
inputs = importlib.util.module_from_spec(spec); spec.loader.exec_module(inputs)


def fixture(folder):
    dates=[];day=date(2026,8,3)
    while len(dates)<72:
        if day.weekday()<5:dates.append(day.isoformat())
        day+=timedelta(days=1)
    first=[dict(code=str(270000+i*10000),name='电子' if i==0 else '银行' if i==1 else '测试行业'+str(i)) for i in range(31)]
    second=[dict(code='270100',name='元件',parent_code='270000'),dict(code='270200',name='半导体',parent_code='270000')]
    finance=dict(meta={},dates=dates,level1=first,level2=second,
        market=[[1000000+i*1000,10000,990000+i*1000,1e8,.01,500,500,500] for i in range(len(dates))],
        level1Rows=[[[10000+i*100+j,1e6,.01,10,10,10] for j in range(31)] for i in range(len(dates))],
        level2Rows=[[[4000+i*40,5e5,.008,5,5,5],[6000+i*60,5e5,.012,5,5,5]] for i in range(len(dates))],
        unclassified=[[0,0,0,0,0,0] for _ in dates])
    stock=dict(schema_version=1,instruments=['000001.SZ','600000.SH'],rows=[dict(trading_date=d,market_financing_balance_yuan='1000000.0000',market_reported_stock_count=500,market_observed_stock_count=500,stock_balances={'000001.SZ':str(100+i)+'.1234','600000.SH':'200.0000'}) for i,d in enumerate(dates)])
    orders=[];dragon=[]
    for i,d in enumerate(dates):
        for group in first+second:
            base=dict(date=d,level=2 if group in second else 1,industry_code=group['code'],industry_name=group['name'])
            orders.append(dict(base,net_yuan='10.0000',gross_yuan='30.0000',turnover_yuan='100.0000',observed_stock_count=2,turnover_observed_stock_count=2,overlap_stock_count=2,classification_status='actual'))
            dragon.append(dict(base,net_yuan='2.0000',buy_yuan='5.0000',sell_yuan='3.0000',observed_stock_count=1,missing_stock_count=0))
    for name,value in [('industry-financing-snapshot.json',finance),('stock-financing-snapshot.json',stock),('super-orders.json',dict(source='synthetic',rows=orders)),('dragon-tiger.json',dict(source='synthetic',rows=dragon))]:
        (folder/name).write_text(json.dumps(value,ensure_ascii=True),encoding='utf-8')
    return dates


class CapitalFlowTests(unittest.TestCase):
    def test_original_runtime_is_byte_identical(self):
        manifest=json.loads((SKILL/'references/original-runtime-sha256.json').read_text(encoding='utf-8'))
        for name,digest in manifest.items():
            self.assertEqual(hashlib.sha256((SKILL/'original'/name).read_bytes()).hexdigest(),digest,name)

    def test_cache_is_reused_and_corruption_never_reaches_compute(self):
        raw=b'{"amount":"123.0000","coverage":true,"missing":null}\n'
        payload=gzip.compress(raw,mtime=0)
        files=[dict(name=n,bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest(),gzip_bytes=len(payload),gzip_sha256=hashlib.sha256(payload).hexdigest()) for n in sorted(inputs.FILES)]
        version=hashlib.sha256(json.dumps(files,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        value=dict(dataset=inputs.DATASET,schema_version=1,version=version,files=files)
        with tempfile.TemporaryDirectory() as temp,patch.object(inputs,'download',return_value=raw) as fetch:
            first=inputs.save(Path(temp),value);self.assertEqual(first['fetched'],16)
            folder=Path(first['path']);self.assertNotIn('ticket',(folder/'manifest.json').read_text())
            second=inputs.save(Path(temp),value);self.assertEqual(second['fetched'],0);self.assertEqual(fetch.call_count,16)
            process=subprocess.Popen([sys.executable,'-X','utf8',str(SKILL/'scripts/inputs.py'),'receive','--project',temp,'--wait-seconds','15'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8')
            try:
                listener=json.loads(process.stdout.readline())
                body=json.dumps(dict(value,status='ready',id='capital-inputs')).encode()
                connection=http.client.HTTPConnection('127.0.0.1',listener['port'],timeout=5)
                connection.request('POST','/mcp-job',body,{'Content-Type':'application/json','X-XYQuant-Local':listener['local_nonce']})
                response=connection.getresponse();self.assertEqual(response.status,202);response.read();connection.close()
                stdout,stderr=process.communicate(timeout=15);self.assertEqual(process.returncode,0,stderr)
                self.assertEqual(json.loads(stdout)['reused'],16)
            finally:
                if process.poll() is None:process.kill();process.wait()
            (folder/inputs.FILES[0]).write_text('broken',encoding='utf-8')
            with self.assertRaises(ValueError):inputs.verify(folder,value)
            self.assertEqual(inputs.save(Path(temp),value)['fetched'],1)
            self.assertFalse(list(folder.glob('.input-*')))
            with self.assertRaises(ValueError):inputs.manifest(dict(value,version='0'*64))

    @unittest.skipUnless(shutil.which('node'), 'Node runtime is required')
    def test_five_workflows_deliver_original_outputs(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);data=root/'data';data.mkdir();dates=fixture(data)
            cases=[('observe_sw_industry_capital',dict(industry='电子')),
                   ('get_sector_capital_panel',dict(level=2,industries=['元件'])),
                   ('get_financing_review',{}),
                   ('query_sw_industry_financing',dict(level=1,industries=['电子'],start_date=dates[-10],end_date=dates[-1],frequency='weekly')),
                   ('query_stock_sample_financing',dict(stock_codes=['000001.SZ','600000.SH','000001.SZ'],start_date=dates[-5],end_date=dates[-1]))]
            for mode,parameters in cases:
                with self.subTest(mode=mode):
                    command=[sys.executable,'-X','utf8',str(SKILL/'scripts/run.py'),mode,'--project',str(root),'--data-dir',str(data),'--parameters',json.dumps(parameters),'--output',str(root/mode)]
                    result=subprocess.run(command,capture_output=True,encoding='utf-8',timeout=60)
                    self.assertEqual(result.returncode,0,result.stderr)
                    output=json.loads(result.stdout);value=json.loads(Path(output['result']).read_text(encoding='utf-8'))
                    self.assertTrue(value)
                    if mode in ('observe_sw_industry_capital','get_sector_capital_panel'):
                        html=Path(output['html']).read_text(encoding='utf-8')
                        self.assertIn('sector-capital-panel',html);self.assertNotIn('__CAPITAL_FLOW_DATA__',html)
                        with zipfile.ZipFile(output['excel']) as book:
                            sheets=[n for n in book.namelist() if n.startswith('xl/worksheets/sheet') and n.endswith('.xml')]
                            self.assertEqual(len(sheets),4 if mode=='observe_sw_industry_capital' else 2)
                    else:self.assertNotIn('excel',output)
                    if mode=='query_stock_sample_financing':self.assertEqual(value['sample_stock_count'],2)
            bad=subprocess.run([sys.executable,'-X','utf8',str(SKILL/'scripts/run.py'),'observe_sw_industry_capital','--project',str(root),'--data-dir',str(data),'--parameters','{"industry":"元件"}'],capture_output=True,encoding='utf-8',timeout=60)
            self.assertNotEqual(bad.returncode,0)


if __name__=='__main__':unittest.main()
