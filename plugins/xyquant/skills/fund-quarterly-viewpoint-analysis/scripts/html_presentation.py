"""Read-only HTML presentation model. Uses existing labels and validated facts; never extracts viewpoints."""
import json
from collections import Counter,defaultdict
from common import OBJECTS,digest

HTML_VERSION='0.3.2'
UNKNOWN={'待分析','分析失败','无数据','部分分析'}

def quarter(period):
    if not period:return '报告期未明确'
    return period[:4]+'Q'+{'03':'1','06':'2','09':'3','12':'4'}.get(period[5:7],'?')

def context_key(j):
    return tuple(json.dumps(j.get(k),ensure_ascii=False,sort_keys=True) for k in ['object_id','object','detail','nature','horizon','conditional','trigger','relative_to','comparison_basis','time_basis','observation_period','forecast_expression'])

def context_label(j):
    s=j['object']+(' / '+j['detail'] if j['detail']!='整体' else '')+' · '+j['nature']+' · '+j['horizon']
    if j.get('conditional'):s+=' · 条件性：'+str(j.get('trigger') or '条件见证据')
    if j.get('relative_to'):s+=' · 相对'+j['relative_to']
    return s

def judgment_signature(j,evidence):
    fields=['object_id','object','detail','direction','state','nature','horizon','time_expression','observation_period','forecast_expression','time_basis','logic','conditional','trigger','risks','qualifiers','policy_stance','indicator_change','relative_to','comparison_basis','absolute_direction','statement_role']
    return {**{k:j.get(k,(j.get('source_opinion') or {}).get(k)) for k in fields},'source_semantics':{k:(j.get('source_opinion') or {}).get(k) for k in ['dimension','original_object','scope_level','industries','themes','styles']},'quotes':[evidence[e]['quote'] for e in j['evidence_ids']]}

def availability(record,object_rows):
    if record is None:return {'availability':'outside_scope','text':'未纳入该期关联范围','judgment_ids':[]}
    if record['analysis_state'] in UNKNOWN:return {'availability':'unknown','text':record['analysis_state'],'judgment_ids':[]}
    statuses=[j['state'] for j in object_rows]
    if '未提及' in statuses:return {'availability':'unmentioned','text':'未提及（对象级）','judgment_ids':[]}
    if '仅提及' in statuses:return {'availability':'mentioned','text':'仅提及／无同口径判断','judgment_ids':[]}
    return {'availability':'no_comparable_judgment','text':'无同口径判断','judgment_ids':[]}

def build_view(doc):
    records={r['record_id']:r for r in doc['records']};judgments={j['judgment_id']:j for j in doc['judgments']};passages={p['passage_id']:p for p in doc['passages']};evidence={e['evidence_id']:e for e in doc['evidence']}
    plan=doc['audit'].get('query_plan',{});periods=doc['periods'];manager=plan.get('manager')
    funds=list(dict.fromkeys(r['fund_name'] for r in doc['records']))
    if manager:subject=manager+'关联产品'
    elif len(funds)<=2:subject='、'.join(funds) or '、'.join(plan.get('funds') or []) or '指定基金范围'
    else:subject=str(len(funds))+'只基金'
    obj=plan.get('object');obj=OBJECTS.get(obj,{}).get('name',obj)
    objects=list(dict.fromkeys(j['object'] for j in doc['judgments']))
    target=(obj+(' / '+plan['detail'] if plan.get('detail') else '')) if obj else ('、'.join(objects) if len(objects)<=2 else '综合观点') or '观点研究'
    span=quarter(periods[0]) if len(periods)==1 else quarter(periods[0])+'—'+quarter(periods[-1]) if periods else '报告期未明确'
    title=subject+'｜'+target+'｜'+span
    text_keys={(r['period'],r['text_hash']) for r in records.values() if r.get('text_hash')}
    metric=doc['metrics'].get('text') or doc['metrics'].get('query') or {}
    counts={'funds':len({r['fund_code'] for r in records.values()}),'records':len(records),'independent_texts':len(text_keys),'analysis_coverage':metric.get('value'),'coverage_label':metric.get('label','分析覆盖率'),'coverage_numerator':metric.get('numerator'),'coverage_denominator':metric.get('denominator')}
    # A real pivot: one comparable product/object/nature/tenor/condition row, report periods as columns.
    slots={};record_index={(r['fund_code'],r['period']):r for r in records.values()}
    for j in judgments.values():
        r=records[j['record_id']];key=(r['fund_code'],context_key(j));entry=slots.setdefault(key,{'row_id':'M-'+digest(key)[:20],'fund_code':r['fund_code'],'fund_name':r['fund_name'],'fund_type':r['fund_type'],'object':j['object'],'object_id':j['object_id'],'detail':j['detail'],'nature':j['nature'],'horizon':j['horizon'],'context':context_label(j),'conditional':j['conditional'],'relative_to':j.get('relative_to'),'cells':{}})
        entry['cells'].setdefault(r['period'],{'availability':'judgments','text':None,'judgment_ids':[]})['judgment_ids'].append(j['judgment_id'])
    for entry in slots.values():
        for period in periods:
            if period not in entry['cells']:
                rec=record_index.get((entry['fund_code'],period));same=[judgments[id] for id in rec['judgment_ids'] if judgments[id]['object']==entry['object'] and judgments[id]['detail']==entry['detail']] if rec else []
                entry['cells'][period]=availability(rec,same)
    matrix=list(slots.values());matrix.sort(key=lambda x:(x['fund_type'],x['fund_code'],x['object'],x['nature'],x['horizon'],x['context']))
    # Search groups must match entire material AND every judgment, including logic and evidence.
    search={}
    for r in records.values():
        sig={'period':r['period'],'passages':[passages[id]['quote'] for id in r['passage_ids']],'judgments':sorted([judgment_signature(judgments[id],evidence) for id in r['judgment_ids']],key=lambda x:json.dumps(x,ensure_ascii=False,sort_keys=True))}
        key=json.dumps(sig,ensure_ascii=False,sort_keys=True)
        group=search.setdefault(key,{'group_id':'S-'+digest(sig)[:20],'period':r['period'],'record_ids':[],'passage_ids':list(r['passage_ids'])})
        group['record_ids'].append(r['record_id'])
    for group in search.values():
        blocks={}
        for rid in group['record_ids']:
            for jid in records[rid]['judgment_ids']:
                signature=json.dumps(judgment_signature(judgments[jid],evidence),ensure_ascii=False,sort_keys=True)
                block=blocks.setdefault(signature,{'representative_id':jid,'judgment_ids':[]});block['judgment_ids'].append(jid)
        group['judgment_groups']=list(blocks.values())
    # Conclusions always cite actual judgments or validated longitudinal events, never a free-text summary.
    conclusions=[]
    directional={}
    for event in doc['transitions']:
        if event['kind']=='direction_change':
            key=json.dumps({k:v for k,v in event.items() if k not in ['fund_code','event_id']},sort_keys=True,ensure_ascii=False)
            directional.setdefault(key,[]).append(event)
    for events in directional.values():
        event=events[0];name=OBJECTS.get(event.get('object_id'),{}).get('name','该对象');names=[]
        for e in events:
            rec=record_index.get((e['fund_code'],e['to_period']));names.append(rec['fund_name'] if rec else e['fund_code'])
        criterion=event.get('criteria',{});nature=criterion.get('nature','同口径')
        text='、'.join(dict.fromkeys(names))+'的'+name+'（'+nature+'）'+(('在条件“'+str(criterion.get('trigger'))+'”下，') if criterion.get('conditional') else '')+(('相对'+str(criterion.get('relative_to'))+'的判断') if criterion.get('relative_to') else '')+'由'+quarter(event['from_period'])+'的'+event['from_direction']+'转为'+quarter(event['to_period'])+'的'+event['to_direction']+'。'
        conclusions.append({'kind':'direction_change','text':text,'event_ids':[e['event_id'] for e in events],'judgment_ids':[]})
    latest=periods[-1] if periods else None
    for f in doc.get('product_findings',[]):
        if f['period']!=latest or f['status']!='存在分歧':continue
        vals=[judgments[id] for id in f['judgment_ids']];groups=defaultdict(list)
        for j in vals:groups[j['direction']].append(records[j['record_id']]['fund_name'])
        text=quarter(latest)+'，'+f['object']+'（'+f['nature']+('／'+f['horizon'] if f['horizon']!='未明确' else '')+'）'+(('在条件“'+str(vals[0]['trigger'])+'”下，') if vals[0]['conditional'] else '')+(('相对'+vals[0]['relative_to']+'的判断') if vals[0].get('relative_to') else '')+'存在产品分歧：'+'；'.join('、'.join(dict.fromkeys(names))+'为'+direction for direction,names in groups.items())+'。'
        conclusions.append({'kind':'product_difference','text':text,'judgment_ids':f['judgment_ids'],'event_ids':[]})
    stable=[]
    if len(periods)>1:
        for row in matrix:
            values=[];ids=[]
            for p in periods:
                cell=row['cells'][p];ops=[judgments[id] for id in cell['judgment_ids']]
                labels={(o['direction'],o['state']) for o in ops}
                if cell['availability']!='judgments' or len(labels)!=1:break
                label=next(iter(labels))
                if label[1]!='明确观点' or label[0] not in ['乐观','中性','悲观']:break
                values.append(label);ids.extend(cell['judgment_ids'])
            if len(values)==len(periods) and len(set(values))==1:
                stable.append({'kind':'stable_direction','text':row['fund_name']+'对'+row['object']+(' / '+row['detail'] if row['detail']!='整体' else '')+'（'+row['nature']+'／'+row['horizon']+'）在所选各期均为'+values[0][0]+('（条件：'+str(judgments[ids[0]].get('trigger') or '条件见原文')+'）' if row['conditional'] else '')+'。','judgment_ids':ids,'event_ids':[]})
    conclusions.extend(stable)
    latest_rows=[j for j in judgments.values() if records[j['record_id']]['period']==latest]
    latest_rows.sort(key=lambda j:(j['object']!=obj,j['state']!='明确观点',j['object'],records[j['record_id']]['fund_code']))
    for j in latest_rows:
        if len(conclusions)>=4:break
        rec=records[j['record_id']]
        if j['state']=='明确观点':status=(j['direction'] or '方向未明确')+('（条件：'+str(j['trigger'])+'）' if j['conditional'] else '')
        else:status={'未提及':'未提及该对象','仅提及':'仅提及，未形成明确方向','混合观点':'存在混合判断，不折中为中性','待分析':'尚待分析，不作方向判断','无数据':'无有效文本，不作方向判断','分析失败':'分析失败，暂不作方向判断','部分分析':'仅部分完成，方向需按已完成范围读取'}.get(j['state'],j['state'])
        text=quarter(latest)+'，'+rec['fund_name']+'对'+j['object']+(' / '+j['detail'] if j['detail']!='整体' else '')+'的'+j['nature']+'为'+status+'（'+j['horizon']+'）。'
        if j['state']=='明确观点' and len(j['logic'])<=180:text+='判断依据：'+j['logic']
        conclusions.append({'kind':'latest_judgment','text':text,'judgment_ids':[j['judgment_id']],'event_ids':[]})
    if not conclusions:conclusions=[{'kind':'empty_scope','text':'当前范围没有可用的结构化研究记录，不能据此判断所选主体没有相关观点。','judgment_ids':[],'event_ids':[]}]
    # Keep a concise overview; every event remains available in the dedicated module.
    categories=[('direction_change','方向标签变化'),('wording_change','措辞或判断程度变化'),('view_presence','观点新增与消失'),('scope_change','基金关联范围变化'),('judgment_state_change','判断状态变化'),('not_comparable','暂不可比')]
    buckets=[]
    for key,label in categories:
        events=[e for e in doc['transitions'] if e['kind'] in (['view_added','view_disappeared'] if key=='view_presence' else [key])]
        buckets.append({'kind':key,'label':label,'event_ids':[e['event_id'] for e in events]})
    distribution=[]
    for direction in ['乐观','中性','悲观']:
        ops=[j for j in judgments.values() if j['state']=='明确观点' and j['direction']==direction]
        distribution.append({'direction':direction,'explicit':sum(not j['conditional'] for j in ops),'conditional':sum(j['conditional'] for j in ops)})
    return {'presentation_version':HTML_VERSION,'document_digest':doc['content_digest'],'title':title,'subject':subject,'target':target,'time_range':span,'counts':counts,'matrix':matrix,'search_groups':list(search.values()),'key_conclusions':conclusions[:4],'all_conclusions':conclusions,'change_categories':buckets,'important_event_ids':[e['event_id'] for e in doc['transitions'] if e['kind'] in ['direction_change','view_added','view_disappeared','scope_change']],'direction_distribution':distribution,'status_distribution':dict(Counter(j['state'] for j in judgments.values())),'distribution_unit':'独立观点或查询状态记录；同文多产品按各产品分别保留，条件性与非条件性分列，不等同于基金数量或全市场共识'}
