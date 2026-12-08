"""Resumable request-batch builder. Does not call a model or classify by keywords."""
import argparse,json
from pathlib import Path
from data_access import LocalData
from extract_viewpoints import request
from common import rules_hash,dumps,OBJECTS,add_db_argument

def build_requests(data,out,period=None,samples_only=False,limit=50,actual_model_id=None,objects=None):
    if not 1<=limit<=5000:raise ValueError('批次上限为1—5000条')
    objects=objects or list(OBJECTS)
    scopes=json.dumps({'objects':objects,'complete':True,'entire_text':True},sort_keys=True)
    from common import digest
    scopehash=digest(json.loads(scopes))
    sql='SELECT min(r.record_id) rid,r.period,r.text_hash FROM records r'
    if samples_only:sql+=' JOIN samples s USING(record_id)'
    sql+=' WHERE r.text_hash IS NOT NULL';args=[]
    if period:sql+=' AND r.period=?';args.append(period)
    # 相同模型和完整范围的已校验结果才跳过；没有模型身份时不猜测跨运行缓存。
    if actual_model_id:
        sql+=' AND NOT EXISTS(SELECT 1 FROM analyses a WHERE a.period=r.period AND a.text_hash=r.text_hash AND a.rule_hash=? AND a.actual_model_id=? AND a.scope_hash=? AND a.status=\'complete\')';args.extend([rules_hash(),actual_model_id,scopehash])
    sql+=' GROUP BY r.period,r.text_hash ORDER BY r.period,r.text_hash LIMIT ?';args.append(limit)
    rr=data.db.execute(sql,args).fetchall();Path(out).parent.mkdir(parents=True,exist_ok=True)
    with open(out,'w',encoding='utf-8') as f:
        for r in rr:f.write(json.dumps(request(data,r['rid'],objects),ensure_ascii=False)+'\n')
    return {'requests':len(rr),'model_called':False,'resume_basis':'实际模型＋报告期＋文本哈希＋规则哈希＋范围','out':out}

if __name__=='__main__':
    p=argparse.ArgumentParser();add_db_argument(p);p.add_argument('--out',required=True);p.add_argument('--period');p.add_argument('--samples-only',action='store_true');p.add_argument('--limit',type=int,default=50);p.add_argument('--actual-model-id');a=p.parse_args();d=LocalData(a.db)
    try:print(dumps(build_requests(d,a.out,a.period,a.samples_only,a.limit,a.actual_model_id)))
    finally:d.close()
