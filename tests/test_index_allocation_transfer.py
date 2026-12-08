import hashlib
from io import BytesIO
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

import pandas as pd

ROOT=Path(__file__).resolve().parents[1]
SKILL=ROOT/'plugins/xyquant/skills/etf-index-allocation-research'
spec=importlib.util.spec_from_file_location('index_data_tests',SKILL/'scripts/data.py')
data=importlib.util.module_from_spec(spec);spec.loader.exec_module(data)


def package(weight=100,corrupt=False):
    members=pd.DataFrame({'date':[pd.Timestamp('2026-11-30').date()],'index':['000300.SH'],
                          'wind_code':['000001.SZ'],'sec_name':['样本股'],'i_weight':[float(weight)]})
    industry=pd.DataFrame({'date':[pd.Timestamp('2026-11-30')],'wind_code':['000001.SZ'],'sw1':['银行']})
    files={'members.parquet':members.to_parquet(index=False),'industry.parquet':industry.to_parquet(index=False),
           'mapping.json':json.dumps({'etfs':[{'index_code':'000300.SH','index_name':'沪深300'}],'evidence_date':None}).encode()}
    version='index-'+hashlib.sha256(b''.join(files.values())).hexdigest()[:32]
    now=time.time();envelope={'schema_version':1,'origin':'xyquant_server','dataset':'index_allocation',
        'server_contract':data.CONTRACT,'data_version':version,'created_at':now,'expires_at':now+3600,
        'files':{k:{'bytes':len(v),'sha256':hashlib.sha256(v).hexdigest()} for k,v in files.items()}}
    manifest=json.dumps(envelope).encode();stream=BytesIO()
    with zipfile.ZipFile(stream,'w') as z:
        for k,v in files.items():z.writestr(k,b'broken' if corrupt and k=='mapping.json' else v)
        z.writestr('index-data.json',manifest)
    body=stream.getvalue()
    job={'id':'a'*32,'status':'ready','tool':'query_index_allocation_data','datasets':['index_allocation'],
         'server_contract':data.CONTRACT,'data_version':version,'expires_at':now+3600,'bytes':len(body),
         'sha256':hashlib.sha256(body).hexdigest(),'manifest_sha256':hashlib.sha256(manifest).hexdigest()}
    return job,body


class IndexTransferTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.project=Path(self.temp.name).resolve()

    def install(self,job,body):
        with patch.object(data,'transfer',side_effect=lambda _,p:p.write_bytes(body)):return data.save(self.project,job)

    def test_reuse_replacement_and_corruption_rollback(self):
        job,body=package()
        with patch.object(data,'transfer',side_effect=lambda _,p:p.write_bytes(body)) as download:
            self.assertEqual(data.save(self.project,job),data.save(self.project,job));self.assertEqual(download.call_count,1)
        bad,broken=package(95,True)
        with self.assertRaises(ValueError):self.install(bad,broken)
        self.assertEqual(data.check(self.project)['data_version'],job['data_version'])
        new,newbody=package(99);self.install(new,newbody)
        self.assertEqual(data.check(self.project)['data_version'],new['data_version'])
        root=self.project/'xyquant-data/inputs/index-allocation'
        self.assertEqual([p.name for p in root.iterdir() if p.is_dir()],['current'])
        self.assertFalse(list(root.rglob('*.zip')))

    def test_expiry_tampering_and_wrong_tool(self):
        job,body=package();installed=self.install(job,body)
        with patch.object(data.time,'time',return_value=job['expires_at']+1):
            with self.assertRaises(ValueError):data.check(self.project)
        (Path(installed['data_root'])/'mapping.json').write_bytes(b'{}')
        with self.assertRaises(ValueError):data.check(self.project)
        with self.assertRaises(ValueError):self.install({**job,'tool':'query_futures_data'},body)

    def test_manifest_cannot_add_a_file_outside_managed_dataset(self):
        job,body=package()
        with zipfile.ZipFile(BytesIO(body)) as z:m=json.loads(z.read('index-data.json'))
        m['files']['../outside.json']={'bytes':2,'sha256':hashlib.sha256(b'{}').hexdigest()}
        raw=json.dumps(m).encode()
        with self.assertRaises(ValueError):data.manifest(raw,hashlib.sha256(raw).hexdigest(),job['data_version'])

    def test_cli_delivers_numeric_result_json_and_local_plot(self):
        job,body=package();self.install(job,body)
        r=subprocess.run([sys.executable,'-B','-X','utf8',str(SKILL/'scripts/analyze.py'),'snapshot','--project',str(self.project),
                          '--params',json.dumps({'index':'000300.SH'})],capture_output=True,encoding='utf-8',timeout=90)
        self.assertEqual(r.returncode,0,r.stdout+r.stderr)
        value=json.loads(r.stdout);self.assertTrue(value['ok'])
        self.assertEqual(value['result']['industries'][0]['weight'],100)
        self.assertEqual(len(value['images']),1)
        image=Path(value['images'][0]);self.assertTrue(image.is_relative_to(self.project))
        self.assertEqual(image.read_bytes()[:8],b'\x89PNG\r\n\x1a\n')
        self.assertEqual(json.loads(Path(value['json_path']).read_bytes()),value['result'])


if __name__=='__main__':unittest.main()
