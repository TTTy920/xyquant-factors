"""Preserve the supplied analysis and validate paired, reusable data downloads."""
import copy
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
SKILL = ROOT / 'plugins/xyquant/skills/fund-portfolio-characteristics'
spec = importlib.util.spec_from_file_location('fund_portfolio_mcp_inputs', SKILL / 'scripts/mcp_inputs.py')
inputs = importlib.util.module_from_spec(spec); spec.loader.exec_module(inputs)
from xyquant_download import DownloadError


def fixture(extra=b''):
    book = Workbook(); out = io.BytesIO(); book.save(out); book.close()
    data = {'workbook':out.getvalue(), 'holdings_h5':b'\x89HDF\r\n\x1a\nfixture'+extra}
    files = [dict(key=k,name=v,bytes=len(data[k]),sha256=hashlib.sha256(data[k]).hexdigest()) for k,v in inputs.NAMES.items()]
    value = dict(status='ready',id='fund-portfolio-input',dataset=inputs.DATASET,schema_version=1,files=files,version=inputs.version_of(files))
    for item in files:
        item['download'] = dict(url=inputs.ORIGIN+'/factors/api/fund-portfolio-inputs/'+value['version']+'/'+inputs.ROUTES[item['key']],ticket='test',expires_at=9999999999)
    return data,value


class FundPortfolioTransferTests(unittest.TestCase):
    def test_original_bytes_except_recorded_data_access_paragraphs(self):
        reference = json.loads((SKILL/'references/original-files-sha256.json').read_text(encoding='utf-8'))
        for name, expected in reference['files'].items():
            raw = (SKILL/name).read_bytes()
            if name in reference['data_access_changes']:
                text = raw.decode('utf-8')
                for edit in reversed(reference['data_access_changes'][name]):
                    self.assertEqual(text.count(edit['new']),1)
                    text = text.replace(edit['new'],edit['old'],1)
                raw = text.encode('utf-8')
            self.assertEqual(hashlib.sha256(raw).hexdigest(),expected,name)

    def test_cache_pair_reuse_failed_update_and_loopback(self):
        data,value = fixture()
        with tempfile.TemporaryDirectory() as temp:
            project=Path(temp)
            self.assertEqual(inputs.save(project,value,True)['status'],'download_required')
            def fetch(item,version,target): target.write_bytes(data[item['key']])
            with patch.object(inputs,'download',side_effect=fetch) as download:
                result = inputs.save(project,value)
                self.assertFalse(result['reused']); self.assertEqual(download.call_count,2)
                self.assertTrue(inputs.save(project,value,True)['reused']); self.assertEqual(download.call_count,2)
            folder=Path(result['config']).parent
            for name in ('manifest.json','data-sources.json'):
                self.assertNotIn('ticket',(folder/name).read_text(encoding='utf-8'))
            changed=copy.deepcopy(value); changed['files'][1]['sha256']='a'*64
            changed['version']=inputs.version_of([{k:f[k] for k in ('key','name','bytes','sha256')} for f in changed['files']])
            with patch.object(inputs,'download',side_effect=ValueError('network failure')):
                with self.assertRaises(ValueError): inputs.save(project,changed)
            self.assertEqual((folder/inputs.NAMES['holdings_h5']).read_bytes(),data['holdings_h5'])
            self.assertFalse(list(folder.parent.glob('.incoming-*')))
            process=subprocess.Popen([sys.executable,'-X','utf8',str(SKILL/'scripts/mcp_inputs.py'),'receive','--project',temp,'--wait-seconds','15'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8')
            try:
                listener=json.loads(process.stdout.readline())
                conn=http.client.HTTPConnection('127.0.0.1',listener['port'],timeout=5)
                conn.request('POST','/mcp-job',json.dumps(value).encode(),{'Content-Type':'application/json','X-XYQuant-Local':listener['local_nonce']})
                response=conn.getresponse(); self.assertEqual(response.status,202); response.read();conn.close()
                stdout,stderr=process.communicate(timeout=15); self.assertEqual(process.returncode,0,stderr)
                self.assertTrue(json.loads(stdout)['reused'])
            finally:
                if process.poll() is None: process.kill(); process.wait()
            # A valid update replaces both metadata and data, without retaining old copies.
            next_data,next_value=fixture(b'updated')
            with patch.object(inputs,'download',side_effect=lambda item,v,target:target.write_bytes(next_data[item['key']])):
                updated=inputs.save(project,next_value)
            self.assertFalse(updated['reused'])
            self.assertEqual((folder/inputs.NAMES['holdings_h5']).read_bytes(),next_data['holdings_h5'])
            self.assertFalse((folder.parent/'.previous').exists())

    def test_streaming_integrity_url_and_path_boundaries(self):
        data,value=fixture(); item=value['files'][1]
        class Response(io.BytesIO):
            def read(self,size=-1):
                assert 0<size<=inputs.CHUNK
                return super().read(size)
        class Opener:
            def open(self,*args,**kwargs): return Response(data['holdings_h5'])
        with tempfile.TemporaryDirectory() as temp:
            target=Path(temp)/'data.h5'
            with patch.object(inputs.urllib.request,'build_opener',return_value=Opener()):
                inputs.download(item,value['version'],target)
                self.assertEqual(target.read_bytes(),data['holdings_h5'])
                with self.assertRaises(ValueError): inputs.download(dict(item,sha256='a'*64),value['version'],target)
            with self.assertRaises(ValueError): inputs.download(dict(item,download=dict(item['download'],url='https://example.com')),value['version'],target)
            evil=copy.deepcopy(value);evil['files'][0]['name']='../other.xlsx'
            with self.assertRaises(ValueError): inputs.save(Path(temp),evil)
            with self.assertRaises(ValueError): inputs.manifest(dict(value,version='0'*64))
            base=inputs.data_path(Path(temp),inputs.PARTS,create=True)
            (base/'current').symlink_to(Path(temp),target_is_directory=True)
            with self.assertRaises(DownloadError): inputs.save(Path(temp),value)


if __name__=='__main__': unittest.main()
