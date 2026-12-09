"""Universe routing must keep labels, signals and prices in the same taxonomy."""
from contextlib import redirect_stdout
from io import StringIO
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import openpyxl
import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from rotation import arguments,execute,main,selected_universe,client_data
from rotation_data import WorkbookData
from rotation_universe import UniverseData
from test_data import fixture


def multi_fixture(path):
    fixture(path,count=30)
    wb=openpyxl.load_workbook(path)
    wb['附_行业指数走势'].title='附_申万一级行业指数走势'
    dates=[r[0] for r in wb['策略净值'].iter_rows(min_row=2,values_only=True)]
    codes={
        'sw_l2':[f'80101{i}.SI' for i in range(1,7)],
        'citic_l1':[f'CI00500{i}.WI' for i in range(1,7)],
        'citic_l2':[f'CI00510{i}.WI' for i in range(1,7)]}
    headers=['一级行业','一级行业代码','二级行业','二级行业代码','三级行业','三级行业代码']
    sw=wb.create_sheet('附_申万行业信息');sw.append(headers)
    for i in range(30):
        sw.append([f'行业{i}',f'801{i:03d}.SI',f'行业{i}' if i<6 else None,
                   codes['sw_l2'][i] if i<6 else None,None,None])
    ci=wb.create_sheet('附_中信行业信息');ci.append(headers)
    for i in range(6):ci.append([f'行业{i}',codes['citic_l1'][i],f'行业{i}',codes['citic_l2'][i],None,None])
    for uid,label in [('sw_l2','申万二级'),('citic_l1','中信一级'),('citic_l2','中信二级')]:
        ws=wb.create_sheet(f'附_{label}行业指数走势');ws.append(['date',*codes[uid]])
        for j,day in enumerate(dates):ws.append([day,*[100*(1+.001*(i+1))**j for i in range(6)]])
    wb.save(path);wb.close()
    return dates,codes


class UniverseCliTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.path=self.root/'source.xlsx';self.days,self.codes=multi_fixture(self.path)
        rows=[{'date':d.strftime('%Y-%m-%d'),'available_date':d.strftime('%Y-%m-%d'),
               'industry':f'行业{i}','factor':'用户测试分数','value':6-i}
              for d in (self.days[0],self.days[-2]) for i in range(6)]
        self.client=self.root/'factors.csv';pd.DataFrame(rows).to_csv(self.client,index=False,encoding='utf-8')

    def tearDown(self):self.temp.cleanup()

    def model(self,universe='citic_l2'):
        return {'mode':'custom','universe':universe,'start':'2026-01-02','end':'2026-01-12',
                'factors':[{'source':'client','field':'用户测试分数','direction':'higher','weight':1}],
                'top_n':2,'allocation':{'method':'equal'},'rebalance':'signal_dates'}

    def test_renamed_team_sheet_and_legacy_model_queries_are_preserved(self):
        data=WorkbookData(self.path)
        self.assertTrue(data.audit()['passed'])
        self.assertEqual(data.source['price_sheet'],'附_申万一级行业指数走势')
        self.assertEqual(data.resolve('801000',allow_prices=True),'801000.SI')
        catalog=data.metadata()['universe_catalog']
        self.assertTrue(all(v['available'] for v in catalog.values()))

    def test_each_taxonomy_resolves_same_names_to_its_own_codes(self):
        data=WorkbookData(self.path)
        for uid,codes in self.codes.items():
            with self.subTest(universe=uid):
                args=arguments(['factors','--universe',uid,'--client-factors',str(self.client),
                                '--fields','用户测试分数','--direction','higher','--rebalance','signal_dates',
                                '--top-n','2','--start','2026-01-02','--end','2026-01-12'])
                result=execute(args,data)['results'][0]
                self.assertEqual(result['status'],'ok')
                self.assertEqual(result['model']['universe'],uid)
                self.assertEqual({h['industry'] for h in result['holdings']},set(codes[:2]))
                self.assertEqual({h['industry_name'] for h in result['holdings']},{'行业0','行业1'})
                self.assertEqual(len(result['groups']),5)
                self.assertEqual({h['industry'] for h in result['equal_weight']['holdings']},set(codes))

    def test_no_external_builtin_factors_or_cross_universe_codes(self):
        args=arguments(['factors','--universe','citic_l1','--start','2026-01-02','--end','2026-01-12'])
        with self.assertRaisesRegex(ValueError,'因子'):execute(args,WorkbookData(self.path))
        data=UniverseData(self.path,'sw_l2')
        with self.assertRaises(ValueError):data.resolve(self.codes['citic_l1'][0],allow_prices=True)
        with self.assertRaisesRegex(ValueError,'行业体系不一致'):
            selected_universe(arguments(['backtest','--model','unused.json','--universe','sw_l2']),self.model())

    def test_user_factor_provenance_describes_the_bytes_actually_parsed(self):
        old_hash=hashlib.sha256(self.client.read_bytes()).hexdigest()
        read=pd.read_csv
        def changed_file_after_parsing(*args,**kwargs):
            result=read(*args,**kwargs)
            self.client.write_text('a newly saved file',encoding='utf-8')
            return result
        args=arguments(['factors','--client-factors',str(self.client),'--start','2026-01-02','--end','2026-01-12'])
        with patch('rotation.pd.read_csv',side_effect=changed_file_after_parsing):
            frame,source=client_data(args,UniverseData(self.path,'citic_l1'))
        self.assertEqual(source['sha256'],old_hash)
        self.assertEqual(len(frame),12)

    def test_main_external_route_does_not_require_team_signal_tables(self):
        wb=openpyxl.load_workbook(self.path)
        for name in ['底层信号','历史持仓']:del wb[name]
        wb.save(self.path);wb.close()
        config=self.root/'model.json';config.write_text(json.dumps(self.model(),ensure_ascii=False),encoding='utf-8')
        output=self.root/'report';capture=StringIO()
        with redirect_stdout(capture):
            status=main(['--source',str(self.path),'backtest','--model',str(config),
                         '--client-factors',str(self.client),'--output',str(output)])
        self.assertEqual(status,0,capture.getvalue())
        result=json.loads((output/'result.json').read_text(encoding='utf-8'))
        self.assertEqual(result['model']['universe'],'citic_l2')
        html=(output/'回测报告.html').read_text(encoding='utf-8')
        self.assertIn('中信二级',html);self.assertIn('行业0',html)
        self.assertNotIn('换手',html)
        evidence=openpyxl.load_workbook(output/'回测底稿.xlsx',read_only=True)
        try:
            self.assertEqual(len(evidence.sheetnames),8)
            self.assertTrue(any(r[1]=='行业体系' and r[2]=='中信二级'
                for r in evidence['模型参数'].iter_rows(min_row=8,min_col=2,max_col=4,values_only=True)))
        finally:evidence.close()


if __name__=='__main__':unittest.main()
