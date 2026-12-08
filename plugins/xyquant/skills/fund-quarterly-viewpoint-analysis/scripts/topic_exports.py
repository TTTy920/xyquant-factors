"""Portable topic papers; full related text and label evidence remain separate."""
import csv,json
from pathlib import Path

def metadata(row):
    return {'基金代码':row['fund_code'],'基金名称':row['fund_name'],'报告期':row['period'],'报告期经理名单':row['period_manager_list'],'查询匹配经理':row['matched_manager'],'共同管理状态':'共同管理' if row['co_managed'] is True else '名单单经理' if row['co_managed'] is False else '名单缺失','观点归属说明':row['attribution_note'],'来源文件':row['source_file'],'来源工作表':row['source_sheet'],'来源单元格':row['source_cell'],'来源记录ID':row['source_record_id'],'文本哈希':row['text_hash']}

def research_rows(result):
    rows=[]
    for row in result['rows']:
        for op in row['opinions'] or [None]:
            selected=row['related_passages']  # complete materials; never evidence-selected
            rows.append({**metadata(row),'对象':op['standard_object'] if op else row['object'],'细分对象':'、'.join(op['sub_objects']) if op else result['topic']['detail'],'方向':op['direction'] if op else row['direction'],'状态':op['state'] if op else row['state'],'材料状态':row['state'],'观点性质':op['nature'] if op else None,'期限':op['horizon'] if op else None,'观察期间':op.get('observation_period') if op else None,'预测原文期限':op.get('forecast_expression') if op else None,'时间口径':op.get('time_basis','未明确') if op else None,'判断依据':op['logic'] if op else None,'条件':op['trigger'] if op else None,'风险因素':'、'.join(op['risks']) if op else None,'限定表达':'、'.join(op['qualifiers']) if op else None,'语句角色':op['statement_role'] if op else None,'政策状态':op['policy_stance'] if op else None,'指标变化':op['indicator_change'] if op else None,'关联原文片段ID':'、'.join(op['related_passage_ids']) if op else '', 'related_passages':json.dumps(selected,ensure_ascii=False),'evidence_spans':json.dumps(op['evidence_spans'] if op else [],ensure_ascii=False),'完整相关原文':'\n'.join(x['quote'] for x in selected),'关键证据语句':'\n'.join(x['quote'] for x in op['evidence_spans']) if op else None,'实际模型标识':row.get('actual_model_id'),'生成类型':row.get('producer_kind'),'复核状态':row.get('review_status')})
    return rows

def groups(result):
    from research_consistency import enrich_topic
    result=enrich_topic(result)
    materials=[]
    for g in result['passage_groups']:
        materials.append({'原文展示ID':g['display_id'],'related_passages':g['quote'],'全部关联来源':json.dumps(g['sources'],ensure_ascii=False)})
    # All passages, even those without judgments, are in this independent table.
    links=[{**metadata(row),'原文展示ID':p['display_id'],'原文片段ID':p['passage_id'],'起始字符':p['start'],'结束字符':p['end'],'相关性说明':p['relevance'],'对象ID':'、'.join(p['object_ids'])} for row in result['rows'] for p in row['related_passages']]
    evidence=[{**metadata(row),'对象':op['standard_object'],'方向':op['direction'],'状态':op['state'],'性质':op['nature'],'期限':op['horizon'],'evidence_spans':json.dumps(op['evidence_spans'],ensure_ascii=False),'关联原文片段ID':'、'.join(op['related_passage_ids'])} for row in result['rows'] for op in row['opinions']]
    return {'研究结果':research_rows(result),'相关原文':materials,'原文来源关联':links,'关键证据':evidence,'统计范围':[{'项目':k,'内容':v} for k,v in {'数据类型':'合成测试' if result['test_only'] else '真实数据','报告期':'、'.join(result['periods']),**result['coverage'],'四项研究指标':result['research_metrics'],'规则版本':result['rule_version'],'规则哈希':result['rule_hash']}.items()]}

def export_topic(result,out):
    out=Path(out);out.mkdir(parents=True,exist_ok=True);files=[]
    for name,rows in groups(result).items():
        headers=list(dict.fromkeys(k for row in rows for k in row)) or ['状态']
        with (out/(name+'.csv')).open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,fieldnames=headers);w.writeheader()
            for row in rows:
                safe={k:json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v for k,v in row.items()}
                w.writerow({k:("'"+v if isinstance(v,str) and v.startswith(('=','+','-','@')) else v) for k,v in safe.items()})
        files.append(str(out/(name+'.csv')))
    return files
