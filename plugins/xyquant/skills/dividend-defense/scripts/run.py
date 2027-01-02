"""按月末因子截面计算分数和目标组合，仅用标准库。"""
import argparse
import csv
import gzip
import json
import math
from collections import defaultdict
from datetime import date
from itertools import groupby, chain
from pathlib import Path
from statistics import NormalDist

ROOT = Path(__file__).resolve().parents[1]
FEATURES = 'CurrentRatio_LR LTDebt2Equity_LR CurDebt_LR_Gr Revenue_SQ_YoY NetProfit_SQ_YoY NetProfit_SQ_Acc 股息率 ROE_TTM_YoY InventoryTurnover ReceivablesTurnover'.split()
BASE = '日期 代码 在市 有价 ST 上市天数'.split()
normal = NormalDist()


def number(value):
    if value in ('', None, 'NA', 'NaN', 'nan'):
        return None
    v = float(value)
    return v if math.isfinite(v) else None


def rank(rows, key, reverse=False, split=False):
    pairs = sorted(((r[key], c) for c, r in rows.items() if r[key] is not None), reverse=reverse)
    out = {}
    i = 0
    for _, group in groupby(pairs, key=lambda x: x[0]):
        ids = [c for _, c in group]
        if split:
            ids.sort(key=lambda c: (rows[c].get('序_'+key) or 0, c))
        for j, c in enumerate(ids):
            out[c] = (i + (j+.5 if split else (len(ids)+1)/2)) / len(pairs)
        i += len(ids)
    return out


def similarity(rows, ids):
    ranks = [rank(rows, k) for k in FEATURES]
    vectors = []
    for c in ids:
        x = [r.get(c, .5) for r in ranks]
        vectors.append([v/math.hypot(*x) for v in x])
    u = [sum(sum(a*b for a,b in zip(x,y)) for y in vectors if y is not x)
         / max(1,len(ids)-1) for x in vectors]
    span = max(u)-min(u)
    return [1/(1+(v-min(u))/span) if span > 1e-14 else 1 for v in u]


def calculate(rows, cfg):
    factors = cfg['评分']
    valid = {c:r for c,r in rows.items() if r['在市']==1 and r['有价']==1}
    pool = {c:r for c,r in valid.items() if r['ST']==0 and r['上市天数'] is not None
            and r['上市天数']>cfg['上市超过']}
    screens = {k:rank(pool,k,reverse=True) for k in cfg.get('前百分比',{})}
    base = {}
    for c,r in pool.items():
        if any(screens[k].get(c,2)>v/100 for k,v in cfg.get('前百分比',{}).items()):
            continue
        if any(r[k] is None or r[k]<v for k,v in cfg.get('下限',{}).items()):
            continue
        if any(r[k] is None or r[k]>v for k,v in cfg.get('上限',{}).items()):
            continue
        base[c] = r
    ranks = {k:rank(valid,k,split=True) for k in factors}
    scale = sum(map(abs,factors.values()))
    details, scores = {}, {}
    for c,r in valid.items():
        item = {'代码':c,'简称':r['简称']}
        missing = []
        total = 0
        for k,w in factors.items():
            p = ranks[k].get(c)
            item[k] = r[k]
            if p is None:
                missing.append(k)
                item[k+'分'] = item[k+'贡献'] = None
            else:
                item[k+'分'] = round(100*(p if w>0 else 1-p),3)
                item[k+'贡献'] = w*normal.inv_cdf(p)/scale
                total += item[k+'贡献']
        for k in screens:
            item[k+'降序百分位'] = screens[k].get(c)
        if not missing:
            item['综合分'] = total
        reason = ('状态或上市天数' if c not in pool else '初筛未通过' if c not in base
                  else '缺少'+'、'.join(missing) if missing else '排名靠后')
        item['状态'] = reason
        if reason=='排名靠后':
            scores[c] = total
        details[c] = item
    ordered = sorted(scores,key=lambda c:(-scores[c],c))
    for i,c in enumerate(ordered,1):
        details[c]['排名'] = i
    ids = ordered[:cfg['持股数']]
    if not ids:
        return details, len(pool), len(base), 0
    mode = cfg['加权']
    if mode=='特异性':
        weights = similarity(rows,ids)
    elif mode=='股息率':
        weights = [rows[c]['股息率'] for c in ids]
        if any(v is None or v<=0 for v in weights):
            raise ValueError('股息率加权须先筛选正股息率')
    else:
        weights = [1]*len(ids)
    for c,w in zip(ids,weights):
        details[c].update(状态='入选',权重=w/sum(weights))
    return details, len(pool), len(base), len(scores)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('input',type=Path,nargs='?')
    p.add_argument('--rules',type=Path,default=ROOT/'assets/抗跌.json')
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--cache',type=Path,default=ROOT/'assets/cache')
    p.add_argument('--date')
    p.add_argument('--start')
    p.add_argument('--end')
    p.add_argument('--all',action='store_true')
    args = p.parse_args()
    if args.date and (args.start or args.end or args.all):
        p.error('指定日期不能同时选择区间')

    cfg = json.loads(args.rules.read_text(encoding='utf-8-sig'))
    unknown = set(cfg)-set('名称 换仓 持股数 上市超过 评分 加权 前百分比 上限 下限'.split())
    if unknown or cfg['换仓'] not in ('月度','季度') or cfg['加权'] not in ('等权','股息率','特异性'):
        raise ValueError(f'不支持的规则、频率或加权方式 {unknown}')
    if type(cfg['持股数']) is not int or cfg['持股数']<1 or not cfg['评分'] or not all(
            v and math.isfinite(v) for v in cfg['评分'].values()):
        raise ValueError('请设置正整数持股数、有限非零的评分系数')
    if any(not 0<v<=100 for v in cfg.get('前百分比',{}).values()):
        raise ValueError('前百分比须大于0且不超过100')
    fields = set(BASE[2:]).union(*(cfg.get(k,{}) for k in ('评分','前百分比','上限','下限')))
    if cfg['加权']=='特异性':
        fields.update(FEATURES)
    if cfg['加权']=='股息率':
        fields.add('股息率')
    def include(dt):
        return (not args.date or dt==args.date) and (args.start or '')<=dt<=(args.end or '9999') and (
            cfg['换仓']=='月度' or int(dt[5:7])%3==0)

    def read_months(path, fields):
        months = defaultdict(dict)
        opener = gzip.open if path.suffix=='.gz' else open
        with opener(path,'rt',encoding='utf-8-sig',newline='') as f:
            reader = csv.DictReader(f)
            names = reader.fieldnames or []
            missing = (fields|set(BASE))-set(names)
            if missing or len(names)!=len(set(names)):
                raise ValueError(f'缺字段 {missing} 或表头重复')
            fields.update('序_'+k for k in cfg['评分'] if '序_'+k in names)
            for r in reader:
                dt,c = r['日期'],r['代码'].strip()
                day = date.fromisoformat(dt)
                if dt!=day.isoformat():
                    raise ValueError('日期应为 YYYY-MM-DD')
                if not include(dt):
                    continue
                if not c or c in months[dt]:
                    raise ValueError(f'空代码或重复记录 {dt} {c}')
                months[dt][c] = {k:number(r[k]) for k in fields}
                months[dt][c]['简称'] = r.get('简称','')
        if len({d[:7] for d in months})!=len(months):
            raise ValueError('没有匹配日期，或同月含多个截面，请提供月末数据')
        for dt in sorted(months):
            yield dt,months[dt]

    if args.input:
        paths = [args.input]
    else:
        paths = sorted(x for x in args.cache.glob('*.csv.gz') if include(x.name[:10]))
        if not (args.start or args.end or args.all or args.date):
            paths = paths[-1:]
    if not paths:
        raise ValueError('缓存无匹配信号日，请核实日期和换仓频率')
    stream = (pair for path in paths for pair in read_months(path,fields.copy()))
    first = next(stream,None)
    if first is None:
        raise ValueError('输入无匹配记录')
    args.out.mkdir(parents=True,exist_ok=True)
    snapshots = {}
    factors = list(cfg['评分'])
    cols = ['日期','代码','简称','状态','排名','综合分','权重']
    cols += [k+'降序百分位' for k in cfg.get('前百分比',{})]
    cols += [k+s for k in factors for s in ('','分','贡献')]
    with (args.out/'个股评分.csv').open('w',encoding='utf-8-sig',newline='') as f, (args.out/'目标组合.csv').open('w',encoding='utf-8-sig',newline='') as g:
        full, chosen = csv.DictWriter(f,cols),csv.DictWriter(g,cols)
        full.writeheader()
        chosen.writeheader()
        for dt,rows in chain([first],stream):
            d,n,b,m = calculate(rows,cfg)
            records = []
            for item in sorted(d.values(),key=lambda x:x.get('排名',math.inf)):
                item['日期'] = dt
                full.writerow(item)
                if '权重' in item:
                    chosen.writerow(item)
                records.append([item.get(k) for k in cols[1:7]]+[item[k+'分'] for k in factors])
            count = min(m,cfg['持股数'])
            print(dt,'可选',n,'初筛',b,'有效',m,'入选',count,'数量不足' if count<cfg['持股数'] else '')
            absent = [k for k in sorted(fields) if not any(r[k] is not None for r in rows.values())]
            if absent:
                print(dt,'整列无数据',','.join(absent))
            snapshots[dt] = [n,b,m,records,absent]
    (args.out/'使用规则.json').write_text(json.dumps(cfg,ensure_ascii=False,indent=2),encoding='utf8')
    payload = json.dumps([cfg,snapshots,args.input.name if args.input else '交接因子缓存 · 仅限授权研究'],ensure_ascii=False,separators=(',',':')).replace('<',r'\u003c')
    page = (ROOT/'assets/看板.html').read_text(encoding='utf8')
    (args.out/'评分看板.html').write_text(page.replace('/*DATA*/',payload),encoding='utf8')


if __name__=='__main__':
    main()
