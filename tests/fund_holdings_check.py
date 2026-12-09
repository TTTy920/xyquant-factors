"""Run in an isolated interpreter so the original skill's module names stay isolated."""
import argparse,json,sys,tempfile
from pathlib import Path
from unittest.mock import patch
from openpyxl import Workbook
import pyarrow as pa
import pyarrow.parquet as pq

ROOT=Path(__file__).resolve().parents[1]
SKILL=ROOT/'plugins/xyquant/skills/fund-holdings-allocation-research'
sys.path.insert(0,str(SKILL/'scripts'))
import mcp_analyze as adapter
import analyze as original

def book(path,sheet,rows,columns):
    w=Workbook();s=w.active;s.title=sheet;s.append(columns)
    for row in rows:s.append([row.get(c) for c in columns])
    w.save(path);w.close()

def main():
    with tempfile.TemporaryDirectory() as temp:
        root=Path(temp);catalog=[{'证券代码':c,'证券简称':n,'是否初始基金':flag,'投资类型(二级分类)':'增强指数型基金','跟踪指数代码':'000300.SH','跟踪指数名称':'沪深300','业绩比较基准':'沪深300指数*95%+存款利率*5%'} for c,n,flag in [('000001.OF','测试A','是'),('000002.OF','测试C','否')]]
        master=[{'基金代码':c,'基金简称':n,'基金全称':n,'初始基金代码':'000001.OF','是否初始基金':flag} for c,n,flag in [('000001.OF','测试A','是'),('000002.OF','测试C','否')]]
        columns={'fund_catalog':list(catalog[0]),'fund_master':list(master[0])}
        config={k:root/(k+'.xlsx') for k in columns}
        book(config['fund_catalog'],'全部基金',catalog,columns['fund_catalog']);book(config['fund_master'],'Sheet1',master,columns['fund_master'])
        holdings={};industry=[];indices=[]
        for scope in ('full','heavy'):
            rows=[]
            for period,published,weights in [('20251231','20260330',[.4,.6]),('20260630','20260828',[.6,.4]),('20260930','20261028',[.2,.1])]:
                for rank,(code,weight) in enumerate(zip(['600001.SH','00700.HK'],weights),1):
                    rows.append({'基金代码':'000001.OF','报告期':period,'信息发布日期':published,'股票代码':code,'序号':rank,'占股票总市值比例':weight,'占资产净值比例':weight*.9,'股票总仓位':.9,'持股数量(股)':100.,'市值(元)':200.})
            holdings[scope]=rows;path=root/(scope+'.parquet');pq.write_table(pa.Table.from_pylist(rows),path);config[scope+'_holdings']=path
        for period in ('2025-12-31','2026-06-30','2026-09-30'):
            for code,name,sector,weight in [('600001.SH','股票甲','银行',50.),('00700.HK','股票乙','传媒',50.)]:
                industry.append({'date':period,'wind_code':code,'sw1':sector})
                indices.append({'date':period,'index':'000300.SH','wind_code':code,'sec_name':name,'i_weight':weight})
        config['industry']=root/'industry.xlsx';book(config['industry'],'Sheet1',industry,['date','wind_code','sw1'])
        version='index-'+'a'*32;pages=[]
        for period in ('2025-12-31','2026-06-30','2026-09-30'):
            rows=[r for r in indices if r['date']==period]
            q=dict(dataset='constituents',index_code='000300.SH',date=period,data_version=version,offset=0,limit=200)
            pages.append(dict(dataset='constituents',delivery='inline',data_version=version,query=q,offset=0,limit=200,rows=rows,total_rows=2,returned_rows=2,next_offset=None,next_request=None))
        pagefile=root/'indices.json';pagefile.write_text(json.dumps(pages),encoding='utf-8')
        configfile=root/'config.json';configfile.write_text(json.dumps({k:str(v) for k,v in config.items()}),encoding='utf-8')
        class Fake:
            def __init__(self,tool):self.tool=tool;self.version=version;self.catalog={'metadata_columns':columns}
            def require_catalog(self):pass
            def query(self,**q):
                d=q['dataset']
                if d=='funds':return {'rows':[{'source':k,'source_row':i+2,'values_json':json.dumps(row,ensure_ascii=False)} for k,values in [('fund_catalog',catalog),('fund_master',master)] for i,row in enumerate(values)]}
                if d.startswith(('full_','heavy_')):
                    rows=holdings[d.split('_')[0]]
                    if d.endswith('_dates'):return {'rows':[{'报告期':r['报告期'],'信息发布日期':r['信息发布日期']} for r in rows]}
                    return {'rows':[r for r in rows if r['报告期']==q['date'].replace('-','')]}
                if d=='indices':return {'rows':[{'index_code':'000300.SH','index_names':['沪深300']}]}
                if d in ('index_dates','industry_dates'):return {'rows':[{'date':p} for p in ('2025-12-31','2026-06-30','2026-09-30')]}
                if d=='constituents':return {'rows':[r for r in indices if r['date']==q['date']]}
                if d=='industry':return {'rows':[r for r in industry if r['date']==q['date'] and r['wind_code'] in q['codes']]}
                raise AssertionError(q)
        scenarios=[('resolve',{}),('holdings',{}),('profile',{}),('compare',{}),('compare',{'scope':'heavy'}),('changes',{}),('compare',{'date':'2025-12'}),('compare',{'as_of':'2026-08-01'}),('changes',{'start':'2025-12-31','date':'2026-06-30'})]
        for action,extra in scenarios:
            args=argparse.Namespace(action=action,project=root,fund='000002.OF',config=configfile,index_pages=pagefile,scope=None,date=None,start=None,as_of=None,benchmark=None,out_dir=None,no_plot=True)
            for k,v in extra.items():setattr(args,k,v)
            expected=original.run(args)
            with patch.object(adapter,'Reader',side_effect=lambda _,tool:Fake(tool)):actual=adapter.run(args)
            assert actual==expected,(action,extra,actual,expected)
            assert not list((root/'xyquant-data/inputs/fund-holdings').glob('.selected-*'))
        # An incomplete disclosure must not become available simply by dropping later rows.
        dates=[{'报告期':'20260630','信息发布日期':'20260801'},{'报告期':'20260630','信息发布日期':'20260828'},{'报告期':'20251231','信息发布日期':'20260330'}]
        assert adapter.select_period(dates,'full',as_of='2026-08-15')=='2025-12-31'
        assert adapter.select_period(dates,'full',as_of='2026-08-28')=='2026-06-30'
        print(json.dumps({'passed':True,'original_equivalence_scenarios':len(scenarios),'disclosure_boundary':True,'temporary_inputs_cleaned':True}))
if __name__=='__main__':main()
