"""One presentation document shared by Markdown, offline HTML and workbook exporters. No extraction."""
import argparse,copy,html,json
from pathlib import Path
from common import digest,OBJECTS
from research_consistency import enrich_topic,longitudinal_facts

VERSION='0.3.1'
TITLES={'topic':'专题观点研究','single':'单基金季报观点分析','history':'历史观点追踪','screen':'多条件基金观点筛选','logic':'筛选结果研究','compare':'多基金观点比较','comprehensive_compare':'多基金全面观点比较','consensus':'基金观点共识与分歧','distribution':'样本观点分布','manager_latest':'基金经理关联产品研究','manager_history':'基金经理历史观点研究','manager_compare':'同一经理多产品比较','manager_screen':'基金经理观点筛选','manager_changes':'经理名单变化观察'}

def output_digest(value):
    def numbers(v):
        if isinstance(v,dict):return {k:numbers(x) for k,x in v.items()}
        if isinstance(v,list):return [numbers(x) for x in v]
        if type(v) is float and v.is_integer():return int(v)
        return v
    return digest(numbers(value))

def selection_rule(plan):
    def leaf(e):
        if 'op' in e:return '('+(' 且 ' if e['op']=='AND' else ' 或 ').join(leaf(x) for x in e['conditions'])+')'
        oid=e.get('object_id',e.get('object'));obj=OBJECTS.get(oid,{}).get('name',oid)
        return str(obj)+' '+str(e.get('direction',''))+'（'+str(e.get('qualification','明确'))+'）'+('；性质：'+('、'.join(e['nature']) if isinstance(e.get('nature'),list) else e['nature']) if e.get('nature') else '')+('；期限：'+e['horizon'] if e.get('horizon') else '')
    return ('基金类型：'+plan['fund_type']+'；' if plan.get('fund_type') else '')+(leaf(plan['where']) if plan.get('where') else '按用户指定产品、报告期和观点范围研究')

def build_document(result):
    if result.get('document_version')==VERSION:
        if result.get('content_digest')!=output_digest({k:v for k,v in result.items() if k!='content_digest'}):raise ValueError('研究文档内容指纹不一致，禁止跨格式使用修改后的结论')
        return copy.deepcopy(result)
    original=result;r=enrich_topic(result) if result.get('kind')=='topic' else copy.deepcopy(result)
    records={};judgments=[];passages={};evidence=[]
    def get_record(x):
        fund=x.get('fund') or {};code=x.get('fund_code') or fund.get('code') or x.get('code');period=x.get('period') or r.get('period');rid=x.get('source_record_id') or ((code or 'unknown')+'_'+str(period))
        if rid not in records:
            records[rid]={'record_id':rid,'fund_code':code,'fund_name':x.get('fund_name') or fund.get('name') or x.get('name') or code,'fund_type':x.get('fund_type') or fund.get('fund_type') or '未分类','period':period,'managers':x.get('period_manager_list') or '季度名单未提供','matched_manager':x.get('matched_manager'),'co_managed':x.get('co_managed'),'attribution':x.get('attribution_note') or r.get('manager_note') or '基金产品公开披露观点，不作为个人独立表达。','analysis_state':x.get('analysis_state') or x.get('state','待分析'),'producer_kind':x.get('producer_kind'),'actual_model_id':x.get('actual_model_id'),'model_identity_status':x.get('model_identity_status'),'analysis_id':x.get('analysis_id'),'data_version':x.get('data_version'),'review_status':x.get('review_status'),'judgment_ids':[],'passage_ids':[],'source_file':x.get('source_file'),'source_sheet':x.get('source_sheet'),'source_cell':x.get('source_cell') or (x.get('source_record') or {}).get('source_cell'),'text_hash':x.get('text_hash')}
        return records[rid]
    def add_passage(rec,p,kind='完整相关原文'):
        key='P-'+digest(p['quote'])[:20];item=passages.setdefault(key,{'passage_id':key,'quote':p['quote'],'kind':kind,'occurrences':[]})
        occurrence={'record_id':rec['record_id'],'start':p.get('start',0),'end':p.get('end',len(p['quote'])),'source_cell':rec['source_cell'],'source_file':rec['source_file'],'source_sheet':rec['source_sheet'],'original_passage_id':p.get('passage_id')}
        if occurrence not in item['occurrences']:item['occurrences'].append(occurrence)
        if key not in rec['passage_ids']:rec['passage_ids'].append(key)
        return key
    def add_judgment(rec,o):
        for field in ['source_file','source_sheet','source_cell','text_hash','review_status','producer_kind','actual_model_id','model_identity_status','analysis_id','data_version']:
            if not rec.get(field) and o.get(field):rec[field]=o[field]
        jid='J-'+digest([rec['record_id'],o.get('opinion_id'),o])[:20]
        if jid in rec['judgment_ids']:return
        row={'judgment_id':jid,'record_id':rec['record_id'],'object_id':o.get('object_id'),'object':o.get('standard_object') or o.get('object') or '未指定','detail':'、'.join(o.get('sub_objects',[])) or o.get('detail') or '整体','direction':o.get('direction'),'state':o.get('state','待分析'),'nature':o.get('nature') or '未明确性质','horizon':o.get('horizon') or '未明确','time_expression':o.get('time_expression') or '', 'source_opinion':copy.deepcopy(o),'observation_period':o.get('observation_period') or (o.get('time_expression') if o.get('time_expression') in ['报告期内','本报告期','本季度','本期'] else None),'forecast_expression':o.get('forecast_expression'),'time_basis':o.get('time_basis') or '未明确','logic':o.get('logic') or '原文未展开判断依据','conditional':o.get('conditional',False),'trigger':o.get('trigger'),'risks':o.get('risks',[]),'qualifiers':o.get('qualifiers',[]),'policy_stance':o.get('policy_stance','未明确'),'indicator_change':o.get('indicator_change','未明确'),'relative_to':o.get('relative_to'),'comparison_basis':o.get('comparison_basis'),'absolute_direction':o.get('absolute_direction'),'statement_role':o.get('statement_role'),'evidence_ids':[],'related_passage_ids':[]}
        if o.get('related_passage_ids'):
            row['related_passage_ids']=[pid for pid in rec['passage_ids'] if any(occ['record_id']==rec['record_id'] and occ.get('original_passage_id') in o['related_passage_ids'] for occ in passages[pid]['occurrences'])]
        spans=o.get('evidence_spans') or ([o['evidence']] if o.get('evidence') else [])
        for s in spans:
            eid='E-'+digest([rec['record_id'],jid,s])[:20];evidence.append({'evidence_id':eid,'judgment_id':jid,'record_id':rec['record_id'],**copy.deepcopy(s)});row['evidence_ids'].append(eid)
            if r['kind']!='topic':
                pid=add_passage(rec,s,'关键证据（非完整专题原文）')
                if pid not in row['related_passage_ids']:row['related_passage_ids'].append(pid)
        judgments.append(row);rec['judgment_ids'].append(jid)
    def ingest(x):
        rec=get_record(x)
        for p in x.get('related_passages',[]):add_passage(rec,p)
        states=x.get('conditions') or x.get('object_states')
        if states:
            for st in states:
                ops=st.get('opinions',[])
                for o in ops:add_judgment(rec,o)
                if not ops:add_judgment(rec,{'object_id':st.get('object_id'),'standard_object':st.get('object'),'direction':st.get('direction'),'state':st.get('state'),'detail':st.get('detail'),'nature':'未明确性质','logic':st.get('note') or '无本口径可用判断，不能据此推断方向'})
        elif x.get('evidence'):add_judgment(rec,x)
        else:
            for o in x.get('opinions',[]):add_judgment(rec,o)
        if r['kind']=='topic':
            core=r['topic']['object_id'];detail=r['topic'].get('detail')
            has_core=any(o.get('object_id')==core and (detail or o.get('scope_level')=='整体') for o in x.get('opinions',[]))
            if not has_core:
                complete=x.get('state') not in ['待分析','分析失败','无数据','部分分析'] and (x.get('analysis_state')=='已分析' or bool(x.get('analysis_id')))
                mentioned=any(core in p['object_ids'] for p in x.get('related_passages',[]))
                state=('仅提及' if mentioned else '未提及') if complete else x.get('state','待分析')
                add_judgment(rec,{'object_id':core,'standard_object':OBJECTS[core]['name'],'detail':detail,'direction':'未提及' if state=='未提及' else None,'state':state,'logic':'仅相关分项或细分材料，不能外推核心对象方向' if mentioned else '本对象未取得可用判断；与相关分项分开呈现'})
        if not rec['judgment_ids']:add_judgment(rec,{'object':x.get('object') or r.get('effective_plan',{}).get('object') or '研究范围','direction':x.get('direction'),'state':x.get('state','待分析'),'logic':x.get('judgment_status') or '无明确判断，不补写方向'})
    source=r.get('product_comparison') or r
    if r['kind']=='single':ingest({**r,'fund':r['fund']})
    else:
        for x in source.get('rows',[]):
            if 'before' in x or 'after' in x:
                for side in ['before','after']:
                    if x.get(side):ingest(x[side])
            else:ingest(x)
    # Exact equality of the complete passage collection, within a report period. Similar text is never merged.
    groups={}
    for rec in records.values():
        key=(rec['period'],tuple(rec['passage_ids'])) if rec['passage_ids'] else (rec['period'],rec['record_id'])
        group=groups.setdefault(key,{'group_id':'G-'+digest(key)[:20],'period':rec['period'],'record_ids':[],'passage_ids':rec['passage_ids']})
        group['record_ids'].append(rec['record_id'])
    cov=r.get('coverage',{});metrics=r.get('research_metrics')
    if not metrics:metrics={'unit':cov.get('unit','按查询口径'),'query':{'label':'查询范围分析完成率','numerator':cov.get('analyzed_record_count',0),'denominator':cov.get('valid_text_count',0),'value':cov.get('analysis_coverage')},'note':'综合/筛选沿用该查询已声明的覆盖口径；没有足够对象分母时不推算提及率或明确比例。'}
    periods=sorted(r.get('periods') or {x['period'] for x in records.values()} or ([r['period']] if r.get('period') else []))
    facts=r.get('transition_facts',[])
    if r['kind'] in ['history','manager_history']:facts=longitudinal_facts(r)
    direction_changes=[e for e in facts if e['kind']=='direction_change'];core='可比记录中有'+str(len(direction_changes))+'项方向标签变化；措辞和范围变化另列。' if len(periods)>1 else '逐对象判断、条件与证据见观点矩阵；不将不同性质或期限合成单一方向。'
    notes=['基金季报是产品或管理团队披露材料；共同管理不认定为某位经理独立表达。','未提及是已完成研究后的有效状态，与待分析、失败及无数据不同。',('本范围结构化结果记录为已复核。' if records and all(x.get('review_status')=='已复核' for x in records.values()) else '部分或全部观点尚需人工研究复核。')]
    if r.get('test_only'):notes.insert(0,'合成测试数据，仅用于展示和程序验证，不是真实基金研究结论。')
    document={'document_version':VERSION,'kind':r['kind'],'title':TITLES.get(r['kind'],'基金观点研究'),'periods':periods,'scope':r.get('scope','指定基金研究范围'),'selection_rule':selection_rule(r.get('effective_plan',{})),'core_conclusion':core,'test_only':r.get('test_only',False),'records':list(records.values()),'judgments':judgments,'passages':list(passages.values()),'evidence':evidence,'groups':list(groups.values()),'metrics':metrics,'transitions':facts,'notes':notes,'audit':{'rule_version':r.get('rule_version'),'rule_hash':r.get('rule_hash'),'input_digest':output_digest(original),'query_plan':r.get('effective_plan',{}),'legacy_coverage':cov,'analysis_provenance':[{k:x.get(k) for k in ['record_id','producer_kind','actual_model_id','model_identity_status','review_status','analysis_id','data_version']} for x in records.values()]}}
    comparable={}
    for j in judgments:
        if j['state']!='明确观点' or j['direction'] not in ['乐观','中性','悲观']:continue
        key=(records[j['record_id']]['period'],j['object'],j['detail'],j['nature'],j['horizon'],j['conditional'],j['trigger'],j['time_basis'],j['forecast_expression'],j['observation_period'],j['relative_to'],j['comparison_basis'])
        comparable.setdefault(key,[]).append(j)
    findings=[]
    for key,values in comparable.items():
        if len({j['record_id'] for j in values})<2:continue
        findings.append({'period':key[0],'object':key[1],'detail':key[2],'nature':key[3],'horizon':key[4],'status':'方向一致' if len({j['direction'] for j in values})==1 else '存在分歧','judgment_ids':[j['judgment_id'] for j in values]})
    document['roster_changes']=[{k:x.get(k) for k in ['fund_code','fund_name','previous_period','period','added_managers','removed_managers','state']} for x in r.get('rows',[]) if 'previous_period' in x]
    document['product_findings']=findings
    if len(periods)==1:
        if findings:document['core_conclusion']='当前可比单元中，'+str(sum(f['status']=='方向一致' for f in findings))+'项方向一致，'+str(sum(f['status']=='存在分歧' for f in findings))+'项存在分歧；结论仅覆盖下列已明确记录。'
        else:document['core_conclusion']='本范围保留'+str(sum(j['state']=='明确观点' for j in judgments))+'条明确方向判断；其余为仅提及、未提及或尚未完成研究的状态，分项见下表。'
    if r['kind'] in ['screen','manager_screen','logic'] and not records:document['core_conclusion']='当前已分析范围内未找到满足筛选条件的记录；未分析产品不作否定判断。'
    total=r.get('total_matches',r.get('total_rows',len(records)))
    document['display_scope']={'shown_records':len(records),'matching_records':total,'truncated':total>len(records)}
    if total>len(records):document['notes'].append('本文件当前展示'+str(len(records))+'条记录，总匹配'+str(total)+'条；需继续分批查询生成完整底稿，不能把当前文件视为全量。')
    document['content_digest']=output_digest(document)
    return document

def cell(v):return html.escape(str('未明确' if v is None or v=='' else v),quote=False).replace('|','\\|').replace('\r',' ').replace('\n',' / ')
def table(headers,rows):return '\n'.join(['| '+' | '.join(headers)+' |','| '+' | '.join(['---']*len(headers))+' |']+['| '+' | '.join(cell(v) for v in row)+' |' for row in rows])
def metric_rows(doc):
    return [[m['label'],str(m['numerator'])+'/'+str(m['denominator']),f"{m['value']:.1%}" if m.get('value') is not None else '分母为零或暂无口径'] for m in doc['metrics'].values() if isinstance(m,dict) and 'label' in m]

def transition_text(e):
    name=OBJECTS.get(e.get('object_id'),{}).get('name','产品范围');prefix=e['fund_code']+' '+e['from_period']+' → '+e['to_period']+'｜'+name+'：'
    if e['kind']=='direction_change':return prefix+e['from_direction']+' → '+e['to_direction']+'（标签'+e['movement']+'）'
    labels={'wording_change':'方向未变，措辞或依据发生变化','view_added':'该口径观点新增','view_disappeared':'该口径观点消失，不解释为中性','scope_change':'关联产品范围变化，不解释为观点变化','not_comparable':'至少一期研究状态不足，暂不可比','judgment_state_change':'方向集合或判断状态变化，不作单一升降'}
    return prefix+labels[e['kind']]

def markdown(doc):
    recs={r['record_id']:r for r in doc['records']};js={j['judgment_id']:j for j in doc['judgments']};ps={p['passage_id']:p for p in doc['passages']};es={e['evidence_id']:e for e in doc['evidence']}
    lines=['# '+doc['title'],'报告期：'+'、'.join(doc['periods'])+'。研究范围：'+doc['scope']+'。']
    if doc['test_only']:lines.append('**合成测试数据，不是真实基金观点。**')
    lines+=['\n## 观点总览',('逐基金/季度判断对照' if doc['kind']=='topic' else '分类观点矩阵'),doc['core_conclusion'],table(['基金','报告期','观点对象','方向','状态','性质','期限'],[[recs[j['record_id']]['fund_name']+'（'+recs[j['record_id']]['fund_code']+'）',recs[j['record_id']]['period'],j['object']+' / '+j['detail']+('（相对'+j['relative_to']+'）' if j['relative_to'] else ''),j['direction'],j['state'],j['nature'],j['horizon']] for j in doc['judgments']])]
    if doc['kind'] in ['screen','manager_screen','logic']:lines+=['\n### 筛选口径',doc['selection_rule']+'。仅已完成对应分析的记录形成匹配名单，未分析不当作否定观点。']
    for g in doc['groups']:
        members=[recs[k] for k in g['record_ids']];lines+=['\n## '+g['period']+'｜'+'、'.join(x['fund_name'] for x in members),table(['基金名称','基金代码','报告期','季度经理名单','共同管理'],[[x['fund_name'],x['fund_code'],x['period'],x['managers'],'是' if x['co_managed'] else '否' if x['co_managed'] is False else '名单未提供'] for x in members]),'\n### 相关原文' if doc['kind']=='topic' else '\n### 重点原文证据']
        if len(members)>1:lines.append('以下相关原文逐字完全相同，合并展示；上表全部产品均为关联来源。')
        for pid in g['passage_ids']:
            p=ps[pid];lines.append('\n'.join('> '+html.escape(line,quote=False) for line in p['quote'].split('\n')))
        if not g['passage_ids']:lines.append('该组未取得可展示材料；请按下表区分未提及、待分析和无数据。')
        jj=[js[k] for x in members for k in x['judgment_ids'] if doc['kind']=='topic' or js[k]['evidence_ids']]
        lines+=['\n### 标签与判断依据',table(['基金','观点对象','方向标签','状态标签','观点性质','观点期限','观察期间','判断依据'],[[recs[j['record_id']]['fund_name'],j['object']+' / '+j['detail']+('（相对'+j['relative_to']+'）' if j['relative_to'] else ''),j['direction'],j['state'],j['nature'],j['horizon'],j['observation_period'],j['logic']] for j in jj]),'\n### 关键原文证据']
        evidence_groups={}
        for j in jj:
            key=digest([j['object'],j['nature'],j['horizon'],j['time_expression'],j['forecast_expression'],j['relative_to'],j['conditional'],j['trigger'],j['qualifiers'],j['risks'],[es[eid]['quote'] for eid in j['evidence_ids']]])
            group=evidence_groups.setdefault(key,{'j':j,'funds':[]});group['funds'].append(recs[j['record_id']]['fund_name'])
        for group in evidence_groups.values():
            j=group['j'];lines.append('**'+'、'.join(dict.fromkeys(group['funds']))+'｜'+j['object']+'｜'+j['nature']+'**')
            if j['time_expression']:lines.append('原文时间表达：'+j['time_expression'])
            if j['forecast_expression'] and j['forecast_expression']!=j['time_expression']:lines.append('原文未来期限：'+j['forecast_expression'])
            if j['conditional']:lines.append('条件：'+str(j['trigger']))
            if j['qualifiers']:lines.append('限定：'+'、'.join(j['qualifiers']))
            if j['risks']:lines.append('风险：'+'、'.join(j['risks']))
            for eid in j['evidence_ids']:lines.append('\n'.join('> '+html.escape(t,quote=False) for t in es[eid]['quote'].split('\n')))
            if not j['evidence_ids']:lines.append('本状态无可用关键证据，不补写方向。')
    applicable=bool(doc['transitions'] or doc.get('product_findings') or doc.get('roster_changes') or len(doc['periods'])>1)
    if applicable:
        lines+=['\n## 研究洞察','### 逐基金/季度判断对照' if doc['kind']=='topic' else '### 可比对象与性质矩阵']
        if doc['transitions']:lines.extend('- '+transition_text(e) for e in doc['transitions'])
        elif len(doc['periods'])>1:lines.append('本范围没有可确认的跨期方向变化；按同对象、性质、期限及条件对照。')
    if doc.get('roster_changes'):
        lines+=['### 季度经理名单变化',table(['基金','变更前报告期','变更后报告期','新增经理','减少经理','状态'],[[e['fund_name'],e['previous_period'],e['period'],'、'.join(e['added_managers'] or []),'、'.join(e['removed_managers'] or []),e['state']] for e in doc['roster_changes']])]
    if doc.get('product_findings'):
        lines+=['### 产品共识与分歧',table(['报告期','对象','性质','期限','对照结论','产品与方向'],[[f['period'],f['object']+' / '+f['detail'],f['nature'],f['horizon'],f['status'],'；'.join(recs[js[k]['record_id']]['fund_name']+'：'+str(js[k]['direction']) for k in f['judgment_ids'])] for f in doc['product_findings']])]
    lines+=['\n## 研究口径',table(['指标','分子/分母','比例'],metric_rows(doc)),doc['metrics'].get('unit',''),doc['metrics'].get('definition_text','')]
    lines.extend('- '+note for note in doc['notes']);lines.append('详细来源及复核记录见研究底稿。')
    return '\n'.join(lines)+'\n'

def read_result(path):
    text=__import__('sys').stdin.read() if path=='-' else Path(path).read_text(encoding='utf-8')
    if path!='-' and Path(path).suffix.lower() in ['.html','.htm']:
        from html.parser import HTMLParser
        class EmbeddedResult(HTMLParser):
            def __init__(self):super().__init__(convert_charrefs=False);self.active=False;self.data=[];self.matches=0
            def handle_starttag(self,tag,attrs):
                if tag=='script' and dict(attrs).get('id')=='research-data':self.active=True;self.matches+=1
            def handle_endtag(self,tag):
                if tag=='script':self.active=False
            def handle_data(self,data):
                if self.active:self.data.append(data)
        parser=EmbeddedResult();parser.feed(text)
        if parser.matches!=1:raise ValueError('HTML没有唯一的research-data结构化结果；不能用正文猜测原始观点')
        text=''.join(parser.data)
    return json.loads(text)

def html_report(doc):
    from html_presentation import build_view
    doc=build_document(doc);view=build_view(doc)
    template=(Path(__file__).resolve().parents[1]/'references/report-template.html').read_text(encoding='utf-8')
    def safe_json(value):return json.dumps(value,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026').replace('\u2028','\\u2028').replace('\u2029','\\u2029')
    replacements={'__REPORT_TITLE__':html.escape(view['title']),'__RESEARCH_DATA__':safe_json(doc),'__RESEARCH_VIEW__':safe_json(view)}
    return __import__('re').sub(r'__REPORT_TITLE__|__RESEARCH_DATA__|__RESEARCH_VIEW__',lambda match:replacements[match.group()],template)

def conversation_brief(doc,artifact):
    from html_presentation import build_view
    doc=build_document(doc);view=build_view(doc);path=Path(artifact).resolve()
    if not path.is_file():raise ValueError('报告文件尚未生成，不得返回虚构访问入口')
    if path.suffix.lower() in ['.html','.htm'] and build_document(read_result(path))['content_digest']!=doc['content_digest']:raise ValueError('报告文件与当前研究结果不一致，不能返回错误入口')
    lines=['**'+view['title']+'**']
    lines.extend('- '+item['text'] for item in view['key_conclusions'][:3])
    lines.append('口径：基金产品或管理团队披露材料；共管不归为个人独立表达。'+('合成示例，不是真实研究结论。' if doc['test_only'] else '复核状态和覆盖范围见报告。'))
    lines.append('[打开研究报告](<'+str(path).replace('>','%3E')+'>)')
    return '\n\n'.join(lines)+'\n'

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--input',required=True);p.add_argument('--format',choices=['markdown','html','json','csv','brief'],required=True);p.add_argument('--out',required=True);p.add_argument('--claims');p.add_argument('--artifact');a=p.parse_args();raw=read_result(a.input)
    if a.claims:
        from research_consistency import validate_summary_claims
        validate_summary_claims(raw,json.loads(Path(a.claims).read_text()))
    d=build_document(raw)
    if a.format=='brief' and not a.artifact:raise ValueError('简报须提供实际已生成的--artifact报告文件')
    if a.format=='csv':
        from research_csv import export_document
        print(json.dumps(export_document(d,a.out),ensure_ascii=False));raise SystemExit(0)
    out=conversation_brief(d,a.artifact) if a.format=='brief' and a.artifact else markdown(d) if a.format=='markdown' else html_report(d) if a.format=='html' else json.dumps(d,ensure_ascii=False,indent=2)
    if a.out=='-':print(out)
    else:Path(a.out).parent.mkdir(parents=True,exist_ok=True);Path(a.out).write_text(out,encoding='utf-8')
