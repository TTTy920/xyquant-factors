"""Keep the supplied engine/delivery unchanged and verify authorized input handling."""
import hashlib
import http.client
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from openpyxl import Workbook

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT/'plugins/xyquant/skills/fixed-income-plus-return-contribution-analysis'
spec = importlib.util.spec_from_file_location('fund_return_mcp_inputs', SKILL/'scripts/mcp_inputs.py')
inputs = importlib.util.module_from_spec(spec); spec.loader.exec_module(inputs)


def fixture():
    book = Workbook(); book.active.title = '股票投资收益拆分'; book.active.append(['基金代码','基金简称'])
    buffer = io.BytesIO(); book.save(buffer); book.close(); raw = buffer.getvalue()
    digest = hashlib.sha256(raw).hexdigest()
    value = dict(dataset=inputs.DATASET, schema_version=1, version=digest, status='ready',
                 id='fund-return-input', files=[dict(name=inputs.NAME, bytes=len(raw), sha256=digest)])
    return raw, value


class FundReturnTransferTests(unittest.TestCase):
    def test_every_original_file_is_unchanged_except_data_paragraphs(self):
        reference = json.loads((SKILL/'references/original-files-sha256.json').read_text(encoding='utf-8'))
        for name, digest in reference['files'].items():
            raw = (SKILL/name).read_bytes()
            if name in reference['approved_changes']:
                text = raw.decode('utf-8')
                for edit in reference['approved_changes'][name]:
                    self.assertEqual(text.count(edit['new']),1)
                    text = text.replace(edit['new'],edit['old'],1)
                raw = text.encode('utf-8')
            self.assertEqual(hashlib.sha256(raw).hexdigest(),digest,name)

    def test_reuse_update_integrity_and_one_shot_handoff(self):
        raw, value = fixture()
        with tempfile.TemporaryDirectory() as temp, patch.object(inputs,'download',return_value=raw) as fetch:
            project = Path(temp)
            first = inputs.save(project,value); path = Path(first['path'])
            self.assertFalse(first['reused']); self.assertEqual(path.read_bytes(),raw)
            self.assertTrue(inputs.save(project,value)['reused']); self.assertEqual(fetch.call_count,1)
            self.assertNotIn('ticket',(path.parent/'manifest.json').read_text(encoding='utf-8'))
            process = subprocess.Popen([sys.executable,'-X','utf8',str(SKILL/'scripts/mcp_inputs.py'),'receive','--project',temp,'--wait-seconds','15'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8')
            try:
                listener = json.loads(process.stdout.readline())
                connection = http.client.HTTPConnection('127.0.0.1',listener['port'],timeout=5)
                connection.request('POST','/mcp-job',json.dumps(value).encode(),{'Content-Type':'application/json','X-XYQuant-Local':listener['local_nonce']})
                response = connection.getresponse(); self.assertEqual(response.status,202); response.read(); connection.close()
                stdout,stderr = process.communicate(timeout=15); self.assertEqual(process.returncode,0,stderr)
                self.assertTrue(json.loads(stdout)['reused'])
            finally:
                if process.poll() is None: process.kill(); process.wait()
            new = dict(value,version='a'*64,files=[dict(value['files'][0],sha256='a'*64)])
            with self.assertRaises(ValueError): inputs.save(project,new)
            self.assertEqual(path.read_bytes(),raw)
            path.write_bytes(b'broken'); self.assertFalse(inputs.save(project,value)['reused'])
            self.assertFalse(list(path.parent.glob('.fund-return-*')))

    def test_download_rejects_other_destinations_and_corrupt_responses(self):
        raw,value = fixture(); item=value['files'][0]
        with self.assertRaises(ValueError): inputs.manifest(dict(value,version='0'*64))
        with self.assertRaises(ValueError): inputs.manifest(dict(value,files=[dict(item,name='../other.xlsx')]))
        with self.assertRaises(ValueError): inputs.download(dict(item,download=dict(url='https://example.com',ticket='secret',expires_at=9999999999)),value['version'])
        grant=dict(url=inputs.ORIGIN+'/factors/api/fund-return-inputs/'+value['version']+'/workbook.xlsx',ticket='test',expires_at=9999999999)
        class Opener:
            def open(self,*args,**kwargs): return io.BytesIO(b'corrupt')
        with patch.object(inputs.urllib.request,'build_opener',return_value=Opener()):
            with self.assertRaises(ValueError): inputs.download(dict(item,download=grant),value['version'])


if __name__ == '__main__': unittest.main()
