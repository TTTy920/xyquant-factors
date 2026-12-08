"""Quarterly roster parsing: exact names; comma is the observed source delimiter."""
import json
MISSING={'','0','00','null','none','fetching','fetching...','nan'}
def parse_managers(value):
    if value is None or isinstance(value,(int,float)) and not isinstance(value,bool) and value==0:return []
    text=str(value).strip()
    if text.lower() in MISSING:return []
    names=[]
    for token in text.split(','):
        name=token.strip()
        if not name:continue
        if name.lower() in MISSING:raise ValueError('非空经理名单内混入占位符，需核验，未推断姓名')
        if name not in names:names.append(name)
    return names

ATTRIBUTION='季报观点属于基金产品或管理团队公开披露材料；季度名单关联不代表该经理独立表达，不推断精确任职起止日期。姓名无唯一人员ID，同名人员可能无法区分。'

def record_managers(data,record_id,matched_manager=None):
    r=data.db.execute('SELECT * FROM quarterly_manager_lists WHERE record_id=?',(record_id,)).fetchone()
    if not r:return {'period_manager_list':None,'period_managers':[],'manager_count':0,'co_managed':None,'manager_roster_status':'季度名单未提供','matched_manager':matched_manager,'attribution_note':ATTRIBUTION,'data_version':data.meta('data_version','legacy-unversioned')}
    d=dict(r);names=json.loads(d['names_json'])
    return {'period_manager_list':json.loads(d['manager_list_original']),'period_managers':names,'manager_count':d['manager_count'],'co_managed':d['manager_count']>1 if names else None,'manager_roster_status':'有效' if names else '缺失','matched_manager':matched_manager,'manager_source_file':d['source_file'],'manager_source_sheet':d['source_sheet'],'manager_source_cell':d['source_cell'],'data_version':d['data_version'],'attribution_note':ATTRIBUTION}
