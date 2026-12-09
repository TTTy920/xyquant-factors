"""构建本地SQLite与新旧核验；不修改源Excel。"""
import argparse,csv,json,sqlite3,os
from pathlib import Path
from collections import Counter,defaultdict
from adapter import ExcelAdapter,METRICS,digest

def build(source,db,old=None,report=None,rules=None):
 source=Path(source).resolve();db=Path(db).resolve()
 if source==db or (old and Path(old).resolve()==db):raise ValueError('输出不得覆盖源文件')
 if db.suffix not in ('.sqlite','.sqlite3','.db'):raise ValueError('数据库输出必须为.sqlite/.sqlite3/.db，不能覆盖Excel')
 config=json.loads(Path(rules or Path(__file__).resolve().parents[1]/'references/rules.json').read_text())
 a=ExcelAdapter(source,True)
 if config['expected_fund_count'] is not None and len(a.base)!=config['expected_fund_count']:raise ValueError('样本数量变化，先调整配置并审核')
 obs=list(a.observations());mgr=list(a.managers());db.parent.mkdir(parents=True,exist_ok=True);tmp=db.with_suffix('.building.sqlite');tmp.unlink(missing_ok=True)
 c=sqlite3.connect(tmp)
 c.executescript('''CREATE TABLE funds(code TEXT PRIMARY KEY,name TEXT,category TEXT,inception TEXT);
 CREATE TABLE observations(code TEXT,period TEXT,metric TEXT,value REAL,raw_json TEXT,raw_type TEXT,raw_state TEXT,status TEXT,raw_field TEXT,sheet TEXT,cell TEXT,number_format TEXT,raw_xml TEXT,version TEXT,PRIMARY KEY(code,period,metric));
 CREATE TABLE manager_snapshots(code TEXT,period TEXT,names_json TEXT,raw_json TEXT,raw_type TEXT,status TEXT,sheet TEXT,cell TEXT,number_format TEXT,version TEXT,PRIMARY KEY(code,period));
 CREATE TABLE manager_names(code TEXT,period TEXT,name TEXT,PRIMARY KEY(code,period,name));
 CREATE INDEX manager_lookup ON manager_names(name,period,code);
 CREATE INDEX observation_lookup ON observations(period,metric,status,code);
 CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT);''')
 c.executemany('INSERT INTO funds VALUES(:code,:name,:category,:inception)',a.base.values())
 c.executemany('INSERT INTO observations VALUES(:code,:period,:metric,:value,:raw_json,:raw_type,:raw_state,:status,:raw_field,:sheet,:cell,:number_format,:raw_xml,:version)',obs)
 for x in mgr:
  c.execute('INSERT INTO manager_snapshots VALUES(?,?,?,?,?,?,?,?,?,?)',(x['code'],x['period'],json.dumps(x['names'],ensure_ascii=False),x['raw_json'],x['raw_type'],x['status'],x['sheet'],x['cell'],x['number_format'],x['version']))
  if x['status']=='available':c.executemany('INSERT INTO manager_names VALUES(?,?,?)',[(x['code'],x['period'],n) for n in x['names']])
 metadata={'version':a.sha256,'source_file':source.name,'periods':a.periods,'manager_periods':sorted({x['period'] for x in mgr}),'latest_contribution_period':max(a.periods),'latest_manager_snapshot':max(x['period'] for x in mgr),'metric_map':METRICS,'prototype_version':'0.2.1','rules_at_build':config}
 c.executemany('INSERT INTO metadata VALUES(?,?)',[(k,json.dumps(v,ensure_ascii=False)) for k,v in metadata.items()]);c.commit();assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok';c.close()
 diffs=[];oldhash=None;oldbase=[]
 if old:
  b=ExcelAdapter(old);oldhash=b.sha256;prev={(x['code'],x['period'],x['metric']):x for x in b.observations()};curr={(x['code'],x['period'],x['metric']):x for x in obs}
  for key in sorted(set(prev)|set(curr)):
   x=prev.get(key);y=curr.get(key)
   if x is None or y is None:typ='key_added' if x is None else 'key_removed';delta=None
   else:
    delta=(y['value']-x['value']) if x['value'] is not None and y['value'] is not None else None
    if x['raw_type']!=y['raw_type']:typ='type_changed'
    elif x['raw_json']!=y['raw_json']:typ='numeric_over_1e-12' if delta is not None and abs(delta)>1e-12 else 'numeric_precision_only' if delta is not None else 'text_changed'
    elif x['raw_xml']!=y['raw_xml']:typ='xml_lexical_only'
    else:continue
   diffs.append({'code':key[0],'period':key[1],'metric':key[2],'difference_kind':typ,'delta':delta,'old_type':x['raw_type'] if x else None,'new_type':y['raw_type'] if y else None,'old_value_json':x['raw_json'] if x else None,'new_value_json':y['raw_json'] if y else None,'old_sheet':x['sheet'] if x else None,'old_cell':x['cell'] if x else None,'new_sheet':y['sheet'] if y else None,'new_cell':y['cell'] if y else None})
  for code in set(a.base)|set(b.base):
   if code not in a.base or code not in b.base or any(a.base[code][k]!=b.base[code][k] for k in ['name','category','inception']):oldbase.append(code)
  assert digest(old)==b.sha256
 coverage=[]
 for p in a.periods:
  group=[x for x in mgr if x['period']==p];available=[x for x in group if x['status']=='available'];coverage.append({'period':p,'total':len(group),'available':len(available),'coverage':len(available)/len(group),'co_managed':sum(len(x['names'])>1 for x in available),'unavailable':len(group)-len(available),'duplicate_tokens':sum(len(x['duplicates']) for x in group)})
 output={'source_file':source.name,'sha256':a.sha256,'old_sha256':oldhash,'layouts':a.layouts,'fund_count':len(a.base),'categories':dict(Counter(x['category'] for x in a.base.values())),'periods':a.periods,'observation_count':len(obs),'raw_states':dict(Counter(x['raw_state'] for x in obs)),'research_states':dict(Counter(x['status'] for x in obs)),'manager_coverage':coverage,'manager_separator_characters':dict(Counter(ch for x in mgr for ch in json.loads(x['raw_json']) if ch in ',，、;；\n')) if all(isinstance(json.loads(x['raw_json']),str) for x in mgr) else dict(Counter(ch for x in mgr if isinstance(json.loads(x['raw_json']),str) for ch in json.loads(x['raw_json']) if ch in ',，、;；\n')),'duplicate_manager_cells':[x for x in mgr if x['duplicates']],'manager_names_count':len(set(n for x in mgr for n in x['names'])),'old_basic_changes':oldbase,'old_value_differences':dict(Counter(x['difference_kind'] for x in diffs)),'max_abs_numeric_difference':max([abs(x['delta']) for x in diffs if x['delta'] is not None] or [0]),'input_unchanged':digest(source)==a.sha256}
 output['manager_raw_type_counts']=dict(Counter(x['raw_type'] for x in mgr))
 output['manager_raw_markers']={label:sum(predicate(json.loads(x['raw_json'])) for x in mgr) for label,predicate in {'numeric_zero':lambda v:type(v) in (int,float) and v==0,'text_zero':lambda v:v=='0','dash':lambda v:v=='-','blank':lambda v:v is None,'boolean':lambda v:type(v) is bool}.items()}
 namefunds=defaultdict(set)
 for x in mgr:
  for name in x['names']:namefunds[name].add(x['code'])
 output['names_associated_with_multiple_funds']=sum(len(v)>1 for v in namefunds.values())
 assert output['input_unchanged']
 if report:
  report=Path(report);report.mkdir(parents=True,exist_ok=True);(report/'adaptation.json').write_text(json.dumps(output,ensure_ascii=False,indent=2))
  with (report/'new_old_differences.csv').open('w',newline='',encoding='utf-8-sig') as fp:
   keys=list(diffs[0]) if diffs else ['code','period','metric','difference_kind'];writer=csv.DictWriter(fp,keys);writer.writeheader();writer.writerows(diffs)
 os.replace(tmp,db)
 return output
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--input',required=True);p.add_argument('--old');p.add_argument('--db',required=True);p.add_argument('--report');p.add_argument('--rules');a=p.parse_args();print(json.dumps(build(a.input,a.db,a.old,a.report,a.rules),ensure_ascii=False,indent=2))
