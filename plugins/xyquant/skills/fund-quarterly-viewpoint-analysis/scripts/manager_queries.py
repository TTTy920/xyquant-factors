"""Quarterly roster-based manager views, never E-column historical backfill."""
import copy,json
from common import RULE_VERSION,QUERY_VERSION,rules_hash
from manager_names import record_managers,ATTRIBUTION

MAP={'single':'manager_latest','history':'manager_history','compare':'manager_compare','screen':'manager_screen','logic':'manager_screen'}
CORE_FIELDS={'funds','fund_type','sample_only','actual_model_id','nature','horizon','object','detail','view_basis','relative_to','include_subthemes','where','limit','replace_where'}
MANAGER_FIELDS={'kind','manager','period','period_start','period_end','periods','within_previous','reset_scope','include_unchanged','and_scope'}

def product_view(data,record_id,p,manager=None):
    from query_viewpoints import execute
    code,period=record_id.split('_');rec=data.get_record(code,period)
    filters={k:p[k] for k in ['nature','horizon','detail','view_basis','relative_to','include_subthemes','actual_model_id','sample_only'] if k in p}
    if p.get('object'):
        sub=execute(data,{'kind':'history','funds':[code],'periods':[period],'object':p['object'],**filters})
        if not sub['rows']:return None
        row=sub['rows'][0]
    else:
        sub=execute(data,{'kind':'single','funds':[code],'period':period,**filters})
        if sub['state']=='不在样本范围':return None
        row={'fund_code':code,'fund_name':rec['name'],'period':period,'state':sub['state'],'direction':None,'opinions':sub['rows'],'object_states':sub['object_states'],'object':'全部研究对象','coverage':sub['coverage']}
    meta=record_managers(data,record_id,manager)
    for op in row.get('opinions',[]):op.update(meta)
    row.update(meta);row.update({'source_record_id':record_id,'source_cell':rec['source_cell'],'source_file':rec['source_file'],'text_hash':rec['text_hash'],'fund_type':rec['fund_type']})
    return row

def execute_manager(data,plan,session_id=None):
    from query_viewpoints import execute,inherit,period_date
    if set(plan)-(CORE_FIELDS|MANAGER_FIELDS):raise ValueError('经理查询含未知字段')
    if not data.has_rosters:raise ValueError('此数据库没有季度经理关系表，请使用V0.2新版库，不回填E列')
    old=data.db.execute('SELECT state_json FROM sessions WHERE session_id=?',(session_id,)).fetchone() if session_id else None
    previous=json.loads(old[0]) if old else {}
    session={} if plan.get('reset_scope') else previous
    # 时间是一组互斥筛选模式。用户显式更新任一时间条件时，只使用本轮给出的时间字段。
    time_keys={'period','periods','period_start','period_end'}
    if any(k in plan for k in time_keys):
        if plan.get('periods') is not None and any(plan.get(k) is not None for k in ['period_start','period_end']):raise ValueError('periods与时间范围不能在同一请求混用，请明确选择一种')
        session={k:v for k,v in session.items() if k not in time_keys}
    inherited_plan=copy.deepcopy(plan)
    if inherited_plan.get('kind')=='manager_screen':inherited_plan['kind']='screen'
    p=inherit(inherited_plan,session)
    for key in ['manager','period_start','period_end','periods','and_scope']:
        if key not in p and key in session:p[key]=session[key]
    p['kind']=MAP.get(p.get('kind'),p.get('kind','manager_latest'));kind=p['kind']
    if p.get('and_scope','same_fund_same_period')!='same_fund_same_period':raise ValueError('V0.2经理AND筛选只支持同基金同报告期共同满足，不跨产品拼接')
    if kind not in ['manager_latest','manager_history','manager_compare','manager_screen','manager_changes']:raise ValueError('不支持的经理研究场景')
    period=period_date(p.get('period') or data.latest_period());p['period']=period
    if kind=='manager_changes' and p.get('period_end'):period=period_date(p['period_end']);p['period']=period
    manager=p.get('manager')
    if manager is not None and (not isinstance(manager,str) or not manager.strip()):raise ValueError('manager须为非空精确姓名')
    if manager:manager=manager.strip();p['manager']=manager
    if kind in ['manager_latest','manager_history','manager_compare'] and not manager:raise ValueError('本场景需明确基金经理姓名')
    # 状态继承基金范围，不把上轮展示limit或某一季度的产品清单自动当成整个历史范围。
    basefunds=data.resolve_funds(p['funds']) if p.get('funds') else data.funds(p.get('fund_type'))
    if p.get('fund_type'):basefunds=[f for f in basefunds if f['fund_type']==p['fund_type']]
    scope=session.get('scope_codes')
    if scope is not None and not p.get('funds'):basefunds=[f for f in basefunds if f['code'] in scope]
    codes={f['code'] for f in basefunds}
    if p.get('within_previous'):
        if 'last_result_codes' not in session:raise ValueError('没有上一轮可继承的经理筛选结果')
        codes&=set(session['last_result_codes'])
    if kind=='manager_history':
        if p.get('periods') is not None:
            if not isinstance(p['periods'],list) or not p['periods']:raise ValueError('periods必须为非空报告期数组')
            periods=sorted(set(period_date(x) for x in p['periods']))
            # 兼容旧会话曾同时保存列表和范围的状态：列表是明确集合，不再交叉裁剪。
            p.pop('period_start',None);p.pop('period_end',None)
            period=periods[-1];p['period']=period
        else:
            start=period_date(p.get('period_start') or data.periods()[0]);end=period_date(p.get('period_end') or period)
            if start>end:raise ValueError('报告期起点晚于终点')
            periods=[x for x in data.periods() if start<=x<=end]
            period=end;p['period']=period
    else:periods=[period]
    sample_ids={x['record_id'] for x in data.sample_rows()} if p.get('sample_only') else None
    out={'kind':kind,'period':period,'effective_plan':p,'scope':'季度经理名单关联的基金产品，非经理独立发言','rule_version':RULE_VERSION,'query_version':QUERY_VERSION,'rule_hash':rules_hash(),'data_version':data.meta('data_version','legacy-unversioned'),'test_only':data.meta('test_only')=='1','manager_note':ATTRIBUTION,'rows':[],'matched_codes':[],'excluded_record_ids':[],'and_scope':'same_fund_same_period'}
    roster_ids=[]
    if kind!='manager_changes':
        sql='SELECT DISTINCT record_id,fund_code,report_period FROM fund_period_managers'+(' WHERE manager_name=?' if manager else '')+' ORDER BY report_period,fund_code'
        roster_ids=[dict(r) for r in data.db.execute(sql,(manager,) if manager else ()) if r['fund_code'] in codes and r['report_period'] in periods and (sample_ids is None or r['record_id'] in sample_ids)]
        if kind=='manager_screen':
            if not p.get('where'):raise ValueError('经理筛选需要where观点条件')
            # 先在基金—报告期内执行完整AND/OR，再关联经理；禁止先按经理合并不同基金的叶子。
            allowed={r['record_id'] for r in roster_ids}
            for pp in periods:
                funds=[r['fund_code'] for r in roster_ids if r['report_period']==pp]
                if not funds:continue
                sub=execute(data,{'kind':'screen','funds':list(dict.fromkeys(funds)),'period':pp,**{k:p[k] for k in CORE_FIELDS if k in p and k not in ['funds','fund_type','limit']},'limit':5000})
                for row in sub['rows']:
                    rid=row['fund_code']+'_'+pp
                    if rid not in allowed:continue
                    roster=record_managers(data,rid)
                    names=[manager] if manager else roster['period_managers']
                    rec=data.get_record(row['fund_code'],pp)
                    for name in names:
                        item=copy.deepcopy(row);meta=record_managers(data,rid,name);item.update(meta);item.update({'source_record_id':rid,'text_hash':rec['text_hash']})
                        for st in item['conditions']:
                            for op in st['opinions']:op.update(meta)
                        out['rows'].append(item)
            out['coverage']=_coverage(data,roster_ids,p)
        else:
            for r in roster_ids:
                row=product_view(data,r['record_id'],p,manager)
                if row:out['rows'].append(row)
            out['coverage']=_coverage(data,roster_ids,p)
        if not roster_ids:
            nearest=data.db.execute('SELECT max(report_period) FROM fund_period_managers WHERE manager_name=? AND report_period<=?',(manager,period)).fetchone()[0] if manager else None
            out['notice']='指定范围没有季度名单关联；不使用E列补全或自动切换报告期。';out['nearest_associated_period']=nearest
        elif out['coverage']['analyzed_record_count']==0:out['notice']='关联范围内尚无本口径已分析观点；零匹配不表示经理没有相关观点。'
        if kind=='manager_compare':
            out['comparison_note']='同一报告期的不同基金分别展示，产品间分歧不合成为唯一的经理个人观点。'
            if len(out['rows'])>=2:
                from compare_funds import compare
                from common import OBJECTS
                comparisons=[{'object':oid,**({'nature':p['nature']} if p.get('nature') else {})} for oid in ([p['object']] if p.get('object') else OBJECTS)]
                cp=compare(data,{'funds':[x['fund_code'] for x in out['rows']],'period':period,'comparisons':comparisons,**{k:p[k] for k in ['sample_only','horizon','detail','view_basis','relative_to','include_subthemes','actual_model_id'] if k in p}})
                for row in cp['rows']:
                    meta=record_managers(data,row['fund_code']+'_'+row['period'],manager);row.update(meta)
                    for op in row['opinions']:op.update(meta)
                out['product_comparison']=cp
    else:
        if not p.get('funds') or len(codes)>20:raise ValueError('名单变化查询需明确1—20只基金')
        allperiods=data.periods()
        for code in sorted(codes):
            for i,pp in enumerate(allperiods[1:],1):
                if pp>period:continue
                if p.get('period_start') and pp<period_date(p['period_start']):continue
                prev=allperiods[i-1];ids=[code+'_'+prev,code+'_'+pp]
                if sample_ids is not None and not all(x in sample_ids for x in ids):continue
                before=record_managers(data,ids[0]);after=record_managers(data,ids[1]);bn=set(before['period_managers']);an=set(after['period_managers'])
                known=bool(bn) and bool(an);changed=(bn!=an) if known else None
                if changed is False and not p.get('include_unchanged'):continue
                out['rows'].append({'fund_code':code,'fund_name':next(f['name'] for f in basefunds if f['code']==code),'period':pp,'previous_period':prev,'state':'名单变化' if changed else '名单未变化' if known else '名单缺失，无法判断变化','roster_changed':changed,'added_managers':sorted(an-bn) if known else [],'removed_managers':sorted(bn-an) if known else [],'before':product_view(data,ids[0],p),'after':product_view(data,ids[1],p),'attribution_note':ATTRIBUTION})
        ids={x for r in out['rows'] for x in [r['fund_code']+'_'+r['previous_period'],r['fund_code']+'_'+r['period']]}
        out['coverage']=_coverage(data,[{'record_id':rid,'fund_code':rid.split('_')[0],'report_period':rid.split('_')[1]} for rid in ids],p)
        out['comparison_note']='只描述相邻季度名单与基金观点的前后差异，不推断精确任职日，不将观点变化归因于新增或退出经理。'
    ids={r['source_record_id'] for r in out['rows'] if r.get('source_record_id')};products={r['fund_code'] for r in out['rows']};names={r['matched_manager'] for r in out['rows'] if r.get('matched_manager')}
    texts={(r['period'],r['text_hash']) for r in out['rows'] if r.get('text_hash')}
    if kind=='manager_changes':
        views=[v for r in out['rows'] for v in [r.get('before'),r.get('after')] if v]
        ids={v['source_record_id'] for v in views};texts={(v['period'],v['text_hash']) for v in views if v.get('text_hash')};names={n for v in views for n in v['period_managers']}
    out['counts']={'fund_products':len(products),'fund_period_records':len(ids),'distinct_period_texts':len(texts),'manager_names':len(names),'manager_product_rows':len(out['rows']),'manager_identity_basis':'精确姓名，非唯一人员ID'}
    out['matched_codes']=sorted(products);out['total_rows']=len(out['rows']);limit=p.get('limit',100)
    if type(limit)!=int or not 1<=limit<=5000:raise ValueError('limit需为1—5000')
    out['rows']=out['rows'][:limit]
    if session_id:
        state={k:v for k,v in p.items() if k not in ['kind','within_previous','reset_scope','limit']};state.update({'manager_context':True,'last_result_codes':out['matched_codes'],'scope_codes':sorted(codes) if p.get('funds') or p.get('within_previous') else session.get('scope_codes')})
        with data.db:data.db.execute('INSERT OR REPLACE INTO sessions(session_id,state_json) VALUES(?,?)',(session_id,json.dumps(state,ensure_ascii=False)))
    return out

def _coverage(data,records,p):
    from query_viewpoints import coverage,canonical,OBJECTS
    required=[]
    def walk(c):
        if 'op' in c:
            for x in c['conditions']:walk(x)
        else:required.append(canonical(c.get('object_id',c.get('object',''))))
    if p.get('where'):walk(p['where'])
    elif p.get('object'):required=[canonical(p['object'])]
    else:required=list(OBJECTS)
    valid=analyzed=0;sources={}
    for r in {x['record_id']:x for x in records}.values():
        fund=data.resolve_funds([r['fund_code']]);c=coverage(data,fund,r['report_period'],p.get('actual_model_id'),False,required);valid+=c['valid_text_count'];analyzed+=c['analyzed_record_count']
        for source in c['sources']:sources[json.dumps(source,sort_keys=True)]=source
    return {'unit':'唯一基金—报告期，季度经理关联','scope_count':len({x['record_id'] for x in records}),'valid_text_count':valid,'analyzed_record_count':analyzed,'analysis_coverage':analyzed/valid if valid else None,'sources':list(sources.values())}

def render_manager_result(r):
    from render_results import table,opinion_rows
    titles={'manager_latest':'基金经理最新关联产品观点报告','manager_history':'基金经理历史观点报告','manager_compare':'同一经理多产品观点比较','manager_screen':'基金经理维度筛选清单','manager_changes':'季度经理名单变化及基金观点比较'}
    lines=['# '+titles[r['kind']],f"报告期：{r['period']}；范围：{r['scope']}。",r['manager_note']]
    if r['test_only']:lines.append('**合成测试数据，不是真实基金或基金经理研究结论。**')
    lines.append(f"唯一基金—报告期{r['coverage']['scope_count']}条，有效文本{r['coverage']['valid_text_count']}条，已分析{r['coverage']['analyzed_record_count']}条。产品数、文本数和经理姓名数分别为：{r['counts']}。")
    sources=r['coverage']['sources'];lines.append('生成来源与复核状态：'+('；'.join(f"{s['producer_kind']} / {s['review_status']} / 实际模型：{s['actual_model_id'] or s.get('model_identity_status','未暴露')}" for s in sources) if sources else '本口径暂无已校验的模型或人工分析结果')+'。')
    if r.get('notice'):lines.append(r['notice'])
    if r['kind']=='manager_changes':
        lines.append(table(['基金','前期','本期','名单状态','新增','减少'],[[x['fund_name'],x['previous_period'],x['period'],x['state'],'、'.join(x['added_managers']),'、'.join(x['removed_managers'])] for x in r['rows']]))
        evidence={'rows':[x for row in r['rows'] for x in [row['before'],row['after']] if x]}
    else:
        lines.append(table(['查询经理','基金','代码','报告期','季度经理名单','共同管理','对象','状态','方向'],[[x.get('matched_manager'),x['fund_name'],x['fund_code'],x['period'],x['period_manager_list'],'是' if x['co_managed'] else '否' if x['co_managed'] is False else '未知',x.get('object','筛选条件'),x.get('state','按观点条件筛选'),x.get('direction')] for x in r['rows']]))
        evidence=r.get('product_comparison',r)
        if r.get('product_comparison'):
            cp=r['product_comparison'];lines+=['## 可比对象与性质矩阵',table(['基金']+cp['matrix_columns'],[[x['fund_name']]+[x['cells'].get(k,'—') for k in cp['matrix_columns']] for x in cp['matrix']]),'## 指定产品的共识与差异',table(['对象/性质','基金计数'],[[x['label'],json.dumps(x['counts'],ensure_ascii=False)] for x in cp['comparison_summary']])]
    ops=opinion_rows(evidence)
    if ops:lines+=['## 观点、逻辑和原文证据',table(['基金','报告期','对象','性质/期限','方向','条件','逻辑及风险','原文证据/来源'],[[x['基金名称'],x['报告期'],x['标准对象'],x['性质']+'/'+x['期限'],x['方向'],x['条件及限定'],x['核心逻辑']+('；风险：'+x['风险因素'] if x['风险因素'] else ''),x['原文证据']+'（'+str(x['来源记录ID'])+'，'+str(x['来源单元格'])+'）'] for x in ops])]
    else:lines.append('方向、逻辑和观点证据：当前没有满足口径的已校验观点，不以原文检索或经理名单代替正式观点结果。')
    if r.get('comparison_note'):lines.append(r['comparison_note'])
    return '\n\n'.join(lines)+'\n'
