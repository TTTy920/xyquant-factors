"""按需导出已有查询JSON；不访问全库、不覆盖文件、xlsx无需Node。"""
import argparse,csv,io,json,tempfile
from pathlib import Path
METRIC_LABELS={'equity_investment_contribution':'股票投资贡献','dividend_contribution':'股息贡献','equity_capital_gain_contribution':'股票资本利得贡献','bond_investment_contribution':'债券投资贡献','coupon_contribution':'票息贡献','bond_capital_gain_contribution':'债券资本利得贡献'}
def flatten(result):
 rows=[]
 for r in result.get('records',[]):
  for o in r.get('observations',[r]):
   x={k:v for k,v in r.items() if k!='observations'}|o
   if 'metric' in x:x['metric_label']=METRIC_LABELS.get(x['metric'],x['metric'])
   snap=x.get('manager_snapshot')
   if snap is not None:
    x.update({'manager_names':'、'.join(snap.get('names',[])),'manager_period':snap.get('period',x.get('period')),'manager_status':snap.get('status'),'manager_sheet':snap.get('sheet'),'manager_cell':snap.get('cell'),'manager_raw_type':snap.get('raw_type'),'manager_raw_value':snap.get('raw_value'),'manager_version':snap.get('version',result.get('data_version'))})
   x.setdefault('version',result.get('data_version'));rows.append(x)
 return rows
def table_rows(result):
 rows=flatten(result)
 keys=['code','name','category','inception','period','metric_label','metric','raw_field','value','display_percent','is_true_zero','rounded_display_zero','status','manager_names','manager_period','manager_status','raw_type','raw_state','raw_value','sheet','cell','number_format','raw_xml','version','manager_sheet','manager_cell','manager_raw_type','manager_raw_value','manager_version','position','competition_rank','tie_count','valid_n','mean','sample_std','positive_count','negative_count','zero_count','positive_ratio','max_positive_streak','trailing_positive_streak','min','max','delta_percentage_points','prior_period']
 if any('sort_metric' in r and r['sort_metric']!=r.get('metric') for r in rows):keys[5:5]=['sort_metric','sort_value']
 keys=[k for k in keys if any(k in r for r in rows)] or ['code','period','status']
 def primitive(v):return json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v
 return [keys]+[[primitive(r.get(k)) for k in keys] for r in rows]
def export(result,out,kind,max_rows=5000):
 if kind not in ('csv','xlsx','trend','bar','html'):raise ValueError('format仅csv/xlsx/trend/bar/html')
 if type(max_rows) is not int or max_rows<1:raise ValueError('导出行数上限须为正整数')
 out=Path(out);matrix=table_rows(result)
 if len(matrix)-1>max_rows:raise ValueError('结果超出授权导出行数上限，请缩小查询范围')
 sidecar=out.with_suffix(out.suffix+'.source.json');files={sidecar:json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False).encode('utf8')}
 if kind=='csv':
  s=io.StringIO(newline='');csv.writer(s).writerows(matrix);files[out]=s.getvalue().encode('utf-8-sig')
 elif kind=='xlsx':
  from xlsx_export import xlsx_bytes
  files[out]=xlsx_bytes(result,matrix)
 elif kind=='html':
  from html_report import render_report
  html,view=render_report(result);files[out]=html.encode('utf8');files[out.with_suffix(out.suffix+'.view.json')]=json.dumps(view,ensure_ascii=False,indent=2,allow_nan=False).encode('utf8')
 else:
  from plotting import plot
  source=flatten(result)
  if not source or any('metric' not in r or 'value' not in r for r in source):raise ValueError('图表需要观察记录；经理快照不可直接绘图')
  with tempfile.TemporaryDirectory() as temp:
   image=Path(temp)/'chart.png';plotted=plot(source,image,kind);files[out]=image.read_bytes()
  files[out.with_suffix(out.suffix+'.plot.json')]=json.dumps({'result_ref':result['result_ref'],'unit':'原始比例绘图为百分比，缺失断线','plotted_records':plotted},ensure_ascii=False,indent=2,allow_nan=False).encode('utf8')
 out.parent.mkdir(parents=True,exist_ok=True)
 if any(p.exists() for p in files):raise FileExistsError('输出或伴随文件已存在；不会覆盖已有文件')
 created=[]
 try:
  for p,content in files.items():
   with p.open('xb') as fp:created.append(p);fp.write(content)
 except Exception:
  for p in created:p.unlink(missing_ok=True)
  raise
 return {'output':str(out),'result_ref':result['result_ref'],'data_version':result['data_version'],'exported_rows':len(matrix)-1,'source_sidecar':str(sidecar)}
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--input',required=True);p.add_argument('--output',required=True);p.add_argument('--format',required=True,choices=['csv','xlsx','trend','bar','html']);p.add_argument('--rules');a=p.parse_args();rules=json.loads(Path(a.rules or Path(__file__).resolve().parents[1]/'references/rules.json').read_text());print(json.dumps(export(json.loads(Path(a.input).read_text()),a.output,a.format,rules['max_export_rows']),ensure_ascii=False))
