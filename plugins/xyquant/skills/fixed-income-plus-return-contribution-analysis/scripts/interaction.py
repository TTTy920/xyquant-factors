"""显式多轮上下文与意图；不推断metrics变化一定表示换排序。"""
import argparse,copy,json,sys
from pathlib import Path
from query import Engine,QueryError,metric_id
from adapter import METRICS
FIELDS={'period','periods','period_range','category','manager','manager_scope','metrics','filters','order','sort_metric','top_n'}
INTENTS={'display_only','change_sort','filter_only'}
def interact(engine,context,operation,patch):
 if not isinstance(context,dict) or not isinstance(patch,dict):raise QueryError('context和patch必须为对象')
 if context and context.get('data_version')!=engine.meta['version']:raise QueryError('上下文数据版本已变化，请重新选择基金')
 ctx=copy.deepcopy(context or {});params=dict(ctx.get('parameters',{}));patch=dict(patch)
 if operation=='select_from_last':
  last=ctx.get('last_result')
  if not last:raise QueryError('没有最近结果可供选择')
  selected=patch.get('funds',last['codes'])
  if not isinstance(selected,list):raise QueryError('选择需基金文本数组')
  codes=[engine.identify(x)[0]['code'] for x in selected]
  if not set(codes)<=set(last['codes']):raise QueryError('选择必须来自最近结果')
  ctx['selected_funds']=list(dict.fromkeys(codes));ctx['data_version']=engine.meta['version'];return {'context':ctx,'selected_funds':ctx['selected_funds']}
 if operation not in ('query','query_selected','rescreen'):raise QueryError('未知多轮操作')
 intent=patch.pop('metric_intent',None)
 if intent is not None and intent not in INTENTS:raise QueryError('metric_intent限display_only/change_sort/filter_only')
 old_sort=params.get('sort_metric')
 if old_sort is None:
  old_sort=ctx.get('last_result',{}).get('sort_metric')
 if old_sort is None and ctx.get('last_result',{}).get('request',{}).get('action') in ('rank','screen'):
  prior=ctx['last_result']['request'];old_sort=metric_id(prior['sort_metric']) if 'sort_metric' in prior else engine._metrics(prior)[0]
 if old_sort is not None:params['sort_metric']=old_sort
 last_action=ctx.get('last_result',{}).get('request',{}).get('action')
 action=patch.get('action','rank' if operation=='rescreen' or (operation=='query_selected' and last_action in ('rank','screen')) else 'history')
 ranked=action in ('rank','screen')
 changed_metrics='metrics' in patch and engine._metrics({'metrics':patch['metrics']})!=engine._metrics({'metrics':params.get('metrics',list(METRICS))})
 if intent=='change_sort':
  if 'sort_metric' not in patch:
   ms=engine._metrics({'metrics':patch.get('metrics',[])})
   if len(ms)!=1:raise QueryError('更换排序指标时请显式指定sort_metric，或提供一个metrics指标')
   patch['sort_metric']=ms[0]
  else:patch['sort_metric']=metric_id(patch['sort_metric'])
 elif intent in ('display_only','filter_only'):
  if 'sort_metric' in patch and old_sort is not None and metric_id(patch['sort_metric'])!=metric_id(old_sort):raise QueryError('保留排序意图与显式更换sort_metric冲突')
  if intent=='filter_only' and 'filters' not in patch:raise QueryError('filter_only需要明确给出filters')
 elif ranked and old_sort is not None and changed_metrics and 'sort_metric' not in patch:
  raise QueryError('指标变化的排序意图不明确：仅修改展示，还是对已有名单更换排序指标？请提供metric_intent或显式sort_metric',['display_only','change_sort','filter_only'])
 for k in ('period','periods','period_range'):
  if k in patch:
   for other in {'period','periods','period_range'}-{k}:params.pop(other,None)
 params.update({k:v for k,v in patch.items() if k in FIELDS})
 if operation=='query_selected':
  if not ctx.get('selected_funds'):raise QueryError('当前没有已选基金名单')
  request={k:v for k,v in params.items() if k not in ('filters','category','manager','manager_scope')};request.update(patch);request['funds']=ctx['selected_funds']
 else:
  request=params|patch
  if operation=='rescreen':request.pop('funds',None)
 request['action']=action
 result=engine.run(request);codes=list(dict.fromkeys(r['code'] for r in result.get('records',[]) if 'code' in r))
 resolved=result.get('sort_rule',{}).get('metric')
 if resolved:params['sort_metric']=resolved
 ctx.update({'context_schema_version':'0.2','data_version':engine.meta['version'],'parameters':params,'last_result':{'ref':result['result_ref'],'codes':codes,'request':request,'sort_metric':resolved}})
 return {'context':ctx,'result':result,'metric_intent':intent,'effective_sort_metric':resolved,'scope':'selected_funds' if operation=='query_selected' else 'fresh_query'}
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--db',required=True);p.add_argument('--request-file',required=True);p.add_argument('--output',required=True);a=p.parse_args();e=None
 try:
  q=json.loads(Path(a.request_file).read_text());e=Engine(a.db);result=interact(e,q.get('context',{}),q['operation'],q.get('patch',{}))
  with Path(a.output).open('x',encoding='utf8') as fp:fp.write(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False))
 except (ValueError,KeyError,TypeError,OSError) as exc:
  print(json.dumps({'error':str(exc),'candidates':getattr(exc,'candidates',None)},ensure_ascii=False));sys.exit(2)
 finally:
  if e:e.close()
