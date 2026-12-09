"""首次初始化与候选数据更新；已有授权库直接只读使用。"""
import argparse,json
from pathlib import Path
from build_data import build
from query import Engine,QueryError

def prepare(db,excel=None,mode='auto',authorized=False,rules=None,previous_db=None,report=None):
 if mode not in ('auto','initialize','update'):raise QueryError('mode限auto/initialize/update')
 db=Path(db)
 if db.is_file() and mode=='auto':
  e=Engine(db,rules)
  try:return {'status':'ready','source':'existing_authorized_database','metadata':e.run({'action':'metadata'})}
  finally:e.close()
 if db.exists():raise QueryError('不覆盖已有库；更新请指定新的候选数据库路径')
 if not excel or not Path(excel).is_file():return {'status':'configuration_required','message':'无可访问数据源，请配置授权数据库或Excel路径'}
 if not authorized:return {'status':'initialization_authorization_required','message':'已有授权Excel，尚需本地建库授权；已有任务授权可直接传authorized=True，无需重复确认'}
 previous=None
 if mode=='update':
  if not previous_db or not Path(previous_db).is_file():raise QueryError('更新需要previous_db用于版本追溯')
  e=Engine(previous_db,rules)
  try:previous=e.meta['version']
  finally:e.close()
 result=build(excel,db,report=report,rules=rules)
 e=Engine(db,rules)
 try:metadata=e.run({'action':'metadata'})
 finally:e.close()
 return {'status':'candidate_ready' if mode=='update' else 'ready','source':'authorized_excel','previous_data_version':previous,'metadata':metadata,'build_audit':result,'activated':False if mode=='update' else True}
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--db',required=True);p.add_argument('--excel');p.add_argument('--mode',choices=['auto','initialize','update'],default='auto');p.add_argument('--authorize-build',action='store_true');p.add_argument('--previous-db');p.add_argument('--report');p.add_argument('--rules');a=p.parse_args()
 print(json.dumps(prepare(a.db,a.excel,a.mode,a.authorize_build,a.rules,a.previous_db,a.report),ensure_ascii=False,indent=2))
