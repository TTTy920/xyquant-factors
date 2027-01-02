"""Select the dated contract, then build its equity sleeve. All input snapshots remain read-only."""
import datetime as dt
import math
import json
import re
from collections import defaultdict
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

from basket import combine
from index_labels import describe_issue
from fund_data import security_key, DataError

# Temporary HK counters with conflicting issuer identities, shared by CLI and MCP.
UNVERIFIED = frozenset({
    ("202511", "02979.HK"), ("202511", "02979!16.HK"),
    ("202604", "02940.HK"), ("202604", "02940!17.HK"),
})
EQUITY = {'股票指数','权益候选'}
INVALID = {'组合按市值加权','组合内部权重待核','行情触发待议','事件触发待议','转型期待议'}

def key(x):
    s = str(x).strip().upper()
    m = re.fullmatch(r'(\d{1,5})(!\d+)?\.HK',s)
    if m:
        return m[1].zfill(5)+(m[2] or '')+'.HK'
    return security_key(s)

def release(root):
    """Old, single-index stores must not silently substitute a pre-master mapping."""
    try:
        manifest=json.loads((root/'release.json').read_text('utf-8-sig'))
        cutoff=dt.date.fromisoformat(manifest['valid_through'])
        if manifest['schema']!='fund-benchmark-v2' or not manifest['version']:raise ValueError
        return manifest,cutoff
    except (OSError,ValueError,KeyError,TypeError) as exc:
        raise DataError('未找到可核实的历史基准数据批次。请连接已升级的基金数据服务。','missing_data_source') from exc

def optional_text(value):
    return None if pd.isna(value) or not str(value).strip() else str(value)

def contract(root, fund, period, override=None):
    d=dt.date.fromisoformat(period)
    if d>release(root)[1]:
        raise DataError("日期超出本批次已核范围。","needs_benchmark")
    if override:
        x=override.strip().upper()
        if not re.fullmatch(r'[A-Z0-9_-]+\.[A-Z0-9]+',x):
            raise DataError('请提供完整的指定指数代码，含市场后缀。')
        component = {'code':x,'equity_weight':1.0}
        # Only attach a verified unique display name. Never change the requested code or dates.
        registry = root/'benchmarks.parquet'
        if registry.is_file():
            verified = pq.read_table(registry, columns=['weight_name'], filters=[
                ('resolved_code','=',x), ('mapping_status','=','可定位'), ('needs_review','=',False)])
            names = {n.strip() for n in verified.column(0).to_pylist() if n and n.strip()}
            if len(names)==1:
                component['weight_index_name']=names.pop()
        return {'source':'指定指数','ratios':{x:1.0},'components':[component]}
    a=pq.read_table(root/'benchmarks.parquet', filters=[('基金代码','=',fund)]).to_pandas()
    t=a[a.开始日.le(d)&(a.结束日.isna()|a.结束日.ge(d))&a.是否初始.eq('是')]
    if t.empty or t.核定版行号.nunique()!=1 or not t.分期状态.isin(['现行','历史']).all():
        raise DataError('报告期没有唯一可核的基准区间。','needs_benchmark')
    raw=t.iloc[0]
    if t.分项序号.duplicated().any() or t.基准原文.nunique(dropna=False)!=1:
        raise DataError('同一期基准分项重复或原文冲突。','needs_benchmark')
    if t.拆分状态.isin(INVALID).any() or t.类别.isin(['复合组合','类别待核']).any():
        raise DataError('业绩比较基准包含特殊条款，暂不推算权益组合。','needs_benchmark')
    eq=t[t.类别.isin(EQUITY)].copy()
    if eq.empty:
        raise DataError('该期没有可识别的权益指数。','needs_benchmark')
    only=(len(t)==1 and raw.拆分状态 in ('单项未列权重','汇率折算未列权重'))
    if only and eq.原权重小数.isna().all():eq['原权重小数']=1.
    if not eq.原权重小数.between(0,1).all():
        raise DataError('权益比例有空值或超出范围，暂不合成。','needs_benchmark')
    eq=eq[eq.原权重小数.gt(0)]
    denom=math.fsum(eq.原权重小数)
    if not 0<denom<=1+1e-8:
        raise DataError('业绩基准没有正权益比例或权益权重总和异常。','needs_benchmark')
    bad=eq[~eq.mapping_status.fillna('').eq('可定位')|eq.needs_review.fillna(True)|eq.resolved_code.fillna('').str.strip().eq('')]
    if not bad.empty:
        raise DataError('下列权益项的指数代码需核实，未放大其余成份。'+'、'.join(bad.分项原文.astype(str)),'needs_benchmark')
    ratios=defaultdict(float)
    legs=[]
    for r in eq.itertuples(index=False):
        c=r.resolved_code.strip().upper()
        pct=r.原权重小数/denom
        ratios[c]+=pct
        legs.append({'name':r.分项原文,'code':c,'contract_code':optional_text(r.业绩基准代码),
                     'weight_index_name':r.weight_name,'currency':optional_text(r.明示币种),'fx_clause':optional_text(r.折算说明),
                     'contract_weight':None if only and pd.isna(raw.原权重小数) else float(r.原权重小数),
                     'equity_weight':pct})
    return {'source':'报告期业绩比较基准的权益部分','raw':raw.基准原文,
            'effective_from':str(raw.开始日),'effective_to':str(raw.结束日) if pd.notna(raw.结束日) else None,
            'equity_fraction':None if only and pd.isna(raw.原权重小数) else denom,
            'ratios':dict(ratios),'components':legs}

def weights(root, period, selection, labels=None):
    month=period[:7].replace('-','')
    ratios=selection['ratios']
    fil=[('month','=',month),('index_code','in',list(ratios))]
    stats=pq.read_table(root/'index_months.parquet',filters=fil).to_pandas().set_index('index_code',verify_integrity=True)
    data=pq.read_table(root/'index_weights.parquet',filters=fil).to_pandas()
    obs,names,dates,unresolved,raw_sums={},{},{},[],{}
    for c in ratios:
        if c not in stats.index:
            unresolved.append(c+' 缺同期权重')
            continue
        st=stats.loc[c]
        if month=="202503" and st.source=="legacy_etf":
            from quality_controls import legacy_issue
            notice=legacy_issue(period, c)
            if notice:
                unresolved.append(notice.rstrip("。"))
                continue
        if st.flagged or not 99.9-1e-8<=st.weight_sum<=100.1+1e-8:
            unresolved.append(f'{c} 原始权重合计{st.weight_sum:.4f}%或截面异常')
            continue
        rows=data[data.index_code.eq(c)]
        if (len(rows)!=st.n or rows.i_weight.isna().sum()!=st.null_count or rows.date.nunique()!=1 or not rows.date.eq(st.date).all()
                or str(st.date)>period or str(st.date)[:7]!=period[:7]
                or abs(rows.i_weight.sum()-st.weight_sum)>1e-6):
            unresolved.append(c+' 月份与明细不一致')
            continue
        dates[c]=str(st.date)
        raw_sums[c]=float(st.weight_sum)
        stocks=[]
        for r in rows.itertuples(index=False):
            code=key(r.wind_code)
            if code in ('','NONE','NAN','<NA>'):
                raise DataError('指数成份代码为空。')
            stocks.append((code,None if pd.isna(r.i_weight) else float(r.i_weight)))
            if pd.notna(r.sec_name):names.setdefault(code,str(r.sec_name))
        obs[c]=stocks
    merged=combine(list(ratios.items()),obs,component_unit='fraction',snapshot_unit='percent')
    meta={'dates':dates,'month':month,'source_sums_pct':raw_sums,'coverage':merged['coverage'],
          'missing':merged['missing'],'warnings':unresolved+[w for w in merged['warnings'] if not any(w.startswith(k+' ') for k in ratios if k not in obs)]}
    meta['warnings']=[describe_issue(selection,w) for w in meta['warnings']]
    if merged['status']!='complete':
        return None,names,meta
    if labels and len(ratios)>1:
        from allocation import _sector, UNKNOWN
        from basket import _snapshot
        legs={}
        for c,r in ratios.items():
            original=_snapshot(obs[c],"percent",c,[])
            kept=math.fsum(w for k,w in original.items() if _sector(labels.get(k))!=UNKNOWN)
            dropped=math.fsum(w for k,w in original.items() if _sector(labels.get(k))==UNKNOWN)
            legs[c]={"equity_pct":100*r,"unclassified_within_index_pct":100*dropped,
                     "excluded_contribution_pp":100*r*dropped,"retained_contribution_pp":100*r*kept}
        total=math.fsum(x["retained_contribution_pp"] for x in legs.values())
        if total>0:
            for x in legs.values():
                x["share_of_classified_pct"]=100*x["retained_contribution_pp"]/total
            meta["classification_by_index"]=legs
    vals=merged['weights']
    # Combine only the weights supplied by the source when some cells are null.
    rows=[dict(wind_code=c,sec_name=names.get(c),i_weight=wt*100,index=selection['source'],
               date=period) for c,wt in sorted(vals.items())]
    return rows,names,meta
