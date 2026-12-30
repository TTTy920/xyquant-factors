"""Local evidence lookup, drafting preparation and Word compilation; no model/network calls."""
from __future__ import annotations
import argparse,copy,difflib,json,re,sys
from collections import Counter
from pathlib import Path

from research_paths import research_root
ROOT=research_root()
CHAPTERS={'principles':'总则、投资理念与目标','governance':'组织架构与职责','evaluation':'指标体系与评价标准','strategy':'可持续投资策略','stewardship':'尽责管理','risk':'风险管理','climate':'关注气候变化','conflicts':'利益冲突管理','disclosure':'信息披露','appendix':'附则'}
ORDER=list(CHAPTERS)
MODES={'active_main','active_includes','index_only','mixed','undetermined'}
METHODS={'negative','positive','integration'}
LABELS={'company_name':'公司全称','company_short_name':'公司简称','scope':'适用范围','lead_group':'领导团队名称','lead_chair':'领导团队牵头人','lead_members':'领导团队成员','execution_group':'ESG执行小组名称','coordinating_department':'ESG牵头部门','liaisons':'各专业团队ESG对口专员','evaluation_owner':'评价体系责任团队或人员','policy_owner':'制度解释及修订责任部门','approval_authority':'制度审议批准机构','evaluation_rules':'评价标准及执行口径','screening_rules':'正面筛选规则','exclusion_rules':'负面剔除规则','investment_policy':'投资管理内部制度','risk_policy':'风险管理内部制度','conflicts_policy':'利益冲突管理内部制度','voting_policy':'投票及沟通内部制度','disclosure_policy':'信息披露内部制度','disclosure_arrangement':'信息披露渠道或安排','effective_date':'制度施行日期'}
TOKEN=re.compile(r'\{\{([a-z_]+)\}\}')

def load(path):return json.loads(Path(path).read_text(encoding='utf-8'))
def save(path,data):
 p=Path(path);p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
def baseline():return load(ROOT/'references/regulatory-baseline.json')
def facts():return load(ROOT/'references/peer-practices.json')['facts']
def sources():return load(ROOT/'references/peer-source-passages.json')['documents']
def cn(n):
 if not 0<n<100:raise ValueError('编号超出范围')
 a='零一二三四五六七八九'
 return a[n] if n<10 else ('十'+(a[n%10] if n%10 else '') if n<20 else a[n//10]+'十'+(a[n%10] if n%10 else ''))

def validate_profile(p):
 errors=[]
 if p.get('business_mode') not in MODES:errors.append('business_mode必须使用指定枚举，不得从基金名称自动推断。')
 if not isinstance(p.get('methods'),list) or any(v not in METHODS for v in p.get('methods',[])):errors.append('methods仅允许negative、positive、integration。')
 if p.get('use_third_party') not in (True,False,None):errors.append('use_third_party须为true、false或null。')
 if p.get('indicator_approach') not in (None,'huaan_topics','custom','generic'):errors.append('indicator_approach仅允许huaan_topics、custom、generic或null。')
 known={d['institution'] for d in sources()}
 if not isinstance(p.get('peer_choices',{}),dict):errors.append('peer_choices必须为按章节配置的对象。')
 else:
  for ch,orgs in p.get('peer_choices',{}).items():
   if ch not in CHAPTERS:errors.append('未知章节：'+str(ch))
   if not isinstance(orgs,list):errors.append('每章的peer_choices必须为数组：'+ch);continue
   for org in orgs:
    if org not in known:errors.append('参考库中未找到机构：'+str(org)+'；请补充该机构原文后再引用。')
 if not isinstance(p.get('governance',{}),dict):errors.append('governance须为对象。')
 return errors

def field_values(p):
 v={k:p.get(k) for k in ('company_name','company_short_name','scope','disclosure_arrangement','effective_date')}
 v.update(p.get('governance',{}))
 v.update({k+'_policy':val for k,val in p.get('internal_policies',{}).items()})
 v.update({k+'_rules':val for k,val in p.get('rule_references',{}).items()})
 return v
def resolve(text,profile):
 v=field_values(profile)
 return TOKEN.sub(lambda m:str(v[m[1]]) if v.get(m[1]) else '【待填：'+LABELS.get(m[1],m[1])+'】',text)
def enabled(clause,p):
 module=clause.get('module')
 return module is None or bool(p.get('modules',{}).get(module,False))
def paragraphs(c,p):return [resolve(t,p) for t in c.get('paragraphs',[])]

def applicability(r,p):
 mode=p['business_mode'];scope=r['scope']
 if scope in ('all','manager-all'):return '适用'
 if scope.startswith('product'):return '产品衔接，另行核实'
 if mode=='undetermined':return '待确认适用范围'
 if scope in ('manager-active','active-fund'):return '不适用指数例外情形' if mode=='index_only' else '适用（mixed时按基金分别判断）' if mode=='mixed' else '适用'
 if scope=='third-party':
  if mode=='index_only':return '不适用指数例外情形'
  return '适用' if p['use_third_party'] is True else '未选择使用' if p['use_third_party'] is False else '待确认是否使用第三方'
 if scope.startswith('method-'):
  if mode=='index_only':return '不适用指数例外情形'
  return '采用时适用' if scope[7:] in p['methods'] else '未选择该方法，采用时须遵循'
 return '待确认'

def selected_facts(p,ch):
 return [f for f in facts() if f['chapter']==ch and f['institution'] in p.get('peer_choices',{}).get(ch,[])]
def resolve_product_reference(ref):
 from market_store import MarketStore,DEFAULT_DB,key
 if not DEFAULT_DB.exists():raise ValueError('产品参考库未加载，无法核对产品策略引用。')
 s=MarketStore()
 try:
  sid=ref.get('snapshot_id');code=str(ref.get('code',''))
  if not sid or not code:raise ValueError('产品引用需snapshot_id及code。')
  row=s.cx.execute('SELECT * FROM products WHERE snapshot=? AND code=?',(sid,code.zfill(6) if code.isdigit() else code)).fetchone()
  if not row:raise ValueError('产品引用未找到真实快照及编码。')
  data=dict(row);data['payload']=json.loads(data['payload'])
  src=s.cx.execute('SELECT * FROM snapshots WHERE id=?',(sid,)).fetchone()
  if not src or src['kind'] not in ('products','overseas_products'):raise ValueError('引用快照不是产品策略来源。')
  data['source']=dict(src)
  if ref.get('manager') and key(ref['manager'])!=data['manager']:raise ValueError('产品引用管理人与原记录不符。')
  excerpt=ref.get('excerpt','')
  if excerpt and excerpt not in (data['payload'].get('投资策略') or data['payload'].get('strategy','')):raise ValueError('产品引用摘录不在策略原文中。')
  return data
 finally:s.close()
def lookup(ch,org,passages=False):
 fs=[f for f in facts() if (not ch or f['chapter']==ch) and (not org or f['institution']==org)]
 out={'chapter':ch,'institution':org,'facts':fs}
 if passages:
  legacy={'principles':['c1'],'governance':['c2','c5','c6'],'evaluation':['c3','x3'],'strategy':['c4'],'stewardship':['x1'],'risk':['c6'],'climate':[],'conflicts':['c6'],'disclosure':['c7'],'appendix':['c5','x5']}
  needles={'principles':['理念','目标','适用','总则'],'governance':['架构','职责','培训','文化','监督'],'evaluation':['评价','评级','指标','议题','数据'],'strategy':['筛选','剔除','整合','策略','融入','投资中'],'stewardship':['沟通','投票','尽责','互动'],'risk':['风险'],'climate':['气候','碳'],'conflicts':['冲突'],'disclosure':['披露','报告'],'appendix':['附则','审查','评估','修订','更新']}
  docs=[]
  for d in sources():
   if org and d['institution']!=org:continue
   secs=[]
   for s in d['sections']:
    hit=not ch or bool(set(legacy.get(ch,[]))&set(s.get('legacy_tags',[]))) or any(w in s['heading'] for w in needles.get(ch,[]))
    if ch=='climate':hit=any(w in s['heading']+s['text'] for w in needles['climate'])
    if hit:secs.append(s)
   if secs:docs.append({k:v for k,v in d.items() if k!='sections'}|{'sections':secs})
  out['source_candidates']=docs;out['warning']='候选依旧标签和标题检索；需核对原章节全文与页码，不能把命中当事实验证。'
 return out

def prepare(profile):
 errors=validate_profile(profile)
 if errors:raise ValueError('\n'.join(errors))
 cs=copy.deepcopy(load(ROOT/'assets/policy-clauses.json')['clauses'])
 if profile['business_mode'] in ('active_main','active_includes','index_only'):
  method_ids={'negative':'negative','positive':'positive','integration':'integration'}
  cs=[c for c in cs if c['id'] not in method_ids or method_ids[c['id']] in profile['methods']]
 if profile.get('indicator_approach')=='huaan_topics':
  if '华安基金' not in profile.get('peer_choices',{}).get('evaluation',[]):raise ValueError('采用华安议题时需在评价章明确选择华安基金，并核对来源。')
  d=load(ROOT/'references/huaan-topics.json')
  c=next(c for c in cs if c['id']=='indicators')
  c['paragraphs'] += [dim+'维度重点关注'+ '、'.join(names)+'。' for dim,names in d['dimensions'].items()]
  c['peer_fact_ids']=[f['id'] for f in selected_facts(profile,'evaluation') if f['institution']=='华安基金' and f['subtopic']=='关注议题']
  c['basis_kind']='协会要求及华安议题框架参考'
  c['adaptation_note']='采用华安政策归纳的13类议题；并非交易所指引完整原文。需结合公司实际核对适用性。'
 if profile['use_third_party'] is True:
  c=next(c for c in cs if c['id']=='evaluation')
  c['paragraphs'].append('公司可参考使用第三方机构提供的可持续投资评价信息，并结合自身研究进行分析和判断，对相关信息的适用性及合理性进行审慎评估，独立作出投资决策，履行投资管理职责。')
  c['requirement_ids'].append('C04-third-party')
 elif profile['use_third_party'] is None:
  next(c for c in cs if c['id']=='evaluation')['paragraphs'].append('【待确认：是否使用第三方评价信息；如使用，应明确审慎评估、独立判断及履职安排】')
 return {'schema_version':1,'client':profile,'clauses':[c for c in cs if enabled(c,profile)],'revision_notes':[],'status':'讨论稿，待核对同业与客户信息'}

def audit(draft):
 p=draft.get('client',{});errors=validate_profile(p);warnings=[];pending=[]
 if errors:return {'errors':errors,'warnings':warnings,'pending':pending,'coverage':[],'ready_for_internal_review':False}
 clauses=draft.get('clauses',[]);ids=[c.get('id') for c in clauses]
 if len(set(ids))!=len(ids):errors.append('条款id重复，不能形成可靠引用。')
 rulemap={r['id']:r for r in baseline()['requirements']};fm={f['id']:f for f in facts()}
 full=[];usedfields=set()
 for c in clauses:
  cid=c.get('id','未知条款');ch=c.get('chapter')
  if ch not in CHAPTERS:errors.append(cid+'章节无效。')
  if not c.get('paragraphs') or not all(isinstance(t,str) and t.strip() for t in c['paragraphs']):errors.append(cid+'缺少有效正文。');continue
  for rid in c.get('requirement_ids',[]):
   if rid not in rulemap:errors.append(cid+'引用不存在的协会要求：'+rid)
  for fid in c.get('peer_fact_ids',[]):
   if fid not in fm:errors.append(cid+'引用不存在的同业证据：'+fid);continue
   f=fm[fid]
   if f['chapter']!=ch:errors.append(cid+'引用的同业证据不属于本章节：'+fid)
   if f['institution'] not in p.get('peer_choices',{}).get(ch,[]):errors.append(cid+'引用未选择机构：'+f['institution'])
  for sid in c.get('company_source_ids',[]):
   sm={s.get('id'):s for s in p.get('public_company_sources',[])}
   if sid not in sm:errors.append(cid+'引用未提供的客户资料：'+sid)
   elif not all(sm[sid].get(k) for k in ('title','url','accessed_at','locator')):errors.append(cid+'客户资料缺少标题、URL、访问日或定位。')
  for ref in c.get('product_strategy_refs',[]):
   try:resolve_product_reference(ref)
   except (ValueError,KeyError,TypeError) as e:errors.append(cid+'产品策略来源错误：'+str(e))
  texts=paragraphs(c,p);full.extend(texts)
  if any(re.match(r'^\s*[•●▪*]',t) for t in texts):errors.append(cid+'正文包含段前项目点或星号。')
  if any('{{' in t or '}}' in t for t in texts):errors.append(cid+'存在未解析的模板标记。')
  for raw in c['paragraphs']:usedfields.update(TOKEN.findall(raw))
  if not c.get('basis_kind'):errors.append(cid+'未说明自拟或参考依据。')
  if not c.get('peer_fact_ids') and not c.get('product_strategy_refs') and '自拟' not in c.get('basis_kind',''):warnings.append(cid+'未列同业证据，需确认自拟标注是否清晰。')
  if c.get('peer_fact_ids') and not c.get('adaptation_note'):warnings.append(cid+'未说明如何采用及为何采用。')
  if c.get('adaptation_note','').startswith('尚未结合') and selected_facts(p,ch):warnings.append(cid+'已选参考机构，但尚未完成逐条同业改写。')
  if ch!='governance' and any('培训' in t for t in texts):warnings.append(cid+'包含培训，宜归组织架构章。')
  if ch!='appendix' and any('至少每年' in t and '评估' in t for t in texts):warnings.append(cid+'包含年度评估，宜归附则。')
 if p['business_mode']=='undetermined':pending.append('基金适用类别未确认，不能判定全部强制项是否适用。')
 if p['business_mode']=='mixed':pending.append('混合业务需要按实际基金分别确认指数例外及其他条件。')
 if p.get('use_third_party') is None:pending.append('是否使用第三方信息待确认。')
 values=field_values(p)
 for f in sorted(usedfields):
  if not values.get(f):pending.append('【待填：'+LABELS.get(f,f)+'】')
 for t in full:
  pending.extend(re.findall(r'【待(?:填|确认)：[^】]+】',t))
 mode=p['business_mode'];methods=set(p['methods'])
 if mode=='active_main' and not ('integration' in methods and bool(methods&{'positive','negative'})):errors.append('主要应用策略的方法选择尚不符合“筛选或剔除至少一项，同时整合”的组合要求；不得把主题投资作为替代。')
 if mode=='active_includes' and not methods:errors.append('其他应用策略基金尚未确认负面、正面或整合至少一种方法。')
 if not p.get('modules',{}).get('stewardship') and mode in ('active_main','active_includes','mixed'):warnings.append('尽责管理模块未启用，须说明积极参与重要持仓治理如何由其他制度落实。')
 if p.get('indicator_approach')=='huaan_topics' and '华安基金' not in p.get('peer_choices',{}).get('evaluation',[]):errors.append('华安议题和本次所选机构不一致。')
 text='\n'.join(full)
 semantic={
  'M04-people': [('人员/团队责任',('团队','人员','研究员','专员'))],
  'M04-indicators':[('ESG三个维度',('环境',)),('ESG三个维度',('社会',)),('ESG三个维度',('治理',)),('指标体系',('指标体系','评价体系'))],
  'M04-rules':[('可执行标准',('可执行',)),('清晰标准',('清晰',)),('评价规则',('规则',))],
  'M04-annual':[('至少年度评估',('至少每年','至少一年一次','每年至少','每年一次','每年开展','每季度','每半年')) ,('适用性评估',('适用性',)),('不足时调整',('调整','优化'))],
  'C04-third-party':[('审慎核验或评估',('审慎','核验','评估')),('独立判断及履职',('独立','履行','承担'))],
  'C05-negative':[('剔除',('剔除',)),('执行规则',('规则',)),('风险或不符要求',('风险','不符合'))],
  'C06-positive':[('筛选',('筛选',)),('评价稳定或改善',('评价稳定','持续改善')),('执行规则',('规则',))],
  'C07-integration':[('基本面融合',('基本面',)),('指标',('指标',)),('分析决策',('决策',))],
  'M13-philosophy':[('理念导向',('理念','导向')),('投资目标',('回报','投资目标','收益'))],
  'M13-supervision':[('体系监督',('监督',)),('体系建设运行',('体系',))],
  'M14-stewardship':[('重要持仓治理',('重要持仓','重要持有')),('治理',('治理',))]
 }
 coverage=[]
 for rid,r in rulemap.items():
  active=applicability(r,p);related=[c for c in clauses if rid in c.get('requirement_ids',[])]
  intext='\n'.join(t for c in related for t in paragraphs(c,p))
  status='已列条款，须人工核验'
  if active.startswith('不适用') or active=='未选择使用':status='不适用'
  elif active.startswith('未选择该方法'):status='未选用，无需列本次方法条款；后续采用时须遵循'
  elif r['scope'].startswith('product'):status='产品衔接，不计入公司条款覆盖'
  elif active.startswith('待确认'):status='待确认适用性'
  elif not related:status='缺少对应条款'
  elif any('【待' in t for c in related for t in paragraphs(c,p)):status='有条款，内部信息待填'
  missing=[label for label,words in semantic.get(rid,[]) if not any(w in intext for w in words)]
  if missing and active in ('适用','采用时适用','适用（mixed时按基金分别判断）'):
   warnings.append(rid+'正文检查提示：'+ '、'.join(dict.fromkeys(missing))+'；需回看语义。')
   status='需补核正文内容'
  if not related and r['classification']=='强制' and active=='适用':errors.append('强制项缺少对应正文：'+rid)
  coverage.append({'requirement_id':rid,'classification':r['classification'],'applicability':active,'status':status,'article_ids':[c['id'] for c in related]})
 # Detect obvious copied passages, not similarity scores as proof of originality.
 for c in clauses:
  for fid in c.get('peer_fact_ids',[]):
   f=fm.get(fid)
   if not f:continue
   for d in sources():
    if d['id'] not in f['source_document_ids']:continue
    for s in d['sections']:
     peer=re.sub(r'\s+','',s['text'])
     for t in paragraphs(c,p):
      plain=re.sub(r'\s+','',t)
      if len(plain)<85:continue
      if difflib.SequenceMatcher(None,plain,peer,autojunk=False).find_longest_match().size>=85:
       warnings.append(c['id']+'存在与'+d['institution']+'较长相同文本，请核对是否逐句照抄。');break
 if any('基金管理人可以参考使用' in t and '免责' in t for t in full):warnings.append('第三方信息正文仍为监管对象口吻，宜改为公司审慎评估、独立判断与履职安排。')
 return {'errors':list(dict.fromkeys(errors)),'warnings':list(dict.fromkeys(warnings)),'pending':list(dict.fromkeys(pending)),'coverage':coverage,'ready_for_internal_review':not errors,'not_compliance_certification':True,'scope_note':'本结果仅为结构、引用及明显内容提示；未证实实际规则已经执行，也未判断全部适用法律规范。','product_handoffs':['结合名称与合同确认第八条类别及第二条指数例外。','核实第九或第十条方法组合、覆盖比例及可投资产池；不在本公司制度内代填产品参数。','核实第十一条业绩比较基准及相对行业偏离安排。']}

def make_word(draft,outdir):
 try:
  from docx import Document
  from docx.shared import Cm,Pt,RGBColor
  from docx.oxml import OxmlElement
  from docx.oxml.ns import qn
 except ImportError as e:raise RuntimeError('生成Word需要python-docx；优先使用平台已带运行环境。') from e
 profile=draft['client'];review=audit(draft)
 if review['errors']:raise ValueError('请先解决输入、引用或强制缺口：\n'+'\n'.join(review['errors']))
 outdir=Path(outdir);outdir.mkdir(parents=True,exist_ok=True)
 rm={r['id']:r for r in baseline()['requirements']};fm={f['id']:f for f in facts()};sm={s['id']:s for s in sources()}
 cmap={s['id']:s for s in profile.get('public_company_sources',[]) if s.get('id')}
 def setup():
  d=Document();s=d.sections[0];s.page_width=Cm(21);s.page_height=Cm(29.7);s.left_margin=s.right_margin=Cm(2.1);s.top_margin=s.bottom_margin=Cm(1.8)
  for name in ('Normal','Title','Heading 1','Heading 2'):
   st=d.styles[name];st.font.name='宋体';st._element.get_or_add_rPr().rFonts.set(qn('w:eastAsia'),'宋体');st.font.color.rgb=RGBColor(0,0,0);st.font.size=Pt(11)
   st.paragraph_format.line_spacing=1.2;st.paragraph_format.space_after=Pt(5)
  for name,size in [('Title',18),('Heading 1',14),('Heading 2',12)]:d.styles[name].font.size=Pt(size);d.styles[name].font.bold=True
  for name in ('Heading 1','Heading 2'):d.styles[name].paragraph_format.keep_with_next=True
  d.core_properties.author='';d.core_properties.title='可持续投资管理制度（讨论稿）'
  return d
 def para(d,text,color=None):
  p=d.add_paragraph()
  for i,part in enumerate(re.split(r'(【待[^】]+】)',text)):
   if not part:continue
   run=p.add_run(part)
   if part.startswith('【待'):run.font.color.rgb=RGBColor.from_string('C00000')
   elif color:run.font.color.rgb=RGBColor.from_string(color)
   if color:run.font.size=Pt(9.5)
  return p
 def link(p,label,url,color='0070C0'):
  from docx.opc.constants import RELATIONSHIP_TYPE as RT
  h=OxmlElement('w:hyperlink');h.set(qn('r:id'),p.part.relate_to(url,RT.HYPERLINK,is_external=True));r=OxmlElement('w:r');rp=OxmlElement('w:rPr');co=OxmlElement('w:color');co.set(qn('w:val'),color);rp.append(co);r.append(rp);t=OxmlElement('w:t');t.text=label;r.append(t);h.append(r);p._p.append(h)
 docs={False:setup(),True:setup()}
 # Risk and stewardship are articles within strategy unless climate deserves its own chapter.
 groups=[('principles',),('governance',),('evaluation',),('strategy','stewardship','risk'),('climate',),('conflicts',),('disclosure',),('appendix',)]
 groupnames=['总则、投资理念与目标','组织架构与职责','指标体系与评价标准','可持续投资策略及风险管理','关注气候变化','利益冲突管理','信息披露','附则']
 for annotated,d in docs.items():
  name=profile.get('company_name') or '【待填：公司全称】'
  d.add_heading(name,0);d.add_heading('可持续投资管理制度（讨论稿）',0)
  if annotated:
   para(d,'蓝色为协会依据与适用性说明；绿色为同业参考；红色为内部待填。自拟条款单独说明。此稿未代表公司已经批准或落实全部管理措施。')
  art=0;chap=0
  for keys,label in zip(groups,groupnames):
   items=[c for c in draft['clauses'] if c['chapter'] in keys]
   if not items:continue
   chap+=1;d.add_heading('第'+cn(chap)+'章 '+label,1)
   for c in items:
    art+=1;d.add_heading('第'+cn(art)+'条 '+c['title'],2)
    for text in paragraphs(c,profile):para(d,text)
    if not annotated:continue
    distinct=[]
    for rid in c.get('requirement_ids',[]):
     r=rm[rid]
     if r['original'] not in distinct:
      para(d,'协会原文（第'+cn(r['article'])+'条）：“'+r['original']+'”','0070C0');distinct.append(r['original'])
     para(d,'要求解释：'+r['explanation'],'0070C0')
     app=applicability(r,profile)
     classification=r['classification']
     if app.startswith('不适用'):classification='本指数例外情形不适用；如在公司制度保留，属自主安排'
     para(d,'是否强制：'+classification+'。本次适用情况：'+app+'。','0070C0')
    if c.get('company_choice_note'):para(d,'本条具体安排：'+c['company_choice_note'],'0070C0')
    p=para(d,'协会来源：','0070C0');link(p,baseline()['title'],baseline()['official_url'])
    para(d,'编写说明：'+c.get('basis_kind','自拟')+'。'+c.get('adaptation_note',''))
    for note in c.get('preserved_notes',[]):para(d,'原有批注：'+note)
    for fid in c.get('peer_fact_ids',[]):
     f=fm[fid];para(d,'同业参考：'+f['institution']+'，'+f['subtopic']+'。'+f['summary'],'008040')
     filenames='、'.join('《'+sm[x]['filename']+'》' for x in f['source_document_ids'])
     para(d,'同业原文定位：'+filenames+'；'+f['locator'],'008040')
    if not c.get('peer_fact_ids') and not c.get('product_strategy_refs'):para(d,'同业参考：本条未采用已核验同业片段；本条为自拟安排，不能视为行业普遍要求。','008040')
    for ref in c.get('product_strategy_refs',[]):
     pr=resolve_product_reference(ref);pp=pr['payload']
     para(d,'产品策略参考：'+(pp.get('管理人名称') or pp.get('manager',''))+'《'+(pp.get('产品全称') or pp.get('name',''))+'》，编码'+pr['code']+'；快照'+pr['source']['asof']+'，来源《'+pr['source']['source_name']+'》'+pp.get('source_sheet','')+'第'+str(pp.get('source_row',pr['row_no']))+'行。此为产品策略，不等同于公司制度。'+('境外监管标签不自动等同中基协分类。' if pr['country']!='CN' else ''),'008040')
     if ref.get('excerpt'):para(d,'产品原文摘录：“'+ref['excerpt']+'”','008040')
    for sid in c.get('company_source_ids',[]):
     s=cmap[sid];p=para(d,'公司公开资料：'+s['title']+'；定位：'+s['locator']+'；访问日：'+s['accessed_at']+'。');link(p,'原始资料',s['url'])
  if annotated:
   d.add_heading('内部待填及衔接事项（非制度正文）',1)
   for x in review['pending']:para(d,x,'C00000')
   for x in review['warnings']:para(d,'核查提示：'+x)
   for x in review['product_handoffs']:para(d,'产品衔接：'+x)
  filename='policy_with_basis.docx' if annotated else 'policy_draft.docx'
  d.save(outdir/filename)
 save(outdir/'coverage-and-pending.json',review)
 return {'files':[str((outdir/f).resolve()) for f in ('policy_draft.docx','policy_with_basis.docx','coverage-and-pending.json')],'pending_count':len(review['pending']),'warning_count':len(review['warnings']),'label':'讨论稿，非合规认证'}

def main():
 ap=argparse.ArgumentParser(description=__doc__);sub=ap.add_subparsers(dest='command',required=True)
 sub.add_parser('catalog')
 a=sub.add_parser('requirements');a.add_argument('--mode',choices=sorted(MODES),default='undetermined')
 a=sub.add_parser('peers');a.add_argument('--chapter',choices=ORDER);a.add_argument('--institution');a.add_argument('--passages',action='store_true')
 a=sub.add_parser('prepare');a.add_argument('--profile',required=True);a.add_argument('--out',required=True)
 a=sub.add_parser('audit');a.add_argument('--draft',required=True);a.add_argument('--out')
 a=sub.add_parser('generate');a.add_argument('--draft',required=True);a.add_argument('--out-dir',required=True)
 args=ap.parse_args()
 try:
  if args.command=='catalog':
   result={'chapters':CHAPTERS,'institutions':[{'name':org,'kind':next(d['kind'] for d in sources() if d['institution']==org),'chapters':sorted({f['chapter'] for f in facts() if f['institution']==org})} for org in dict.fromkeys(d['institution'] for d in sources())]}
  elif args.command=='requirements':
   p=load(ROOT/'assets/client-intake.json');p['business_mode']=args.mode
   result={'source':baseline()['title'],'verified_at':baseline()['verified_at'],'requirements':[r|{'applicability':applicability(r,p)} for r in baseline()['requirements']]}
  elif args.command=='peers':result=lookup(args.chapter,args.institution,args.passages)
  elif args.command=='prepare':
   data=prepare(load(args.profile));save(args.out,data);result={'draft':str(Path(args.out).resolve()),'status':data['status']}
  elif args.command=='audit':
   result=audit(load(args.draft))
   if args.out:save(args.out,result)
  else:result=make_word(load(args.draft),args.out_dir)
  print(json.dumps(result,ensure_ascii=False,indent=2))
  if args.command=='audit' and result.get('errors'):return 2
  return 0
 except (ValueError,KeyError,TypeError,RuntimeError) as e:
  print(json.dumps({'error':str(e)},ensure_ascii=False),file=sys.stderr);return 2

if __name__=='__main__':sys.exit(main())
