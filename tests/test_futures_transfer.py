"""Authorized shared futures inputs, safe replacement and local execution."""
from io import BytesIO
import hashlib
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

import openpyxl

ROOT = Path(__file__).resolve().parents[1]
SHARED = ROOT/'plugins/xyquant/shared/futures'
spec = importlib.util.spec_from_file_location('futures_transfer_tests', SHARED/'transfer.py')
futures = importlib.util.module_from_spec(spec);spec.loader.exec_module(futures)


class FuturesTransferTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name)

    def package(self, *, snapshot='20261208_123222', corrupt=False):
        book = openpyxl.Workbook();sheet = book.active;sheet.title = '每日信号'
        sheet.append(['日期', 'M']);sheet.append(['2026-12-03', '中性']);sheet.append(['2026-12-04', '看多'])
        stream = BytesIO();book.save(stream);book.close()
        files = {'calendar.json': b'["2026-12-03","2026-12-04"]',
                 'strategies/商品期货会员持仓策略信号.xlsx': stream.getvalue()}
        publication = {'schema': 1, 'snapshot': snapshot, 'status': 'complete', 'created_at': '2026-12-08T00:00:00Z',
                       'strategy_end': '2026-12-04', 'files': {n: hashlib.sha256(v).hexdigest() for n,v in files.items()}}
        raw = json.dumps(publication, ensure_ascii=False).encode()
        version = 'futures-'+hashlib.sha256(raw).hexdigest()[:32];files['manifest.json'] = raw
        created = time.time()
        metadata = {'schema_version': 1, 'origin': 'xyquant_server', 'dataset': 'futures',
                    'server_contract': futures.CONTRACT, 'data_version': version, 'snapshot': snapshot,
                    'created_at': created, 'expires_at': created+3600,
                    'files': {n: {'bytes': len(v), 'sha256': hashlib.sha256(v).hexdigest()} for n,v in files.items()}}
        envelope = json.dumps(metadata, ensure_ascii=False).encode()
        archive = BytesIO()
        with zipfile.ZipFile(archive, 'w') as z:
            for n,v in files.items():z.writestr(n, b'broken' if corrupt and n == 'calendar.json' else v)
            z.writestr('futures-data.json', envelope)
        body = archive.getvalue()
        job = {'id': 'a'*32, 'status': 'ready', 'tool': 'query_futures_data', 'datasets': ['futures'],
               'server_contract': futures.CONTRACT, 'data_version': version, 'expires_at': created+3600,
               'bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest(),
               'manifest_sha256': hashlib.sha256(envelope).hexdigest()}
        return job,body

    def install(self, job, body):
        with patch.object(futures, 'transfer', side_effect=lambda _,p:p.write_bytes(body)):
            return futures.save(self.project, job)

    def test_four_skills_share_one_copy_and_updates_replace_it(self):
        job,body = self.package()
        with patch.object(futures, 'transfer', side_effect=lambda _,p:p.write_bytes(body)) as download:
            one = futures.save(self.project, job);two = futures.save(self.project, job)
            self.assertEqual(one, two);self.assertEqual(download.call_count, 1)
        updated,newbody = self.package(snapshot='20261208_140000')
        self.install(updated, newbody)
        root = self.project/'xyquant-data/inputs/futures'
        self.assertEqual(futures.check(self.project)['snapshot'], '20261208_140000')
        self.assertEqual([p.name for p in root.iterdir() if p.is_dir()], ['current'])
        self.assertFalse(list(root.rglob('*.zip')))

    def test_bad_download_does_not_replace_existing_publication(self):
        job,body = self.package();self.install(job, body)
        bad,broken = self.package(snapshot='20261208_140000', corrupt=True)
        with self.assertRaises(ValueError):self.install(bad, broken)
        self.assertEqual(futures.check(self.project)['snapshot'], '20261208_123222')

    def test_expired_or_modified_local_data_is_rejected(self):
        job,body = self.package();self.install(job, body)
        with patch.object(futures.time, 'time', return_value=job['expires_at']+1):
            with self.assertRaises(ValueError):futures.check(self.project)
        target=self.project/'xyquant-data/inputs/futures/current/calendar.json'
        target.write_bytes(b'[]')
        with self.assertRaises(ValueError):futures.check(self.project)

    def test_other_tool_or_unsafe_manifest_is_rejected(self):
        job,body = self.package()
        with self.assertRaises(ValueError):self.install({**job, 'tool': 'query_ipo_data'}, body)
        with zipfile.ZipFile(BytesIO(body)) as archive:value=json.loads(archive.read('futures-data.json'))
        value['files']['../outside.csv'] = {'bytes': 1, 'sha256': '0'*64}
        raw=json.dumps(value).encode()
        with self.assertRaises(ValueError):futures.manifest(raw,hashlib.sha256(raw).hexdigest(),job['data_version'])

    def test_skill_entry_runs_calculations_locally_with_original_signal_contract(self):
        job,body = self.package();self.install(job, body)
        script=ROOT/'plugins/xyquant/skills/futures-strategy-comparison/scripts/run.py'
        result=subprocess.run([sys.executable,'-B','-X','utf8',str(script),'signals','--project',str(self.project),
                               '--params',json.dumps({'strategy':'commodity'})],capture_output=True,encoding='utf-8',timeout=30)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        value=json.loads(result.stdout);self.assertTrue(value['ok'])
        item=value['result']['results'][0]
        self.assertEqual(item['labels'],{'M':'看多'});self.assertEqual(item['changed_symbols'],['M'])
        self.assertEqual(item['signal_date'],'2026-12-04')
