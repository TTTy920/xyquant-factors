"""CSV research papers from the same presentation document used by HTML/Excel."""
import csv,json
from pathlib import Path

def export_document(doc,out):
    out=Path(out);out.mkdir(parents=True,exist_ok=True);records={r['record_id']:r for r in doc['records']}
    def meta(rid):
        r=records[rid];return {'记录ID':rid,'基金名称':r['fund_name'],'基金代码':r['fund_code'],'产品类型':r['fund_type'],'报告期':r['period'],'季度经理名单':r['managers'],'共同管理':r['co_managed']}
    overview=[];details=[];materials=[];evidence=[]
    for j in doc['judgments']:
        row={**meta(j['record_id']),'观点ID':j['judgment_id'],'观点对象':j['object'],'细分范围':j['detail'],'方向':j['direction'],'状态':j['state'],'性质':j['nature'],'观点期限':j['horizon'],'判断依据':j['logic']};overview.append(row)
        details.append({**row,'原文时间表达':j['time_expression'],'观察期间':j['observation_period'],'未来预测原文期限':j['forecast_expression'],'时间口径':j['time_basis'],'相对比较对象':j['relative_to'],'比较依据':j['comparison_basis'],'绝对价格方向':j['absolute_direction'],'是否条件性':j['conditional'],'触发条件':j['trigger'],'限定措辞':j['qualifiers'],'风险':j['risks'],'证据ID':j['evidence_ids'],'相关原文ID':j['related_passage_ids'],'结构化明细JSON':j})
    for p in doc['passages']:
        for occurrence in p['occurrences']:
            r=records[occurrence['record_id']];materials.append({**meta(r['record_id']),'原文ID':p['passage_id'],'材料类型':p['kind'],'完整相关原文':p['quote'],'原文JSON':json.dumps(p['quote'],ensure_ascii=False),'起始字符':occurrence['start'],'结束字符':occurrence['end'],'来源文件':r['source_file'],'来源工作表':r['source_sheet'],'来源单元格':r['source_cell'],'文本哈希':r['text_hash']})
    for e in doc['evidence']:
        r=records[e['record_id']];evidence.append({**meta(e['record_id']),'观点ID':e['judgment_id'],'证据ID':e['evidence_id'],'关键证据语句':e['quote'],'证据JSON':json.dumps(e['quote'],ensure_ascii=False),'起始字符':e['start'],'结束字符':e['end'],'来源文件':r['source_file'],'来源工作表':r['source_sheet'],'来源单元格':r['source_cell']})
    method=[{'指标或项目':v['label'],'分子或内容':v['numerator'],'分母':v['denominator'],'比例':v['value']} for v in doc['metrics'].values() if isinstance(v,dict) and 'label' in v]
    method.extend({'指标或项目':k,'分子或内容':v} for k,v in {'统计单位':doc['metrics'].get('unit'),'分母口径':doc['metrics'].get('definition_text'),'研究范围':doc['scope'],'内容指纹':doc['content_digest'],'执行底稿':doc['audit'],'研究说明':doc['notes'],'名单变化':doc['roster_changes']}.items())
    files=[]
    for name,rows in {'观点总览':overview,'观点明细':details,'相关原文':materials,'关键证据':evidence,'研究口径':method}.items():
        headers=list(dict.fromkeys(k for row in rows for k in row)) or {'观点总览':['记录ID','基金名称','基金代码','报告期','观点ID','观点对象','方向','状态','性质','观点期限','判断依据'],'观点明细':['记录ID','观点ID','观察期间','未来预测原文期限','证据ID','相关原文ID'],'相关原文':['记录ID','原文ID','完整相关原文','原文JSON','起始字符','结束字符','来源单元格'],'关键证据':['记录ID','观点ID','证据ID','关键证据语句','证据JSON','起始字符','结束字符'],'研究口径':['指标或项目','分子或内容','分母','比例']}[name]
        with (out/(name+'.csv')).open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,fieldnames=headers);w.writeheader()
            for row in rows:
                converted={k:json.dumps(v,ensure_ascii=False) if isinstance(v,(list,dict)) else v for k,v in row.items()}
                w.writerow({k:("'"+v if isinstance(v,str) and v.startswith(('=','+','-','@')) else v) for k,v in converted.items()})
        files.append(str(out/(name+'.csv')))
    return files
