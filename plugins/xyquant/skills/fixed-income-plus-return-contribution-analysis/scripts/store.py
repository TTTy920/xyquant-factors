"""可替换的规范化读取契约；SQLite实现，不包含研究过滤与排序。"""
from pathlib import Path
from typing import Protocol
import json,sqlite3
class DataStore(Protocol):
 def metadata(self)->dict:...
 def funds(self)->list[dict]:...
 def observations(self,codes:list[str],periods:list[str],metrics:list[str])->list[dict]:...
 def manager_snapshot(self,code:str,period:str)->dict|None:...
 def manager_matches(self,code:str,period:str,name:str)->bool:...
 def close(self):...
class SQLiteStore:
 def __init__(self,path):
  self.path=Path(path).resolve()
  if not self.path.is_file():raise ValueError('找不到本地数据库，请先build_data')
  self.con=sqlite3.connect(self.path.as_uri()+'?mode=ro',uri=True);self.con.row_factory=sqlite3.Row
 def metadata(self):
  meta={r['key']:json.loads(r['value']) for r in self.con.execute('SELECT * FROM metadata')}
  # 旧版可信本地库迁移：只读从真实快照表取得日期，不以收益期或配置猜测经理期。
  if 'manager_periods' not in meta:meta['manager_periods']=[r[0] for r in self.con.execute('SELECT DISTINCT period FROM manager_snapshots ORDER BY period')]
  return meta
 def funds(self):return [dict(r) for r in self.con.execute('SELECT * FROM funds')]
 def observations(self,codes,periods,metrics):
  output=[]
  if not codes or not periods or not metrics:return output
  for start in range(0,len(codes),400):
   chunk=codes[start:start+400];args=chunk+periods+metrics
   sql='SELECT * FROM observations WHERE code IN ('+','.join('?' for _ in chunk)+') AND period IN ('+','.join('?' for _ in periods)+') AND metric IN ('+','.join('?' for _ in metrics)+')'
   for r in self.con.execute(sql,args):
    x=dict(r);x['raw_value']=json.loads(x.pop('raw_json'));output.append(x)
  return output
 def manager_snapshot(self,code,period):
  r=self.con.execute('SELECT * FROM manager_snapshots WHERE code=? AND period=?',(code,period)).fetchone()
  if not r:return None
  x=dict(r);x['names']=json.loads(x.pop('names_json'));x['raw_value']=json.loads(x.pop('raw_json'));return x
 def manager_matches(self,code,period,name):return self.con.execute('SELECT 1 FROM manager_names WHERE code=? AND period=? AND name=?',(code,period,name)).fetchone() is not None
 def close(self):self.con.close()
