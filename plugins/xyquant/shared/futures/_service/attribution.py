"""已发布的单利收益贡献：逐日对账后汇总，不读取行情或数值信号。"""
import json
import numpy as np
import pandas as pd
import store
from store import PublicError

COLUMNS=['日期','品种','资金权重','品种策略日收益','品种基准日收益','策略收益贡献','基准收益贡献']
TITLES={'equity':'股指期货会员持仓策略','commodity':'商品期货会员持仓策略','bond':'国债期货高频时间策略'}
SYMBOLS={'equity':['IH','IF','IM'],'commodity':['AG','CU','FU','M','MA','RB','TA','V'],'bond':['T']}
FACTORS=['持续时间因子1','持续时间因子2','持续时间因子3','持续时间因子4','日内最高价出现时间','日内最低价出现时间','最大成交量出现时间','午后最高价出现时间','午后最低价出现时间','最大成交量是否在上午','上午新高次数']
FILES={k:v+'收益归因.xlsx' for k,v in TITLES.items()}
FILES['bond_factors']='国债期货高频时间策略因子收益归因.xlsx'
TOLERANCE=1e-10

def validate_frame(data,nav,symbols):
    d=data.copy();n=nav.copy()
    if list(d.columns)!=COLUMNS:raise PublicError('收益归因字段不匹配')
    d['日期']=pd.to_datetime(d['日期']);n.index=pd.to_datetime(n.index)
    if d.empty or d.duplicated(['日期','品种']).any() or not n.index.is_monotonic_increasing or n.index.has_duplicates:raise PublicError('收益归因日期或品种重复')
    if set(d['品种'])!=set(symbols):raise PublicError('收益归因品种范围不符')
    grid=pd.MultiIndex.from_product([n.index,symbols],names=['日期','品种'])
    if set(d.set_index(['日期','品种']).index)!=set(grid):raise PublicError('收益归因未覆盖完整净值日期与品种')
    values=d[COLUMNS[2:]].to_numpy(float)
    if not np.isfinite(values).all():raise PublicError('收益归因含无效数值')
    weight=1/len(symbols)
    if not np.allclose(d['资金权重'],weight,atol=1e-12,rtol=0):raise PublicError('收益归因资金权重不符')
    for raw,contribution in [('品种策略日收益','策略收益贡献'),('品种基准日收益','基准收益贡献')]:
        if np.max(np.abs(d[raw]*d['资金权重']-d[contribution]))>TOLERANCE:raise PublicError('收益贡献与品种收益、权重不符')
    daily=d.groupby('日期')[['策略收益贡献','基准收益贡献']].sum().reindex(n.index)
    expected=n.iloc[:,:2].diff();expected.iloc[0]=n.iloc[0,:2]-1
    error=float(np.max(np.abs(daily.to_numpy()-expected.to_numpy())))
    if error>TOLERANCE:raise PublicError('品种贡献与组合净值逐日对账未通过，最大差异 '+str(error))
    return {'rows':len(d),'dates':len(n),'start':str(n.index.min().date()),'end':str(n.index.max().date()),'components':list(symbols),'max_daily_error':error}

def read_frame(path):
    d=pd.read_excel(path,sheet_name='收益归因',usecols='A:G');d['日期']=pd.to_datetime(d['日期']);return d

def calculate(strategy='commodity',start=None,end=None,window=60,dimension='instrument'):
    if strategy not in TITLES:raise PublicError('策略为equity、commodity或bond')
    if dimension not in ['instrument','factor'] or (dimension=='factor' and strategy!='bond'):raise PublicError('品种归因适用于三个策略；因子归因目前仅支持国债')
    if not isinstance(window,int) or not 1<=window<=3000:raise PublicError('窗口为1至3000个交易日')
    key='bond_factors' if dimension=='factor' else strategy
    relative=store.manifest().get('attribution_files',{}).get(key)
    if not relative:raise PublicError('该策略的收益归因明细尚未发布，不能从方向标签推断贡献')
    d=read_frame(store.read(relative))
    nav=pd.read_excel(store.read('strategies/'+TITLES[strategy]+'净值.xlsx'),sheet_name='净值',index_col=0);nav.index=pd.to_datetime(nav.index)
    check=validate_frame(d,nav,FACTORS if key=='bond_factors' else SYMBOLS[strategy])
    dates=nav.index
    if start and end and pd.Timestamp(start)>pd.Timestamp(end):raise PublicError('开始日期晚于结束日期')
    if start and pd.Timestamp(start)<dates.min():raise PublicError('开始日期早于已发布归因历史')
    if end:dates=dates[dates<=pd.Timestamp(end)]
    dates=dates[dates>=pd.Timestamp(start)] if start else dates[-window:]
    if not len(dates):raise PublicError('所选区间没有已发布归因记录')
    part=d[d['日期'].isin(dates)]
    totals=part.groupby('品种')[['策略收益贡献','基准收益贡献']].sum()
    rows=[{'component':name,'strategy_contribution':float(x.iloc[0]),'benchmark_contribution':float(x.iloc[1]),'excess_contribution':float(x.iloc[0]-x.iloc[1])} for name,x in totals.iterrows()]
    rows.sort(key=lambda x:x['strategy_contribution'],reverse=True)
    sr=float(totals.iloc[:,0].sum());br=float(totals.iloc[:,1].sum())
    return {'strategy':TITLES[strategy],'dimension':dimension,'start':str(dates.min().date()),'end':str(dates.max().date()),'source_end':check['end'],'observations':len(dates),
        'strategy_return':sr,'benchmark_return':br,'excess_return':sr-br,'contributions':rows,
        'positive_contributors':[x for x in rows if x['strategy_contribution']>0],
        'negative_contributors':sorted([x for x in rows if x['strategy_contribution']<0],key=lambda x:x['strategy_contribution']),
        'reconciliation':check,'method':'单利收益实现日口径；贡献已包含资金权重，区间按日相加。乘100后单位为个百分点，不再乘权重或转成复利收益。',
        'notes':(['国债品种仅T；内部3倍信号敞口已体现在收益中，不重复放大。'] if strategy=='bond' else [])+(['因子基准为T基准收益的11等分，用于超额贡献对账，不是各因子独立基准回测。'] if dimension=='factor' else [])}
