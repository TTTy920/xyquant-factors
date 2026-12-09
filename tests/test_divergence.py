"""Portable divergence entry points and authorized five-file installation."""
import csv
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

ROOT=Path(__file__).resolve().parents[1]
SKILL=ROOT/'plugins/xyquant/skills/indicator-divergence-backtest'
spec=importlib.util.spec_from_file_location('divergence_transfer',SKILL/'scripts/transfer.py')
transfer=importlib.util.module_from_spec(spec);spec.loader.exec_module(transfer)
spec=importlib.util.spec_from_file_location('divergence_prepare',SKILL/'scripts/prepare_inputs.py')
prepare=importlib.util.module_from_spec(spec);spec.loader.exec_module(prepare)


def encoded(value):
    return (json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))+'\n').encode()


class DivergenceTests(unittest.TestCase):
    def fixture(self,change='100',corrupt=False):
        files={n:('date,value\n2026-12-07,'+change+'\n').encode() for n in transfer.FILES}
        specs={n:dict(bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest()) for n,raw in files.items()}
        version=hashlib.sha256(encoded(specs)).hexdigest()[:24];now=time.time()
        m=dict(schema_version=1,origin='xyquant_server',server_contract=transfer.CONTRACT,dataset=transfer.DATASET,
               data_version=version,created_at=now,expires_at=now+3600,files=specs)
        raw=encoded(m);buf=io.BytesIO()
        with zipfile.ZipFile(buf,'w') as z:
            for name,content in files.items():z.writestr(name,content+b'bad' if corrupt and name=='bonds.csv' else content)
            z.writestr('divergence-inputs.json',raw)
        archive=buf.getvalue()
        job=dict(id='a'*32,status='ready',tool='query_market_observation',datasets=['divergence_inputs'],
                 server_contract=transfer.CONTRACT,data_version=version,bytes=len(archive),sha256=hashlib.sha256(archive).hexdigest(),
                 manifest_sha256=hashlib.sha256(raw).hexdigest(),expires_at=now+3600,
                 download=dict(url='https://47.103.215.251/factors/api/attribution-data/'+'a'*32,ticket='test-only',expires_at=now+300))
        return job,archive,files

    def test_install_and_update_replace_one_directory_and_remove_temporary_archives(self):
        with tempfile.TemporaryDirectory() as tmp:
            project=Path(tmp).resolve();previous=None
            for changed in ('100','200'):
                job,archive,files=self.fixture(changed)
                with patch.object(transfer,'transfer',side_effect=lambda j,p:p.write_bytes(archive)):
                    result=transfer.save(project,job)
                target=Path(result['path'])
                if previous is not None:self.assertEqual(target,previous)
                for name,content in files.items():self.assertEqual((target/name).read_bytes(),content)
                self.assertNotIn('test-only',(target/'.xyquant-source.json').read_text())
                self.assertFalse(list(project.rglob('*.zip')))
                self.assertFalse(list(target.parent.glob('.download-*')))
                previous=target

    def test_invalid_input_leaves_previous_download_intact(self):
        with tempfile.TemporaryDirectory() as tmp:
            project=Path(tmp).resolve();job,archive,files=self.fixture()
            with patch.object(transfer,'transfer',side_effect=lambda j,p:p.write_bytes(archive)):
                target=Path(transfer.save(project,job)['path'])
            job,archive,_=self.fixture('300',corrupt=True)
            with patch.object(transfer,'transfer',side_effect=lambda j,p:p.write_bytes(archive)),self.assertRaises(ValueError):
                transfer.save(project,job)
            for name,content in files.items():self.assertEqual((target/name).read_bytes(),content)

    def test_prepare_preserves_raw_data_and_refreshes_demo_inputs_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)/'current';directory.mkdir()
            for name in prepare.FILES:
                (directory/name).write_text('date,code,open,close\n2026-12-07,000300,1,2\n',encoding='utf-8')
            signals=directory/'signals.csv'
            signals.write_text('date,financing,turnover,turnover_sh,turnover_sz\n2026-12-07,100,30,10,20\n',encoding='utf-8')
            originals={name:(directory/name).read_bytes() for name in prepare.FILES}
            first=prepare.prepare(directory)
            for name,content in originals.items():self.assertEqual((directory/name).read_bytes(),content)
            with (directory/'indicators.csv').open(encoding='utf-8',newline='') as source:
                records={row['indicator_id']:row for row in csv.DictReader(source)}
            self.assertEqual(records['financing']['available_at'],'2026-12-07T18:00:00')
            self.assertEqual(records['turnover']['available_at'],'2026-12-07T15:00:00')
            self.assertEqual(records['turnover']['value'],'30')
            self.assertEqual(json.loads((directory/'market.json').read_text())['data_version'],first['data_version'])
            signals.write_text(signals.read_text().replace(',100,',',101,'),encoding='utf-8')
            second=prepare.prepare(directory)
            self.assertEqual(first['path'],second['path']);self.assertNotEqual(first['data_version'],second['data_version'])
            with (directory/'indicators.csv').open(encoding='utf-8',newline='') as source:
                records={row['indicator_id']:row for row in csv.DictReader(source)}
            self.assertEqual(records['financing']['value'],'101')
            self.assertFalse(list(directory.glob('.prepare-*')))
            self.assertFalse(list(directory.rglob('*.zip')))
            before=(directory/'indicators.csv').read_bytes()
            signals.write_text('date,financing\n2026-12-07,102\n',encoding='utf-8')
            with self.assertRaises(ValueError):prepare.prepare(directory)
            self.assertEqual((directory/'indicators.csv').read_bytes(),before)

    def test_packaged_entry_points_have_dependencies_and_no_private_data(self):
        sys.path.insert(0,str(ROOT/'scripts'))
        from package import build
        with tempfile.TemporaryDirectory() as tmp:
            with zipfile.ZipFile(build(Path(tmp))) as z:
                names=z.namelist();z.extractall(tmp)
            packaged=Path(tmp)/'xyquant/skills/indicator-divergence-backtest'
            for name in ('run_backtest.py','transfer.py','prepare_inputs.py'):
                result=subprocess.run([sys.executable,'-X','utf8','-B',str(packaged/'scripts'/name),'--help'],capture_output=True,text=True,encoding='utf-8',timeout=30)
                self.assertEqual(result.returncode,0,result.stderr);self.assertIn('usage:',result.stdout)
            self.assertFalse(any('/indicator-divergence-backtest/' in n and n.endswith(('.csv','snapshot.json','.xlsx')) for n in names))


if __name__=='__main__':unittest.main()
