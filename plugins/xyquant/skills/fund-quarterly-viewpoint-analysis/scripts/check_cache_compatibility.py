"""Audit-only old semantic-cache compatibility. Never copies E/manager/source/session attributes."""
import argparse,json,sqlite3
from pathlib import Path
from data_access import LocalData
from validate_results import validate
from common import dumps

def audit(old_db,new_data):
    old=sqlite3.connect('file:'+str(Path(old_db).resolve())+'?mode=ro',uri=True);old.row_factory=sqlite3.Row
    checked=eligible=0;rejected=[]
    try:
        for row in old.execute('SELECT * FROM analyses'):
            checked+=1
            try:
                p=json.loads(row['payload_json']);text=new_data.db.execute('SELECT clean_text FROM texts WHERE text_hash=?',(p['text_hash'],)).fetchone()
                if not text:raise ValueError('新数据源无此文本哈希')
                if not new_data.db.execute('SELECT 1 FROM records WHERE period=? AND text_hash=?',(p['period'],p['text_hash'])).fetchone():raise ValueError('报告期或文本不对应')
                validate(p,text[0],p['period'])
                if p['producer']['kind']=='test_mock' and new_data.meta('test_only')!='1':raise ValueError('模拟结果不能复用到真实库')
                eligible+=1
            except Exception as e:rejected.append({'analysis_id':row['analysis_id'],'reason':str(e)})
    finally:old.close()
    return {'old_analyses_checked':checked,'compatible_pure_text_analyses':eligible,'rejected':rejected,'analyses_imported':0,'mode':'audit_only','source_mapping':'若复用，查询时从新records和季度经理表重新关联，绝不复用旧经理字段、来源单元格或会话范围','old_research_reports':'旧报告继续保留为旧源归档，不直接充当新源经理报告'}

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--old-db',required=True);p.add_argument('--new-db',required=True);p.add_argument('--out',required=True);a=p.parse_args();d=LocalData(a.new_db)
    try:Path(a.out).write_text(dumps(audit(a.old_db,d)),encoding='utf-8')
    finally:d.close()
