"""Charts preserve the same base, fees and excess definition as tabulated returns."""
import copy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from rotation_charts import chart_series,export_charts,_field_label


def sample(initial=False):
    r=[-.001,.1,-.05] if initial else [999.,.1,-.05]
    b=[0.,.02,.01] if initial else [999.,.02,.01]
    nav=np.cumprod([1+x for x in r]) if initial else [1.,1.1,1.045]
    bnav=[1.,1.02,1.0302]
    dates=['2025-12-31','2026-01-02','2026-01-05']
    return {'field':'技术面排名','status':'ok','top_label':'TOP6',
            'requested_start':dates[0 if initial else 1],'requested_end':dates[-1],
            'baseline_close':dates[0],'baseline_kind':'initial_cash' if initial else 'previous_trading_close',
            'model':{'fee_bps':10 if initial else 0},'source':{'sha256':'synthetic'},
            'daily':[{'date':d,'return':a,'benchmark_return':c,'period_nav':float(n),'benchmark_nav':float(m),
                      'is_baseline':not initial and i==0}
                     for i,(d,a,c,n,m) in enumerate(zip(dates,r,b,nav,bnav))]}


class ChartTests(unittest.TestCase):
    def test_base_and_first_period_return_are_retained(self):
        data=chart_series(sample())
        self.assertEqual(data['portfolio'].iloc[0],1.)
        self.assertAlmostEqual(data['portfolio'].iloc[-1],1.1*.95)
        self.assertAlmostEqual(data['benchmark'].iloc[-1],1.02*1.01)
        self.assertAlmostEqual(data['excess'].iloc[-1],1.08*.94)
        self.assertNotAlmostEqual(data['excess'].iloc[-1],data['portfolio'].iloc[-1]/data['benchmark'].iloc[-1])

    def test_initial_fee_is_not_normalized_away(self):
        data=chart_series(sample(initial=True))
        self.assertAlmostEqual(data['portfolio'].iloc[0],.999)
        self.assertAlmostEqual(data['portfolio'].iloc[-1],.999*1.1*.95)
        self.assertAlmostEqual(data['excess'].iloc[-1],.999*1.08*.94)

    def test_missing_benchmark_preserves_portfolio_without_excess(self):
        result=sample()
        result['daily'][1]['benchmark_nav']=None
        result['daily'][1]['benchmark_return']=None
        frame=chart_series(result)
        self.assertEqual(list(frame.columns),['portfolio'])
        with tempfile.TemporaryDirectory() as temp:
            charts=export_charts(result,Path(temp))
            self.assertEqual([c['kind'] for c in charts],['portfolio-nav'])
            self.assertEqual(len(charts[0]['series']),1)

    def test_daily_nav_and_return_mismatch_is_rejected(self):
        result=sample()
        result['daily'][1]['period_nav']=1.
        with self.assertRaisesRegex(ValueError,'对账'):
            chart_series(result)

    def test_groups_and_top_share_lines_and_save_real_formats(self):
        factor=sample()
        factor['groups']=[dict(sample(),group=i,label=f'G{i}') for i in range(1,6)]
        with tempfile.TemporaryDirectory() as temp:
            charts=export_charts({'results':[factor]},Path(temp))
            self.assertEqual(len(charts),3)
            group,top,excess=charts
            self.assertEqual(len(group['series']),5)
            self.assertEqual(group['series'][0]['last_nav'],top['series'][0]['last_nav'])
            self.assertAlmostEqual(excess['series'][0]['last_nav'],1.08*.94)
            for c in charts:
                self.assertTrue(Path(c['path']).read_bytes().startswith(b'\x89PNG'))
                self.assertIn('<svg',Path(c['svg_path']).read_text(encoding='utf-8'))
                self.assertEqual(c['source_sha256'],'synthetic')

    def test_metadata_does_not_import_plotting_runtime(self):
        with patch('rotation_charts._plotting',side_effect=AssertionError('should not import')):
            self.assertEqual(export_charts({'coverage':{}},Path('.')),[])
            self.assertEqual(export_charts({'results':[{'status':'unavailable'}]},Path('.')),[])

    def test_font_fallback_is_readable_and_does_not_change_data(self):
        self.assertEqual(_field_label('技术面排名',False),'Technical rank')
        self.assertEqual(_field_label('用户中文分数',False),'Custom factor')
        self.assertEqual(_field_label('score',False),'score')
        self.assertEqual(_field_label('技术面排名',True),'技术面排名')

    def test_different_group_dates_cannot_share_chart(self):
        factor=sample()
        group=copy.deepcopy(factor)
        group.update(group=1,label='G1')
        group['baseline_close']='2025-12-30'
        factor['groups']=[group]
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(ValueError,'基点'):
                export_charts({'results':[factor]},Path(temp))


if __name__=='__main__':
    unittest.main()
