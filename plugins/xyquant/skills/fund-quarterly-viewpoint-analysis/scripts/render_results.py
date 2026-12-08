"""Five client-facing research outputs. Preserve qualifications and source evidence."""
import argparse,json
from pathlib import Path

TITLES={'single':'单基金季报观点分析报告','screen':'多条件基金观点筛选清单','logic':'多条件基金观点筛选清单：核心逻辑','history':'历史观点追踪报告','compare':'多基金观点对比矩阵','comprehensive_compare':'多基金全面观点对比矩阵','consensus':'基金观点共识与分歧分析报告','distribution':'基金观点共识与分歧分析报告：样本分布'}
def cell(v):return str('—' if v is None or v=='' else v).replace('|','\\|').replace('\n','<br>')
def table(headers,rows):
    return '\n'.join(['| '+' | '.join(headers)+' |','| '+' | '.join(['---']*len(headers))+' |']+['| '+' | '.join(cell(x) for x in row)+' |' for row in rows])
def opinion_rows(result):
    if result.get('product_comparison'):return opinion_rows(result['product_comparison'])
    rr=[]
    def emit(op,container=None):
        row=container or op
        relative=(f"相对{op['relative_to']}，依据：{op['comparison_basis']}" if op.get('relative_to') else '非相对比较')
        qualification=('条件：'+str(op['trigger']) if op.get('conditional') else '非条件判断')
        rr.append({'基金代码':op.get('fund_code',row.get('fund_code')),'基金名称':op.get('fund_name',row.get('fund_name')),'报告期':op.get('period',row.get('period')),'报告期经理名单':op.get('period_manager_list',row.get('period_manager_list')),'查询匹配经理':op.get('matched_manager',row.get('matched_manager')),'共同管理状态':'共同管理' if op.get('co_managed',row.get('co_managed')) is True else '名单单经理' if op.get('co_managed',row.get('co_managed')) is False else '名单缺失','观点归属说明':op.get('attribution_note',row.get('attribution_note')),'数据版本':op.get('data_version',row.get('data_version')),'一级维度':op['dimension'],'标准对象':op['standard_object'],'细分对象':'、'.join(op['sub_objects']),'原文对象':op['original_object'],'方向':op['direction'],'状态':op['state'],'性质':op['nature'],'期限':op['horizon'],'条件及限定':qualification,'相对比较':relative,'绝对价格方向':op.get('absolute_direction'),'核心逻辑':op['logic'],'风险因素':'、'.join(op['risks']),'原文证据':op['evidence']['quote'],'来源记录ID':op.get('source_record_id'),'来源单元格':op.get('source_cell'),'文本哈希':op.get('text_hash'),'分析ID':op.get('analysis_id'),'实际模型标识':op.get('actual_model_id'),'生成类型':op.get('producer_kind'),'复核状态':op.get('review_status')})
    for r in result.get('rows',[]):
        if 'before' in r and 'after' in r:
            for v in [r['before'],r['after']]:
                if v:
                    for op in v.get('opinions',[]):emit(op,v)
            continue
        if 'evidence' in r:emit(r)
        elif 'conditions' in r:
            for c in r['conditions']:
                for op in c['opinions']:emit(op,r)
        else:
            for op in r.get('opinions',[]):emit(op,r)
    return rr

def legacy_render(r):
    if r['kind']=='topic':
        from topic_research import render_topic
        return render_topic(r)
    if r['kind'].startswith('manager_'):
        from manager_queries import render_manager_result
        return render_manager_result(r)
    p=r.get('effective_plan',{});cov=r['coverage'];lines=[f"# {TITLES[r['kind']]}",f"报告期：{r['period']}。研究范围：{r['scope']}。"]
    if r['test_only']:lines+=['**合成测试数据，仅用于执行流程演示，不是真实基金研究结论。**']
    lines+=[f"统计单位：{cov['unit']}。范围内{cov['scope_count']}条，有效文本{cov['valid_text_count']}条，查询所需范围已分析{cov['analyzed_record_count']}条。",r['manager_note']]
    sources=cov.get('sources',[])
    lines.append('分析来源与复核状态：'+('；'.join(f"{s['producer_kind']} / {s['review_status']} / 实际模型：{s['actual_model_id'] or s.get('model_identity_status','未暴露')}" for s in sources) if sources else '当前没有可用于本次查询的模型/人工分析结果；尚未复核，不生成研究方向')+'。')
    if p.get('object'):lines.append(f"对象：{p['object']}；性质：{p.get('nature','按对象默认研究性质')}；期限：{p.get('horizon','分别保留原期限')}；比较口径：{ {'absolute':'非相对观点（不混入相对偏好）','relative':'相对资产偏好','all':'分别保留'}[p.get('view_basis','absolute')]}。")
    if r.get('excluded_record_ids'):lines.append('已排除样本范围外记录：'+ '、'.join(r['excluded_record_ids'])+'。')
    if r['kind']=='single':
        lines+=[f"基金：{r['fund']['name']}（{r['fund']['code']}）；状态：**{r['state']}**。"]
        if r.get('period_manager_list') is not None:lines.append(f"本报告期经理名单：{r['period_manager_list']}；共同管理：{'是' if r.get('co_managed') else '否'}。{r.get('attribution_note','')}")
        if 'required_object_count' in r:lines.append(f"本次要求{r['required_object_count']}个标准对象，已完成{r['completed_object_count']}个，待分析{r['pending_object_count']}个；基金完整报告状态：{r['fund_report_analysis_state']}（{r['fund_report_completed_object_count']}/{r['fund_report_required_object_count']}对象）。完整报告覆盖率与对象覆盖率分列，不用单个对象代替全部完成。")
        if r['state']=='不在样本范围':lines.append('所选基金—报告期记录不在样本清单内，不展示其原文或观点；这不是无数据或未提及。')
        if r['state']=='无数据':lines.append(f"所选期无可用文本。最近有数据的报告期：{r.get('nearest_valid_period') or '无'}；未自动替换研究报告期。")
        elif r['state'] in ['待分析','分析失败']:
            lines.append('当前不生成观点方向和投资逻辑。以下为原文预览，供授权后分析定位：')
            lines.append('> '+(r.get('source_excerpt') or '').replace('\n','\n> '))
        if r.get('source_record'):lines.append('来源：'+r['source_record']['record_id']+'，单元格 '+r['source_record']['source_cell']+'。')
        states=[x for x in r.get('object_states',[]) if x['state']!='待分析']
        if states:lines+=['',table(['对象','状态','方向'],[[x['object'],x['state'],x['direction']] for x in states])]
    elif r['kind'] in ['screen','logic']:
        lines.append(f"匹配{r.get('total_matches',len(r['rows']))}只基金；展示{len(r['rows'])}只。默认筛选明确观点，条件性和分化观点需单独指定。")
        if r.get('notice'):lines.append(r['notice'])
        summary=[]
        for row in r['rows']:
            for st in row['conditions']:
                qualification=st.get('qualification')
                if len(st.get('qualifications',[]))>1 and st.get('matched_qualifications'):qualification+='（本次匹配：'+'、'.join(st['matched_qualifications'])+'）'
                summary.append([row['fund_name'],row['fund_code'],st['object'],st['state'],st['direction'],qualification])
        lines+=['',table(['基金','代码','对象','状态','方向','限定'],summary)]
    elif r['kind']=='comprehensive_compare':
        lines+=['',table(['基金','代码']+r['matrix_columns'],[[x['fund_name'],x['fund_code']]+[x['cells'].get(k,'—') for k in r['matrix_columns']] for x in r['matrix']])]
        lines+=['','主要共识与分歧（仅限指定基金及可比口径）：',table(['对象/性质','分组计数'],[[x['label'],json.dumps(x['counts'],ensure_ascii=False)] for x in r['comparison_summary']])]
    else:
        summary=[[x.get('fund_name'),x['period'],x['object'],x['state'],x['direction'],x.get('qualification')] for x in r['rows']]
        lines+=['',table(['基金','报告期','对象','状态','方向','限定'],summary)]
    opinions=opinion_rows(r)
    relative=r.get('relative_preference_rows',[])
    if not relative:
        for row in r.get('object_states',[]) if r['kind']=='single' else r.get('rows',[]):
            for st in row.get('conditions',[row]):
                if st.get('relative_preferences'):relative.append({'fund_name':r['fund']['name'] if r['kind']=='single' else row.get('fund_name'),'opinions':st['relative_preferences']})
    if relative:
        lines+=['','## 相对偏好证据（与非相对观点分别展示）','默认非相对观点筛选不纳入相对偏好；显式相对筛选按所给条件处理。',table(['基金','比较','核心逻辑','原文证据'],[[row['fund_name'],o['standard_object']+' 相对 '+o['relative_to'],o['logic'],o['evidence']['quote']] for row in relative for o in row['opinions']])]
    if opinions:
        lines+=['','## 观点、逻辑与证据','',table(['基金','对象/细分','性质/期限','方向/状态','条件/相对比较','核心逻辑及风险','原文证据/来源'],[[x['基金名称'],x['标准对象']+(' / '+x['细分对象'] if x['细分对象'] else ''),x['性质']+' / '+x['期限'],str(x['方向'] or '空')+' / '+x['状态'],x['条件及限定']+'；'+x['相对比较'],x['核心逻辑']+('；风险：'+x['风险因素'] if x['风险因素'] else ''),x['原文证据']+'（'+str(x['来源记录ID'])+'，'+str(x['来源单元格'])+'）'] for x in opinions])]
        sources=sorted({(x['生成类型'],x['复核状态'],str(x['实际模型标识'] or ('平台未暴露' if x['生成类型']=='agent_native' else '不适用'))) for x in opinions})
        lines+=['','结果来源：'+'；'.join(f'{k}，{review}，实际模型：{model}' for k,review,model in sources)+'。未暴露模型身份不补写型号。']
    if 'statistics' in r:
        st=r['statistics'];lines+=['','## 样本共识与分歧','',table(['分组','基金—报告期数'],list(st['counts'].items()))]
        def rate(k):return '不可计算' if st[k] is None else f'{st[k]:.1%}'
        lines+=[f"分母{st['denominator']}，有效文本{st['valid_text_count']}，已分析{st['analyzed_count']}，提及{st['mentioned_count']}。分析覆盖率（已分析/有效文本）：{rate('analysis_coverage')}；提及率（提及/已分析）：{rate('mention_rate')}；方向有效覆盖率（明确及条件性方向/已分析）：{rate('direction_effective_coverage')}。",st['mixed_rule']+'。'+st['scope_note']+'。']
        if st['analyzed_count']==0:lines.append('尚无可据以判断共识或分歧的已分析结果；未提及数量不从待分析记录推算。')
        else:
            positive=st['counts']['明确乐观'];negative=st['counts']['明确悲观']
            lines.append(f'在本次同口径样本中，明确乐观{positive}条、明确悲观{negative}条；其余限定状态按上表单列。共识与分歧的投资逻辑应由Agent逐条引用上述证据说明，不用计数替代因果分析。')
    if r['kind']=='history':lines+=['',r['tracking_rule']]
    if not opinions:lines+=['','方向、核心逻辑和观点证据：当前无满足本次口径的已校验观点记录，不以缺失值补成中性。']
    return '\n\n'.join(lines)+'\n'


def render(r):
    from research_outputs import build_document,markdown
    return markdown(build_document(r))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--input',required=True);p.add_argument('--out',required=True);a=p.parse_args();r=json.loads(Path(a.input).read_text(encoding='utf-8'));Path(a.out).write_text(render(r),encoding='utf-8')

