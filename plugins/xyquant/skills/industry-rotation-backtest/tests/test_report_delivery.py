"""Delivery evidence must match the engine, remain portable, and avoid unsafe cells."""
from copy import deepcopy
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
import sys
import tempfile
import unittest

import openpyxl
import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from rotation_data import WorkbookData
from rotation_study import run_portfolio_study,study_rows
from rotation_evaluation import evaluate_result
from rotation_report import export_report,ORDER,_parameters,_top_note,_annual_panel
from rotation_report_charts import daily_frames
from test_data import fixture


class ReportParser(HTMLParser):
    def __init__(self,text):
        super().__init__();self.tables=[];self.selects=[];self.series_rows=[]
        self.table=None;self.row=None;self.cell=None
        self.feed(text)

    def handle_starttag(self,tag,attrs):
        attrs=dict(attrs)
        if tag=='table':self.table=[]
        if tag=='tr':
            self.row=[]
            if 'data-series' in attrs:self.series_rows.append(attrs)
        if tag in {'th','td'}:self.cell=[]
        if tag=='select':self.selects.append({'attributes':attrs,'options':[]})
        if tag=='option':self.selects[-1]['options'].append(attrs)

    def handle_data(self,data):
        if self.cell is not None:self.cell.append(data)

    def handle_endtag(self,tag):
        if tag in {'th','td'}:
            self.row.append(''.join(self.cell));self.cell=None
        if tag=='tr':self.table.append(self.row);self.row=None
        if tag=='table':self.tables.append(self.table);self.table=None


class ReportDeliveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cls.root=Path(cls.temp.name)
        fixture(cls.root/'source.xlsx',count=30)
        cls.data=WorkbookData(cls.root/'source.xlsx')
        cls.config={'mode':'custom','name':'技术面50%＋资金流50% TOP5 <script>bad()</script>',
                    'start':'2026-01-02','end':'2026-01-12',
                    'factors':[{'source':'builtin','field':f,'direction':'lower','weight':.5}
                               for f in ['技术面排名','资金流排名']],
                    'top_n':5,'allocation':{'method':'equal'},'rebalance':'signal_dates'}
        cls.study=run_portfolio_study(cls.data,cls.config)
        cls.study['holdings'][0]['industry_name']='=HYPERLINK("https://bad.invalid")'
        cls.delivery=export_report(cls.study,cls.root/'delivery')
        cls.workbook=openpyxl.load_workbook(cls.delivery['workbook'],data_only=False)

    @classmethod
    def tearDownClass(cls):
        cls.workbook.close()
        cls.temp.cleanup()

    def test_html_is_complete_self_contained_and_only_shows_requested_source(self):
        html=Path(self.delivery['report']).read_text(encoding='utf-8')
        for title in ['模型参数及设定','全区间表现','分年度收益表现','净值走势',
                      '最新一期持仓','分年度完整回测指标']:
            self.assertIn(title,html)
        self.assertIn('<footer>来源：兴证金工</footer>',html)
        self.assertNotIn(self.study['source']['sha256'],html)
        self.assertNotIn('source_rows',html)
        self.assertNotIn('<script>bad()',html)
        self.assertIn('&lt;script&gt;bad()',html)
        self.assertNotIn('换手',html)
        self.assertNotIn('turnover',html)
        self.assertIn('<h3>6. 分年度完整回测指标</h3>',html)
        self.assertEqual(html.count('src="data:image/png;base64,'),3)
        self.assertEqual(self.delivery['report_version'],'report-delivery-v3')
        self.assertEqual({c['kind'] for c in self.delivery['charts']},
                         {'groups-nav','portfolio-nav','excess-nav'})
        for chart in self.delivery['charts']:
            self.assertGreater(Path(chart['path']).stat().st_size,1000)
            self.assertTrue(Path(chart['svg_path']).is_file())

    def test_concise_parameters_preserve_actual_counts_and_nondefault_rules(self):
        parameters=_parameters(self.study)
        self.assertEqual(dict(parameters)['选取行业数'],'5/30')
        self.assertEqual(dict(parameters)['因子'],'技术面排名权重50%；资金流排名权重50%')
        self.assertEqual(len([r for r in parameters if r[0]=='因子']),1)
        for removed in ['实际收益区间','因子输入','候选行业数','行业等权基准','合成排序','交易时序']:
            self.assertNotIn(removed,dict(parameters))
        changing=deepcopy(self.study)
        last=max(h['rebalance_date'] for h in changing['equal_weight']['holdings'])
        candidates=changing['equal_weight']['holdings']
        removed=next(h for h in candidates if h['rebalance_date']==last)
        candidates.remove(removed)
        changing['model']['missing_policy']='drop_industry'
        self.assertEqual(dict(_parameters(changing))['选取行业数'],'5/29–30')
        self.assertEqual(dict(_parameters(changing))['缺失处理'],'剔除所需因子缺失行业')
        changing['model']['factors'][0].update(source='client',direction='higher')
        self.assertIn('数值越大越优',dict(_parameters(changing))['因子'])

    def test_construction_note_matches_equal_rank_weights_and_workbook_rules(self):
        self.assertEqual(_top_note(self.study),'注：多头行业组合为综合排名最靠前的5个行业，等权持有。')
        weighted=deepcopy(self.study)
        weighted['model']['allocation']={'method':'rank_weights','weights':[.6,.1,.1,.1,.1]}
        self.assertIn('按排名依次配置60%、10%、10%、10%、10%',_top_note(weighted))
        self.assertNotIn('等权',_top_note(weighted))
        weighted['model']['group_selection']={'groups':5,'group':2}
        self.assertIn('分为5组后的G2行业',_top_note(weighted))
        weighted['model']['mode']='workbook'
        self.assertNotIn('最靠前',_top_note(weighted))

    def test_holdings_are_compact_with_codes_and_annual_filter_preserves_every_row(self):
        html=Path(self.delivery['report']).read_text(encoding='utf-8')
        parsed=ReportParser(html)
        top_table=next(t for t in parsed.tables if '行业代码' in t[0])
        last=max(h['rebalance_date'] for h in self.study['holdings'])
        expected=[h for h in self.study['holdings'] if h['rebalance_date']==last]
        self.assertEqual([r[1] for r in top_table[1:]],[h['industry'] for h in expected])
        compact=next(t for t in parsed.tables if t[0]==['组合','行业'])
        self.assertEqual(len(compact),7)
        self.assertEqual([r[0] for r in compact[1:]],['G1','G2','G3','G4','G5','行业等权'])
        self.assertTrue(all('、' in r[1] for r in compact[1:]))
        self.assertNotIn('<details',html)
        for note in ['年化按252交易日','红色表示正收益','*表示部分年度','2026年：']:
            self.assertNotIn(note,html)
        self.assertIn('2026（部分）',html)
        self.assertEqual(len(parsed.selects),1)
        options=parsed.selects[0]['options']
        self.assertEqual([o['value'] for o in options if 'selected' in o],['top'])
        self.assertEqual({o['value'] for o in options},set(ORDER)|{'all'})
        self.assertEqual(len(parsed.series_rows),len(study_rows(self.study)[1]))
        self.assertTrue(all('hidden' not in attrs for attrs in parsed.series_rows))

    def test_annual_filter_only_offers_series_with_annual_records(self):
        summary,annual,_=study_rows(self.study)
        remaining=[r for r in annual if not r['series_key'].startswith('G')]
        panel={'keys':ORDER,'labels':{r['series_key']:r['series_label'] for r in summary},'annual':remaining}
        parsed=ReportParser(_annual_panel(panel,1))
        offered={o['value'] for o in parsed.selects[0]['options']}
        self.assertEqual(offered,{'all','top','equal_weight','benchmark_800r','excess_equal_weight','excess_800r'})
        self.assertEqual(len(parsed.series_rows),len(remaining))

    def test_excel_metrics_nav_and_all_holdings_match_engine(self):
        wb=self.workbook
        self.assertEqual(wb.sheetnames,['全区间表现','年度收益','年度完整指标','模型参数',
                                       '最新持仓','每期持仓','每日净值','月度明细'])
        summary,annual,monthly=study_rows(self.study)
        ws=wb['全区间表现']
        self.assertEqual(ws.max_row,17)
        for i,row in enumerate(summary,8):
            self.assertEqual(ws.cell(i,3).value,row['series_label'])
            self.assertAlmostEqual(ws.cell(i,4).value,row['total_return'])
            self.assertEqual(ws.cell(i,4).number_format,'0.00%')
        nav=daily_frames(self.study)
        ws=wb['每日净值']
        self.assertEqual(ws.max_row,len(nav)+7)
        for i,(day,row) in enumerate(nav.iterrows(),8):
            self.assertEqual(ws.cell(i,3).value,day.to_pydatetime())
            for j,key in enumerate(ORDER,4):self.assertAlmostEqual(ws.cell(i,j).value,row[key])
        expected=sum(len(p['holdings']) for p in self.study['groups']+[self.study,self.study['equal_weight']])
        self.assertEqual(wb['每期持仓'].max_row,expected+7)
        self.assertEqual(wb['月度明细'].max_row,len(monthly)+7)
        # All 7 investable portfolios are represented; synthetic excess has no fabricated holdings.
        self.assertEqual(len({r[2].value for r in wb['每期持仓'].iter_rows(min_row=8)}),7)

    def test_excel_is_readable_typed_and_has_no_executable_formula(self):
        wb=self.workbook
        self.assertEqual(wb['年度收益'].freeze_panes,'D8')
        self.assertEqual(len(wb['年度收益'].conditional_formatting),1)
        self.assertIsInstance(wb['年度完整指标']['E8'].value,datetime)
        self.assertGreater(wb['全区间表现'].row_dimensions[8].height,14)
        self.assertTrue(wb['全区间表现']['B8'].alignment.wrap_text)
        injected=[c for row in wb['每期持仓'].iter_rows() for c in row
                  if isinstance(c.value,str) and 'HYPERLINK' in c.value]
        self.assertTrue(injected)
        self.assertTrue(all(c.value.startswith("'=") and c.data_type=='s' for c in injected))
        for sheet in wb:
            self.assertFalse(sheet.sheet_view.showGridLines)
            for row in sheet.iter_rows():
                self.assertFalse(any(c.data_type in {'f','e'} for c in row))
                self.assertFalse(any('换手' in str(c.value) or 'turnover' in str(c.value) for c in row))

    def test_nav_delivery_does_not_require_or_expose_turnover_data(self):
        study=deepcopy(self.study)
        for portfolio in study['groups']+[study,study['equal_weight']]:
            for row in portfolio['daily']:row.pop('turnover',None)
        nav=daily_frames(study)
        pd.testing.assert_frame_equal(nav,daily_frames(self.study))
        self.assertEqual(set(nav.columns),set(ORDER))

    def test_missing_benchmark_is_not_replaced_with_zero(self):
        study=deepcopy(self.study)
        for row in study['daily']:
            row['benchmark_return']=row['benchmark_nav']=None
        study['evaluation']=evaluate_result(study,self.data.prices.index)
        nav=daily_frames(study)
        self.assertNotIn('benchmark_800r',nav)
        self.assertNotIn('excess_800r',nav)
        self.assertIn('excess_equal_weight',nav)
        summary,_,_=study_rows(study)
        benchmark=next(r for r in summary if r['series_key']=='benchmark_800r')
        self.assertIsNone(benchmark['total_return'])

    def test_multifactor_bundle_keeps_each_study_and_unique_chart_paths(self):
        a=deepcopy(self.study);b=deepcopy(self.study)
        a.update(status='ok',field='技术面排名');b.update(status='ok',field='资金流排名')
        delivery=export_report({'results':[a,b]},self.root/'multiple')
        self.assertEqual(len({c['path'] for c in delivery['charts']}),6)
        parsed=ReportParser(Path(delivery['report']).read_text(encoding='utf-8'))
        self.assertEqual([s['attributes']['id'] for s in parsed.selects],['annual-filter-1','annual-filter-2'])
        self.assertEqual(len(parsed.series_rows),2*len(study_rows(self.study)[1]))
        wb=openpyxl.load_workbook(delivery['workbook'],read_only=True)
        try:
            self.assertEqual(wb['全区间表现'].max_row,27)
            self.assertEqual(wb['每日净值'].max_row,2*len(self.study['daily'])+7)
        finally:wb.close()


if __name__=='__main__':unittest.main()
