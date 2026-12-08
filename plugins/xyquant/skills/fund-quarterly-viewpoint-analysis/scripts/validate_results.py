"""Dependency-free validator for the bundled JSON Schema subset + evidence/provenance checks."""
import argparse,json,re,sys
from pathlib import Path
from common import ROOT,OBJECTS,RULE_VERSION,TAXONOMY,rules_hash,digest,dumps,add_db_argument
from data_access import LocalData

SCHEMA=json.loads((ROOT/'references/output-schema.json').read_text(encoding='utf-8'))

def check_schema(value,schema,path='$'):
    if '$ref' in schema:schema=SCHEMA['$defs'][schema['$ref'].split('/')[-1]]
    if 'const' in schema and value!=schema['const']:raise ValueError(f'{path}: const不匹配')
    if 'enum' in schema and value not in schema['enum']:raise ValueError(f'{path}: 枚举值错误：{value}')
    types=schema.get('type');types=[types] if isinstance(types,str) else types
    testers={'object':lambda x:isinstance(x,dict),'array':lambda x:isinstance(x,list),'string':lambda x:isinstance(x,str),'integer':lambda x:type(x)==int,'boolean':lambda x:type(x)==bool,'null':lambda x:x is None}
    if types and not any(testers[t](value) for t in types):raise ValueError(f'{path}: 类型应为{types}')
    if isinstance(value,dict):
        for k in schema.get('required',[]):
            if k not in value:raise ValueError(f'{path}.{k}: 缺少字段')
        if schema.get('additionalProperties') is False:
            extra=set(value)-set(schema.get('properties',{}))
            if extra:raise ValueError(f'{path}: 未定义字段{sorted(extra)}')
        for k,v in value.items():
            if k in schema.get('properties',{}):check_schema(v,schema['properties'][k],path+'.'+k)
    elif isinstance(value,list):
        if len(value)<schema.get('minItems',0):raise ValueError(f'{path}: 数组为空')
        if schema.get('uniqueItems') and len({json.dumps(x,sort_keys=True) for x in value})!=len(value):raise ValueError(f'{path}: 重复元素')
        for i,v in enumerate(value):check_schema(v,schema.get('items',{}),f'{path}[{i}]')
    elif isinstance(value,str):
        if len(value)<schema.get('minLength',0):raise ValueError(f'{path}: 空字符串')
        if 'pattern' in schema and not re.search(schema['pattern'],value):raise ValueError(f'{path}: 格式不匹配')
    elif type(value)==int and value<schema.get('minimum',value):raise ValueError(f'{path}: 小于最小值')

def validate(payload,text,period=None):
    check_schema(payload,SCHEMA)
    if payload['text_hash']!=digest(text):raise ValueError('文本哈希不一致')
    if period and payload['period']!=period:raise ValueError('报告期不一致')
    if payload['rule_version']!=RULE_VERSION or payload['rule_hash']!=rules_hash():raise ValueError('分析规则已变更，旧结果不能作为当前缓存')
    if payload['taxonomy_version']!=TAXONOMY['version']:raise ValueError('分类版本不一致')
    producer=payload['producer'];kind=producer['kind'];mid=producer['actual_model_id']
    if kind=='authorized_model' and (not mid or producer['model_identity_status']!='已确认'):raise ValueError('批量模型结果必须提供实际模型标识')
    if kind=='agent_native' and not mid and producer['model_identity_status']!='平台未暴露':raise ValueError('Agent未暴露模型标识时需明确记录')
    if kind in ['human','test_mock'] and (mid is not None or producer['model_identity_status']!='不适用'):raise ValueError('人工/模拟数据不能伪造实际模型标识')
    if (kind=='test_mock')!=(producer['review_status']=='测试数据'):raise ValueError('模拟结果必须标记测试数据')
    scope=payload['scope']['objects']
    if any(o not in OBJECTS for o in scope):raise ValueError('分析范围含未定义标准对象')
    seen=set()
    for op in payload['opinions']:
        oid=op['object_id']
        if oid not in scope or oid not in OBJECTS:raise ValueError('观点对象不在声明分析范围内')
        if op['dimension']!=OBJECTS[oid]['dimension'] or op['standard_object']!=OBJECTS[oid]['name']:raise ValueError('标准对象与维度不一致')
        e=op['evidence'];quote=e['quote']
        if text[e['start']:e['end']]!=quote or e['end']<=e['start']:raise ValueError('原文证据及字符位置不匹配')
        if op['original_object'] not in quote:raise ValueError('原文对象必须出现在证据中')
        if op['time_expression'] and op['time_expression'] not in quote:raise ValueError('原文时间表达不在证据内')
        if op['conditional']:
            if not op['trigger'] or op['trigger'] not in quote:raise ValueError('条件性观点缺少原文触发条件')
        elif op['trigger'] is not None:raise ValueError('非条件观点的触发条件应为空')
        if op['relative_to']:
            if not op['comparison_basis']:raise ValueError('相对观点必须记录比较依据')
        elif op['comparison_basis'] is not None:raise ValueError('比较对象为空时比较依据应为空')
        if op['state']=='明确观点' and op['direction'] is None:raise ValueError('明确观点必须给出方向')
        if op['state'] in ['仅提及','混合观点'] and op['direction'] is not None:raise ValueError('仅提及或未拆分混合观点不应强给方向')
        if op['nature'] in ['历史市场回顾','投资操作与计划'] and (op['direction'] is not None or op['absolute_direction'] is not None):raise ValueError('历史涨跌或操作不能直接标为投资方向')
        if op['nature']=='未明确性质' and (op['direction'] is not None or op['state']!='仅提及'):raise ValueError('未明确性质仅用于无方向的提及记录')
        if op['direction'] is not None and not op['logic'].strip():raise ValueError('方向判断需提供核心逻辑')
        if op['scope_level']=='整体' and op['sub_objects']:raise ValueError('细分对象不能自动外推至整个标准对象')
        if op['scope_level']!='整体' and not op['sub_objects']:raise ValueError('局部判断应保留细分对象')
        k=digest(op)
        if k in seen:raise ValueError('重复观点记录')
        seen.add(k)
    return payload

def cache_key(p):
    producer=p['producer']
    # 平台未暴露实际模型身份时，只在同一run_id内缓存，禁止跨运行假定模型相同。
    identity=producer['actual_model_id'] or {'kind':producer['kind'],'run_id':producer['run_id']}
    return digest([p['period'],p['text_hash'],p['rule_version'],p['rule_hash'],p['taxonomy_version'],identity,producer['kind'],digest(p['scope'])])

def import_one(data,p,authorized_real_model=False):
    text=data.db.execute('SELECT clean_text FROM texts WHERE text_hash=?',(p.get('text_hash'),)).fetchone()
    if not text:raise ValueError('文本不存在于本地数据源')
    if not data.db.execute('SELECT 1 FROM records WHERE period=? AND text_hash=?',(p.get('period'),p.get('text_hash'))).fetchone():raise ValueError('报告期与文本不对应')
    validate(p,text[0],p['period'])
    if p['producer']['kind'] in ['agent_native','authorized_model'] and data.meta('test_only')!='1' and not authorized_real_model:
        raise ValueError('真实数据的模型结果导入需 --authorized-real-results；当前不得以演示名义绕过团队授权')
    if p['producer']['kind']=='test_mock' and data.meta('test_only')!='1':raise ValueError('模拟数据只能写入明确标记的测试数据库')
    # 合成语料测试库也允许真实Agent原生执行，结果仍由test_only标记，绝不作为真实基金研究。
    key=cache_key(p);aid=key
    if data.db.execute('SELECT 1 FROM analyses WHERE cache_key=?',(key,)).fetchone():return {'status':'cache_hit','analysis_id':aid}
    with data.db:
        data.db.execute('INSERT INTO analyses(analysis_id,cache_key,period,text_hash,rule_version,rule_hash,taxonomy_version,producer_kind,actual_model_id,producer_run_id,scope_json,scope_hash,status,payload_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(aid,key,p['period'],p['text_hash'],p['rule_version'],p['rule_hash'],p['taxonomy_version'],p['producer']['kind'],p['producer']['actual_model_id'],p['producer']['run_id'],json.dumps(p['scope'],ensure_ascii=False),digest(p['scope']),'complete',json.dumps(p,ensure_ascii=False)))
        for i,op in enumerate(p['opinions']):
            data.db.execute('INSERT INTO opinions VALUES(?,?,?,?,?,?,?,?,?,?,?)',(f'{aid}:{i}',aid,op['object_id'],op['direction'],op['state'],op['nature'],op['horizon'],int(op['conditional']),op['scope_level'],json.dumps(op['sub_objects'],ensure_ascii=False),json.dumps(op,ensure_ascii=False)))
    return {'status':'imported','analysis_id':aid}

def import_file(data,path,authorized_real_model=False):
    results=[]
    with open(path,encoding='utf-8') as f:
        for i,line in enumerate(f,1):
            if not line.strip():continue
            try:results.append({'line':i,**import_one(data,json.loads(line),authorized_real_model)})
            except Exception as e:results.append({'line':i,'status':'rejected','error':str(e)})
    return results

if __name__=='__main__':
    p=argparse.ArgumentParser();add_db_argument(p);p.add_argument('--input',required=True);p.add_argument('--authorized-real-results',action='store_true');a=p.parse_args();d=LocalData(a.db)
    try:
        r=import_file(d,a.input,a.authorized_real_results);print(dumps(r));sys.exit(int(any(x['status']=='rejected' for x in r)))
    finally:d.close()
