import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from inline_fixtures import PLUGIN,initialize,response,finish
sys.path.insert(0,str(PLUGIN/'shared/futures'))
from queried_data import prepare


class FuturesQueryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.project=Path(self.tmp.name);self.reader=initialize(self.project,'query_futures_data')

    def provider(self,q):
        rows=[{'日期':'2026-12-03','M':'中性'},{'日期':'2026-12-04','M':'看多'}]
        publication={'schema':1,'snapshot':'20261208_123222','status':'complete','created_at':'2026-12-08T04:32:47+00:00',
                     'board_dates':['2026-12-04'],'available_files':['strategies/商品期货会员持仓策略信号.xlsx']}
        return response(q,rows,['日期','M'],date_column='日期',publication=publication)

    def test_signal_entry_preserves_labels_previous_day_and_publication(self):
        result,requests=finish(lambda:prepare(self.reader,'signals',{'strategy':'commodity'}),self.reader,self.provider)
        self.assertTrue(requests)
        command=[sys.executable,'-B','-X','utf8',str(PLUGIN/'skills/futures-strategy-comparison/scripts/run.py'),
                 'signals','--project',str(self.project),'--params',json.dumps({'strategy':'commodity'})]
        run=subprocess.run(command,capture_output=True,encoding='utf-8',timeout=60)
        self.assertEqual(run.returncode,0,run.stdout+run.stderr)
        value=json.loads(run.stdout)['result'];item=value['results'][0]
        self.assertEqual(item['labels'],{'M':'看多'});self.assertEqual(item['previous_labels'],{'M':'中性'})
        self.assertEqual(item['changed_symbols'],['M']);self.assertEqual(item['signal_date'],'2026-12-04')
        self.assertEqual(value['publication']['snapshot'],'20261208_123222')
        root=self.project/'xyquant-data/inputs/futures'
        self.assertEqual({p.name for p in root.iterdir() if p.is_dir()},{'queries','queried'})
        self.assertFalse(list(root.rglob('*.zip')))

    def test_missing_page_does_not_replace_ready_inputs(self):
        result,_=finish(lambda:prepare(self.reader,'signals',{'strategy':'commodity'}),self.reader,self.provider)
        manifest=Path(result['data_root'])/'manifest.json';before=manifest.read_bytes()
        from inline_data import NeedData
        with self.assertRaises(NeedData):prepare(self.reader,'signals',{'strategy':'equity'})
        self.assertEqual(manifest.read_bytes(),before)

    def test_unnamed_date_column_preserves_original_chart_axis(self):
        def provider(q):
            meta=self.provider({**q,'dataset':'strategy_signals'})['publication']
            rows=[{'date':'2026-12-0'+str(i),'会员甲':i,'会员乙':-i} for i in range(1,5)]
            return response(q,rows,['date','会员甲','会员乙'],date_column='date',publication=meta,
                            published_scope={'scope':'dominant','contract':None},source_index_name=None)
        ready,_=finish(lambda:prepare(self.reader,'heatmap',{'symbol':'IF'}),self.reader,provider)
        import pandas as pd
        frame=pd.read_csv(Path(ready['data_root'])/'members/IF/net.csv',index_col=0)
        self.assertIsNone(frame.index.name)
        self.assertEqual(frame['会员甲'].tolist(),[1,2,3,4])

    def weekly(self, q):
        publication = self.provider(q)['publication']
        day = '2026-12-04'
        products = [
            dict(symbol='TS', name='2年期国债', aliases=['两年期国债'], category='国债', rank=None, average_lots=None),
            dict(symbol='IC', name='中证500', aliases=['中证五百'], category='股指', rank=None, average_lots=None),
            dict(symbol='MA', name='甲醇', aliases=[], category='商品', rank=1, average_lots=11.5),
        ]
        kind = q['dataset']
        if kind == 'universe':
            return response(q, products, list(products[0]), publication=publication,
                            universe=dict(as_of=day, window=60, start='2026-09-01', method='成交量'))
        metadata = {}
        if kind in ('member_positions', 'crowding'):
            self.assertEqual(q['symbol'], 'TS')
            metadata['published_scope'] = {'scope': 'dominant', 'contract': None}
            rows = [dict(date=day, **({'会员甲': 10, '会员乙': -2} if kind == 'member_positions' else {'indicator': .125}))]
        elif kind == 'calendar':
            rows = [dict(date=day)]
        elif kind == 'market_board':
            metadata['boards'] = {day: {'as_of': day, 'contract_order': ['IC2612']}}
            rows = [dict(date=day, symbol='IC', contract='IC2612')]
        elif kind == 'adjusted_history':
            rows = [dict(date=day, symbol='IC', term_slot='当月', contract='IC2612', listed='2026-11-01',
                         expiry='2026-12-18', spot=6000, futures=5980, dividend=6.042019520341462)]
        else:
            self.fail(q)
        return response(q, rows, list(rows[0]), date_column='date', publication=publication, **metadata)

    def test_diagnosis_uses_weekly_aliases_and_both_member_series(self):
        self.reader.catalog['datasets'] = ['universe']
        ready, queries = finish(lambda: prepare(self.reader, 'diagnose', {'symbol': '两年期国债期货'}),
                                self.reader, self.weekly)
        root = Path(ready['data_root'])
        self.assertEqual({q['dataset'] for q in queries}, {'universe', 'calendar', 'member_positions', 'crowding'})
        self.assertEqual(json.loads((root/'universe.json').read_bytes())['products'][-1]['average_lots'], 11.5)
        self.assertTrue(all((root/'members/TS'/file).exists() for file in ('crowding1.csv', 'net.csv', 'meta.json')))
        with self.assertRaisesRegex(ValueError, '未覆盖'):
            prepare(self.reader, 'heatmap', {'symbol': '沪铜'})

    def test_roll_hedge_preserves_contract_values_and_requests_only_selected_index_history(self):
        import csv
        ready, queries = finish(lambda: prepare(self.reader, 'roll_hedge', {'symbol': '中证五百'}),
                                self.reader, self.weekly)
        self.assertEqual({q['symbol'] for q in queries if q['dataset'] == 'adjusted_history'}, {'IC'})
        with (Path(ready['data_root'])/'market/adjusted_history.csv').open(encoding='utf-8-sig') as f:
            row, = csv.DictReader(f)
        self.assertEqual(row['term_slot'], '当月')
        self.assertEqual(float(row['dividend']), 6.042019520341462)
        self.assertEqual(row['contract'], 'IC2612')
        with self.assertRaisesRegex(ValueError, '仅支持'):
            prepare(self.reader, 'roll_hedge', {'symbol': '甲醇'})
