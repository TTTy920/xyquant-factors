"""只对已计算的贡献做描述统计，不做归因重算或跨期收益链接。"""
from collections import defaultdict
import math,statistics
from query import half_periods,shift_period

def describe(values,display_scale=100):
 """只用有限原始数值；零的定义不取决于百分比展示舍入。"""
 v=list(values)
 if any(type(x) not in (int,float) or not math.isfinite(x) for x in v):raise ValueError('研究统计只接受有效有限原始数值，不接受布尔或缺失')
 n=len(v)
 return {'valid_n':n,'mean':statistics.mean(v) if n else None,'sample_std':statistics.stdev(v) if n>=2 else None,'min':min(v) if n else None,'max':max(v) if n else None,'positive_count':sum(x>0 for x in v),'negative_count':sum(x<0 for x in v),'zero_count':sum(x==0 for x in v),'rounded_zero_nonzero_count':sum(x!=0 and f'{x*display_scale:.2f}' in ('0.00','-0.00') for x in v)}

def sign_transition(prior,current):
 if prior>0 and current<0:return 'positive_to_negative'
 if prior<0 and current>0:return 'negative_to_positive'
 if prior==0 or current==0:return 'involves_true_zero'
 return 'same_sign'

def evidence_ref(row):
 if row is None:return None
 return {k:row.get(k) for k in ('code','name','period','metric','value','status','raw_type','sheet','cell','version')}

def research_evidence(rows,requested_periods=None):
 """对本次返回观察计算研究证据；不把TopN摘要冒充全候选池统计。"""
 groups=defaultdict(dict);period_groups=defaultdict(dict)
 for r in rows:
  groups[(r['code'],r['metric'])][r['period']]=r
  period_groups[(r['period'],r['metric'])][r['code']]=r
 histories=[]
 for (code,m),g in groups.items():
  periods=sorted(set(requested_periods or g));valid=[r for r in g.values() if r['status']=='available'];summary=describe(r['value'] for r in valid)
  first,last=g.get(periods[0]),g.get(periods[-1]);paired=len(periods)>1 and first is not None and last is not None and first['status']==last['status']=='available'
  histories.append({'code':code,'metric':m,**summary,'requested_n':len(periods),'first_period':periods[0],'last_period':periods[-1],'endpoint_pair_available':paired,'endpoint_delta_percentage_points':100*(last['value']-first['value']) if paired else None,'endpoint_sign_transition':sign_transition(first['value'],last['value']) if paired else None,'max_observations':[evidence_ref(r) for r in valid if r['value']==summary['max']],'min_observations':[evidence_ref(r) for r in valid if r['value']==summary['min']],'latest_observation':evidence_ref(last),'above_100_percent_observations':[evidence_ref(r) for r in valid if abs(r['value'])>1]})
 periods=sorted(set(requested_periods or {p for p,m in period_groups}));cross=[]
 for m in sorted({m for p,m in period_groups}):
  for prior,current in zip(periods,periods[1:]):
   a=period_groups.get((prior,m),{});b=period_groups.get((current,m),{});av={c:r for c,r in a.items() if r['status']=='available'};bv={c:r for c,r in b.items() if r['status']=='available'};common=sorted(set(av)&set(bv));pairs=[]
   for c in common:
    pairs.append({'code':c,'prior':evidence_ref(av[c]),'current':evidence_ref(bv[c]),'delta_percentage_points':100*(bv[c]['value']-av[c]['value']),'sign_transition':sign_transition(av[c]['value'],bv[c]['value'])})
   cross.append({'metric':m,'prior_period':prior,'period':current,'prior_valid_n':len(av),'current_valid_n':len(bv),'common_valid_n':len(common),'prior_only_codes':sorted(set(av)-set(bv)),'current_only_codes':sorted(set(bv)-set(av)),'fixed_sample_codes':common,'prior_all_valid':describe(r['value'] for r in av.values()),'current_all_valid':describe(r['value'] for r in bv.values()),'fixed_prior':describe(av[c]['value'] for c in common),'fixed_current':describe(bv[c]['value'] for c in common),'paired_delta_percentage_points':describe((p['delta_percentage_points'] for p in pairs),display_scale=1),'positive_to_negative_count':sum(p['sign_transition']=='positive_to_negative' for p in pairs),'negative_to_positive_count':sum(p['sign_transition']=='negative_to_positive' for p in pairs),'pairs':pairs,'comparison_basis':'同一批基金的变化仅依据两期均可用的固定交集；各期有效池摘要分列'})
 samples=[]
 for (p,m),g in sorted(period_groups.items()):
  valid=[r for r in g.values() if r['status']=='available'];stat=describe(r['value'] for r in valid)
  samples.append({'period':p,'metric':m,**stat,'available_codes':sorted(r['code'] for r in valid),'max_observations':[evidence_ref(r) for r in valid if r['value']==stat['max']],'min_observations':[evidence_ref(r) for r in valid if r['value']==stat['min']]})
 return {'scope':'本次返回的基金—报告期—指标观察；排名结果仅为已返回名单，不代表完整候选池','fund_histories':histories,'period_samples':samples,'period_comparisons':cross,'formulas':{'mean':'sum(x)/n','sample_std':'样本标准差ddof=1，n>=2；贡献离散程度，不是基金净值波动率或风险贡献','delta_percentage_points':'100*(current-prior)，两期均可用','sign_counts':'按未舍入原值严格>0、<0、==0判定'}}

def summarize(rows,periods):
 groups=defaultdict(dict)
 for r in rows:groups[(r['code'],r['metric'])][r['period']]=r
 output=[]
 expected=half_periods(min(periods),max(periods)) if periods else []
 for (code,m),g in groups.items():
  valid=[r for r in g.values() if r['status']=='available'];v=[r['value'] for r in valid];streak=best=0
  for p in expected:
   r=g.get(p)
   if r and r['status']=='available' and r['value']>0:streak+=1;best=max(best,streak)
   else:streak=0
  output.append({'code':code,'metric':m,**describe(v),'requested_n':len(periods),'calendar_span_n':len(expected),'positive_ratio':sum(x>0 for x in v)/len(v) if v else None,'max_positive_streak':best,'trailing_positive_streak':streak,'unavailable_periods':[p for p in expected if p not in g or g[p]['status']!='available'],'observations':list(g.values()),'unit':'原始比例；半年度平均贡献非年化，贡献标准差非基金波动率'})
 return output

def changes(rows,periods,mode,load,available_periods):
 if mode not in ('half_year','year_on_year'):raise ValueError('change仅支持half_year/year_on_year')
 output=[]
 for current in rows:
  prior=shift_period(current['period'],mode=='year_on_year');old=load([current['code']],[prior],[current['metric']])[0] if prior in available_periods else None
  available=current['status']=='available' and old is not None and old['status']=='available'
  output.append({'code':current['code'],'period':current['period'],'prior_period':prior,'metric':current['metric'],'change':mode,'status':'available' if available else 'unavailable_pair','valid_n':2 if available else int(current['status']=='available')+int(old is not None and old['status']=='available'),'delta_raw':current['value']-old['value'] if available else None,'delta_percentage_points':100*(current['value']-old['value']) if available else None,'sign_transition':sign_transition(old['value'],current['value']) if available else None,'current':current,'prior':old,'unit':'百分点；不是增长率'})
 return output
