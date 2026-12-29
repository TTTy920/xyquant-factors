"""Only published close data. Signed basis cost is measured against spot notional."""
import pandas as pd
import numpy as np
import store, research, member_offline

def percentile(data, v):
    data=data.sort_values('date')
    if v is None or data.empty:return None
    p=float((data.rate<=v+1e-12).mean())
    return dict(percentile=p,valid_samples=len(data),start=data.date.iloc[0],end=data.date.iloc[-1],
                level='偏低' if p<=.2 else '偏高' if p>=.8 else '居中',short_sample=len(data)<20)

def calculate(symbol='all',date=None,min_days=5,notional=None):
    selected=list(research.INDEX) if symbol.strip().upper() in ('ALL','全部','股指','四个股指') else [member_offline.symbol_code(symbol)]
    if not set(selected)<=set(research.INDEX):raise store.PublicError('仅支持 IH、IF、IC、IM 或对应中文名')
    if notional is not None:notional=research.finite(notional,'现货名义金额（元）',.01,1e16)
    board=research.board(date=date,annualization='calendar365',min_days=min_days)
    ranked=research.rank_pairs(board,mode='calendar',basis='adjusted',cost_bps=0,top_n=100)
    day=board['as_of']
    h=pd.read_csv(store.read('market/adjusted_history.csv'),float_precision='round_trip',keep_default_na=False)
    first=str((pd.Timestamp(day)-pd.DateOffset(years=2)).date())
    h=h[(h.date<=day)&(h.date>=first)&(h.date<h.expiry)].copy()
    h['rate']=(h.futures-h.spot+h.dividend)/h.spot*365/(pd.to_datetime(h.expiry)-pd.to_datetime(h.date)).dt.days
    if not np.isfinite(h.rate).all():raise store.PublicError('合约历史存在无效价格')
    results={}
    def choice(pair):
        if not pair:return None
        s=pair['short_score'];l=pair['long_score']
        why='多头取符合条件的最低年化基差率'+('（贴水最深）' if l<0 else '（无贴水）')
        why+='，空头取最高年化基差率'+('（升水最高）' if s>0 else '（贴水最浅）' if s<0 else '（平水）')
        return dict(long=pair['long'],short=pair['short'],long_rate=l,short_rate=s,
                    spread=s-l,reason=why,near_expiry=bool(pair['long_expiry_warning'] or pair['short_expiry_warning']))
    for u in selected:
        rows=[]
        for x in board['contracts']:
            if x['symbol']!=u:continue
            code=x['contract']; v=x['adjusted_annual_basis']
            pts=x['raw_basis_points']+x['predicted_dividend_points']
            sample=h[h.contract==code]
            if v is not None:
                current=sample[sample.date==day]
                if len(current)!=1 or abs(current.iloc[0].rate-v)>1e-10:
                    raise store.PublicError(code+'当前年化率与历史末值不一致')
            slot=h[(h.symbol==u)&(h.term_slot==x['term_slot'])]
            same=percentile(sample,v)
            if same:
                same['listed']=sample.listed.iloc[0]
                same['covers_listing']=same['start']==same['listed']
            row={k:x[k] for k in ('contract','term_slot','spot_close','futures_close','multiplier','expiry',
                'calendar_days','trading_days_inclusive','remaining_calendar_days_at_check','expiry_warning',
                'eligible','exclusion','predicted_dividend_points','raw_basis_points','adjusted_annual_basis')}
            carry=-pts/x['spot_close'] if v is not None else None
            row.update(adjusted_basis_points=pts,same_contract=same,slot_2y=percentile(slot,v),
                hedge_cost_rate_to_expiry=carry,hedge_cost_per_lot_yuan=-pts*x['multiplier'] if v is not None else None,
                hedge_cost_on_notional_yuan=carry*notional if notional is not None and carry is not None else None,
                hedge_cost_annual=None if v is None else -v,long_excess_annual=None if v is None else -v,
                short_relative_return_annual=v,expired_at_check=x['remaining_calendar_days_at_check']<=0)
            rows.append(row)
        first_pair=next((p for p in ranked['pairs'] if p['long'].startswith(u)),None)
        longer=next((s['pair'] for s in ranked['longer_holding_choices'] if s['symbol']==u),None)
        results[u]=dict(contracts=rows,best_pair=choice(first_pair),alternative_20d=choice(longer),
                        selection='按有效跨期组合的年化基差率差降序取首对' if first_pair else '当前条件没有有效配对')
    return dict(as_of=day,expiry_check_date=board['expiry_check_date'],minimum_calendar_days=min_days,
        notional_yuan=notional,results=results,units='比率及分位为小数，金额为元，按现货等名义敞口估算',
        assumptions='按发布日收盘和发布日剩余自然日年化。假设到期基差收敛、预测分红兑现。相对含分红现货，空头成本和多头超额均为负的调整基差率，成本为负表示增益。未含资金收益、交易摩擦、提前换月及跟踪误差。不是连续展期回测或保证收益。',
        history='同一真实合约上市以来、同品种同期限档近两年，均按当日预测分红及365自然日年化。含当日，有效样本中不高于当前的比例。20%及以下偏低，80%及以上偏高，样本少于20日标记短样本。')
