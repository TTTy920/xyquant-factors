"""Protect the original scorer and exercise authorized snapshot caching without real data."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pyarrow as pa
import pyarrow.parquet as pq


SKILL = Path(__file__).resolve().parents[1] / 'plugins/xyquant/skills/earnings-score-offline'
spec = importlib.util.spec_from_file_location('earnings_mcp_inputs', SKILL / 'scripts/mcp_inputs.py')
inputs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inputs)


def fixture(n=1):
    stream = io.BytesIO()
    pq.write_table(pa.table({'code': ['sample']}), stream)
    data = {key: stream.getvalue() for key in inputs.NAMES}
    data['metadata'] = json.dumps(dict(n=n, as_of='2025-01-01', trade_date='20241231',
                                       latest_announcement='2024-12-10', car_through='2024-12-30')).encode()
    files = [dict(key=k, name=name, bytes=len(data[k]), sha256=hashlib.sha256(data[k]).hexdigest())
             for k, name in inputs.NAMES.items()]
    return data, dict(dataset='earnings_score', schema_version=1, files=files, version=inputs.version_of(files))


class EarningsTests(unittest.TestCase):
    def test_original_scorer_except_input_directory(self):
        self.assertFalse((SKILL / 'data').exists())
        for name, expected in {
            'scripts/engine.py': '407594adf5e4eb08d5eab3f4b906c0f539801f9a5e864f5c25c6850fdae20c0f',
            'scripts/score.py': 'fdcd990707805d86933067bbaec847371a513be17ef2e36572465eddb1cb1e66',
            'agents/openai.yaml': '8bffd499fc5ae252421a1104f1ed396051203b3c0da9cdf77eaaca5a7039723b',
            'requirements.txt': '6d5c87f0a07443b36ea46f857cf53efdd1f2b404e1414a37ca69ad2c07c17558',
        }.items():
            content = (SKILL / name).read_bytes()
            if name == 'scripts/score.py':
                content = content.replace(b"DATA=Path.cwd()/'xyquant-data'/'inputs'/'earnings-score'/'current'",
                                          b"DATA=Path(__file__).resolve().parents[1]/'data'")
            self.assertEqual(hashlib.sha256(content).hexdigest(), expected, name)

    def test_version_reuse_and_failed_refresh(self):
        data, catalog = fixture()

        def download(item, version, target):
            target.write_bytes(data[item['key']])

        with tempfile.TemporaryDirectory() as temp, patch.object(inputs, 'download', side_effect=download) as fetch:
            project = Path(temp)
            check = inputs.save(project, catalog, check_only=True)
            self.assertEqual(check['arguments'], dict(dataset='earnings_score', metric='files', version=catalog['version']))
            self.assertEqual(fetch.call_count, 0)
            saved = inputs.save(project, catalog)
            current = Path(saved['directory'])
            self.assertFalse(saved['reused'])
            self.assertEqual(fetch.call_count, 4)
            self.assertTrue(inputs.save(project, catalog, check_only=True)['reused'])
            self.assertEqual(fetch.call_count, 4)
            original = (current / 'metadata.json').read_bytes()
            data, mismatched = fixture(n=2)
            with self.assertRaises(ValueError):
                inputs.save(project, mismatched)
            self.assertEqual(fetch.call_count, 5)
            self.assertEqual((current / 'metadata.json').read_bytes(), original)
            self.assertTrue(inputs.save(project, catalog, check_only=True)['reused'])
            self.assertFalse(list(current.parent.glob('.incoming-*')))
            self.assertEqual(sorted(p.name for p in current.iterdir()), sorted(inputs.NAMES.values()))

    def test_reject_unexpected_source_or_unverified_data(self):
        _, value = fixture()
        for change in (dict(version='f' * 64), dict(files=value['files'][:-1]), dict(dataset='other')):
            with self.assertRaises(ValueError):
                inputs.manifest({**value, **change})
        item = value['files'][0]
        url = inputs.ORIGIN + '/factors/api/earnings-score-inputs/' + value['version'] + '/' + item['name']
        with tempfile.TemporaryDirectory() as tmp, patch.object(inputs.urllib.request, 'build_opener') as opener:
            for target_url, expiry in [(url, 1), (url + '/unknown', 9999999999)]:
                with self.assertRaises(ValueError):
                    inputs.download(dict(item, download=dict(url=target_url, expires_at=expiry, ticket='sample')),
                                    value['version'], Path(tmp) / item['name'])
            opener.assert_not_called()
            opener.return_value.open.return_value = io.BytesIO(b'incomplete')
            with self.assertRaises(ValueError):
                inputs.download(dict(item, download=dict(url=url, expires_at=9999999999, ticket='sample')),
                                value['version'], Path(tmp) / item['name'])
