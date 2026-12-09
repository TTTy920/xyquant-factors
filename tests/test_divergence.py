"""Portable divergence entry points and authorized five-file installation."""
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
SKILL=ROOT/'plugins/xyquant/skills/financing-turnover-divergence'
spec=importlib.util.spec_from_file_location('divergence_transfer',SKILL/'scripts/transfer.py')
transfer=importlib.util.module_from_spec(spec);spec.loader.exec_module(transfer)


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

    def test_packaged_entry_points_have_dependencies_and_no_private_data(self):
        sys.path.insert(0,str(ROOT/'scripts'))
        from package import build
        with tempfile.TemporaryDirectory() as tmp:
            with zipfile.ZipFile(build(Path(tmp))) as z:
                names=z.namelist();z.extractall(tmp)
            packaged=Path(tmp)/'xyquant/skills/financing-turnover-divergence'
            for name in ('run.py','transfer.py'):
                result=subprocess.run([sys.executable,'-B',str(packaged/'scripts'/name),'--help'],capture_output=True,text=True,timeout=30)
                self.assertEqual(result.returncode,0,result.stderr);self.assertIn('usage:',result.stdout)
            self.assertFalse(any('/financing-turnover-divergence/' in n and n.endswith(('.csv','snapshot.json','.xlsx')) for n in names))


if __name__=='__main__':unittest.main()
