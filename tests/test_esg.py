"""Synthetic ESG files only. The public plugin never ships the research library."""
import gzip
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

SKILL = Path(__file__).resolve().parents[1] / 'plugins/xyquant/skills/cn-asset-esg-practice-policy-design'
spec = importlib.util.spec_from_file_location('esg_mcp_inputs', SKILL / 'scripts/mcp_inputs.py')
esg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(esg)


def sample(n=1, extra=None):
    payload = {name: b'{}' for name in esg.FILES}
    db = gzip.compress(str(n).encode('ascii'), mtime=0)
    payload['assets/research-data/fund_esg.sqlite.gz'] = db
    payload['assets/research-data/manifest.json'] = json.dumps(
        {'compressed_sha256': hashlib.sha256(db).hexdigest()}).encode()
    payload['references/user-approved-guides.json'] = json.dumps({'documents': [{'sample': n}]}).encode()
    if extra:
        payload[extra] = b'{}'
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        for filename, plain in payload.items():
            archive.writestr(filename, plain)
    raw = data.getvalue()
    version = hashlib.sha256(raw).hexdigest()
    grant = dict(url=esg.ORIGIN + '/factors/api/esg-inputs/' + version + '/' + esg.NAME,
                 ticket='sample-ticket-not-for-storage', expires_at=int(time.time()) + 300)
    item = dict(name=esg.NAME, bytes=len(raw), sha256=version, download=grant)
    return raw, dict(status='ready', id='esg-input', files=[item], version=version,
                     schema_version=1, transport='zip', dataset='esg_research')


class ESGTests(unittest.TestCase):
    def test_no_sources_in_plugin(self):
        for path in SKILL.rglob('*'):
            self.assertNotIn(path.suffix.lower(), {'.json', '.sqlite', '.gz', '.pdf', '.xlsx', '.csv', '.zip'})

    def test_version_switch_and_local_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw, job = sample()
            with patch.object(esg, 'download', return_value=raw) as transfer:
                first = esg.save(tmp, job)
                self.assertFalse(first['reused'])
                self.assertTrue(esg.save(tmp, job)['reused'])
                transfer.assert_called_once()
            folder = Path(first['path'])
            db = folder / 'work/fund_esg.sqlite'
            db.parent.mkdir()
            db.write_bytes(b'monthly update')
            self.assertFalse(any(b'sample-ticket-not-for-storage' in p.read_bytes()
                                 for p in Path(tmp).rglob('*') if p.is_file()))
            new, revised = sample(2)
            with patch.object(esg, 'download', return_value=new):
                second = esg.save(tmp, revised)
            self.assertNotEqual(second['path'], first['path'])
            self.assertEqual(db.read_bytes(), b'monthly update')
            result = subprocess.check_output([sys.executable, '-B', '-X', 'utf8',
                                              str(SKILL / 'scripts/guide_tool.py'), 'requirements'], cwd=tmp)
            self.assertEqual(json.loads(result), {'sample': 2})

    def test_reject_bad_download_and_unsafe_archive(self):
        for extra in ('../outside.json', 'scripts/bad.py', None):
            with tempfile.TemporaryDirectory() as tmp:
                raw, job = sample(extra=extra)
                with patch.object(esg, 'download', return_value=raw if extra else raw[:-1]):
                    with self.assertRaises(ValueError):
                        esg.save(tmp, job)
                self.assertFalse((Path(tmp) / 'xyquant-data/inputs/esg/current').exists())

    def test_reject_wrong_origin_or_expired_ticket_before_download(self):
        for change in ({'url': 'https://example.invalid/'}, {'expires_at': 1}):
            _, job = sample()
            job['files'][0]['download'].update(change)
            with tempfile.TemporaryDirectory() as tmp, patch.object(esg, 'download') as transfer:
                with self.assertRaises(ValueError):
                    esg.save(tmp, job)
                transfer.assert_not_called()
