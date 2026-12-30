"""Versioned local fund-manager research store. Counting rules are explicit, never inferred from missing rows."""
from __future__ import annotations
import argparse,csv,datetime,hashlib,json,os,re,sqlite3,sys,unicodedata
from collections import Counter,defaultdict
from contextlib import closing,ExitStack
from pathlib import Path

from research_paths import research_db, research_root
SKILL=research_root()
DEFAULT_DB=research_db()
def j(x):return json.dumps(x,ensure_ascii=False,default=str)
def clean(v):
 if v is None:return ''
 if isinstance(v,(datetime.datetime,datetime.date)):return v.isoformat()[:10]
 return str(v).replace('_x005F_x000D_','\n').replace('_x000D_','\n').strip()
def raw_key(name):
 s=re.sub(r'\s+','',unicodedata.normalize('NFKC',clean(name)))
 for suffix in ['股份有限公司','有限责任公司','有限公司']:
  if s.endswith(suffix):s=s[:-len(suffix)];break
 return s.replace('基金管理','基金')
ALIASES=json.loads((SKILL/'assets/manager-aliases.json').read_text(encoding='utf-8'))['aliases'] if (SKILL/'assets/manager-aliases.json').exists() else []
ALIAS_KEYS={raw_key(x['old']):raw_key(x['current']) for x in ALIASES}
def key(name):return ALIAS_KEYS.get(raw_key(name),raw_key(name))
def number(v):
 if v is None or isinstance(v,bool):return None
 s=clean(v).replace(',','')
 if s in ('','-','--','nan','None','N/A'):return None
 try:
  f=float(s)
  return f if __import__('math').isfinite(f) else None
 except ValueError:return None
def count_num(v):
 f=number(v)
 return int(f) if f is not None and f>=0 and f.is_integer() else None
def ranks(rows,field):
 vals=sorted({r[field] for r in rows if r.get(field) is not None},reverse=True)
 return {v:1+sum(1 for r in rows if r.get(field) is not None and r[field]>v) for v in vals}
def excel_sheets(path):
 from openpyxl import load_workbook
 handle=Path(path).open('rb')
 try:w=load_workbook(handle,read_only=True,data_only=True)
 except Exception:handle.close();raise
 original_close=w.close
 def close_all():
  try:original_close()
  finally:handle.close()
 w.close=close_all
 return w
def rows_of(ws):
 ws.reset_dimensions();it=ws.iter_rows(values_only=True)
 for rn,row in enumerate(it,1):
  if any(v is not None for v in row):yield rn,list(row)

class MarketStore:
 def __init__(self,db=DEFAULT_DB):
  self.path=Path(db);self.path.parent.mkdir(parents=True,exist_ok=True)
  self.cx=sqlite3.connect(self.path,timeout=30);self.cx.row_factory=sqlite3.Row;self.cx.execute('PRAGMA foreign_keys=ON')
  self.cx.executescript('''
  CREATE TABLE IF NOT EXISTS snapshots(id TEXT PRIMARY KEY,kind TEXT,asof TEXT,label TEXT,source_name TEXT,source_url TEXT,sha256 TEXT,imported_at TEXT,metadata TEXT);
  CREATE TABLE IF NOT EXISTS managers(id TEXT PRIMARY KEY,name TEXT,in_master INTEGER DEFAULT 0);
  CREATE TABLE IF NOT EXISTS aum(snapshot TEXT,manager TEXT,total REAL,money REAL,nonmoney REAL,source_row INTEGER,PRIMARY KEY(snapshot,manager));
  CREATE TABLE IF NOT EXISTS votes(snapshot TEXT,row_no INTEGER,manager TEXT,opinion TEXT,product_count INTEGER,duplicate INTEGER,payload TEXT,PRIMARY KEY(snapshot,row_no));
  CREATE INDEX IF NOT EXISTS ix_votes ON votes(snapshot,manager,opinion);
  CREATE TABLE IF NOT EXISTS products(snapshot TEXT,row_no INTEGER,manager TEXT,code TEXT,family TEXT,category TEXT,status TEXT,active TEXT,scale REAL,country TEXT,payload TEXT,PRIMARY KEY(snapshot,row_no));
  CREATE INDEX IF NOT EXISTS ix_products ON products(snapshot,manager,status,category);
  CREATE TABLE IF NOT EXISTS nominations(snapshot TEXT,manager TEXT,reported_count INTEGER,listed_count INTEGER,payload TEXT,PRIMARY KEY(snapshot,manager));
  CREATE TABLE IF NOT EXISTS policies(manager TEXT,document_id TEXT PRIMARY KEY,payload TEXT);
  ''');self.cx.commit()
 def close(self):self.cx.close()
 def register(self,name,master=False):
  k=key(name)
  if not k or k.lower() in ('nan','none','null'):raise ValueError('管理人名称为空或缺失占位符，不能创建虚假机构')
  self.cx.execute('INSERT INTO managers(id,name,in_master) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET in_master=max(managers.in_master,excluded.in_master)',(k,clean(name),int(master)))
  return k
 def migrate_aliases(self):
  updated=[]
  with self.cx:
   for a in ALIASES:
    old=raw_key(a['old']);new=raw_key(a['current'])
    r=self.cx.execute('SELECT * FROM managers WHERE id=?',(old,)).fetchone()
    if not r:continue
    self.register(a['current'],bool(r['in_master']))
    for table in ('aum','votes','products','nominations','policies'):
     self.cx.execute('UPDATE '+table+' SET manager=? WHERE manager=?',(new,old))
    self.cx.execute('UPDATE products SET family=replace(family,?,?) WHERE manager=?',(old+'|',new+'|',new))
    self.cx.execute('DELETE FROM managers WHERE id=?',(old,));updated.append(a)
  return {'migrated':updated}
 def snapshot(self,kind,path,asof,source_name=None,url='',metadata=None):
  if not re.fullmatch(r'\d{4}(?:-\d{2}-\d{2})?',asof):raise ValueError('快照期间需YYYY或YYYY-MM-DD，不将模糊期间当作日期。')
  if len(asof)>4:datetime.date.fromisoformat(asof)
  p=Path(path);sha=hashlib.sha256(p.read_bytes()).hexdigest();sid=kind+':'+asof+':'+sha[:12]
  if self.cx.execute('SELECT 1 FROM snapshots WHERE id=?',(sid,)).fetchone():return sid,False
  self.cx.execute('INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,?,?)',(sid,kind,asof,kind+' '+asof,source_name or p.name,url,sha,datetime.datetime.now(datetime.timezone.utc).isoformat(),j(metadata or {})))
  return sid,True
 def latest(self,kind,snapshot=None):
  if snapshot:
   row=self.cx.execute('SELECT * FROM snapshots WHERE id=? AND kind=?',(snapshot,kind)).fetchone()
   if not row:raise ValueError('快照不存在或类型错误')
  else:row=self.cx.execute('SELECT * FROM snapshots WHERE kind=? ORDER BY asof DESC,imported_at DESC LIMIT 1',(kind,)).fetchone()
  return dict(row) if row else None
 def list_snapshots(self):
  return [dict(r)|{'metadata':json.loads(r['metadata'])} for r in self.cx.execute('SELECT * FROM snapshots ORDER BY kind,asof DESC,imported_at DESC')]
 def import_aum(self,path,asof,source_url='',source_name=None):
  with self.cx:
   sid,new=self.snapshot('aum',path,asof,source_name,source_url,{'basis':'非货币公募规模=同一来源同一期总规模−货币型规模；不混用不同更新日的总规模。'})
   if not new:return {'snapshot':sid,'status':'already_imported'}
   with Path(path).open(encoding='utf-8-sig',newline='') as f:rows=list(csv.DictReader(f))
   if not rows:raise ValueError('规模文件为空')
   n=0
   for i,r in enumerate(rows,2):
    name=r.get('manager_name') or r.get('基金公司');k=self.register(name,True)
    total=number(r.get('total_aum'));money=number(r.get('money_aum'));nonmoney=number(r.get('nonmoney_aum'))
    if nonmoney is None and total is not None and money is not None:nonmoney=round(total-money,8)
    if nonmoney is not None and nonmoney<0:raise ValueError('非货币规模小于0，行'+str(i))
    self.cx.execute('INSERT INTO aum VALUES(?,?,?,?,?,?)',(sid,k,total,money,nonmoney,i));n+=1
   return {'snapshot':sid,'rows':n}
 def import_manager_master(self,path,asof,source_url='',source_name=None):
  with self.cx:
   sid,new=self.snapshot('manager_master',path,asof,source_name,source_url,{'scope':'来源基金管理人清单，包含证券/资管等来源列示机构；不等同于逐一核定的监管资格名录。'})
   if not new:return {'snapshot':sid,'status':'already_imported'}
   n=0
   with Path(path).open(encoding='utf-8-sig',newline='') as f:
    for r in csv.DictReader(f):self.register(r.get('manager_name') or r.get('基金公司'),True);n+=1
   return {'snapshot':sid,'rows':n}
 def import_votes(self,path,asof,source_name=None):
  with self.cx,ExitStack() as stack:
   sid,new=self.snapshot('votes',path,asof,source_name,metadata={'default_year_filter':None,'duplicate_policy':'保留附件全部有效记录，完全相同行另作提示；可切换完全去重核查。','main_unit':'有明确赞成、反对、弃权的议案意见记录数；不是股份表决权票数。'})
   if not new:return {'snapshot':sid,'status':'already_imported'}
   w=stack.enter_context(closing(excel_sheets(path)));ws=w['总表'] if '总表' in w.sheetnames else w.worksheets[0];it=rows_of(ws);_,h=next(it)
   needed={'基金公司','投票意见','议案名称'}
   if not needed<=set(h):raise ValueError('投票表缺字段：'+','.join(needed-set(h)))
   seen=set();n=0
   for rn,vals in it:
    r={str(k):clean(v) for k,v in zip(h,vals) if k is not None}
    if not r.get('基金公司'):continue
    k=self.register(r['基金公司']);raw=r.get('投票意见','')
    opinion={'赞成':'agree','同意':'agree','反对':'against','弃权':'abstain'}.get(raw)
    if not opinion:opinion='nonvoting' if any(x in raw for x in ['母议案','无需投票','子议案']) else 'unknown'
    fingerprint=hashlib.sha256(j(r).encode()).digest();dup=int(fingerprint in seen);seen.add(fingerprint)
    self.cx.execute('INSERT INTO votes VALUES(?,?,?,?,?,?,?)',(sid,rn,k,opinion,count_num(r.get('投票产品数')),dup,j(r|{'source_sheet':ws.title,'source_row':rn})));n+=1
   if n==0:raise ValueError('未读取到管理人投票记录，未启用空快照。')
   w.close();return {'snapshot':sid,'rows':n,'duplicate_rows':n-len(seen)}
 def import_products(self,path,asof,source_name=None):
  with self.cx,ExitStack() as stack:
   sid,new=self.snapshot('products',path,asof,source_name,metadata={'taxonomy':'数据提供方的基金名称/基金合同触发分类，不是自动监管合规认定。','count_basis':'管理人及产品全称合并；另列编码数。规模仅加总已披露编码行，不冒称覆盖全部份额。'})
   if not new:return {'snapshot':sid,'status':'already_imported'}
   w=stack.enter_context(closing(excel_sheets(path)));ws=w['底层数据'] if '底层数据' in w.sheetnames else w.worksheets[0];it=rows_of(ws);_,h=next(it)
   needed={'产品编码','产品全称','管理人名称','投资策略'}
   if not needed<=set(h):raise ValueError('产品表缺字段：'+','.join(needed-set(h)))
   sc=next((x for x in h if x and '最新资产规模' in str(x)),None)
   if sc and ('亿元' not in sc):raise ValueError('未能确认产品规模单位为亿元，不自动换算。')
   n=0;codes=set();skipped=0
   for rn,vals in it:
    r={str(k):clean(v) for k,v in zip(h,vals) if k is not None}
    if r.get('产品类型')!='公募基金':skipped+=1;continue
    if not r.get('产品全称') or not r.get('产品编码'):raise ValueError('产品名称或编码缺失，行'+str(rn))
    k=self.register(r['管理人名称']);code=r['产品编码']
    if re.fullmatch(r'\d+\.0+',code):code=code.split('.')[0]
    code=code.zfill(6) if code.isdigit() and len(code)<6 else code
    if code in codes:raise ValueError('同快照产品编码重复：'+code+'，须确认原始口径后导入')
    codes.add(code)
    cat=r.get('中基协关键词来源') or r.get('是否符合中基协标准') or '未分类'
    if cat not in ('基金名称','基金合同'):cat='未分类'
    r.update({'产品编码':code,'source_sheet':ws.title,'source_row':rn,'scale_field':sc,'source_classification':cat})
    self.cx.execute('INSERT INTO products VALUES(?,?,?,?,?,?,?,?,?,?,?)',(sid,rn,k,code,key(r['管理人名称'])+'|'+r['产品全称'],cat,r.get('产品状态'),r.get('是否为主动投资'),number(r.get(sc)), 'CN',j(r)));n+=1
   if n==0:raise ValueError('未匹配到公募基金记录，未用空数据替代已有快照。')
   w.close();return {'snapshot':sid,'rows':n,'excluded_non_public_rows':skipped}
 def import_nominations(self,path,asof,source_name=None):
  with self.cx,ExitStack() as stack:
   sid,new=self.snapshot('nominations',path,asof,source_name,metadata={'basis':'第一页公司家数及上市公司清单；度量是涉及上市公司数，不是提名次数、候选人数、当选人数。','coverage':'附件未列入机构显示未列入本表，不自动填0。'})
   if not new:return {'snapshot':sid,'status':'already_imported'}
   w=stack.enter_context(closing(excel_sheets(path)));ws=w.worksheets[0];it=rows_of(ws);_,h=next(it)
   if not {'基金公司','公司家数','上市公司清单'}<=set(h):raise ValueError('第一页缺少基金公司、公司家数或上市公司清单字段。')
   n=0;warnings=[]
   for rn,vals in it:
    r={str(k):clean(v) for k,v in zip(h,vals) if k is not None}
    if not r.get('基金公司'):continue
    if r['基金公司'] in ('合计','总计'):continue
    k=self.register(r['基金公司']);reported=count_num(r.get('公司家数'))
    names=list(dict.fromkeys(x.strip() for x in re.split(r'[、，,;；\n]+',r.get('上市公司清单','')) if x.strip()))
    if reported!=len(names):warnings.append({'manager':r['基金公司'],'reported':reported,'parsed_list_count':len(names)})
    self.cx.execute('INSERT INTO nominations VALUES(?,?,?,?,?)',(sid,k,reported,len(names),j(r|{'companies':names,'source_sheet':ws.title,'source_row':rn})));n+=1
   if n==0:raise ValueError('未读取到第一页机构提名统计，未启用空快照。')
   w.close();return {'snapshot':sid,'rows':n,'count_list_mismatches':warnings}
 def sync_policies(self):
  docs=json.loads((SKILL/'references/peer-source-passages.json').read_text(encoding='utf-8'))['documents'];n=0
  with self.cx:
   for d in docs:
    if d['kind']!='境内公募':continue
    k=self.register(d['institution']);r={x:d[x] for x in ('id','institution','filename','title','sha256','sections')};r['status']='已收录公开政策';r['verification']='现有研究来源，不代表截至本次查询日的全网完整检索'
    self.cx.execute('INSERT OR REPLACE INTO policies VALUES(?,?,?)',(k,d['id'],j(r)));n+=1
  return {'documents':n}
 def voting_summary(self,snapshot=None,dedupe=False):
  ss=self.latest('votes',snapshot)
  if not ss:return {}
  sql='''SELECT manager,count(*) source_records,
  sum(CASE WHEN opinion IN ('agree','against','abstain') THEN 1 ELSE 0 END) vote_records,
  sum(opinion='agree') agree_records,sum(opinion='against') against_records,sum(opinion='abstain') abstain_records,
  sum(opinion='unknown') unknown_records,sum(opinion='nonvoting') nonvoting_records,sum(duplicate) duplicate_records,
  sum(CASE WHEN opinion IN ('agree','against','abstain') THEN COALESCE(product_count,0) ELSE 0 END) known_product_votes,
  sum(CASE WHEN opinion='against' THEN COALESCE(product_count,0) ELSE 0 END) known_product_against,
  sum(CASE WHEN opinion='abstain' THEN COALESCE(product_count,0) ELSE 0 END) known_product_abstain,
  sum(CASE WHEN opinion IN ('agree','against','abstain') AND product_count IS NULL THEN 1 ELSE 0 END) missing_product_counts
  FROM votes WHERE snapshot=?'''+(' AND duplicate=0' if dedupe else '')+' GROUP BY manager'
  return {r['manager']:dict(r) for r in self.cx.execute(sql,(ss['id'],))}
 def product_rows(self,manager=None,snapshot=None,status='存续期',category=None,active=None,country='CN',q=None,limit=1000,offset=0):
  ss=self.latest('products',snapshot)
  if not ss:return []
  where=['snapshot=?'];args=[ss['id']]
  for col,v in [('manager',key(manager) if manager else None),('status',status if status!='all' else None),('category',category),('active',active),('country',country)]:
   if v:where.append(col+'=?');args.append(v)
  if q:where.append('payload LIKE ?');args.append('%'+q+'%')
  rows=self.cx.execute('SELECT * FROM products WHERE '+' AND '.join(where)+' ORDER BY scale DESC,code LIMIT ? OFFSET ?',args+[min(max(int(limit),1),5000),max(int(offset),0)])
  return [dict(r)|{'payload':json.loads(r['payload'])} for r in rows]
 def dashboard(self,q='',snapshot=None,dedupe=False,sort='nonmoney_aum',limit=1000):
  pss=self.latest('products',snapshot);ass=self.latest('aum');nss=self.latest('nominations');vs=self.voting_summary(dedupe=dedupe)
  aums={r['manager']:dict(r) for r in self.cx.execute('SELECT * FROM aum WHERE snapshot=?',(ass['id'],))} if ass else {}
  ps=defaultdict(lambda:{'families':set(),'name':set(),'contract':set(),'active':set(),'passive':set(),'code_count':0,'known_scale':0.,'missing_scale':0,'terminated':set()})
  if pss:
   for r in self.cx.execute('SELECT manager,family,category,status,active,scale FROM products WHERE snapshot=?',(pss['id'],)):
    g=ps[r['manager']]
    if r['status']=='已终止':g['terminated'].add(r['family']);continue
    if r['status']!='存续期':continue
    g['families'].add(r['family']);g['code_count']+=1
    if r['category']=='基金名称':g['name'].add(r['family'])
    if r['category']=='基金合同':g['contract'].add(r['family'])
    if r['active']=='主动':g['active'].add(r['family'])
    if r['active']=='被动':g['passive'].add(r['family'])
    if r['scale'] is None:g['missing_scale']+=1
    else:g['known_scale']+=r['scale']
  ns={r['manager']:dict(r) for r in self.cx.execute('SELECT * FROM nominations WHERE snapshot=?',(nss['id'],))} if nss else {}
  policy=Counter(r[0] for r in self.cx.execute('SELECT manager FROM policies'))
  result=[]
  for mr in self.cx.execute('SELECT * FROM managers'):
   k=mr['id'];a=aums.get(k,{});v=vs.get(k,{});g=ps.get(k);n=ns.get(k,{})
   z=dict(mr)|{'nonmoney_aum':a.get('nonmoney'),'aum_total':a.get('total'),'aum_money':a.get('money'),'aum_period':ass['asof'] if ass else None,'aum_source_url':ass['source_url'] if ass else None,
    'policy_status':'已收录公开政策' if policy[k] else '尚未核查或未收录','policy_documents':policy[k],
    'esg_products':len(g['families']) if g else 0,'name_products':len(g['name']) if g else 0,'contract_products':len(g['contract']) if g else 0,
    'active_products':len(g['active']) if g else 0,'passive_products':len(g['passive']) if g else 0,'product_code_count':g['code_count'] if g else 0,
    'sample_known_scale':round(g['known_scale'],8) if g else None,'sample_missing_scale_rows':g['missing_scale'] if g else 0,'terminated_products':len(g['terminated']) if g else 0,
    'product_status':'本期样本有存续产品' if g and g['families'] else '本期样本未匹配存续产品（非全市场无产品认定）',
    'nomination_companies':n.get('reported_count'),'nomination_list_count':n.get('listed_count'),'nomination_status':'附件有记录' if n else '未列入本表',
    'vote_status':'附件有记录' if v else '附件未覆盖；不能视为0'}
   for f in ['vote_records','agree_records','against_records','abstain_records','source_records','unknown_records','nonvoting_records','duplicate_records','known_product_votes','known_product_against','known_product_abstain','missing_product_counts']:z[f]=v.get(f)
   result.append(z)
  for f in ['nonmoney_aum','vote_records','against_records','abstain_records','known_product_votes','known_product_against','known_product_abstain','esg_products','name_products','contract_products','nomination_companies']:
   rank=ranks(result,f)
   for r in result:r[f+'_rank']=rank.get(r.get(f))
  fields={'nonmoney_aum','vote_records','against_records','abstain_records','known_product_votes','known_product_against','known_product_abstain','esg_products','nomination_companies'}
  if sort not in fields:raise ValueError('不支持的排序字段')
  result.sort(key=lambda r:(r.get(sort) is None,-(r.get(sort) or 0),r['name']))
  if q:result=[r for r in result if q in r['name'] or q in r['id']]
  return {'rows':result[:min(max(int(limit),1),5000)],'matched_managers':len(result),'snapshots':{'aum':ass,'products':pss,'nominations':nss,'votes':self.latest('votes')},'methodology':self.methodology(),'coverage':{'manager_count':len(result),'aum_known':sum(r['nonmoney_aum'] is not None for r in result),'vote_covered':sum(r['vote_records'] is not None for r in result),'nomination_covered':sum(r['nomination_companies'] is not None for r in result),'published_policy_collected':sum(r['policy_documents']>0 for r in result)}}
 def manager_detail(self,manager,snapshot=None):
  k=key(manager);m=self.cx.execute('SELECT * FROM managers WHERE id=?',(k,)).fetchone()
  if not m:raise ValueError('未找到该管理人，请用机构表中的名称。')
  d=next((r for r in self.dashboard(snapshot=snapshot)['rows'] if r['id']==k),dict(m))
  nss=self.latest('nominations');nr=self.cx.execute('SELECT * FROM nominations WHERE snapshot=? AND manager=?',(nss['id'],k)).fetchone() if nss else None
  return {'manager':d,'products':self.product_rows(manager,snapshot,status='all'),'policies':[json.loads(r[0]) for r in self.cx.execute('SELECT payload FROM policies WHERE manager=?',(k,))],'nomination':json.loads(nr['payload']) if nr else None,'votes':self.vote_rows(manager,limit=30),'reference_use':{'votes':'已披露实践可作为信息披露及尽责管理参考，不代表ESG治理质量高低。','products':'现有产品和合同策略可提示制度建设需求，标签本身不替代协会适用性判断。','nominations':'联合提名涉及公司数可展示治理参与实践，不等于实际当选或独立提名次数。'}}
 def vote_rows(self,manager=None,opinion=None,limit=50,offset=0,dedupe=False):
  ss=self.latest('votes')
  if not ss:return []
  where=['snapshot=?'];args=[ss['id']]
  if manager:where.append('manager=?');args.append(key(manager))
  if opinion:
   if opinion not in ('agree','against','abstain','unknown','nonvoting'):raise ValueError('投票意见无效')
   where.append('opinion=?');args.append(opinion)
  if dedupe:where.append('duplicate=0')
  return [dict(r)|{'payload':json.loads(r['payload'])} for r in self.cx.execute('SELECT * FROM votes WHERE '+' AND '.join(where)+' ORDER BY row_no LIMIT ? OFFSET ?',args+[min(max(int(limit),1),500),max(int(offset),0)])]
 def product_diff(self,old,new):
  oldss=self.latest('products',old);newss=self.latest('products',new)
  def collect(s):return {r['code']:dict(r)|{'payload':json.loads(r['payload'])} for r in self.cx.execute('SELECT * FROM products WHERE snapshot=?',(s['id'],))}
  a,b=collect(oldss),collect(newss);added=sorted(b.keys()-a.keys());gone=sorted(a.keys()-b.keys());changed=[]
  for code in a.keys()&b.keys():
   fs={f:{'old':a[code][f],'new':b[code][f]} for f in ('status','category','active','scale') if a[code][f]!=b[code][f]}
   # Strategy changes are source-text changes, not an automatic strategy category reassignment.
   sa=a[code]['payload'].get('投资策略','');sb=b[code]['payload'].get('投资策略','')
   if sa!=sb:fs['strategy_text']={'old_length':len(sa),'new_length':len(sb)}
   if fs:changed.append({'code':code,'changes':fs})
  return {'old':oldss,'new':newss,'added_codes':[b[c] for c in added],'not_in_new_snapshot':[a[c] for c in gone],'changed_codes':changed,'note':'未出现在新清单不自动认定为清盘；新增指样本新增编码，不自动等同新成立基金。规模时点不同须保留。'}
 def import_overseas(self,path,asof):
  rows=json.loads(Path(path).read_text(encoding='utf-8'))
  if not isinstance(rows,list):raise ValueError('海外策略JSON须为记录数组')
  with self.cx:
   sid,new=self.snapshot('overseas_products',path,asof,metadata={'scope':'海外产品原文独立保管，不计入国内机构表统计；不自动转换SFDR等标签为中基协类别。'})
   if not new:return {'snapshot':sid,'status':'already_imported'}
   for rn,r in enumerate(rows,1):
    if not all(r.get(x) for x in ('code','manager','name','country','source_url','strategy')):raise ValueError('海外记录需code、manager、name、country、source_url、strategy')
    if r['country']=='CN':raise ValueError('国内产品请走公募Excel导入')
    # Overseas managers are intentionally not inserted into the domestic manager universe.
    self.cx.execute('INSERT INTO products VALUES(?,?,?,?,?,?,?,?,?,?,?)',(sid,rn,key(r['manager']),r['code'],r['name'],r.get('regulatory_label','未分类'),r.get('status','未提供'),r.get('active','未提供'),None,r['country'],j(r)))
   return {'snapshot':sid,'rows':len(rows)}
 def overseas(self,q='',country=None,limit=50):
  ss=self.latest('overseas_products')
  if not ss:return []
  sql='SELECT * FROM products WHERE snapshot=?';args=[ss['id']]
  if country:sql+=' AND country=?';args.append(country)
  if q:sql+=' AND payload LIKE ?';args.append('%'+q+'%')
  return [dict(r)|{'payload':json.loads(r['payload'])} for r in self.cx.execute(sql+' LIMIT ?',args+[min(int(limit),200)])]
 @staticmethod
 def methodology():return {
  'manager_rank':'默认非货币公募规模，同源同期间总规模减货币型；缺失不填0、无名次并列末尾。当前来源年表未标明具体季末，不冒称统一最新季度；支持导入带明确时点的替代规模表。',
  'votes':'默认附件全部年份、保留源记录；仅有明确赞成/反对/弃权的记录计入投票总数。母子议案提示和意见缺失另列。排名采用并列最小名次（1、1、3）。',
  'vote_units':'议案意见记录数为默认；投票产品数加总只代表已知产品参与议案次数，缺失不按1补，不是表决权股数。',
  'vote_duplicates':'完全相同源行保留并标记，支持切换去重核查；不能确定每条记录的底层基金身份时不擅自合并。',
  'products':'默认存续期，按管理人及基金全称合并基金数，同时显示编码数。两类沿用提供方名称/合同关键词来源，不能仅凭标签认定监管合规。',
  'product_scale':'样本已披露编码行规模，亿元；不冒称覆盖全部份额或同业全部ESG资产。缺失份额规模另列，历史终止产品不计入存续数。',
  'policy':'已收录公开政策只表示本库有公开来源，其他机构为尚未核查/未收录，不标作无政策。内部客户草案不计公开政策。',
  'nominations':'第一页公司家数=联合提名涉及上市公司数；非提名事件数、候选人数、当选人数。多家联合每家保留参与关系，行业总数需去重公司清单，不能加总机构参与数当独立事件。',
  'updates':'每次导入按文件哈希保留快照，同一文件重复导入不重复计数；旧时点导入不替换最新时点。来源缺失与零值分别展示。'}

def main():
 ap=argparse.ArgumentParser();ap.add_argument('--db',default=str(DEFAULT_DB));sub=ap.add_subparsers(dest='cmd',required=True)
 for kind in ['aum','master','votes','products','nominations','overseas']:
  p=sub.add_parser('import-'+kind);p.add_argument('file');p.add_argument('--asof',required=True);p.add_argument('--source-name');p.add_argument('--source-url',default='')
 sub.add_parser('sync-policies');sub.add_parser('snapshots')
 p=sub.add_parser('overview');p.add_argument('--search',default='');p.add_argument('--sort',default='nonmoney_aum');p.add_argument('--snapshot');p.add_argument('--dedupe',action='store_true')
 p=sub.add_parser('manager');p.add_argument('name')
 p=sub.add_parser('products');p.add_argument('--manager');p.add_argument('--snapshot');p.add_argument('--status',default='存续期');p.add_argument('--category');p.add_argument('--search')
 p=sub.add_parser('diff');p.add_argument('old');p.add_argument('new')
 a=ap.parse_args();s=MarketStore(a.db)
 try:
  if a.cmd=='sync-policies':r=s.sync_policies()
  elif a.cmd=='snapshots':r=s.list_snapshots()
  elif a.cmd=='overview':r=s.dashboard(a.search,a.snapshot,a.dedupe,a.sort)
  elif a.cmd=='manager':r=s.manager_detail(a.name)
  elif a.cmd=='products':r=s.product_rows(a.manager,a.snapshot,a.status,a.category,q=a.search)
  elif a.cmd=='diff':r=s.product_diff(a.old,a.new)
  elif a.cmd=='import-master':r=s.import_manager_master(a.file,a.asof,a.source_url,a.source_name)
  elif a.cmd=='import-aum':r=s.import_aum(a.file,a.asof,a.source_url,a.source_name)
  elif a.cmd=='import-overseas':r=s.import_overseas(a.file,a.asof)
  else:r=getattr(s,'import_'+a.cmd[7:])(a.file,a.asof,a.source_name)
  print(j(r));return 0
 except (ValueError,KeyError,sqlite3.IntegrityError) as e:print(j({'error':str(e)}),file=sys.stderr);return 2
 finally:s.close()
if __name__=='__main__':sys.exit(main())
