"""客户侧离线研究计算；只使用已发布数据，不接入任何数据接口。"""
import datetime as dt,itertools,json,math,os
from zoneinfo import ZoneInfo
from pathlib import Path
import numpy as np
import pandas as pd
import member_offline as member
import store
INDEX={'IH':'000016.XSHG','IF':'399300.XSHE','IC':'000905.XSHG','IM':'000852.XSHG'}
TITLES={'equity':'股指期货会员持仓策略','commodity':'商品期货会员持仓策略','bond':'国债期货高频时间策略'}
def strategy_files():return store.active()/'strategies'

def expiry_details(expiry,check_date):
    days=(pd.Timestamp(expiry).normalize()-pd.Timestamp(check_date).normalize()).days
    warning=('合约已到期' if days<0 else ('临近到期：剩余不足20个自然日' if days<20 else None))
    return {'remaining_calendar_days_at_check':int(days),'near_expiry':bool(0<=days<20),'expired':bool(days<0),'expiry_warning':warning}

def board(date=None,annualization='calendar365',vol_window=60,min_days=5):
    if annualization not in ['calendar365','trading250']:raise member.PublicError('年化口径无效')
    if not isinstance(vol_window,int) or not 20<=vol_window<=250:raise member.PublicError('波动窗口为20至250交易日')
    if not isinstance(min_days,int) or not 1<=min_days<=120:raise member.PublicError('最短到期日为1至120自然日')
    data=store.select_board(date);source_ann=data['annualization'];day=pd.Timestamp(data['as_of'])
    check_day=day if date is not None else pd.Timestamp(dt.datetime.now(ZoneInfo('Asia/Shanghai')).date())
    sigmas={}
    for symbol in INDEX:
        try:
            d=pd.read_csv(store.read('market/'+symbol+'_spot.csv'),index_col=0);d.index=pd.to_datetime(d.index)
            values=np.log(d.iloc[:,0]).diff().loc[lambda x:x.index<day].dropna().tail(vol_window)
            sigmas[symbol]=float(values.std(ddof=1)) if len(values)>=20 else None
        except member.PublicError:
            if vol_window!=data['vol_window']:raise member.PublicError('该波动窗口所需现货历史未发布')
            sigmas[symbol]=next(x['lagged_spot_daily_vol'] for x in data['contracts'] if x['symbol']==symbol)
    for x in data['contracts']:
        x.update(expiry_details(x['expiry'],check_day))
        n=x['calendar_days'] if annualization=='calendar365' else x['trading_days_inclusive']
        a=(365 if annualization=='calendar365' else 250)/n if n>0 else None
        x['raw_annual_basis']=x['raw_basis_points']/x['spot_close']*a if a else None
        dividend=x['predicted_dividend_points'];x['adjusted_annual_basis']=(x['raw_basis_points']+dividend)/x['spot_close']*a if a and dividend is not None else None
        sigma=sigmas[x['symbol']];x['lagged_spot_daily_vol']=sigma
        x['raw_vol_score']=x['raw_annual_basis']/sigma if sigma and sigma>0 and a else None
        x['adjusted_vol_score']=x['adjusted_annual_basis']/sigma if sigma and sigma>0 and x['adjusted_annual_basis'] is not None else None
        x['eligible']=bool(x['remaining_calendar_days_at_check']>=min_days and x['volume']>0 and x['open_interest']>0 and a)
        x['exclusion']=None if x['eligible'] else '到期日或成交持仓筛选未通过'
        if source_ann!=annualization:
            x['raw_same_contract_percentile']=None;x['raw_percentile_samples']=0;x['raw_percentile_start']=None
        x.pop('funding_residual',None)
    data.update(annualization=annualization,vol_window=vol_window,data_source='服务器已发布数据包',snapshot=store.manifest()['snapshot'],
        expiry_check_date=str(check_day.date()),expiry_warning_threshold_calendar_days=20,
        expiry_date_semantics='默认按查询当日北京时间检查到期日；明确查询历史快照时按该快照日期检查。价格、分红及年化基差始终沿用所选发布日。',
        percentile_note='历史原始基差分位是发布者预计算结果；切换未发布的年化口径时留空，客户端不会调用接口补数')
    return data
def finite(value,name,lo,hi):
    x=float(value)
    if not math.isfinite(x) or not lo<=x<=hi:raise member.PublicError(name+'超出允许范围')
    return x

def read_strategy(code,kind):
    if code not in TITLES:raise member.PublicError('策略只支持equity、commodity、bond')
    p=store.read('strategies/'+TITLES[code]+('净值.xlsx' if kind=='nav' else '信号.xlsx'))
    if not p.is_file():raise member.PublicError('未找到对应策略文件，请管理员配置数据源')
    d=pd.read_excel(p,sheet_name='净值' if kind=='nav' else '每日信号',index_col=0)
    d.index=pd.to_datetime(d.index)
    if d.index.has_duplicates or not d.index.is_monotonic_increasing:raise member.PublicError('策略日期异常')
    return d

def signals(strategy='all',date=None):
    codes=list(TITLES) if strategy=='all' else [strategy]
    output=[]
    for code in codes:
        d=read_strategy(code,'signal');last=d.index.max()
        if date:d=d.loc[:pd.Timestamp(date)]
        if d.empty:raise member.PublicError('指定日期之前无信号')
        row=d.iloc[-1];prior=d.iloc[-2] if len(d)>1 else row
        allowed={'看多','谨慎看多','中性','谨慎看空','看空'}
        if any(x not in allowed for x in row):raise member.PublicError('信号文件不是已确认的五档文字版本')
        output.append({'strategy':TITLES[code],'signal_date':str(d.index[-1].date()),'source_end':str(last.date()),'labels':row.to_dict(),'previous_labels':prior.to_dict(),'changed_symbols':[s for s in row.index if row[s]!=prior[s]]})
    return {'results':output,'date_semantics':'收盘信号形成日，下一交易日开盘执行；不是净值收益实现日','explanation_limit':'标签可展示转向；收益贡献应另调用get_futures_return_attribution，不能从标签反推仓位、触发原因或归因'}

def basis_history(symbol='IF',start=None,end=None):
    if symbol not in INDEX:raise member.PublicError('品种为IH、IF、IC、IM')
    p=store.read('strategies/'+symbol+'剔除分红基差数据.xlsx')
    if not p.exists():raise member.PublicError('未找到已发布基差历史，管理员需配置含基差表的数据目录')
    d=pd.read_excel(p,index_col=0);d.index=pd.to_datetime(d.index)
    annual=next((c for c in d if str(c).startswith(('当季_剔除分红年化',symbol+'当季_剔除分红年化'))),None)
    percentile=next((c for c in d if '分位' in str(c)),None)
    if annual is None or percentile is None:raise member.PublicError('基差表字段不匹配，不能猜测列含义')
    source_end=d.index.max()
    if start:d=d.loc[pd.Timestamp(start):]
    if end:d=d.loc[:pd.Timestamp(end)]
    if d.empty:raise member.PublicError('指定区间无基差历史')
    series=d[[annual,percentile]].dropna()
    if series.empty:raise member.PublicError('指定区间分红调整基差或分位缺失')
    return {'symbol':symbol,'source_end':str(source_end.date()),'actual_end':str(series.index[-1].date()),
        'annual_adjusted_basis':float(series.iloc[-1,0])/100,'historical_percentile':float(series.iloc[-1,1]),
        'observations':len(series),'recent':[{'date':str(t.date()),'annual_adjusted_basis':float(v.iloc[0])/100,'historical_percentile':float(v.iloc[1])} for t,v in series.tail(10).iterrows()],
        'definition':'沿用已发布当季第3档、250/含当日剩余交易日年化、近2年有效样本含当日分位；是滚动档位历史，不能冒称同一真实合约历史或今天实时数据'}

def period_stats(nav,benchmark,baseline,benchmark_baseline):
    path=np.r_[baseline,nav.to_numpy(float)];peak=np.maximum.accumulate(path)
    return {'strategy_return':float(nav.iloc[-1]-baseline),'benchmark_return':float(benchmark.iloc[-1]-benchmark_baseline),
            'excess_return':float(nav.iloc[-1]-baseline-benchmark.iloc[-1]+benchmark_baseline),
            'arithmetic_drawdown':float(np.min(path-peak)),
            'nav_ratio_drawdown':float(np.min(path/peak-1)) if np.all(peak>0) else None}

def compare(start=None,end=None,window=60,weights=None,out=None):
    if not isinstance(window,int) or not 1<=window<=3000:raise member.PublicError('窗口为1至3000个共同观测日')
    data={c:read_strategy(c,'nav') for c in TITLES}
    for d in data.values():
        if list(d.columns)!=['策略净值','基准净值'] or not np.isfinite(d.to_numpy(float)).all():raise member.PublicError('净值表字段或数值异常')
    common=data['equity'].index
    for d in data.values():common=common.intersection(d.index)
    common=common.sort_values()
    if end:common=common[common<=pd.Timestamp(end)]
    if start:
        start=pd.Timestamp(start)
        if end and start>pd.Timestamp(end):raise member.PublicError('开始日期晚于结束日期')
        if start<max(d.index.min() for d in data.values()):raise member.PublicError('开始日期早于三策略共同历史，请缩短区间')
        selected=common[common>=start]
    else:selected=common[-window:]
    if len(selected)==0:raise member.PublicError('没有共同区间')
    # 净值为单利。区间以开始前最后一个真实观测为基点，不能用净值比值。
    result=[];increments=[];benchmarks=[]
    for code,d in data.items():
        before=d.loc[d.index<selected[0]]
        base=before.iloc[-1] if len(before) else pd.Series({'策略净值':1.,'基准净值':1.})
        part=d.loc[selected];values=part['策略净值'];bench=part['基准净值']
        result.append({'strategy':TITLES[code],**period_stats(values,bench,float(base.iloc[0]),float(base.iloc[1]))})
        increments.append(values-values.iloc[0]+values.iloc[0]-base.iloc[0]);benchmarks.append(bench-base.iloc[1])
    payload={'start':str(selected[0].date()),'end':str(selected[-1].date()),'observations':len(selected),'source_ends':{TITLES[k]:str(v.index.max().date()) for k,v in data.items()},'results':result,'return_method':'单利净值差；回撤同时标明算术净值差和净值比例，不替代原研究绩效定义'}
    if weights is not None:
        if len(weights)!=3:raise member.PublicError('权重依次为股指、商品、国债，共3个')
        w=[finite(x,'权重',0,1) for x in weights]
        if abs(sum(w)-1)>1e-8:raise member.PublicError('权重之和须为1')
        mix=1+sum(x*y for x,y in zip(increments,w));bm=1+sum(x*y for x,y in zip(benchmarks,w))
        payload['scenario']={'weights':dict(zip(TITLES,w)),**period_stats(mix,bm,1.,1.),'meaning':'固定资金权重的单利情景合成，费用沿用各自原净值口径，未新增组合执行成本'}
    if out:
        import matplotlib;matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        fig,ax=plt.subplots(figsize=(9,4.5))
        for code,inc in zip(TITLES,increments):ax.plot(selected,1+inc,label=code)
        from matplotlib.dates import AutoDateLocator,ConciseDateFormatter
        locator=AutoDateLocator(maxticks=7);ax.xaxis.set_major_locator(locator);ax.xaxis.set_major_formatter(ConciseDateFormatter(locator))
        ax.legend();ax.set_title('Strategy comparison | single-interest NAV');ax.grid(alpha=.2);fig.tight_layout()
        p=out/'策略区间比较.png';fig.savefig(p,dpi=140);plt.close(fig);payload['image_path']=str(p)
    return payload

def rank_pairs(snapshot,mode='calendar',basis='adjusted',cost_bps=1.,total_notional=None,top_n=10):
    if mode not in ['calendar','cross_index']:raise member.PublicError('配对模式为calendar或cross_index')
    if basis not in ['adjusted','raw']:raise member.PublicError('基差口径为adjusted或raw')
    if not isinstance(top_n,int) or not 1<=top_n<=100:raise member.PublicError('展示数量为1至100')
    cost=finite(cost_bps,'单边费滑bp',0,100)
    budget=finite(total_notional,'双边总名义预算',1,1e12) if total_notional is not None else None
    field=('adjusted_annual_basis' if basis=='adjusted' else 'raw_annual_basis') if mode=='calendar' else ('adjusted_vol_score' if basis=='adjusted' else 'raw_vol_score')
    ready=[x for x in snapshot['contracts'] if x['eligible'] and x[field] is not None]
    pairs=[]
    for a,b in itertools.combinations(ready,2):
        if mode=='calendar' and a['symbol']!=b['symbol']:continue
        if mode=='cross_index' and (a['symbol']==b['symbol'] or a['expiry']!=b['expiry']):continue
        if mode=='cross_index' and {x['symbol'] for x in ready if x['expiry']==a['expiry']}!=set(INDEX):continue
        long,short=sorted([a,b],key=lambda x:(x[field],x['contract']));gap=short[field]-long[field]
        if gap<=1e-12:continue
        pair={'long':long['contract'],'short':short['contract'],'expiry_long':long['expiry'],'expiry_short':short['expiry'],
            'long_score':long[field],'short_score':short[field],'score_gap':gap,
            'long_calendar_days_remaining':long['remaining_calendar_days_at_check'],
            'short_calendar_days_remaining':short['remaining_calendar_days_at_check'],
            'long_expiry_warning':long['expiry_warning'],'short_expiry_warning':short['expiry_warning'],
            'gap_units':'年化基差率差，小数' if mode=='calendar' else '年化基差率/日波动率的分数差',
            'roundtrip_cost_per_total_gross':2*cost/10000,'cost_assumption':'两腿开平共四次收费；每笔按该腿名义×单边费滑；成本率为双边总名义口径，未从年化评分差直接扣除'}
        if budget:
            fl=long['futures_close']*long['multiplier'];fs=short['futures_close']*short['multiplier']
            if mode=='calendar':ql=qs=int(budget//(fl+fs))
            else:ql=int(budget*.5//fl);qs=int(budget*.5//fs)
            pair.update(long_contracts=ql,short_contracts=qs,long_notional=ql*fl,short_notional=qs*fs,executable_size=bool(ql>0 and qs>0),unused_budget=budget-ql*fl-qs*fs,
                estimated_roundtrip_cost=(ql*fl+qs*fs)*2*cost/10000)
        pairs.append(pair)
    pairs.sort(key=lambda x:x['score_gap'],reverse=True)
    longer_choices=[]
    if mode=='calendar':
        for symbol in INDEX:
            group=[p for p in pairs if p['long'].startswith(symbol)]
            if not group:continue
            alternatives=[p for p in group if p['long_calendar_days_remaining']>=20 and p['short_calendar_days_remaining']>=20]
            longer_choices.append({'symbol':symbol,'minimum_remaining_calendar_days':20,
                'pair':alternatives[0] if alternatives else None,
                'reason':None if alternatives else '至少剩余20自然日且满足现有筛选的合约不足以形成有效套利对'})
    key=field
    return {'as_of':snapshot['as_of'],'mode':mode,'basis':basis,'score_field':key,'annualization':snapshot['annualization'],
        'candidate_count':len(pairs),'pairs':pairs[:top_n],
        'expiry_check_date':snapshot['expiry_check_date'],
        'expiry_notices':[{'symbol':x['symbol'],'contract':x['contract'],'expiry':x['expiry'],
            'remaining_calendar_days':x['remaining_calendar_days_at_check'],'warning':x['expiry_warning']} for x in snapshot['contracts'] if x['expiry_warning']],
        'longer_holding_choices':longer_choices,
        'longer_holding_note':'原排序保持不变；希望持有更久时使用至少剩余20自然日的替代配对。多头取最低年化基差率，空头取最高；若无升水，空头只能称贴水最浅，不称升水。',
        'long_candidates':sorted(ready,key=lambda x:x[field])[:top_n],
        'short_candidates':sorted(ready,key=lambda x:x[field],reverse=True)[:top_n],
        'interpretation':'按所选估值评分做多较低分、做空较高分；这是相对价值候选顺序，不是收益预测或确定套利利润',
        'hedging':'同品种跨期等手；跨品种同到期月且等名义50/50，不做风格中性化，仍有风格与相关性风险',
        'research_relation':'保留原研究不含分红/滞后60日波动率的横截面评分，也支持分红调整版；这里是收盘全合约扩展，不复刻原14:45选主力及执行策略、历史40日偏离法或换腿阈值k',
        'missing_dividends':basis=='adjusted' and any(x['predicted_dividend_points'] is None for x in snapshot['contracts']),
        'dividend_coverage':snapshot.get('dividend_coverage')}
