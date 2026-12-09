"""确定性本地查询API。CLI读取JSON请求，只读打开SQLite。"""
import argparse,hashlib,json,math,sqlite3,sys
from collections import Counter,defaultdict
from pathlib import Path
from adapter import ALIASES,METRICS
from store import SQLiteStore

class QueryError(ValueError):
 def __init__(self,message,candidates=None):super().__init__(message);self.candidates=candidates
def metric_id(name):
 if not isinstance(name,str):raise QueryError('指标必须是文本标识')
 if name in ('资本利得贡献','资本利得'):raise QueryError('请选择股票资本利得或债券资本利得，或显式请求两项',['equity_capital_gain_contribution','bond_capital_gain_contribution'])
 if name not in ALIASES:raise QueryError('未知指标：'+str(name))
 return ALIASES[name]
def half_periods(start,end):
 return [f'{y}-{suffix}' for y in range(int(start[:4]),int(end[:4])+1) for suffix in ('06-30','12-31') if start<=f'{y}-{suffix}'<=end]
def shift_period(period,year_on_year=False):
 y=int(period[:4]);m=period[5:]
 return f'{y-1}-{m}' if year_on_year else (f'{y-1}-12-31' if m=='06-30' else f'{y}-06-30')

class Engine:
 def __init__(self,db=None,rules=None,store=None):
  self.store=store if store is not None else SQLiteStore(db)
  self.meta=self.store.metadata()
  self.rules=json.loads(Path(rules or Path(__file__).resolve().parents[1]/'references/rules.json').read_text())
  self.rule_hash=hashlib.sha256(json.dumps(self.rules,sort_keys=True).encode()).hexdigest()
  self.funds={r['code']:dict(r) for r in self.store.funds()};self.periods=sorted(self.meta['periods'])
  if not self.periods or any(p[5:] not in ('06-30','12-31') for p in self.periods):raise QueryError('数据元信息报告期无效')
  self.latest_period=max(self.periods)
  manager_periods=self.meta.get('manager_periods',[])
  self.latest_manager_snapshot=max(manager_periods) if manager_periods else None
  if self.meta.get('latest_contribution_period',self.latest_period)!=self.latest_period:raise QueryError('收益报告期元信息冲突')
  if self.meta.get('latest_manager_snapshot',self.latest_manager_snapshot)!=self.latest_manager_snapshot:raise QueryError('经理快照元信息冲突')
 def close(self):self.store.close()
 def identify(self,term):
  if not isinstance(term,str) or not term.strip():raise QueryError('基金标识必须为非空文本，六位代码请保留前导零')
  term=term.strip()
  if term in self.funds:return [self.funds[term]]
  if len(term)==6 and term.isdigit():matches=[f for k,f in self.funds.items() if k.split('.')[0]==term]
  else:
   matches=[f for f in self.funds.values() if f['name']==term]
   if not matches:matches=[f for f in self.funds.values() if term in f['name']]
  if not matches:raise QueryError('未找到基金：'+term)
  if len(matches)>1:raise QueryError('基金名称或代码有歧义，请选择完整代码',matches)
  return matches
 def _codes(self,q):
  codes=set(self.funds)
  if self.rules['included_codes'] is not None:codes &= set(self.rules['included_codes'])
  if self.rules['included_categories'] is not None:codes={k for k in codes if self.funds[k]['category'] in self.rules['included_categories']}
  if 'funds' in q:
   if not isinstance(q['funds'],list):raise QueryError('funds必须为标识数组')
   requested=set()
   for term in q['funds']:requested.add(self.identify(term)[0]['code'])
   codes &= requested
  if q.get('category') is not None:
   cats=q['category'] if isinstance(q['category'],list) else [q['category']]
   if not set(cats)<=set(f['category'] for f in self.funds.values()):raise QueryError('未知基金分类')
   codes={k for k in codes if self.funds[k]['category'] in cats}
  return sorted(codes)
 def _periods(self,q,history=False):
  if 'periods' in q:
   if not isinstance(q['periods'],list) or not q['periods']:raise QueryError('periods需要非空日期数组')
   ps=sorted(set(q['periods']))
   if not set(ps)<=set(self.periods):raise QueryError('请求报告期不在源数据中',self.periods)
   return ps
  if 'period_range' in q:
   lo,hi=q['period_range']
   if lo>hi:raise QueryError('报告期范围倒置')
   if lo not in self.periods or hi not in self.periods:raise QueryError('范围端点必须为数据中实际报告期',self.periods)
   return half_periods(lo,hi)
  if q.get('period')=='all' or (history and 'period' not in q):return self.periods
  p=q.get('period',self.latest_period)
  if p not in self.periods:raise QueryError('报告期不存在',self.periods)
  return [p]
 def _metrics(self,q):
  ms=q.get('metrics',list(METRICS))
  if isinstance(ms,str):ms=[ms]
  if not isinstance(ms,list) or not ms:raise QueryError('metrics需要非空数组或明确指标文本')
  return list(dict.fromkeys(metric_id(m) for m in ms))
 def _managers(self,code,p):
  r=self.store.manager_snapshot(code,p)
  if r is None:return {'names':[],'status':'record_missing','cell':None,'period':p}
  x=dict(r)
  if x['version']!=self.meta['version']:raise QueryError('经理快照版本与查询元数据不一致')
  return x
 def _manager_matches(self,q,code,p):
  name=q.get('manager')
  if name is None:return True
  if not isinstance(name,str) or not name.strip():raise QueryError('经理姓名必须为非空文本')
  name=name.strip()
  scope=q.get('manager_scope','period')
  if scope not in ('latest','period'):raise QueryError('manager_scope限period/latest/history')
  mp=self.latest_manager_snapshot if scope=='latest' else p
  return self.store.manager_matches(code,mp,name)
 def _load(self,codes,ps,metrics):
  if not codes or not metrics:return []
  # 按code分块，避免SQLite参数限制；只读访问。
  found={}
  for r in self.store.observations(codes,ps,metrics):
   if r['version']!=self.meta['version']:raise QueryError('数据访问层返回了不同版本的观察，拒绝混合')
   if r['status']=='available' and (type(r['value']) not in (int,float) or not math.isfinite(r['value'])):raise QueryError('数据访问层把非有限实数或布尔值标为可用，拒绝计算')
   found[(r['code'],r['period'],r['metric'])]=dict(r)
  rows=[]
  manager_cache={}
  for code in codes:
   for p in ps:
    key=(code,p)
    if key not in manager_cache:manager_cache[key]=self._managers(code,p)
    for m in metrics:
     x=found.get((code,p,m))
     if x is None:x={'code':code,'period':p,'metric':m,'value':None,'raw_value':None,'raw_type':None,'raw_state':'record_missing','status':'record_missing','raw_field':METRICS[m][1],'sheet':METRICS[m][0],'cell':None,'number_format':None,'raw_xml':None,'version':self.meta['version']}
     else:x=x.copy()
     x.update({k:v for k,v in self.funds[code].items() if k!='code'});x['display_percent']=f"{x['value']*100:.2f}%" if x['status']=='available' else None
     x['manager_snapshot']=manager_cache[key];rows.append(x)
     numeric=type(x.get('value')) in (int,float) and math.isfinite(x['value'])
     x['is_true_zero']=x['value']==0 if numeric else None
     x['rounded_display_zero']=f"{x['value']*100:.2f}" in ('0.00','-0.00') if numeric else None
  return rows
 def _filter_keys(self,q,rows):
  bykey=defaultdict(dict)
  for r in rows:bykey[(r['code'],r['period'])][r['metric']]=r
  keep=set();reasons=Counter()
  ops={'>':lambda a,b:a>b,'>=':lambda a,b:a>=b,'<':lambda a,b:a<b,'<=':lambda a,b:a<=b,'==':lambda a,b:a==b,'!=':lambda a,b:a!=b}
  for key,g in bykey.items():
   if not self._manager_matches(q,*key):reasons['manager_condition']+=1;continue
   failed=False
   for cond in q.get('filters',[]):
    left=g[metric_id(cond['metric'])];op=cond['op']
    if op not in ops:raise QueryError('未知筛选操作符')
    if left['status']!='available':reasons['filter_metric_unavailable']+=1;failed=True;break
    if 'other_metric' in cond:
     right=g[metric_id(cond['other_metric'])]
     if right['status']!='available':reasons['filter_metric_unavailable']+=1;failed=True;break
     rv=right['value']
    else:
     rv=cond.get('value')
     if type(rv) not in (int,float) or not math.isfinite(rv):raise QueryError('阈值必须是有限原始比例数值，5%应传0.05')
    lv=left['value']
    if cond.get('absolute',False):lv,rv=abs(lv),abs(rv)
    if not ops[op](lv,rv):reasons['numeric_condition']+=1;failed=True;break
   if not failed:keep.add(key)
  return keep,dict(reasons)
 def validate_request(self,q):
  """在解析候选基金、读取观察和计算前完整检查请求，空池也不能掩盖错误。"""
  if not isinstance(q,dict) or any(not isinstance(k,str) for k in q):raise QueryError('请求必须为文本键JSON对象')
  allowed={'action','term','funds','category','period','periods','period_range','metrics','manager','manager_scope','filters','sort_metric','order','top_n','change','scope'}
  if set(q)-allowed:raise QueryError('不支持的请求字段：'+','.join(sorted(set(q)-allowed)))
  if q.get('action','history') not in ('metadata','identify','history','compare','rank','screen','managers','manager_funds','statistics','changes'):raise QueryError('未知action')
  if sum(k in q for k in ('period','periods','period_range'))>1:raise QueryError('period、periods、period_range只能给一项')
  for key in ('periods','period_range'):
   if key in q and (not isinstance(q[key],list) or not q[key] or not all(isinstance(p,str) for p in q[key])):raise QueryError(key+'需要日期文本数组')
  if 'period_range' in q and len(q['period_range'])!=2:raise QueryError('period_range必须为起止两期')
  if 'period' in q and not isinstance(q['period'],str):raise QueryError('period需日期文本或all')
  if 'manager' in q and q['manager'] is not None and (not isinstance(q['manager'],str) or not q['manager'].strip()):raise QueryError('经理姓名必须为非空文本')
  if q.get('manager_scope','period') not in ('period','latest','history'):raise QueryError('manager_scope限period/latest/history')
  if q.get('manager_scope')=='latest' and self.latest_manager_snapshot is None:raise QueryError('可信元信息中没有经理快照日期')
  if 'scope' in q and q['scope']!='universe':raise QueryError('scope仅支持显式universe')
  if 'funds' in q and (not isinstance(q['funds'],list) or any(not isinstance(x,str) or not x.strip() for x in q['funds'])):raise QueryError('funds需基金标识文本数组')
  if 'category' in q and q['category'] is not None:
   cs=q['category'] if isinstance(q['category'],list) else [q['category']]
   if any(not isinstance(x,str) or x not in {f['category'] for f in self.funds.values()} for x in cs):raise QueryError('未知基金分类')
  self._metrics(q)
  if 'sort_metric' in q:metric_id(q['sort_metric'])
  if q.get('order','desc') not in ('desc','asc','abs_desc','abs_asc'):raise QueryError('未知排序方向')
  n=q.get('top_n',self.rules['default_top_n'])
  if type(n) is not int or not 1<=n<=self.rules['max_top_n']:raise QueryError('Top N超出配置范围')
  if q.get('change','half_year') not in ('half_year','year_on_year'):raise QueryError('change仅支持half_year/year_on_year')
  if not isinstance(q.get('filters',[]),list):raise QueryError('filters必须为条件数组')
  for condition in q.get('filters',[]):
   if not isinstance(condition,dict) or set(condition)-{'metric','op','value','other_metric','absolute'}:raise QueryError('筛选条件字段错误')
   if not all(k in condition for k in ('metric','op')) or sum(k in condition for k in ('value','other_metric'))!=1:raise QueryError('筛选需metric、op及value或other_metric其中一项')
   metric_id(condition['metric'])
   if condition['op'] not in ('>','>=','<','<=','==','!='):raise QueryError('未知筛选操作符')
   if 'other_metric' in condition:metric_id(condition['other_metric'])
   else:
    v=condition['value']
    try:valid=type(v) in (int,float) and math.isfinite(v)
    except OverflowError:valid=False
    if not valid:raise QueryError('阈值必须是有限原始比例数值，5%应传0.05')
   if 'absolute' in condition and type(condition['absolute']) is not bool:raise QueryError('absolute需布尔值')
 def run(self,q):
  self.validate_request(q)
  action=q.get('action','history');base={'data_version':self.meta['version'],'source_file':self.meta.get('source_file'),'rules_version':self.rules['rules_version'],'rules_hash':self.rule_hash,'prototype_version':'0.2.1','request':q,'warnings':['经理为报告期末快照；缺乏唯一经理ID，同名身份无法区分；历史贡献不直接归属于期末经理个人。','贡献分母为平均规模；股债贡献之和不等于基金总收益；不作跨期加总。']}
  base['result_ref']=hashlib.sha256(json.dumps({'q':q,'version':self.meta['version'],'rules':self.rule_hash},sort_keys=True,ensure_ascii=False).encode()).hexdigest()
  if action=='metadata':return base|{'latest_contribution_period':self.latest_period,'latest_manager_snapshot':self.latest_manager_snapshot,'manager_periods':self.meta.get('manager_periods',[]),'periods':self.periods,'metrics':METRICS,'fund_count':len(self._codes({})),'categories':sorted(set(f['category'] for f in self.funds.values()))}
  if action=='identify':return base|{'records':self.identify(q.get('term'))}
  if action in ('history','compare','statistics','changes','managers') and not q.get('funds') and not q.get('manager') and q.get('scope')!='universe':raise QueryError('请指定基金或经理；全样本历史需显式scope=universe，不默认返回数据库')
  ps=self._periods(q,history=action in ('history','statistics','changes'));ms=self._metrics(q)
  if action in ('rank','screen') and len(ps)!=1:raise QueryError('排名与筛选需指定单个报告期')
  codes=self._codes(q)
  if action in ('managers','manager_funds'):
   if action=='manager_funds' and not q.get('manager'):raise QueryError('manager_funds需要精确经理姓名')
   manager_scope=q.get('manager_scope','period' if any(k in q for k in ('period','periods','period_range')) else 'latest')
   if manager_scope=='latest':
    if self.latest_manager_snapshot is None:raise QueryError('可信元信息中没有经理快照日期')
    if any(k in q for k in ('period','periods','period_range')) and ps!=[self.latest_manager_snapshot]:raise QueryError('latest经理快照与指定报告期冲突')
    ps=[self.latest_manager_snapshot]
   if manager_scope=='history' and not any(k in q for k in ('period','periods','period_range')):ps=self.meta.get('manager_periods',[])
   records=[]
   for code in codes:
    for p in ps:
     # 历史快照关联仅返回该期实际姓名匹配，不能把全部历史贴给经理。
     test=q|{'manager_scope':'period'}
     if self._manager_matches(test,code,p):records.append(self.funds[code]|{'period':p,'manager_snapshot':self._managers(code,p),'data_version':self.meta['version']})
   return base|{'records':records,'actual_result_count':len(records),'scope':'report_end_snapshot'}
  if action not in ('history','compare','rank','screen','statistics','changes'):raise QueryError('未知action')
  if q.get('manager') and q.get('manager_scope','period')!='period' and not(q.get('manager_scope')=='latest' and ps==[self.latest_manager_snapshot]):raise QueryError('贡献查询按同报告期经理快照匹配；跨期研究最新或历史关联基金，请先查询经理基金名单，再显式按代码研究')
  needed=list(ms)
  rankmetric=metric_id(q.get('sort_metric',ms[0]))
  if action in ('rank','screen'):needed=list(dict.fromkeys(needed+[rankmetric]))
  for cond in q.get('filters',[]):
   for name in [cond['metric']]+([cond['other_metric']] if 'other_metric' in cond else []):
    m=metric_id(name)
    if m not in needed:needed.append(m)
  rows=self._load(codes,ps,needed);keep,reasons=self._filter_keys(q,rows)
  if action in ('statistics','changes'):
   from analysis import summarize,changes
   selected=[r for r in rows if (r['code'],r['period']) in keep and r['metric'] in ms]
   if action=='statistics':results=summarize(selected,ps)
   else:results=changes(selected,ps,q.get('change','half_year'),lambda cs,pp,mm:self._load(cs,pp,mm),self.periods)
   return base|{'records':results,'actual_result_count':len(results),'filters_excluded_fund_periods':reasons,'units':'原始比例；贡献差值另给百分点','formulas':{'mean':'sum(x)/n，非年化','sample_std':'sqrt(sum((x-mean)^2)/(n-1)), n>=2；贡献标准差','positive_ratio':'positive_count/n','change_pp':'100*(current-prior)','continuity':'按实际相邻半年度；不可用或缺期打断'}}
  rows=[r for r in rows if (r['code'],r['period']) in keep]
  if action in ('rank','screen'):
   if len(ps)!=1:raise QueryError('排名与筛选需指定单个报告期')
   eligible=[r for r in rows if r['metric']==rankmetric and r['status']=='available'];unavailable=Counter(r['status'] for r in rows if r['metric']==rankmetric and r['status']!='available')
   order=q.get('order','desc')
   if order not in ('desc','asc','abs_desc','abs_asc'):raise QueryError('未知排序方向')
   sign=1 if order in ('asc','abs_asc') else -1
   score=lambda r:abs(r['value']) if order.startswith('abs_') else r['value']
   eligible.sort(key=lambda r:(sign*score(r),r['code']));n=q.get('top_n',self.rules['default_top_n'])
   if type(n) is not int or n<1 or n>self.rules['max_top_n']:raise QueryError('Top N超出配置范围')
   counts=Counter(score(r) for r in eligible);score_rank={};selected=eligible[:n]
   for pos,r in enumerate(eligible,1):score_rank.setdefault(score(r),pos)
   records=[]
   for pos,r in enumerate(selected,1):
    cellrows=[v for v in rows if v['code']==r['code'] and v['metric'] in ms]
    evidence=[v for v in rows if v['code']==r['code'] and v['metric'] not in ms]
    records.append({'position':pos,'competition_rank':score_rank[score(r)],'tie_count':counts[score(r)],'code':r['code'],'name':r['name'],'category':r['category'],'period':r['period'],'sort_metric':rankmetric,'sort_value':r['value'],'sort_observation':r,'evidence_observations':evidence,'observations':cellrows})
   from analysis import research_evidence
   evidence_rows=[o for r in records for o in r['observations']]
   return base|{'research_summary':research_evidence(evidence_rows,ps),'records':records,'effective_candidate_count':len(eligible),'actual_result_count':len(records),'base_fund_count':len(codes),'excluded':{'filter_conditions_fund_periods':reasons,'sort_metric_states':dict(unavailable)},'sort_rule':{'order':order,'metric':rankmetric,'secondary':'完整代码升序','ties':'精确原值／绝对值比较；competition_rank并列；按position截取Top N','precision':'原始浮点精度，不按展示百分比排序'}}
  output=[r for r in rows if r['metric'] in ms]
  output.sort(key=lambda r:(r['code'],r['period'],ms.index(r['metric'])))
  from analysis import research_evidence
  return base|{'research_summary':research_evidence(output,ps),'records':output,'actual_result_count':len(output),'available_observation_count':sum(r['status']=='available' for r in output),'filters_excluded_fund_periods':reasons,'filter_evidence':[r for r in rows if r['metric'] not in ms],'scope':'fund_period_metric'}

def main():
 p=argparse.ArgumentParser();p.add_argument('--db',required=True);p.add_argument('--rules');g=p.add_mutually_exclusive_group(required=True);g.add_argument('--request');g.add_argument('--request-file');p.add_argument('--output');a=p.parse_args();e=None
 try:
  q=json.loads(a.request or Path(a.request_file).read_text());e=Engine(a.db,a.rules);result=e.run(q);s=json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False)
  if a.output:
   with Path(a.output).open('x',encoding='utf8') as fp:fp.write(s)
  else:print(s)
 except (QueryError,ValueError,KeyError,TypeError,OSError) as exc:
  print(json.dumps({'error':str(exc),'candidates':getattr(exc,'candidates',None)},ensure_ascii=False));sys.exit(2)
 finally:
  if e:e.close()
if __name__=='__main__':main()
