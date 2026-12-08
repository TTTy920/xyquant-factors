"""Portable UTF-8 CSV research papers; Python standard library only, no platform-specific runtime."""
import argparse,csv,json
from pathlib import Path
from render_results import opinion_rows

def research_rows(result):
    if result.get('kind')=='topic':
        from topic_exports import research_rows as topical_rows
        return topical_rows(result)
    if result.get('product_comparison'):return research_rows(result['product_comparison'])
    rows=[]
    def emit(fund,st,period):
        ops=st.get('opinions',[])
        rows.append({'基金代码':fund.get('fund_code',fund.get('code')),'基金名称':fund.get('fund_name',fund.get('name')),'报告期':period,'对象':st['object'],'状态':st['state'],'方向':st['direction'],'限定':st.get('qualification',''),'细分对象':st.get('detail') or '', '核心投资逻辑':'；'.join(dict.fromkeys(o['logic'] for o in ops)), '风险因素':'；'.join(dict.fromkeys(r for o in ops for r in o['risks'])),'比较口径':{'absolute':'非相对观点','relative':'相对偏好','all':'分别保留'}.get(st.get('view_basis','absolute')),'判断性质':'、'.join(st.get('selected_natures') or dict.fromkeys(o['nature'] for o in ops)),'时间期限':st.get('selected_horizon') or '、'.join(dict.fromkeys(o['horizon'] for o in ops)) or '未明确'})
        meta=ops[0] if ops else fund
        co=fund.get('co_managed',meta.get('co_managed'))
        rows[-1].update({'报告期经理名单':fund.get('period_manager_list',meta.get('period_manager_list')),'查询匹配经理':fund.get('matched_manager',meta.get('matched_manager')),'共同管理状态':'共同管理' if co is True else '名单单经理' if co is False else '名单缺失','观点归属说明':fund.get('attribution_note',meta.get('attribution_note')),'数据版本':fund.get('data_version',meta.get('data_version')),'原文证据':'\n'.join(dict.fromkeys(o['evidence']['quote'] for o in ops)),'来源记录ID':fund.get('source_record_id') or (ops[0].get('source_record_id') if ops else None),'来源单元格':fund.get('source_cell') or (ops[0].get('source_cell') if ops else None)})
    def emit_view(v,change=None,side=None):
        for st in v.get('object_states') or [v]:
            emit(v,st,v['period'])
            if change:
                rows[-1].update({'变更前报告期':change['previous_period'],'变更后报告期':change['period'],'变更阶段':side,'新增经理':'、'.join(change['added_managers']),'减少经理':'、'.join(change['removed_managers']),'名单变化状态':change['state']})
    if result['kind']=='manager_changes':
        for r in result['rows']:
            for side in ['before','after']:
                v=r.get(side)
                if v:emit_view(v,r,'变更前' if side=='before' else '变更后')
    elif result['kind']=='single':
        fund={**result['fund'],**{k:result.get(k) for k in ['period_manager_list','matched_manager','co_managed','attribution_note','data_version']}}
        for st in result.get('object_states',[]):emit(fund,st,result['period'])
    else:
        for r in result['rows']:
            if 'conditions' in r:
                for st in r['conditions']:emit(r,st,r['period'])
            elif 'object' in r:emit_view(r)
    return rows

def export(result,out):
    if result.get('document_version'):
        from research_outputs import build_document
        from research_csv import export_document
        return export_document(build_document(result),out)
    if result.get('kind')=='topic':
        from topic_exports import export_topic
        return export_topic(result,out)
    out=Path(out);out.mkdir(parents=True,exist_ok=True)
    groups={'研究结果':research_rows(result),'原文证据':opinion_rows(result),'相对偏好':[o for row in result.get('relative_preference_rows',[]) for o in row['opinions']]}
    groups['统计范围']=[{'项目':k,'内容':json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v} for k,v in {'报告期':result['period'],'数据类型':'合成测试数据' if result['test_only'] else '真实数据','规则版本':result['rule_version'],**result['coverage']}.items()]
    files=[]
    for name,rows in groups.items():
        fields=list(dict.fromkeys(k for row in rows for k in row)) or ['状态']
        with (out/(name+'.csv')).open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
            for row in rows:
                safe={k:json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v for k,v in row.items()}
                # CSV以文本导入Excel，避免原文成为公式；不改变底层JSON证据。
                safe={k:("'"+v if isinstance(v,str) and v.startswith(('=','+','-','@')) else v) for k,v in safe.items()}
                w.writerow(safe)
        files.append(str(out/(name+'.csv')))
    return files

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--input',required=True);p.add_argument('--out',required=True);a=p.parse_args()
    print(json.dumps(export(json.loads(Path(a.input).read_text(encoding='utf-8')),a.out),ensure_ascii=False,indent=2))
