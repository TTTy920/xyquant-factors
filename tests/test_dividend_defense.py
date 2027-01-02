"""Only synthetic data is used when checking the monthly input adapter."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

SKILL = Path(__file__).resolve().parents[1] / 'plugins/xyquant/skills/dividend-defense'
spec = importlib.util.spec_from_file_location('dividend_mcp_inputs', SKILL/'scripts/mcp_inputs.py')
inputs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inputs)


class DividendTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.files = [dict(name=d+'.csv.gz', bytes=1, sha256=hashlib.sha256(b'x').hexdigest())
                      for d in ('2025-12-31','2026-01-30','2026-02-27')]
        v = hashlib.sha256(json.dumps(self.files, sort_keys=True, separators=(',',':')).encode()).hexdigest()
        self.args = argparse.Namespace(project=self.base, rules=SKILL/'assets/抗跌.json', version=v,
                                       date=None, start=None, end=None, all=False)
        self.grant = dict(dataset='dividend_defense', id='dividend-defense-input', status='ready', version=v,
                          download=dict(url=inputs.PREFIX+v+'/manifest.json',
                                        ticket='ephemeral', expires_at=time.time()+900))

    def fetch(self, url, ticket, limit):
        if url.endswith('/manifest.json'):
            return json.dumps(dict(files=[dict(r,ticket='ephemeral') for r in self.files])).encode()
        return b'x'

    def test_select_reuse_and_integrity(self):
        self.assertFalse((SKILL/'assets/cache').exists())
        self.assertEqual(inputs.prepare(self.args)['status'],'download_required')
        with patch.object(inputs,'fetch',side_effect=self.fetch):
            first = inputs.prepare(self.args,json.dumps(self.grant).encode())
            self.assertEqual(first['dates'],['2026-02-27'])
            self.assertEqual(inputs.prepare(self.args)['downloaded'],0)
            self.args.all=True
            self.assertEqual(inputs.prepare(self.args,json.dumps(self.grant).encode())['downloaded'],2)
        cache = Path(first['directory'])
        self.assertNotIn('ephemeral',(cache.parent/'manifest.json').read_text())
        (cache/self.files[0]['name']).write_bytes(b'z')
        self.assertEqual(inputs.prepare(self.args)['status'],'download_required')

    def test_dates(self):
        f = self.base/'quarter.json'
        f.write_text(json.dumps({'换仓':'季度'}))
        self.args.rules=f
        self.assertEqual(inputs.select(self.files,self.args),self.files[:1])
        self.args.date='2026-02-27'
        with self.assertRaises(ValueError):inputs.select(self.files,self.args)
        self.args.rules=SKILL/'assets/红利增强.json'
        self.args.date='2026-02-28'
        with self.assertRaises(ValueError):inputs.select(self.files,self.args)
        self.args.date=None
        self.args.start='2026-01-30'
        self.assertEqual(inputs.select(self.files,self.args),self.files[1:])

    def test_reject_unrelated_source(self):
        self.grant['download']['url']='https://example.invalid/manifest.json'
        with patch.object(inputs,'fetch') as fetch:
            with self.assertRaises(ValueError):inputs.prepare(self.args,json.dumps(self.grant).encode())
            fetch.assert_not_called()
