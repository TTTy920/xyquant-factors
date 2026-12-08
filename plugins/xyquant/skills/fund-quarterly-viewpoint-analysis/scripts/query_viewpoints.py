"""Deterministic research queries. The Agent supplies a structured plan; no text sentiment heuristics."""
import argparse,copy,json,re,sys
from pathlib import Path
from common import OBJECTS,RULE_VERSION,QUERY_VERSION,JUDGMENTS,NATURES,HORIZONS,canonical,rules_hash,dumps,add_db_argument
from data_access import LocalData

def manager_metadata(record):
    return {k:record.get(k) for k in ['period_manager_list','period_managers','manager_count','co_managed','manager_roster_status','manager_source_file','manager_source_sheet','manager_source_cell','data_version','attribution_note']} if record else {}

def period_date(p):
    if re.fullmatch(r'\d{4}Q[1-4]',p,re.I):return p[:4]+'-'+['03-31','06-30','09-30','12-31'][int(p[-1])-1]
    if re.fullmatch(r'\d{4}-(03-31|06-30|09-30|12-31)',p):return p
    raise ValueError(f'报告期格式错误：{p}')

def analyses(data,r,actual_model_id=None):
    if not r or not r['text_hash']:return []
    sql="SELECT * FROM analyses WHERE period=? AND text_hash=? AND rule_hash=? AND status='complete'";args=[r['period'],r['text_hash'],rules_hash()]
    if actual_model_id:sql+=' AND actual_model_id=?';args.append(actual_model_id)
    sql+=' ORDER BY created_at DESC,rowid DESC'
    return [(dict(a),json.loads(a['payload_json'])) for a in data.db.execute(sql,args)]

def materialize(r,a,p,op,i):
    manager_fields={k:r.get(k) for k in ['period_manager_list','period_managers','manager_count','co_managed','manager_roster_status','manager_source_file','manager_source_sheet','manager_source_cell','data_version','attribution_note']}
    return {**copy.deepcopy(op),**manager_fields,'opinion_id':f'{a["analysis_id"]}:{i}','analysis_id':a['analysis_id'],'fund_code':r['code'],'fund_name':r['name'],'fund_type':r['fund_type'],'period':r['period'],'manager_original':r['manager_original'],'source_record_id':r['record_id'],'source_file':r['source_file'],'source_sheet':r['source_sheet'],'source_cell':r['source_cell'],'text_hash':r['text_hash'],'rule_version':a['rule_version'],'rule_hash':a['rule_hash'],'actual_model_id':a['actual_model_id'],'producer_kind':a['producer_kind'],'model_identity_status':p['producer']['model_identity_status'],'review_status':p['producer']['review_status']}

def selected_natures(object_id,nature=None):
    if nature is None:
        return ['当前基本面判断','未来基本面展望'] if OBJECTS[object_id]['dimension']=='宏观经济' else ['市场走势判断','投资价值判断']
    values=[nature] if isinstance(nature,str) else nature
    if not isinstance(values,list) or not values or any(x not in NATURES for x in values):raise ValueError('nature需为合法性质或非空性质数组')
    return list(dict.fromkeys(values))

def state_for(data,r,object_id,detail=None,nature=None,horizon=None,actual_model_id=None,include_subthemes=False,view_basis='absolute',relative_to=None):
    if view_basis not in ['absolute','relative','all']:raise ValueError('view_basis需为absolute、relative或all')
    natures=selected_natures(object_id,nature)
    base={'object_id':object_id,'object':OBJECTS[object_id]['name'],'detail':detail,'selected_natures':natures,'selected_horizon':horizon,'view_basis':view_basis,'state':'待分析','direction':None,'opinions':[],'relative_preferences':[],'analyzed':False,'mentioned':False}
    if not r or not r['text_hash']:return {**base,'state':'无数据'}
    aa=[(a,p) for a,p in analyses(data,r,actual_model_id) if object_id in p['scope']['objects']]
    if not aa:
        sql="SELECT 1 FROM jobs WHERE period=? AND text_hash=? AND rule_hash=? AND status='failed'";args=[r['period'],r['text_hash'],rules_hash()]
        if actual_model_id:sql+=' AND model_id=?';args.append(actual_model_id)
        fail=data.db.execute(sql,args).fetchone()
        return {**base,'state':'分析失败' if fail else '待分析'}
    a,p=aa[0];allop=[(i,op) for i,op in enumerate(p['opinions']) if op['object_id']==object_id]
    def scoped(op):
        if detail:
            return detail.casefold() in {x.casefold() for x in op['sub_objects']+op['themes']+op['industries']+op['styles']}
        return include_subthemes or op['scope_level']=='整体'
    relevant=[(i,op) for i,op in allop if scoped(op)]
    qualified=[(i,op) for i,op in relevant if op['nature'] in natures and (not horizon or op['horizon']==horizon)]
    relative=[(i,op) for i,op in qualified if op.get('relative_to') and (not relative_to or op['relative_to']==relative_to)]
    selected=[(i,op) for i,op in qualified if (view_basis=='all' or bool(op.get('relative_to'))==(view_basis=='relative')) and (not relative_to or op.get('relative_to')==relative_to)]
    result={**base,'analyzed':True,'mentioned':bool(relevant),'analysis_id':a['analysis_id'],'producer_kind':a['producer_kind'],'actual_model_id':a['actual_model_id'],'review_status':p['producer']['review_status'],'opinions':[materialize(r,a,p,o,i) for i,o in selected],'relative_preferences':[materialize(r,a,p,o,i) for i,o in relative]}
    if not relevant:
        # 有细分记录、无整体判断，不能外推，也不能说整个主题完全没有出现。
        if not detail and allop:
            return {**result,'state':'仅提及','mentioned':True,'note':'只有细分对象记录，未形成该标准对象的整体判断','related_subobject_count':len(allop)}
        return {**result,'state':'未提及','direction':'未提及'}
    if not selected:return {**result,'state':'仅提及','note':'仅存在相对资产偏好，已单列，未生成绝对观点' if relative else '对象已提及，但所选性质或期限下没有方向判断'}
    judged=[o for _,o in selected if o['nature'] in JUDGMENTS and o['state']=='明确观点' and o['direction'] is not None]
    dirs={o['direction'] for o in judged}
    if any(o['state']=='混合观点' for _,o in selected) or len(dirs)>1:return {**result,'state':'混合观点','qualification':'期限或判断性质分化，未平均为中性'}
    if not judged:return {**result,'state':'仅提及'}
    # 同方向的明确与条件性依据并存时分别保留，不能用any(conditional)覆盖明确依据。
    explicit=[o for o in result['opinions'] if o['nature'] in JUDGMENTS and o['state']=='明确观点' and o['direction'] is not None and not o['conditional']]
    conditional_ops=[o for o in result['opinions'] if o['nature'] in JUDGMENTS and o['state']=='明确观点' and o['direction'] is not None and o['conditional']]
    qualifications=(['明确'] if explicit else [])+(['条件性'] if conditional_ops else [])
    return {**result,'state':'明确观点','direction':next(iter(dirs)),'qualification':'及'.join(qualifications),'qualifications':qualifications,'explicit_opinions':explicit,'conditional_opinions':conditional_ops,'conditional':not bool(explicit),'has_conditional':bool(conditional_ops)}

def leaf(data,r,c,model=None):
    oid=canonical(c.get('object_id',c.get('object','')))
    direction=c.get('direction','乐观')
    if direction not in ['乐观','中性','悲观','未提及']:raise ValueError('筛选方向错误')
    result=state_for(data,r,oid,c.get('detail'),c.get('nature'),c.get('horizon'),model,c.get('include_subthemes',False),c.get('view_basis','absolute'),c.get('relative_to'))
    policy=c.get('qualification','明确')
    if policy not in ['明确','条件性','全部']:raise ValueError('qualification应为明确、条件性或全部')
    direct=result['state']=='明确观点' and result['direction']==direction
    if direct and policy!='全部':direct=policy in result['qualifications']
    if direct:
        result['matched_qualifications']=result['qualifications'] if policy=='全部' else [policy]
        result['matched_opinion_ids']=[o['opinion_id'] for o in result['opinions'] if o['nature'] in JUDGMENTS and o['state']=='明确观点' and o['direction']==direction and (policy=='全部' or o['conditional']==(policy=='条件性'))]
    if direction=='未提及':direct=result['state']=='未提及'
    # “全部”也不把混合强制视为乐观：只作为需另行展示的分化项。
    mixed=policy=='全部' and result['state']=='混合观点' and any(o['direction']==direction for o in result['opinions'])
    return direct or mixed,result

def evaluate(data,r,expr,model=None):
    if 'op' not in expr:
        matched,detail=leaf(data,r,expr,model);return matched,[detail]
    op=expr['op'].upper();children=expr.get('conditions',[])
    if op not in ['AND','OR'] or not children:raise ValueError('AND/OR需包含至少一个条件')
    rr=[evaluate(data,r,x,model) for x in children]
    return (all(x[0] for x in rr) if op=='AND' else any(x[0] for x in rr)),[v for _,details in rr for v in details]

def resolve_scope(data,plan,session):
    if plan.get('funds'):funds=data.resolve_funds(plan['funds'])
    elif plan.get('sample_only'):
        codes={r['code'] for r in data.sample_rows()};funds=[f for f in data.funds() if f['code'] in codes]
    else:funds=data.funds(plan.get('fund_type'))
    if plan.get('fund_type'):funds=[f for f in funds if f['fund_type']==plan['fund_type']]
    if plan.get('within_previous'):
        if not session or 'last_result_codes' not in session:raise ValueError('没有可继承的上一轮结果，请先执行筛选')
        allowed=set(session['last_result_codes']);funds=[f for f in funds if f['code'] in allowed]
    elif session.get('scope_codes') is not None and not plan.get('reset_scope') and not plan.get('funds'):
        allowed=set(session['scope_codes']);funds=[f for f in funds if f['code'] in allowed]
    manager=plan.get('manager_original')
    if manager:funds=[f for f in funds if manager in re.split('[,，、;；]',f['manager_original'] or '')]
    return funds

INHERITED=['period','periods','fund_type','sample_only','actual_model_id','nature','horizon','object','detail','manager_original','include_subthemes','view_basis','relative_to','objects']
LEAF_FILTERS=['nature','horizon','detail','include_subthemes','view_basis','relative_to']

def effective_where(expr,plan):
    if not expr:return expr
    if 'op' in expr:return {**expr,'conditions':[effective_where(x,plan) for x in expr['conditions']]}
    c=copy.deepcopy(expr)
    for key in LEAF_FILTERS:
        if key not in c and key in plan:
            if key=='detail' and plan.get('object') and canonical(plan['object'])!=canonical(c.get('object_id',c.get('object',''))):continue
            c[key]=plan[key]
    return c

def inherit(plan,session):
    p=copy.deepcopy(plan)
    if p.get('reset_scope'):return p
    for key in INHERITED:
        if key not in p and key in session:p[key]=session[key]
    # 显式修改同一对象时替换该对象条件；其他条件继续保留。复杂OR树必须由Agent完整提交。
    old=session.get('where');new=p.get('where')
    if old and not p.get('replace_where') and p.get('kind') in ['screen','logic']:
        if new:
            def flat(e):return e.get('conditions',[]) if e.get('op')=='AND' else [e]
            oc,nc=flat(old),flat(new)
            if any('op' in x for x in oc+nc):raise ValueError('复杂条件追问请提供完整where并设置replace_where=true')
            oid=lambda x:canonical(x.get('object_id',x.get('object','')))
            changed={oid(x) for x in nc}
            merged=[]
            for newleaf in nc:
                prior=[x for x in oc if oid(x)==oid(newleaf)]
                if len(prior)>1:raise ValueError('同对象有多个细分条件，请提交完整where并设置replace_where=true')
                merged.append({**(prior[0] if prior else {}),**newleaf})
            p['where']={'op':'AND','conditions':[x for x in oc if oid(x) not in changed]+merged}
        else:p['where']=old
    # 显式全局条件更新覆盖已继承的同名叶子条件；本轮叶子明确指定的值优先。
    def refresh(e,newexpr=None):
        if 'op' in e:
            return {**e,'conditions':[refresh(x) for x in e['conditions']]}
        d=dict(e)
        fresh=[]
        def leaves(x):
            if not x:return []
            return sum((leaves(c) for c in x['conditions']),[]) if 'op' in x else [x]
        fresh=[x for x in leaves(plan.get('where')) if canonical(x.get('object_id',x.get('object','')))==canonical(e.get('object_id',e.get('object','')))]
        for key in LEAF_FILTERS:
            if key in plan and not any(key in x for x in fresh):d.pop(key,None)
        return d
    if p.get('where'):p['where']=refresh(p['where'])
    return p

def coverage(data,funds,period,model=None,sample_only=False,required_objects=None):
    valid=analyzed=partial=completed_objects=0
    required_objects=list(dict.fromkeys(required_objects or OBJECTS))
    sources={}
    sampleids={r['record_id'] for r in data.sample_rows()} if sample_only else None
    eligible=0
    for f in funds:
        rid=f['code']+'_'+period
        if sampleids is not None and rid not in sampleids:continue
        eligible+=1;r=data.get_record(f['code'],period)
        if r and r['text_hash']:
            valid+=1
            aa=analyses(data,r,model)
            chosen={}
            for ar,payload in aa:
                for oid in required_objects:
                    if oid in payload['scope']['objects'] and oid not in chosen:chosen[oid]=(ar,payload)
            used={a['analysis_id']:(a,payload) for a,payload in chosen.values()}
            for ar,payload in used.values():
                pr=payload['producer'];src={'producer_kind':pr['kind'],'actual_model_id':pr['actual_model_id'],'model_identity_status':pr['model_identity_status'],'review_status':pr['review_status']}
                sources[json.dumps(src,sort_keys=True)]=src
            completed_objects+=len(chosen)
            if len(chosen)==len(required_objects):analyzed+=1
            elif chosen:partial+=1
    return {'unit':'基金—报告期','scope_count':eligible,'valid_text_count':valid,'analyzed_record_count':analyzed,'partially_analyzed_record_count':partial,'analysis_coverage':analyzed/valid if valid else None,'required_standard_objects':required_objects,'standard_objects_per_record':len(required_objects),'required_object_count':eligible*len(required_objects),'completed_object_count':completed_objects,'pending_object_count':valid*len(required_objects)-completed_objects,'no_data_object_count':(eligible-valid)*len(required_objects),'object_analysis_coverage':completed_objects/(valid*len(required_objects)) if valid else None,'unanalysed_valid_count':valid-analyzed,'no_data_count':eligible-valid,'sample_only':sample_only,'sources':list(sources.values())}

def execute(data,plan,session_id=None):
    prior_topic=data.db.execute('SELECT state_json FROM sessions WHERE session_id=?',(session_id,)).fetchone() if session_id else None
    topic_context=bool(prior_topic and json.loads(prior_topic[0]).get('topic_context'))
    if plan.get('kind')=='topic' or plan.get('mode')=='topic' or (topic_context and not plan.get('kind') and not plan.get('reset_scope') and plan.get('mode')!='comprehensive'):
        from topic_research import execute_topic
        return execute_topic(data,plan,session_id)
    if plan.get('mode')=='comprehensive':
        plan={k:v for k,v in plan.items() if k!='mode'}
        if topic_context and session_id:
            # Keep explicit subject context but clear the topical marker on an explicit comprehensive request.
            state=json.loads(prior_topic[0]);state.pop('topic_context',None)
            with data.db:data.db.execute('INSERT OR REPLACE INTO sessions(session_id,state_json) VALUES(?,?)',(session_id,json.dumps(state,ensure_ascii=False)))
    manager_kinds={'manager_latest','manager_history','manager_compare','manager_screen','manager_changes'}
    prior=data.db.execute('SELECT state_json FROM sessions WHERE session_id=?',(session_id,)).fetchone() if session_id else None
    prior_state=json.loads(prior[0]) if prior else {}
    if 'manager' in plan and plan['manager'] is None and plan.get('kind') not in manager_kinds:
        plan={k:v for k,v in plan.items() if k!='manager'}
        if session_id and prior_state:
            for key in ['manager','manager_context','period_start','period_end']:prior_state.pop(key,None)
            with data.db:data.db.execute('INSERT OR REPLACE INTO sessions(session_id,state_json) VALUES(?,?)',(session_id,json.dumps(prior_state,ensure_ascii=False)))
    context=prior_state.get('manager_context') and not plan.get('reset_scope') and 'manager' not in plan
    if plan.get('kind') in manager_kinds or plan.get('manager') or context:
        from manager_queries import execute_manager
        return execute_manager(data,plan,session_id)
    allowed={'kind','funds','period','periods','fund_type','object','detail','nature','horizon','where','sample_only','within_previous','reset_scope','replace_where','limit','actual_model_id','manager_original','include_subthemes','view_basis','relative_to','objects'}
    if not isinstance(plan,dict) or set(plan)-allowed:raise ValueError('QueryPlan包含未知字段或不是对象')
    for k in ['sample_only','within_previous','reset_scope','replace_where','include_subthemes']:
        if k in plan and type(plan[k])!=bool:raise ValueError(f'{k}必须为布尔值')
    if 'funds' in plan and (not isinstance(plan['funds'],list) or not plan['funds'] or not all(isinstance(v,str) and v.strip() for v in plan['funds'])):raise ValueError('funds必须为非空基金标识数组')
    if 'periods' in plan and (not isinstance(plan['periods'],list) or not plan['periods']):raise ValueError('periods必须为非空数组')
    if 'limit' in plan and type(plan['limit'])!=int:raise ValueError('limit必须为整数')
    def check_expr(e):
        if not isinstance(e,dict):raise ValueError('where条件必须为对象')
        if 'op' in e:
            if set(e)-{'op','conditions'} or e['op'] not in ['AND','OR'] or not isinstance(e.get('conditions'),list) or not e['conditions']:raise ValueError('组合条件需AND/OR及非空conditions')
            for c in e['conditions']:check_expr(c)
        else:
            if set(e)-{'object','object_id','direction','nature','horizon','detail','qualification','include_subthemes','view_basis','relative_to'}:raise ValueError('where叶子包含未知字段')
            canonical(e.get('object_id',e.get('object','')))
            if e.get('direction') not in ['乐观','中性','悲观','未提及']:raise ValueError('where需明确合法direction')
            if e.get('nature') is not None:selected_natures(canonical(e.get('object_id',e.get('object',''))),e['nature'])
            if e.get('view_basis','absolute') not in ['absolute','relative','all']:raise ValueError('view_basis错误')
            if e.get('horizon') and e['horizon'] not in HORIZONS:raise ValueError('horizon不在期限枚举中')
            if 'include_subthemes' in e and type(e['include_subthemes'])!=bool:raise ValueError('include_subthemes必须布尔值')
    if plan.get('where'):check_expr(plan['where'])
    if plan.get('nature') is not None:selected_natures('equity.tech',plan['nature'])
    if plan.get('view_basis','absolute') not in ['absolute','relative','all']:raise ValueError('view_basis错误')
    if 'objects' in plan and (not isinstance(plan['objects'],list) or not plan['objects']):raise ValueError('objects需为非空对象数组')
    if plan.get('objects'):
        for o in plan['objects']:canonical(o)
    if plan.get('horizon') and plan['horizon'] not in HORIZONS:raise ValueError('horizon不在期限枚举中')
    stored=data.db.execute('SELECT state_json FROM sessions WHERE session_id=?',(session_id,)).fetchone() if session_id else None
    session=json.loads(stored[0]) if stored else {}
    p=inherit(plan,session);kind=p.get('kind','single');period=period_date(p.get('period') or data.latest_period());p['period']=period
    if p.get('objects'):p['objects']=list(dict.fromkeys(canonical(o) for o in p['objects']))
    if p.get('where'):p['where']=effective_where(p['where'],p)
    funds=resolve_scope(data,p,session);model=p.get('actual_model_id')
    if not 1<=p.get('limit',50)<=5000:raise ValueError('limit应为1—5000')
    def needed(expr):
        if not expr:return []
        if 'op' in expr:return [o for c in expr.get('conditions',[]) for o in needed(c)]
        return [canonical(expr.get('object_id',expr.get('object','')))]
    required=([canonical(o) for o in p['objects']] if kind=='single' and p.get('objects') else list(OBJECTS) if kind=='single' else needed(p.get('where')) or ([canonical(p['object'])] if p.get('object') else None))
    result={'kind':kind,'period':period,'scope':'真实目的性样本（含待分析记录）' if p.get('sample_only') else '指定基金范围','test_only':data.meta('test_only')=='1','rule_version':RULE_VERSION,'query_version':QUERY_VERSION,'rule_hash':rules_hash(),'effective_plan':p,'coverage':coverage(data,funds,period,model,p.get('sample_only',False),required),'manager_note':'基金经理为原始辅助字段，不表示报告期历史任职','rows':[],'matched_codes':[]}
    sampleids={r['record_id'] for r in data.sample_rows()} if p.get('sample_only') else None
    result['excluded_record_ids']=[]
    result['data_version']=data.meta('data_version','legacy-unversioned')
    if kind=='single':
        if not p.get('funds'):raise ValueError('单基金分析需提供基金名称或代码')
        if len(funds)!=1:raise ValueError('单基金场景只接受一只基金')
        f=funds[0];r=data.get_record(f['code'],period)
        rid=f['code']+'_'+period
        if sampleids is not None and rid not in sampleids:
            result.update({'fund':f,'state':'不在样本范围','fund_report_analysis_state':'不在样本范围','object_states':[],'source_record':None,'source_excerpt':None,'excluded_record_ids':[rid]})
        else:
            scopes=[state_for(data,r,o,p.get('detail'),p.get('nature'),p.get('horizon'),model,True,p.get('view_basis','absolute'),p.get('relative_to')) for o in required]
            allscopes=[state_for(data,r,o,actual_model_id=model,include_subthemes=True) for o in OBJECTS]
            # 完整报告保留各性质独立记录，方向汇总仍采用对象对应的默认研究口径。
            rawscopes=[state_for(data,r,o,p.get('detail'),p.get('nature') or NATURES,p.get('horizon'),model,True,'all',p.get('relative_to')) for o in required]
            opinions={o['opinion_id']:o for st in rawscopes for o in st['opinions']}
            def completion(ss):
                if not r or not r['text_hash']:return '无数据'
                n=sum(st['analyzed'] for st in ss)
                return '已分析' if n==len(ss) else '部分分析' if n else '分析失败' if any(st['state']=='分析失败' for st in ss) else '待分析'
            state=completion(scopes)
            result.update({'fund':f,'state':state,'fund_report_analysis_state':completion(allscopes),'required_object_count':len(required),'completed_object_count':sum(x['analyzed'] for x in scopes),'pending_object_count':sum(not x['analyzed'] and x['state']!='无数据' for x in scopes),'fund_report_required_object_count':len(OBJECTS),'fund_report_completed_object_count':sum(x['analyzed'] for x in allscopes),'nearest_valid_period':data.nearest_valid_period(f['code'],period),'object_states':scopes,'rows':list(opinions.values()),'source_record':{k:r[k] for k in ['record_id','source_file','source_sheet','source_cell','text_hash']} if r else None,'source_excerpt':r['clean_text'][:300] if r and r['clean_text'] else None,'source_excerpt_note':'仅原文预览，全文通过extract_viewpoints.py按需读取；未据此生成方向判断'})
            result.update(manager_metadata(r))
            result['matched_codes']=[f['code']]
    elif kind in ['screen','logic']:
        where=p.get('where')
        result['relative_preference_rows']=[]
        if not where and kind=='screen':raise ValueError('筛选需where条件')
        for f in funds:
            r=data.get_record(f['code'],period)
            if sampleids is not None and (not r or r['record_id'] not in sampleids):continue
            if where:matched,details=evaluate(data,r,where,model)
            else:matched,details=True,[state_for(data,r,canonical(p['object']),p.get('detail'),p.get('nature'),p.get('horizon'),model,p.get('include_subthemes',False),p.get('view_basis','absolute'),p.get('relative_to'))]
            relative={o['opinion_id']:o for st in details for o in st.get('relative_preferences',[])}
            if relative:result['relative_preference_rows'].append({'fund_code':f['code'],'fund_name':f['name'],'period':period,'opinions':list(relative.values()),'notice':'相对偏好单列，不等于绝对看好或看空；不计入默认匹配名单'})
            if not matched:continue
            result['matched_codes'].append(f['code'])
            shown=[d for d in details if d['object_id']==canonical(p['object'])] if kind=='logic' and p.get('object') else details
            result['rows'].append({'fund_code':f['code'],'fund_name':f['name'],'fund_type':f['fund_type'],'period':period,'conditions':shown,**manager_metadata(r)})
        result['total_matches']=len(result['rows']);result['rows']=result['rows'][:p.get('limit',50)]
        if not result['coverage']['analyzed_record_count']:result['notice']='当前范围尚无已分析结果；零匹配不表示没有基金持该观点。'
    elif kind=='history':
        if len(funds)!=1 or not p.get('funds'):raise ValueError('历史追踪需唯一基金')
        oid=canonical(p['object']);periods=[period_date(x) for x in p['periods']] if p.get('periods') else data.periods()
        f=funds[0]
        for pp in sorted(set(periods)):
            rid=f['code']+'_'+pp
            if sampleids is not None and rid not in sampleids:result['excluded_record_ids'].append(rid);continue
            r=data.get_record(f['code'],pp);st=state_for(data,r,oid,p.get('detail'),p.get('nature'),p.get('horizon'),model,p.get('include_subthemes',False),p.get('view_basis','absolute'),p.get('relative_to'))
            result['rows'].append({'fund_code':f['code'],'fund_name':f['name'],'period':pp,**st,**manager_metadata(r)})
        result['tracking_rule']='只有可比对象、性质、期限和条件一致的明确判断才描述方向变化；缺失不解释为转向中性。'
        hs={}
        for rr in result['rows']:
            if rr.get('producer_kind'):
                sr={k:rr.get(k) for k in ['producer_kind','actual_model_id','review_status']};hs[json.dumps(sr,sort_keys=True)]=sr
        result['coverage']={'unit':'基金—报告期—指定对象','scope_count':len(result['rows']),'analyzed_record_count':sum(r['analyzed'] for r in result['rows']),'valid_text_count':sum(r['state']!='无数据' for r in result['rows']),'sources':list(hs.values())}
        result['matched_codes']=[f['code']] if result['rows'] else []
    elif kind in ['compare','distribution','consensus']:
        if not p.get('object'):raise ValueError('比较和统计需明确对象')
        oid=canonical(p['object']);nature=p.get('nature')
        if kind=='compare' and not nature:raise ValueError('横向比较需指定同一观点性质nature')
        if kind in ['distribution','consensus'] and not p.get('sample_only'):raise ValueError('V0.1分布与共识统计仅支持sample_only=true')
        for f in funds:
            r=data.get_record(f['code'],period)
            if sampleids is not None and (not r or r['record_id'] not in sampleids):continue
            result['rows'].append({'fund_code':f['code'],'fund_name':f['name'],'fund_type':f['fund_type'],'period':period,**state_for(data,r,oid,p.get('detail'),nature,p.get('horizon'),model,p.get('include_subthemes',False),p.get('view_basis','absolute'),p.get('relative_to')),**manager_metadata(r)})
        result['matched_codes']=[r['fund_code'] for r in result['rows']]
        counts={s:0 for s in ['明确乐观','明确中性','明确悲观','条件性乐观','条件性中性','条件性悲观','混合观点','仅提及','未提及','无数据','待分析','分析失败']}
        for r in result['rows']:
            key=(('条件性' if r.get('conditional') else '明确')+r['direction']) if r['state']=='明确观点' else r['state'];counts[key]+=1
        analyzed=sum(r['analyzed'] for r in result['rows']);mentioned=sum(r['mentioned'] for r in result['rows']);valid=sum(r['state']!='无数据' for r in result['rows'])
        result['statistics']={'unit':'基金—报告期—对象（性质/期限以effective_plan为准）','denominator':len(result['rows']),'valid_text_count':valid,'analyzed_count':analyzed,'mentioned_count':mentioned,'analysis_coverage':analyzed/valid if valid else None,'mention_rate':mentioned/analyzed if analyzed else None,'direction_effective_coverage':sum(v for k,v in counts.items() if k.startswith(('明确','条件性')))/analyzed if analyzed else None,'counts':counts,'mixed_rule':'多条相反方向及未拆分混合判断单列，不折中为中性；条件性独立计数','scope_note':'目的性样本或指定基金子样本，不代表全市场共识'}
    else:raise ValueError(f'未知研究场景：{kind}')
    if session_id:
        state={k:p[k] for k in INHERITED+['where'] if k in p}
        prior_scope=session.get('scope_codes')
        state['scope_codes']=[f['code'] for f in data.resolve_funds(p['funds'])] if p.get('funds') else [f['code'] for f in funds] if p.get('within_previous') else (None if p.get('reset_scope') else prior_scope)
        state['last_result_codes']=result['matched_codes']
        with data.db:data.db.execute('INSERT OR REPLACE INTO sessions(session_id,state_json) VALUES(?,?)',(session_id,json.dumps(state,ensure_ascii=False)))
    return result

def parse_question(question,session=None):
    """有限命令行演示适配；通用自然语言语义由加载Skill的Agent转QueryPlan。"""
    q=question.strip();p={};dates=re.findall(r'20\d{2}Q[1-4]|20\d{2}-(?:03-31|06-30|09-30|12-31)',q,re.I)
    if ('悲观' in q or '看空' in q) and ('乐观' in q or '看好' in q):raise ValueError('多个对象方向不同，请由Agent提交分别指定方向的结构化where')
    if dates:p['period']=dates[-1]
    codes=re.findall(r'(?<!\d)\d{6}(?:\.OF)?(?!\d)',q,re.I)
    if codes:p['funds']=codes
    if '主动权益' in q:p['fund_type']='主动权益'
    elif '固收+' in q:p['fund_type']='固收+'
    if any(x in q for x in ['刚才','这些基金','在上轮']):p['within_previous']=True
    candidates=[]
    for oid,entry in OBJECTS.items():
        if any(x in q for x in [entry['name']]+entry['aliases']):candidates.append((oid,entry['name']))
    # 限定词与对象必须由本地小解析器明确关联，复杂句直接要求Agent结构化，禁止猜测。
    candidates=list(dict.fromkeys(candidates))
    direction='悲观' if '悲观' in q or '看空' in q else ('中性' if '中性' in q else '乐观')
    if '逻辑' in q:p['kind']='logic';p['object']=candidates[0][1] if candidates else (session or {}).get('object','科技')
    elif '历史' in q or '追踪' in q:p['kind']='history';p['object']=candidates[0][1] if candidates else '科技'
    elif '对比' in q or '比较' in q:p['kind']='compare';p['object']=candidates[0][1] if candidates else '科技';p['nature']='投资价值判断'
    elif '共识' in q or '分歧' in q or '分布' in q:
        p['kind']='consensus' if '共识' in q or '分歧' in q else 'distribution';p['sample_only']=True;p['object']=candidates[0][1] if candidates else '科技'
    elif '哪些' in q or '筛选' in q or '看好' in q:
        if not candidates:raise ValueError('命令行未识别对象，请由Agent生成结构化查询计划')
        p['kind']='screen';leaves=[{'object_id':oid,'direction':direction} for oid,_ in candidates]
        p['where']=leaves[0] if len(leaves)==1 else {'op':'OR' if '或者' in q or '或' in q or 'OR' in q else 'AND','conditions':leaves}
    else:p['kind']='single'
    if '最新一期' in q:p['period']=None
    if '改为' in q:p['replace_where']=False
    if '基金经理' in q and p['kind']=='screen':p['kind']='manager_screen'
    if not codes and p['kind']=='single':
        name=re.sub(r'20\d{2}Q[1-4]|分析|查询|最新一期|的|季报|观点|[，。？? ]','',q)
        if name:p['funds']=[name]
    return p

if __name__=='__main__':
    p=argparse.ArgumentParser();add_db_argument(p);p.add_argument('--plan');p.add_argument('--question');p.add_argument('--session');p.add_argument('--out');p.add_argument('--markdown');a=p.parse_args();d=LocalData(a.db)
    try:
        old=d.db.execute('SELECT state_json FROM sessions WHERE session_id=?',(a.session,)).fetchone() if a.session else None
        if a.plan:plan=json.loads(Path(a.plan).read_text(encoding='utf-8'))
        else:
            from topic_research import parse_topic_question
            previous=json.loads(old[0]) if old else None
            plan=parse_topic_question(d,a.question or '',previous) or parse_question(a.question or '',previous)
        result=execute(d,plan,a.session)
        if a.out:Path(a.out).parent.mkdir(parents=True,exist_ok=True);Path(a.out).write_text(dumps(result),encoding='utf-8')
        if a.markdown:
            from render_results import render
            Path(a.markdown).parent.mkdir(parents=True,exist_ok=True);Path(a.markdown).write_text(render(result),encoding='utf-8')
        if not a.out:print(dumps(result))
        else:print(dumps({'out':a.out,'state':result.get('state'),'rows':len(result['rows']),'coverage':result['coverage']}))
    except Exception as e:print(str(e),file=sys.stderr);sys.exit(1)
    finally:d.close()
