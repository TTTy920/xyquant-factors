"""Small Agent orchestration helper: reuse single-object comparison, keeping object/nature cells separate."""
import argparse,json
from pathlib import Path
from common import OBJECTS,canonical,dumps,add_db_argument
from data_access import LocalData
from query_viewpoints import execute,selected_natures,coverage,resolve_scope
from render_results import render

def compare(data,plan):
    if not isinstance(plan.get('funds'),list) or not 2<=len(plan['funds'])<=20:raise ValueError('全面比较需2—20个明确基金标识')
    requests=plan.get('comparisons') or [{'object':oid} for oid in OBJECTS]
    if not requests:raise ValueError('comparisons不能为空')
    results=[]
    for req in requests:
        oid=canonical(req['object'])
        for nature in selected_natures(oid,req.get('nature')):
            sub={k:v for k,v in plan.items() if k not in ['comparisons','kind']}
            sub.update(req);sub.update({'kind':'compare','object':oid,'nature':nature})
            results.append(execute(data,sub))
    base=results[0];out={**base,'kind':'comprehensive_compare','effective_plan':plan,'rows':[],'matrix':[],'matrix_columns':[],'comparison_summary':[],'cell_coverage':[]}
    out.pop('statistics',None)  # 每个单元格分别统计，不把首个对象的统计冒充全面比较结论。
    funds={}
    for r in results:
        p=r['effective_plan'];label=OBJECTS[canonical(p['object'])]['name']+(' / '+p['detail'] if p.get('detail') else '')+' / '+p['nature']
        if label in out['matrix_columns']:raise ValueError('全面比较包含重复对象/性质单元格')
        out['matrix_columns'].append(label);counts={}
        for row in r['rows']:
            code=row['fund_code'];funds.setdefault(code,{'fund_code':code,'fund_name':row['fund_name'],'cells':{}})
            category=row['state']+(' / '+str(row['direction']) if row['direction'] else '')+(' / '+row['qualification'] if row.get('qualification') else '')
            funds[code]['cells'][label]=category;counts[category]=counts.get(category,0)+1
        out['rows'].extend(r['rows']);out['comparison_summary'].append({'label':label,'counts':counts});out['cell_coverage'].append({'label':label,**r['coverage']})
    out['matrix']=list(funds.values());out['matched_codes']=list(funds)
    # 每个请求对象均完成才算完成全面比较；逐单元格覆盖另行列出。
    required=list(dict.fromkeys(canonical(req['object']) for req in requests))
    out['coverage']=coverage(data,resolve_scope(data,base['effective_plan'],{}),base['period'],plan.get('actual_model_id'),plan.get('sample_only',False),required)
    out['comparison_note']='不同对象和性质分列，计数不替代Agent依据逐条证据解释主要共识与分歧；不外推全市场。'
    return out

if __name__=='__main__':
    p=argparse.ArgumentParser();add_db_argument(p);p.add_argument('--plan',required=True);p.add_argument('--out',required=True);p.add_argument('--markdown');a=p.parse_args();d=LocalData(a.db)
    try:
        r=compare(d,json.loads(Path(a.plan).read_text(encoding='utf-8')));Path(a.out).write_text(dumps(r),encoding='utf-8')
        if a.markdown:Path(a.markdown).write_text(render(r),encoding='utf-8')
    finally:d.close()
