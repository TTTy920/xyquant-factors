"""从已发布指标历史和会员净持仓计算分位、相关矩阵。"""
import json,re
from pathlib import Path
import numpy as np
import pandas as pd
import store
from store import PublicError
from plots import draw
ALIASES={'豆粕':'M','螺纹钢':'RB','白银':'AG','沪铜':'CU','燃油':'FU','甲醇':'MA','PTA':'TA','PVC':'V','上证50':'IH','沪深300':'IF','中证500':'IC','中证1000':'IM'}
FIN={'IH','IF','IC','IM','T','TL','TF','TS'}

def catalog():
    return store.json_file('universe.json')

def normalize(value):
    import unicodedata
    name=re.sub(r'\s+','',unicodedata.normalize('NFKC',value)).upper()
    return re.sub(r'(?:股指期货|期货|主力合约|主力)$','',name)

def symbol_code(value):
    manifest=store.manifest()
    products=catalog()['products'] if 'universe.json' in manifest['files'] else None
    return resolve_symbol(value,products,manifest.get('member_symbols'))

def resolve_symbol(value,products=None,member_symbols=None):
    name=normalize(value)
    if products is None:
        code=ALIASES.get(name,name)
        if re.fullmatch('[A-Z]{1,3}',code) and (member_symbols is None or code in member_symbols):return code
        raise PublicError('当前批次未覆盖该品种')
    for p in products:
        if name in {normalize(v) for v in [p['symbol'],p['name'],*p['aliases']]}:
            return p['symbol']
    raise PublicError('本周研究数据未覆盖该品种。可查询品种为'+'、'.join(p['name']+'('+p['symbol']+')' for p in products))

def run(symbol,mode='crowding',date=None,windows=None,lookback=10,scope='dominant',contract=None,output_dir=None):
    symbol=symbol_code(symbol);out=Path(output_dir);info=store.json_file('members/'+symbol+'/meta.json')
    result={'ok':True,'symbol':symbol,'requested_date':date,'data_source':'服务器已发布数据包','snapshot':store.manifest()['snapshot'],'warnings':[]}
    if mode=='crowding':
        windows=windows or [60,120,250]
        if len(windows)>8 or any(not isinstance(w,int) or not 3<=w<=750 for w in windows):raise PublicError('分位窗口范围3至750交易日，至多8个')
        d=pd.read_csv(store.read('members/'+symbol+'/crowding1.csv'),index_col=0);d.index=pd.to_datetime(d.index)
        if date:
            if pd.Timestamp(date) not in d.index:raise PublicError('所选日期的拥挤度没有发布')
            d=d.loc[:pd.Timestamp(date)]
        if d.empty:raise PublicError('指标历史为空')
        calendar=pd.DatetimeIndex(store.json_file('calendar.json'))
        last=d.index[-1];current=float(d.iloc[-1,0]);stats=[]
        past=calendar[calendar<=last]
        for w in windows:
            required=past[-w:];values=d.iloc[:,0].reindex(required).dropna()
            if not len(required):raise PublicError('数据包未提供对应交易日历')
            stats.append({'window_trading_days':w,'window_start':str(required[0].date()),'valid_samples':len(values),'missing_samples':w-len(values),'percentile':float((values<=current).mean()) if len(values) else None})
        if any(x['missing_samples'] for x in stats):
            result['warnings'].append('分位按窗口内实际有效样本计算；无定义或未发布日不填零、不沿用前值。样本明细用于计算核对，默认回答不主动展开。')
        result.update(actual_date=str(last.date()),crowding={'value':current,'indicator':'crowdedness_1','percentiles':stats,'meaning':'既定筛选会员净多/双边持仓，未平滑；分位含当日，仅基于已发布历史，不能作为直接交易方向'})
        return result
    if not isinstance(lookback,int) or not 3<=lookback<=250:raise PublicError('相关窗口为3至250交易日')
    if scope!=info.get('scope','dominant') or (contract and contract!=info.get('contract')):raise PublicError('该合约范围未发布，请管理员补充相应会员序列')
    d=pd.read_csv(store.read('members/'+symbol+'/net.csv'),index_col=0);d.index=pd.to_datetime(d.index)
    if date:
        if pd.Timestamp(date) not in d.index:raise PublicError('所选会员持仓日期未发布')
        d=d.loc[:pd.Timestamp(date)]
    if len(d)<lookback:raise PublicError('已发布会员序列不足'+str(lookback)+'个交易日，请管理员补充')
    d=d.tail(lookback).dropna(axis=1);d=d.reindex(columns=d.iloc[-1].sort_values().index)
    if len(d.columns)<2:raise PublicError('完整会员样本不足')
    corr=d.corr();d.to_csv(out/(symbol+'_会员净持仓.csv'),encoding='utf-8-sig')
    name=next((p['name'] for p in catalog()['products'] if p['symbol']==symbol),symbol) if 'universe.json' in store.manifest()['files'] else symbol
    p=out/(symbol+'多空热力图.png');draw(corr,d.iloc[-1],symbol,info.get('contract'),list(d.index),min(5,len(corr)),{}, {},p,extra_note=name)
    result.update(actual_date=str(d.index[-1].date()),heatmap={'image_path':str(p),'window_trading_days':lookback,'contract':info.get('contract'),'complete_members':len(corr)})
    return result


def diagnose(symbol,date=None,output_dir=None,windows=None):
    code=symbol_code(symbol)
    crowd=run(code,'crowding',date,windows,output_dir=output_dir)
    heat=run(code,'heatmap',date,lookback=10,output_dir=output_dir)
    if crowd['actual_date']!=heat['actual_date']:raise PublicError('所选日期两项数据不一致')
    product=next(p for p in catalog()['products'] if p['symbol']==code)
    net=pd.read_csv(Path(output_dir)/(code+'_会员净持仓.csv'),index_col=0)
    corr=net.corr()
    pairs=[(float(corr.iloc[i,j]),corr.columns[i],corr.columns[j]) for i in range(len(corr)) for j in range(i) if np.isfinite(corr.iloc[i,j])]
    if not pairs:raise PublicError('没有可计算的会员相关系数')
    def describe(item):
        v,a,b=item
        return {'members':[a,b],'correlation':v}
    c=crowd['crowding']
    side='偏净多' if c['value']>0 else ('偏净空' if c['value']<0 else '多空平衡')
    values=[x[0] for x in pairs]
    msg=[f"入选会员{side}，拥挤度指标1为{c['value']:.2%}。"]
    for w in c['percentiles']:
        q=w['percentile']
        level='偏高' if q>=.8 else '偏低' if q<=.2 else '居中'
        msg.append(f"近{w['window_trading_days']}个交易日处于{q:.1%}分位，"+(level+'。' if w['valid_samples']>=20 else '样本较短。'))
    v,a,b=max(pairs)
    msg.append(f"近10个交易日，会员净持仓水平两两相关系数的均值为{np.mean(values):.2f}，最高为{a}与{b}的{v:.2f}。")
    if min(values)<0:
        v,a,b=min(pairs)
        msg.append(f"{a}与{b}的相关系数为{v:.2f}，净持仓走势呈负相关。")
    msg.append('相关性反映净持仓走势的同步程度，不能据此推断持仓方向或会员自营观点。')
    crowd.update(product=product,heatmap=heat['heatmap'],interpretation=''.join(msg),
        synchronization={'window_start':net.index[0],'window_end':net.index[-1],
        'mean_pair_correlation':float(np.mean(values)),'highest':describe(max(pairs)),'lowest':describe(min(pairs))})
    crowd['image_path']=crowd['heatmap'].pop('image_path')
    return crowd
