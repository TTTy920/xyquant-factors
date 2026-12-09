"""静态、自包含HTML研究输出；只使用查询JSON，不访问数据库或网络。"""
import html,json,math
from collections import OrderedDict
from pathlib import Path
from export import flatten,table_rows,METRIC_LABELS
from xlsx_export import LABELS
from query import half_periods
from analysis import research_evidence
E=lambda x:html.escape(str(x if x is not None else ''),quote=True)
STATES={'available':'可用','pre_inception':'成立前，不参与研究','missing_dash':'缺失（短横线）','unavailable_false':'不可用（FALSE）','record_missing':'无观察记录','unavailable':'不可用'}
def pct(x):return f'{x*100:.6g}%' if x!=0 and abs(x)<.0001 else f'{x*100:.4f}%' if x!=0 and abs(x)<.01 else f'{x*100:.2f}%'
def period_label(p):return p[:4]+('年上半年' if p.endswith('06-30') else '年下半年')
def attrs(point):
 return ' '.join(f'data-{k.replace("_","-")}="{E(json.dumps(point[k],ensure_ascii=False) if k in ("value","names") else point[k])}"' for k in ('source_index','code','period','metric','value','names') if k in point)
def value_chart(metric,rows,trend):
 points=[];parts=[];width=620;left,right,top,bottom=110,590,45,260
 codes=list(dict.fromkeys(r['code'] for _,r in rows))[:12];rs=[(i,r) for i,r in rows if r['code'] in codes]
 good=[r['value'] for _,r in rs if r.get('status')=='available']
 if not good:return None
 low=min(0,min(good));high=max(0,max(good));span=high-low or .01;low-=span*.08;high+=span*.08
 y=lambda v:bottom-(v-low)/(high-low)*(bottom-top)
 parts.append(f'<svg viewBox="0 0 {width} 340" role="img" aria-label="{E(METRIC_LABELS.get(metric,metric))}">')
 for i in range(5):
  v=low+(high-low)*i/4;yy=y(v);parts.append(f'<line x1="{left}" x2="{right}" y1="{yy:.5f}" y2="{yy:.5f}" stroke="#e0e5ea"/><text x="{left-8}" y="{yy+4:.5f}" text-anchor="end" font-size="11" fill="#627583">{E(pct(v))}</text>')
 colors=['#304f68','#b06b43','#42816b','#825da3','#a34155','#59798b']
 if trend:
  dates=half_periods(min(r['period'] for _,r in rs),max(r['period'] for _,r in rs));x=lambda p:left+(right-left)*(dates.index(p)/(len(dates)-1) if len(dates)>1 else .5)
  for j,(code,series_metric) in enumerate(dict.fromkeys((r['code'],r['metric']) for _,r in rs)):
   by={r['period']:(i,r) for i,r in rs if r['code']==code and r['metric']==series_metric};previous=None
   for p in dates:
    pair=by.get(p);value=pair[1]['value'] if pair and pair[1].get('status')=='available' else None
    point={'source_index':pair[0] if pair else None,'code':code,'period':p,'metric':series_metric,'value':value};points.append(point)
    if value is None:previous=None;continue
    xx,yy=x(p),y(value)
    if previous:parts.append(f'<line x1="{previous[0]:.5f}" y1="{previous[1]:.5f}" x2="{xx:.5f}" y2="{yy:.5f}" stroke="{colors[j%6]}" stroke-width="2"/>')
    parts.append(f'<circle {attrs(point)} cx="{xx:.5f}" cy="{yy:.5f}" r="3.5" fill="{colors[j%6]}"><title>{E(code)} {E(p)}：{E(METRIC_LABELS.get(series_metric,series_metric))} {E(pct(value))}</title></circle>');previous=(xx,yy)
  for p in dates:parts.append(f'<text x="{x(p):.4f}" y="282" font-size="9" text-anchor="middle">{E(p[2:])}</text>')
  if metric=='joint_equity_bond':
   parts.append(f'<text x="{left}" y="320" font-size="11" fill="{colors[0]}">股票投资贡献</text><text x="{left+180}" y="320" font-size="11" fill="{colors[1]}">债券投资贡献</text>')
  else:
   legend=codes[0] if len(codes)==1 else '多基金趋势：代码及数值见点位提示与下方表格'
   parts.append(f'<text x="{left}" y="320" font-size="11" fill="#627583">{E(legend)}</text>')
 else:
  points=[{'source_index':i,'code':r['code'],'period':r['period'],'metric':metric,'value':r['value'] if r.get('status')=='available' else None} for i,r in rs]
  step=(right-left)/max(len(points),1)
  for k,p in enumerate(points):
   xx=left+(k+.5)*step;v=p['value']
   if v is not None:
    yy=y(v);zero=y(0);color='#805752' if v<0 else '#304f68';parts.append(f'<rect {attrs(p)} x="{xx-step*.3:.5f}" y="{min(yy,zero):.5f}" width="{step*.6:.5f}" height="{max(abs(yy-zero),.3):.5f}" fill="{color}"><title>{E(p["code"])} {E(p["period"])}：{E(pct(v))}</title></rect>')
   else:parts.append(f'<text x="{xx:.3f}" y="{y(0)-8:.3f}" font-size="10" text-anchor="middle">缺失</text>')
   parts.append(f'<text x="{xx:.4f}" y="282" font-size="9" text-anchor="middle" transform="rotate(-35 {xx:.4f} 282)">{E(p["code"])}</text>')
 parts.append('</svg>');return {'kind':'trend' if trend else 'comparison','metric':metric,'points':points,'svg':''.join(parts),'selection':('股债贡献分别展示、不加总；不可用期断线。' if metric=='joint_equity_bond' else '按实际半年度展示，不可用期断线。' if trend and len(codes)==1 else '按查询列表前12个基金，未重新筛选；表格保留全部结果')}
def snapshot_chart(rows):
 selected=[];codes=list(dict.fromkeys(r['code'] for _,r in rows))[:12];dates=sorted({r['period'] for _,r in rows})
 if not codes or not dates:return None
 h=90+len(codes)*35;parts=[f'<svg viewBox="0 0 800 {h}" role="img" aria-label="期末经理关联快照">']
 for j,code in enumerate(codes):parts.append(f'<text x="10" y="{47+j*35}" font-size="12">{E(code)}</text>')
 for i,p in enumerate(dates):
  xx=170+(600*i/(len(dates)-1) if len(dates)>1 else 300);parts.append(f'<text x="{xx:.3f}" y="20" font-size="10" text-anchor="middle">{E(p[2:])}</text>')
 for i,r in rows:
  if r['code'] not in codes:continue
  snap=r.get('manager_snapshot',{});point={'source_index':i,'code':r['code'],'period':r['period'],'names':snap.get('names',[]),'status':snap.get('status')};selected.append(point)
  xx=170+(600*dates.index(r['period'])/(len(dates)-1) if len(dates)>1 else 300);yy=43+codes.index(r['code'])*35
  parts.append(f'<circle {attrs(point)} cx="{xx:.5f}" cy="{yy}" r="6" fill="{"#304f68" if snap.get("status")=="available" else "#c6cdd3"}"><title>{E(r["code"])} {E(r["period"])}：{E("、".join(point["names"]) or "经理信息不可用")}</title></circle>')
 parts.append('</svg>');return {'kind':'manager_snapshots','points':selected,'svg':''.join(parts),'selection':'按返回名单前12个基金展示，点表示期末关联而非任职区间；表格保留全部结果'}
def render_report(result):
 if 'error' in result or not isinstance(result.get('records'),list) or not all(k in result for k in ('data_version','request','result_ref')):raise ValueError('HTML需要成功的结构化研究查询结果，不能把错误当零结果')
 rows=flatten(result);observed=[(i,r) for i,r in enumerate(rows) if 'metric' in r and 'value' in r];q=result['request'];action=q.get('action','history');codes=list(dict.fromkeys(r['code'] for r in rows if 'code' in r));periods=sorted({r['period'] for r in rows if 'period' in r})
 kind='manager' if q.get('manager') or action in ('manager_funds','managers') else 'ranking' if action in ('rank','screen') else 'history' if len(codes)==1 else 'comparison'
 title={'manager':'基金经理关联产品研究','ranking':'基金筛选与收益贡献排名','history':'单基金历史收益贡献研究','comparison':'多基金收益来源比较'}[kind]
 subject=q.get('manager') or '、'.join((r.get('name') or r.get('code','')) for r in result['records'][:1]) if len(codes)==1 else q.get('manager') or f'本次返回基金名单（{len(codes)}个代码）'
 evidence=result.get('research_summary') or research_evidence([r for _,r in observed])
 charts=[]
 metrics=list(dict.fromkeys(r['metric'] for _,r in observed))
 parents=['equity_investment_contribution','bond_investment_contribution']
 joint=kind=='history' and len(periods)>1 and all(m in metrics for m in parents)
 if joint:
  chart=value_chart('joint_equity_bond',[(i,r) for i,r in observed if r['metric'] in parents],True)
  if chart:charts.append(chart)
 for m in metrics:
  if joint and m in parents:continue
  group=[(i,r) for i,r in observed if r['metric']==m];chart=value_chart(m,group,len({r['period'] for _,r in group})>1)
  if chart:charts.append(chart)
 if kind=='manager' and not observed:
  chart=snapshot_chart(list(enumerate(rows)))
  if chart:charts.append(chart)
 findings=[]
 if action in ('rank','screen') and result['records']:
  r=result['records'][0];rank=r.get('competition_rank');tie=r.get('tie_count',1)
  rank_text=f'实际排名第{rank}名'+(f'（并列{tie}只）' if tie>1 else '') if rank is not None else '实际排名未提供'
  findings.append(f'展示首行为{r.get("name",r["code"])}（{r["code"]}），{rank_text}；排序指标{METRIC_LABELS.get(r["sort_metric"],r["sort_metric"])}，贡献{pct(r["sort_value"])}。展示序号不替代实际并列名次。')
 elif kind=='history' and observed:
  focus=[m for m in parents if m in metrics] or metrics[:2]
  for h in evidence['fund_histories']:
   if h['metric'] not in focus or h['valid_n']==0:continue
   m=METRIC_LABELS.get(h['metric'],h['metric']);mx=h['max_observations'][0];mn=h['min_observations'][0]
   line=f"{m}：{h['valid_n']}个有效半年度，平均贡献{pct(h['mean'])}；正贡献{h['positive_count']}期、负贡献{h['negative_count']}期、原始零{h['zero_count']}期。最高为{period_label(mx['period'])}的{pct(h['max'])}，最低为{period_label(mn['period'])}的{pct(h['min'])}。"
   if h['sample_std'] is not None:line+=f"贡献样本标准差为{pct(h['sample_std'])}。"
   findings.append(line)
  last_period=max(periods)
  for comp in evidence['period_comparisons']:
   if comp['metric'] not in focus or comp['period']!=last_period or comp['common_valid_n']==0:continue
   pair=comp['pairs'][0];transition={'positive_to_negative':'，由正转负','negative_to_positive':'，由负转正'}.get(pair['sign_transition'],'')
   findings.append(f"{METRIC_LABELS.get(comp['metric'],comp['metric'])}：{period_label(comp['prior_period'])}至{period_label(comp['period'])}变化{pair['delta_percentage_points']:+.4f}个百分点{transition}；两期数据均有效。")
 elif observed:
  for stat in evidence['period_samples']:
   if not stat['max_observations']:continue
   r=stat['max_observations'][0];findings.append(f"{period_label(stat['period'])}的{METRIC_LABELS.get(stat['metric'],stat['metric'])}：本次返回范围内最高观察为{r.get('name',r['code'])}（{r['code']}）{pct(stat['max'])}，有效样本{stat['valid_n']}。")
 elif kind=='manager':findings.append('本次结果为姓名精确匹配的报告期末关联快照，图中各点不代表精确任职区间；未附收益贡献观察时，不补算收益或个人业绩。')
 if not rows:findings.append('本次合法查询没有符合条件的记录；不是将缺失数据当作0，也不代表基金无收益。')
 if observed and any(r.get('status')!='available' for _,r in observed):findings.append('结果保留不可用观察的原值和状态；图表对应位置留空或断线，真实数值0正常展示。')
 scope='、'.join(period_label(p) for p in periods) if len(periods)<=2 else period_label(periods[0])+'至'+period_label(periods[-1])
 if kind=='manager' and not observed:scope=('、'.join(periods) if len(periods)<=2 else periods[0]+'至'+periods[-1])+'（期末快照）'
 kpis=[('研究对象',subject or '本次查询范围'),('报告期',scope or '无符合条件记录')]
 if action in ('rank','screen'):kpis.extend([('展示基金数',len(result['records'])),('有效候选',result['effective_candidate_count'])])
 elif kind=='history':kpis.extend([('覆盖报告期',len(periods)),('可用贡献观察',sum(r.get('status')=='available' for _,r in observed))])
 elif kind=='manager':kpis.append(('关联记录',result.get('actual_result_count',len(result['records']))))
 else:kpis.extend([('比较基金数',len(codes)),('贡献观察',len(observed))])
 eyebrow='合成示例 · 非真实基金数据' if result.get('test_only') else '固收+基金 · 机构研究'
 parts=['<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'none\'; style-src \'unsafe-inline\'; connect-src \'none\'; img-src data:; base-uri \'none\'; form-action \'none\'">',f'<title>{E(title)}</title><style>{(Path(__file__).resolve().parents[1]/"references/research_style.css").read_text()}</style></head><body><main><header><p class="eyebrow">{E(eyebrow)}</p>',f'<h1>{E(title)}</h1><p>{E(subject)}</p><p class="subtle">{E(scope)} · 既有收益贡献研究 · 本地查询快照</p></header><section class="kpis">']
 parts.extend(f'<div class="kpi"><span class="label">{E(k)}</span><span class="number">{E(v)}</span></div>' for k,v in kpis);parts.append('</section><section class="panel"><h2>主要研究发现</h2><ul class="points">');parts.extend(f'<li>{E(x)}</li>' for x in findings);parts.append('</ul>')
 criteria=[]
 if q.get('category'):criteria.append('原分类：'+str(q['category']))
 for condition in q.get('filters',[]):
  left=METRIC_LABELS.get(condition['metric'],condition['metric']);right=METRIC_LABELS.get(condition['other_metric'],condition['other_metric']) if 'other_metric' in condition else pct(condition['value']);criteria.append(left+condition['op']+right)
 if 'sort_rule' in result:criteria.append('排序：'+METRIC_LABELS.get(result['sort_rule']['metric'],result['sort_rule']['metric'])+' / '+result['sort_rule']['order'])
 if criteria:parts.append('<p class="subtle">本次口径：'+E('；'.join(criteria))+'</p>')
 chart_note='各点表示该期末的经理关联，不代表精确任职区间或收益贡献。' if kind=='manager' and not observed else '贡献以原比例的百分比展示，不将父子项堆叠或直接加总。'
 parts.append('</section><section class="panel"><h2>核心图表</h2><p class="subtle">'+E(chart_note)+'</p><div class="charts">')
 for c in charts:parts.append(f'<figure><h3>{E(('股债贡献联合趋势' if c.get('metric')=='joint_equity_bond' else METRIC_LABELS.get(c.get('metric'),'经理期末关联')))}</h3>{c["svg"]}<figcaption>{E(c["selection"])}</figcaption></figure>')
 if not charts:parts.append('<p class="subtle">本次结果没有可绘制的贡献或经理关联记录，保留数据表。</p>')
 parts.append('</div></section><section class="panel"><h2>研究数据表</h2><div class="table-wrap"><table>')
 if observed:
  ranked=action in ('rank','screen');ranking={(r['code'],r['period']):r for r in result['records']} if ranked else {}
  prefix=['实际排名','展示顺序','基金','代码','报告期末','排序值'] if ranked else ['基金','代码','报告期末']
  parts.append('<thead><tr>'+''.join(f'<th>{E(h)}</th>' for h in prefix+[METRIC_LABELS.get(m,m) for m in metrics]+['期末经理'])+'</tr></thead><tbody>');groups=OrderedDict()
  for i,r in observed:groups.setdefault((r['code'],r['period']),[]).append((i,r))
  for key,group in groups.items():
   r=group[0][1];by={x['metric']:(i,x) for i,x in group};parts.append('<tr>')
   if ranked:parts.append(f'<td>{E(ranking[key].get("competition_rank"))}'+('（并列）' if ranking[key].get('tie_count',1)>1 else '')+f'</td><td>{E(ranking[key]["position"])}</td>')
   parts.append(f'<td>{E(r.get("name"))}</td><td>{E(key[0])}</td><td>{E(key[1])}</td>')
   if ranked:parts.append(f'<td>{E(METRIC_LABELS.get(ranking[key]["sort_metric"],ranking[key]["sort_metric"]))}：{E(pct(ranking[key]["sort_value"]))}</td>')
   for m in metrics:
    pair=by.get(m)
    if pair:
     i,x=pair;v=x['value'] if x.get('status')=='available' else None;point={'source_index':i,'code':key[0],'period':key[1],'metric':m,'value':v};text=pct(v) if v is not None else STATES.get(x.get('status'),'不可用');parts.append(f'<td class="num" {attrs(point)}>{E(text)}</td>')
    else:parts.append('<td class="unavailable">未请求</td>')
   parts.append(f'<td>{E(r.get("manager_names") or "经理信息不可用")}</td></tr>')
 else:
  parts.append('<thead><tr>'+''.join('<th>'+x+'</th>' for x in ['基金代码','基金简称','快照日期','经理名单','经理状态','原始位置'])+'</tr></thead><tbody>')
  for r in rows:parts.append('<tr>'+''.join(f'<td>{E(v)}</td>' for v in [r.get('code'),r.get('name'),r.get('period'),r.get('manager_names') or '经理信息不可用',STATES.get(r.get('manager_status'),r.get('manager_status')),str(r.get('manager_sheet') or '')+'!'+str(r.get('manager_cell') or '')])+'</tr>')
 parts.append('</tbody></table></div></section><section class="panel"><h2>研究范围与口径</h2><p>当前样本保留原始四类分类及完整份额代码，不称经过严格筛选的固收+基金池。06-30为上半年，12-31为下半年。</p><p>收益贡献分母为基金平均规模，可转债归入债券端；股票与债券贡献之和不等于基金总收益率。保留原值与真实0；成立前排除研究计算。贡献及其历史离散程度不等同基金总收益率、基金净值波动率、配置权重或风险贡献；不跨期加总、合并份额或评价经理能力。</p><p>经理是报告期末快照，不是实时在管信息；缺乏唯一经理ID与精确任期，不将整期或全部历史贡献归给期末个人。</p>')
 parts.append(f'<p>来源版本：<span class="source">{E(result["data_version"])}</span></p><p>查询引用：<span class="source">{E(result["result_ref"])}</span></p><details><summary>查询条件及完整原始定位</summary><pre>{E(json.dumps(result.get("request",{}),ensure_ascii=False,indent=2))}</pre>')
 parts.append('<p>正负及原始零按未舍入数值判断；极小非零值保留更多显示位，不能把0.00%一律理解为原始零。跨期同批基金变化仅使用两期均有效的固定可比样本。</p>')
 matrix=table_rows(result);parts.append('<div class="table-wrap"><table><thead><tr>'+''.join(f'<th>{E(LABELS.get(k,k))}</th>' for k in matrix[0])+'</tr></thead><tbody>')
 parts.extend('<tr>'+''.join(f'<td>{E(v)}</td>' for v in row)+'</tr>' for row in matrix[1:]);parts.append('</tbody></table></div></details></section><footer>本报告只展示本次授权查询JSON，不访问网络或完整数据库。平均规模的具体过程、分子会计定义及精确任期未补充。</footer>')
 view={'kind':kind,'data_version':result['data_version'],'result_ref':result['result_ref'],'charts':[{k:v for k,v in c.items() if k!='svg'} for c in charts],'findings':findings,'research_summary':evidence,'table_rows':len(rows),'chart_value_unit':'原始比例；可视化显示百分比'}
 for ident,data in [('research-data',result),('research-view',view)]:
  safe=json.dumps(data,ensure_ascii=False,allow_nan=False)
  for char,code in [('<','003c'),('>','003e'),('&','0026')]:safe=safe.replace(char,chr(92)+'u'+code)
  parts.append(f'<script type="application/json" id="{ident}">{safe}</script>')
 parts.append('</main></body></html>');return ''.join(parts),view
