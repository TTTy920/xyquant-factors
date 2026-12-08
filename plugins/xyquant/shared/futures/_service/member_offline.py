"""从已发布指标历史和会员净持仓计算分位、相关矩阵。"""
import json,re
from pathlib import Path
import numpy as np
import pandas as pd
import store
from store import PublicError
from plots import draw
ALIASES={'豆粕':'M','螺纹钢':'RB','白银':'AG','沪铜':'CU','燃油':'FU','甲醇':'MA','PTA':'TA','PVC':'V','上证50':'IH','沪深300':'IF','中证500':'IC','中证1000':'IM'}
FIN={'IH','IF','IC','IM','T','TL'}
def symbol_code(value):
    code=ALIASES.get(value.strip(),value.strip().upper())
    if not re.fullmatch('[A-Z]{1,3}',code):raise PublicError('品种代码无效')
    return code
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
    p=out/(symbol+'多空热力图.png');draw(corr,d.iloc[-1],symbol,info.get('contract'),list(d.index),min(5,len(corr)),{}, {},p)
    result.update(actual_date=str(d.index[-1].date()),heatmap={'image_path':str(p),'window_trading_days':lookback,'contract':info.get('contract'),'complete_members':len(corr)})
    return result
