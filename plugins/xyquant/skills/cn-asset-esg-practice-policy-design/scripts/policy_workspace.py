"""Session-scoped document ingestion, evidence-checked reviews and policy design artifacts."""
from __future__ import annotations
from pathlib import Path
import os,re,json,sqlite3,uuid,hashlib,datetime,unicodedata,copy
from policy_tool import ROOT,baseline,facts,prepare,audit,make_word,resolve

DATA_ROOT=Path(os.environ.get('FUND_ESG_WORKSPACES',str(Path.cwd()/'work/esg-policy-workspaces')))
STATUSES={'已覆盖','部分覆盖','未覆盖','不适用','材料不足以判断'}
def norm(s):return re.sub(r'\s+','',unicodedata.normalize('NFKC',s))
def jd(x):return json.dumps(x,ensure_ascii=False)
def merge(base,update):
 out=copy.deepcopy(base)
 for k,v in update.items():
  if isinstance(v,dict) and isinstance(out.get(k),dict):out[k]=merge(out[k],v)
  else:out[k]=v
 return out

class PolicyWorkspace:
 def __init__(self,session_id='local',data_root=None):
  if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',session_id):raise ValueError('无效会话标识')
  self.session_id=session_id;self.root=Path(data_root or DATA_ROOT)/session_id;self.root.mkdir(parents=True,exist_ok=True)
  self.cx=sqlite3.connect(self.root/'workspace.sqlite',timeout=30);self.cx.row_factory=sqlite3.Row
  self.cx.executescript('''CREATE TABLE IF NOT EXISTS documents(id TEXT PRIMARY KEY,filename TEXT,digest TEXT,pages TEXT,metadata TEXT,read_pages TEXT);
  CREATE TABLE IF NOT EXISTS drafts(id TEXT PRIMARY KEY,data TEXT);
  CREATE TABLE IF NOT EXISTS reviews(id TEXT PRIMARY KEY,document_id TEXT,profile TEXT,data TEXT);
  CREATE TABLE IF NOT EXISTS artifacts(id TEXT PRIMARY KEY,relative_path TEXT,filename TEXT,mime TEXT);''');self.cx.commit()
 def close(self):self.cx.close()
 def register_pages(self,filename,pages,source_digest=None,complete=True):
  if not pages or len(pages)>200:raise ValueError('文档需1—200页；空文档不能审阅。')
  checked=[];seen=set()
  for p in pages:
   n=p.get('page');text=p.get('text')
   if not isinstance(n,int) or n<1 or n in seen or not isinstance(text,str):raise ValueError('每页需唯一的正整数页码和原文text。')
   if len(text)>100000:raise ValueError('单页文本超过限制')
   checked.append({'page':n,'text':text});seen.add(n)
  checked.sort(key=lambda x:x['page'])
  if sum(len(p['text']) for p in checked)>1000000:raise ValueError('原文总长度超过限制')
  docid=uuid.uuid4().hex;filename=Path(filename.replace('\\','/')).name
  digest=source_digest or hashlib.sha256(jd(checked).encode()).hexdigest()
  meta={'document_id':docid,'filename':filename,'page_count':len(checked),'complete_document':bool(complete),'empty_pages':[p['page'] for p in checked if not p['text'].strip()],'source_digest':digest,'digest_type':'original_pdf_sha256' if source_digest else 'extracted_pages_sha256','created_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'scope':'本会话客户资料；不加入同业公开政策库'}
  with self.cx:self.cx.execute('INSERT INTO documents VALUES(?,?,?,?,?,?)',(docid,filename,digest,jd(checked),jd(meta),'[]'))
  return meta
 def register_pdf(self,path,filename=None):
  from pypdf import PdfReader
  p=Path(path)
  if p.stat().st_size>25*1024*1024:raise ValueError('PDF超过25MB')
  reader=PdfReader(p)
  if reader.is_encrypted and not reader.decrypt(''):raise ValueError('PDF有密码，请提供已解锁的副本。')
  if not 0<len(reader.pages)<=200:raise ValueError('支持1—200页PDF')
  pages=[]
  for i,page in enumerate(reader.pages,1):
   try:text=page.extract_text() or ''
   except Exception:text=''
   pages.append({'page':i,'text':text})
  return self.register_pages(filename or p.name,pages,hashlib.sha256(p.read_bytes()).hexdigest(),True)
 def list_documents(self):return [json.loads(r[0]) for r in self.cx.execute('SELECT metadata FROM documents')]
 def get_document(self,document_id,start_page=1,end_page=None):
  r=self.cx.execute('SELECT * FROM documents WHERE id=?',(document_id,)).fetchone()
  if not r:raise ValueError('本会话未找到该文档')
  all_pages=json.loads(r['pages']);end=end_page if end_page is not None else start_page+11
  end=min(end,start_page+11)
  selected=[p for p in all_pages if start_page<=p['page']<=end]
  seen=set(json.loads(r['read_pages']));seen.update(p['page'] for p in selected)
  with self.cx:self.cx.execute('UPDATE documents SET read_pages=? WHERE id=?',(jd(sorted(seen)),document_id))
  nexts=[p['page'] for p in all_pages if p['page']>end]
  return {'metadata':json.loads(r['metadata']),'pages':selected,'next_start_page':min(nexts) if nexts else None,'note':'页码为上传PDF物理页；扫描或提取空白页不能当作不存在相关条款。'}
 def start_review(self,document_id,business_mode='undetermined',peer_institutions=None):
  if business_mode not in ('active_main','active_includes','index_only','mixed','undetermined'):raise ValueError('业务适用类别无效')
  r=self.cx.execute('SELECT metadata FROM documents WHERE id=?',(document_id,)).fetchone()
  if not r:raise ValueError('本会话未找到上传文档')
  rid=uuid.uuid4().hex;profile={'business_mode':business_mode,'peer_institutions':peer_institutions or []}
  with self.cx:self.cx.execute('INSERT INTO reviews VALUES(?,?,?,?)',(rid,document_id,jd(profile),'{}'))
  return {'review_id':rid,'document':json.loads(r[0]),'profile':profile,'regulatory_source':{k:v for k,v in baseline().items() if k not in ('articles','requirements')},'requirements':baseline()['requirements'],'instructions':'先通过get_uploaded_policy_document读完逐页原文，再填写每项已覆盖/部分覆盖/未覆盖/不适用/材料不足以判断。已覆盖和部分覆盖须有可核验页码及原文。条件适用必须先明确条件；产品层面要求另列衔接，不当成公司制度遗漏。行业比较只用已核对同业事实ID，不把同行配套说成协会强制。最后调用save_policy_review生成审阅稿。'}
 def save_review(self,review_id,findings,industry_observations=None,summary=''):
  r=self.cx.execute('SELECT * FROM reviews WHERE id=?',(review_id,)).fetchone()
  if not r:raise ValueError('未找到审阅任务')
  doc=self.cx.execute('SELECT * FROM documents WHERE id=?',(r['document_id'],)).fetchone();pages={p['page']:p['text'] for p in json.loads(doc['pages'])};meta=json.loads(doc['metadata']);read=set(json.loads(doc['read_pages']))
  requirements={x['id']:x for x in baseline()['requirements']};provided=[x.get('requirement_id') for x in findings]
  if set(provided)!=set(requirements) or len(provided)!=len(set(provided)):raise ValueError('须逐项填写全部'+str(len(requirements))+'项已分拆要求，不得遗漏或重复；产品要求可写衔接及材料不足。')
  fm={f['id']:f for f in facts()};checked=[]
  for f in findings:
   status=f.get('status');rid=f['requirement_id']
   if status not in STATUSES:raise ValueError('审阅状态无效：'+str(status))
   evidences=f.get('evidence',[])
   for e in evidences:
    if e.get('page') not in pages or not e.get('quote') or norm(e['quote']) not in norm(pages[e['page']]):raise ValueError(rid+'引用不在所列PDF页面原文中')
   if status in ('已覆盖','部分覆盖') and not evidences:raise ValueError(rid+'判为覆盖需原文证据')
   if status=='未覆盖' and (not meta['complete_document'] or meta['empty_pages'] or read!=set(pages)):raise ValueError(rid+'全文未读完或有提取空白，不能判未覆盖；应判材料不足以判断。')
   for fid in f.get('peer_fact_ids',[]):
    if fid not in fm:raise ValueError('引用不存在的同行证据：'+fid)
   if not f.get('explanation'):raise ValueError(rid+'缺少判断说明')
   checked.append(f|{'regulatory_requirement':requirements[rid]})
  observations=industry_observations or []
  for item in observations:
   if not item.get('peer_fact_ids'):raise ValueError('行业实践比较须列已核验同行证据ID，不能无依据称行业通用。')
   if any(fid not in fm for fid in item['peer_fact_ids']):raise ValueError('行业实践证据ID不存在')
  data={'review_id':review_id,'document':meta,'profile':json.loads(r['profile']),'summary':summary,'findings':checked,'industry_observations':observations,'not_legal_certification':True,'note':'结论限于上传制度的文本覆盖，不能证明实际执行或全部法律合规。'}
  with self.cx:self.cx.execute('UPDATE reviews SET data=? WHERE id=?',(jd(data),review_id))
  out=self.root/'reviews'/review_id;out.mkdir(parents=True,exist_ok=True)
  js=out/'policy_review.json';js.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
  word=out/'policy_review.docx';self._review_word(data,word)
  return {'review_id':review_id,'status':'completed','artifacts':[self.add_artifact(word),self.add_artifact(js)],'counts':{s:sum(f['status']==s for f in findings) for s in STATUSES},'note':data['note']}
 def _review_word(self,data,path):
  from docx import Document
  from docx.shared import Pt,Cm,RGBColor
  from docx.oxml.ns import qn
  d=Document();s=d.sections[0];s.left_margin=s.right_margin=Cm(2)
  for name in ('Normal','Title','Heading 1','Heading 2'):
   st=d.styles[name];st.font.name='宋体';st._element.get_or_add_rPr().rFonts.set(qn('w:eastAsia'),'宋体');st.font.color.rgb=RGBColor(0,0,0);st.font.size=Pt(11);st.paragraph_format.space_after=Pt(5)
  d.add_heading('公司ESG制度文本审阅',0);d.add_paragraph('来源：'+data['document']['filename']);d.add_paragraph(data['note'])
  if data['summary']:d.add_paragraph(data['summary'])
  for f in data['findings']:
   r=f['regulatory_requirement'];d.add_heading(r['id']+' '+f['status'],2)
   for label,text in [('协会原文',r['original']),('适用及强制性',r['classification']+'；'+r['explanation'])]:
    p=d.add_paragraph(label+'：'+text)
    for run in p.runs:run.font.color.rgb=RGBColor.from_string('0070C0')
   for e in f.get('evidence',[]):d.add_paragraph('本制度PDF第'+str(e['page'])+'页：“'+e['quote']+'”')
   d.add_paragraph('判断说明：'+f['explanation'])
   if f.get('suggestion'):d.add_paragraph('修改建议：'+f['suggestion'])
  fm={f['id']:f for f in facts()}
  if data['industry_observations']:d.add_heading('同行实践对照',1)
  for item in data['industry_observations']:
   d.add_paragraph(item.get('topic','同行实践'));d.add_paragraph(item.get('assessment',''))
   for fid in item['peer_fact_ids']:
    f=fm[fid];p=d.add_paragraph(f['institution']+'：'+f['summary']+'；原文定位：'+f['locator'])
    for run in p.runs:run.font.color.rgb=RGBColor.from_string('008040')
  d.save(path)
 def new_design(self,client_profile):
  template=json.loads((ROOT/'assets/client-intake.json').read_text(encoding='utf-8'));profile=merge(template,client_profile);draft=prepare(profile);did=uuid.uuid4().hex
  with self.cx:self.cx.execute('INSERT INTO drafts VALUES(?,?)',(did,jd(draft)))
  return {'draft_id':did,'draft':draft,'instructions':'基础条款仍需AI结合所选同行原章节及客户事实原创改写；未知项留位。用save_policy_design保存改写，再export_policy_design输出Word。不得直接把模板称定制完成。'}
 def get_design(self,draft_id):
  r=self.cx.execute('SELECT data FROM drafts WHERE id=?',(draft_id,)).fetchone()
  if not r:raise ValueError('本会话未找到制度草稿')
  return json.loads(r[0])
 def save_design(self,draft_id,clauses,client_updates=None):
  draft=self.get_design(draft_id)
  if not isinstance(clauses,list) or not 1<=len(clauses)<=100:raise ValueError('需提供1—100个有效条款')
  draft['clauses']=clauses
  if client_updates:draft['client']=merge(draft['client'],client_updates)
  report=audit(draft)
  if report['errors']:return {'saved':False,'audit':report}
  with self.cx:self.cx.execute('UPDATE drafts SET data=? WHERE id=?',(jd(draft),draft_id))
  return {'saved':True,'draft_id':draft_id,'audit':report}
 def export_design(self,draft_id):
  draft=self.get_design(draft_id);result=make_word(draft,self.root/'drafts'/draft_id/'output')
  return {'draft_id':draft_id,'status':'discussion_draft','pending_count':result['pending_count'],'artifacts':[self.add_artifact(Path(p)) for p in result['files']],'note':'含待填项时为讨论稿，不代表已批准、已实际执行或全面满足监管。'}
 def add_artifact(self,path):
  path=Path(path).resolve()
  if not path.is_relative_to(self.root.resolve()):raise ValueError('产物不在本会话目录')
  aid=uuid.uuid4().hex;mime='application/vnd.openxmlformats-officedocument.wordprocessingml.document' if path.suffix=='.docx' else 'application/json'
  with self.cx:self.cx.execute('INSERT INTO artifacts VALUES(?,?,?,?)',(aid,str(path.relative_to(self.root)),path.name,mime))
  return {'artifact_id':aid,'filename':path.name,'mime_type':mime,'path':str(path)}
 def artifact(self,artifact_id):
  r=self.cx.execute('SELECT * FROM artifacts WHERE id=?',(artifact_id,)).fetchone()
  if not r:raise ValueError('本会话未找到该文件')
  p=(self.root/r['relative_path']).resolve()
  if not p.is_relative_to(self.root.resolve()) or not p.is_file():raise ValueError('文件不可用')
  return dict(r)|{'path':p}

def current_workspace():return PolicyWorkspace(os.environ.get('FUND_ESG_SESSION_ID','local'))

def main():
 import argparse
 ap=argparse.ArgumentParser();ap.add_argument('--session',default='local');sub=ap.add_subparsers(dest='command',required=True)
 p=sub.add_parser('ingest');p.add_argument('pdf')
 p=sub.add_parser('read');p.add_argument('document_id');p.add_argument('--start',type=int,default=1);p.add_argument('--end',type=int)
 p=sub.add_parser('prepare-review');p.add_argument('document_id');p.add_argument('--mode',default='undetermined');p.add_argument('--peer',action='append',default=[])
 p=sub.add_parser('save-review');p.add_argument('review_id');p.add_argument('file')
 a=ap.parse_args();w=PolicyWorkspace(a.session)
 try:
  if a.command=='ingest':result=w.register_pdf(a.pdf)
  elif a.command=='read':result=w.get_document(a.document_id,a.start,a.end)
  elif a.command=='prepare-review':result=w.start_review(a.document_id,a.mode,a.peer)
  else:
   data=json.loads(Path(a.file).read_text('utf-8'));result=w.save_review(a.review_id,data['findings'],data.get('industry_observations'),data.get('summary',''))
  print(json.dumps(result,ensure_ascii=False,default=str))
 finally:w.close()

if __name__=='__main__':main()
