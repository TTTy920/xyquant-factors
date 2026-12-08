"""Deterministic coverage and longitudinal facts. No semantic analysis or free-text trend inference."""
import copy,json
from common import digest,OBJECTS

RANK={'悲观':0,'中性':1,'乐观':2}
def ratio(n,d):return n/d if d else None

def topic_metrics(result):
    required=[result['topic']['object_id']]+result['topic']['related_object_ids'];completed=mentioned=explicit=valid=text_done=0;valid_text_keys=set();done_text_keys=set()
    for row in result['rows']:
        valid+=bool(row.get('text_hash'))
        if row.get('text_hash'):valid_text_keys.add((row['period'],row['text_hash']))
        done=bool(row.get('text_hash')) and row['state'] not in ['待分析','分析失败','无数据','部分分析'] and (row.get('analysis_state')=='已分析' or bool(row.get('analysis_id')))
        analysed=(set(row.get('analyzed_object_ids',required)) & set(required)) if done else set()
        if done:text_done+=1;done_text_keys.add((row['period'],row['text_hash']))
        mentions={oid for p in row.get('related_passages',[]) for oid in p['object_ids']} & analysed
        clear={o['object_id'] for o in row.get('opinions',[]) if o['state']=='明确观点' and o['direction'] in RANK} & mentions
        completed+=len(analysed);mentioned+=len(mentions);explicit+=len(clear)
    return {'unit':'文本按报告期＋文本哈希去重；其余按基金—报告期—标准对象，同文产品分别计数，共管经理不重复计数','text':{'numerator':len(done_text_keys),'denominator':len(valid_text_keys),'value':ratio(len(done_text_keys),len(valid_text_keys)),'label':'文本分析覆盖率'},'object':{'numerator':completed,'denominator':valid*len(required),'value':ratio(completed,valid*len(required)),'label':'观点对象分析覆盖率'},'mention':{'numerator':mentioned,'denominator':completed,'value':ratio(mentioned,completed),'label':'观点提及率'},'explicit':{'numerator':explicit,'denominator':mentioned,'value':ratio(explicit,mentioned),'label':'明确观点比例'},'required_objects':required,'explicit_definition':'已提及的基金—期—对象中至少有一条符合本次性质/期限的明确方向记录的比例；混合性质/期限不折中或重复计数','unmentioned_object_count':completed-mentioned,'definition_text':'文本：完成全文审阅的独立期文本/有效独立期文本（报告期＋哈希去重）；对象：已分析对象单位/有效基金期×所需对象数；提及：有相关原文对象单位/已分析对象单位；明确：至少一条明确方向对象单位/有提及对象单位。多性质和期限分列，不表示所有判断同向。'}

def comparable_key(op):
    return {k:op.get(k) for k in ['object_id','sub_objects','scope_level','nature','horizon','conditional','trigger','relative_to','comparison_basis','statement_role','observation_period','forecast_expression','time_basis']}

def wording_signature(ops):
    items=[{'logic':o.get('logic'),'qualifiers':o.get('qualifiers',[]),'quotes':[e['quote'] for e in (o.get('evidence_spans') or [o.get('evidence',{})]) if 'quote' in e],'policy':o.get('policy_stance'),'indicator':o.get('indicator_change')} for o in ops]
    return digest(sorted(items,key=lambda x:json.dumps(x,sort_keys=True,ensure_ascii=False)))

def longitudinal_facts(result):
    rows=result.get('rows',[]);periods=sorted(result.get('periods') or {x['period'] for x in rows});index={(x['fund_code'],x['period']):x for x in rows};events=[]
    def emit(kind,code,p0,p1,oid=None,**extra):
        e={'kind':kind,'fund_code':code,'from_period':p0,'to_period':p1,'object_id':oid,**extra};e['event_id']='T-'+digest(e)[:16];events.append(e)
    def complete(row):return bool(row.get('analysis_id') or row.get('analysis_state')=='已分析' or row.get('state') in ['已分析','未提及']) and row['state'] not in ['待分析','分析失败','无数据','部分分析']
    for p0,p1 in zip(periods,periods[1:]):
        for code in sorted({r['fund_code'] for r in rows}):
            before=index.get((code,p0));after=index.get((code,p1))
            if not before or not after:
                emit('scope_change',code,p0,p1,present_before=bool(before),present_after=bool(after));continue
            if not complete(before) or not complete(after):
                emit('not_comparable',code,p0,p1,reason='至少一期无数据、待分析或分析失败');continue
            slots={}
            for side,row in [('before',before),('after',after)]:
                for o in row.get('opinions',[]):
                    key=comparable_key(o);item=slots.setdefault(digest(key),{'criteria':key,'before':[],'after':[]});item[side].append(o)
            for slot in slots.values():
                a,b=slot['before'],slot['after'];criteria=slot['criteria'];oid=criteria['object_id']
                if not a or not b:
                    emit('view_added' if b else 'view_disappeared',code,p0,p1,oid,criteria=criteria,reason='同口径判断记录新增/消失，不表示转为中性');continue
                def directions(ops):return {o['direction'] for o in ops if o['state']=='明确观点' and o['direction'] in RANK}
                da,db=directions(a),directions(b)
                if len(da)==len(db)==1 and da!=db:
                    left=next(iter(da));right=next(iter(db));emit('direction_change',code,p0,p1,oid,criteria=criteria,from_direction=left,to_direction=right,movement='下调' if RANK[right]<RANK[left] else '上调')
                elif da!=db:
                    emit('judgment_state_change',code,p0,p1,oid,criteria=criteria,before_directions=sorted(da),after_directions=sorted(db),reason='明确/混合/无方向状态变化，不作单一升降')
                elif wording_signature(a)!=wording_signature(b):
                    emit('wording_change',code,p0,p1,oid,criteria=criteria,directions=sorted(da),reason='方向未变，措辞、指标描述或判断依据变化；不自动认定判断程度升降')
    return events

def validate_summary_claims(result,claims):
    """Claims reference deterministic facts. Arbitrary prose is not treated as validated analysis."""
    facts=longitudinal_facts(result);byid={e['event_id']:e for e in facts}
    for claim in claims:
        if not isinstance(claim,dict):raise ValueError('跨期结论必须为结构化声明')
        kind=claim.get('kind')
        allowed={'kind','object_id'} if kind=='only_downgrade' else {'kind','event_ids','object_id','from_direction','to_direction','from_period','to_period','fund_code'}
        if set(claim)-allowed:raise ValueError('跨期结论包含未经校验的字段')
        if kind=='only_downgrade':
            if max(result.get('total_rows',len(result.get('rows',[]))),result.get('total_matches',len(result.get('rows',[]))))>len(result.get('rows',[])):raise ValueError('结果已截断，不能认证唯一性结论')
            downs=[e for e in facts if e['kind']=='direction_change' and e['movement']=='下调']
            if not downs or {e['object_id'] for e in downs}!={claim.get('object_id')}:
                raise ValueError('唯一明确下调结论与方向变化记录不一致')
        elif kind in ['direction_change','wording_change','view_added','view_disappeared','scope_change','judgment_state_change','not_comparable']:
            ids=claim.get('event_ids')
            if not ids or any(i not in byid or byid[i]['kind']!=kind for i in ids):raise ValueError('跨期结论引用了不存在或类型不符的事实')
            for field in ['object_id','from_direction','to_direction','from_period','to_period','fund_code']:
                if field in claim and any(byid[i].get(field)!=claim[field] for i in ids):raise ValueError('跨期结论字段与事实不一致')
        else:raise ValueError('不支持的跨期结论类型；不可直接认证自由文本')
    return facts

def enrich_topic(result):
    r=copy.deepcopy(result)
    r['research_metrics']=topic_metrics(r);r['transition_facts']=longitudinal_facts(r)
    if r.get('summary_claims'):validate_summary_claims(r,r['summary_claims'])
    return r
