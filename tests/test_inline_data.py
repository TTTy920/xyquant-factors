import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from inline_fixtures import initialize,response,finish,write,Reader,NeedData


class InlineDataTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.project=Path(self.tmp.name);self.r=initialize(self.project,'query_futures_data')

    def source(self,q):
        return response(q,[{'date':'2024-01-01','value':None},{'date':'2025-01-02','value':0.0},
                           {'date':'2026-12-04','value':-2.5}],['date','value'],date_column='date')

    def test_complete_version_pinned_history_without_archives(self):
        result,queries=finish(lambda:self.r.history(dataset='crowding',symbol='M'),self.r,self.source)
        self.assertEqual([r['value'] for r in result['rows']],[None,0.0,-2.5])
        self.assertGreater(len(queries),3)
        again,queries=finish(lambda:self.r.history(dataset='crowding',symbol='M'),self.r,self.source)
        self.assertEqual(result,again);self.assertEqual(queries,[])
        self.assertFalse(list(self.project.rglob('*.zip')))
        self.assertFalse(list(self.project.rglob('*.response.json')))

    def test_wrong_version_query_and_broken_pagination_are_rejected(self):
        with self.assertRaises(NeedData) as caught:self.r.query(dataset='crowding',symbol='M')
        request=caught.exception.payload;q=request['arguments']
        good=self.source(q)
        for wrong in [{**good,'data_version':'futures-'+'b'*32},{**good,'query':{**q,'symbol':'IH'}},
                      {**good,'returned_rows':99},{**good,'total_rows':7},
                      {**good,'rows':[{'date':'2026-12-04'}]}]:
            write(Path(request['response_file']),wrong)
            with self.assertRaises(ValueError):self.r.ingest(request['request_file'],request['response_file'])
        self.assertFalse(list((self.r.root/'pages').glob('*.json')))

    def test_cache_corruption_expiry_and_version_change(self):
        finish(lambda:self.r.query(dataset='calendar'),self.r,self.source)
        page=next((self.r.root/'pages').glob('*.json'));saved=json.loads(page.read_bytes())
        saved['response']['rows'][0]['value']=99;write(page,saved)
        with self.assertRaises(ValueError):self.r.query(dataset='calendar')
        with patch('inline_data.time.time',return_value=time.time()+3601):
            with self.assertRaises(NeedData):Reader(self.project,self.r.tool).require_catalog()
        self.r.begin({'data_version':'futures-'+'b'*32,'calculation_location':'local_skill'})
        self.assertFalse(page.exists())
        with self.assertRaises(NeedData):self.r.query(dataset='calendar')

    def test_symlink_is_not_used_as_a_cache(self):
        outside=self.project/'outside';outside.mkdir()
        target=self.r.root/'pages'
        try:target.symlink_to(outside,target_is_directory=True)
        except (OSError,NotImplementedError):self.skipTest('Symlinks unavailable on this host')
        with self.assertRaises(ValueError):self.r.query(dataset='calendar')
        self.assertEqual(list(outside.iterdir()),[])
