from pathlib import Path
import argparse, json, sys
import numpy as np
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parent))
from engine import LABELS, score
DATA=Path.cwd()/'xyquant-data'/'inputs'/'earnings-score'/'current'
POINTS=[k+'_分' for k in LABELS]+['综合分','有效维度']

def load():
    m=json.loads((DATA/'metadata.json').read_text(encoding='utf8'))
    d=pd.read_parquet(DATA/'factor_snapshot.parquet')
    return m,d,pd.Timestamp(m['as_of'])

def resolve(d,t):
    rows=d[(d.code==t.upper())|(d.code.str[:6]==t)|(d.name==t)]
    if len(rows)!=1: raise ValueError(f'{t} 未唯一匹配本期股票池')
    return rows.index[0]

def show(d,i):
    r=d.loc[i]
    src={1:'预告',2:'快报',3:'正式财报'}.get(r.src,'缺失')
    print(f"\n{r['name']} {r.code} {r.industry_name} | {str(r.pe)[:10]} {src} 公告 {str(r.ann)[:10]} | 综合 {r.综合分:.2f} ({r.有效维度}/5)")
    print(f"单季归母 {r.npq/10000:.4f} 亿元，ROE来源 {r.roe_method}，预约 {r.sched_period} / {str(r.appt)[:10]}")
    for k,label in LABELS.items():
        v=r[k]
        value='缺失' if pd.isna(v) else (f'{v:g}天' if k=='sched_dist' else f'{v:.2f}个百分点' if k=='roe_yoy' else f'{v:.2f}%' if k=='roe_q' else f'{v:.2%}')
        print(label,value,'得分',round(r[k+'_分'],2))
    print(f"上季归母同比 {r.prior:.2%}，事前对数超额 {r.car:.2%}")
    print(f"对照综合分 | 基础 {r.base:.2f} | 仅上季 {r.lag:.2f} | 仅事前 {r.price:.2f} | 双控 {r.both:.2f}")

def simulate(d,i,day,period,mode,value,roe,car):
    r=d.loc[i]
    h=pd.read_parquet(DATA/'quarterly_financials.parquet',filters=[('code','=',r.code)])
    h=h.set_index('pe').sort_index()
    end=day.to_period('Q').end_time.normalize()
    if not period.is_quarter_end or period<r.pe or period>end or period>r.pe+pd.offsets.QuarterEnd():
        raise ValueError('只支持该公司最新报告期或紧接的一季，最晚为缓存日所在季度')
    def lag(n,col='npq'):
        return h[col].get(period-pd.offsets.QuarterEnd(n),np.nan)
    def growth(a,b,limit):
        return np.clip((a-b)/abs(b),-limit,limit) if pd.notna(b) and b!=0 else np.nan
    old=lag(4)
    if mode=='yoy':
        if pd.isna(old) or old==0: raise ValueError('去年同季利润缺失或为零，无法按增速反推')
        profit=old+abs(old)*value/100
    elif mode=='cumulative':
        profit=value*10000-(0 if period.month==3 else lag(1,'profit'))
    else:
        profit=value*10000
    if not np.isfinite(profit): raise ValueError('输入或上季累计利润无效')
    equity=h.loc[h.index<=period,'equity'].dropna()
    if roe is None:
        roe=np.clip(profit*1e6/equity.iloc[-1],-100,100) if len(equity) and equity.iloc[-1]>0 else np.nan
    ttm=profit+sum(lag(j) for j in range(1,4))
    last=sum(lag(j) for j in range(4,8))
    prior=growth(lag(1),lag(5),3) if lag(1,'src')==lag(5,'src')==3 else np.nan
    if car is not None: excess=car/100
    elif period==r.pe: excess=r.car
    else:
        cur=pd.read_parquet(DATA/'current_period.parquet',filters=[('code','=',r.code)]).iloc[0]
        excess=cur.scenario_car if period==cur.scenario_period else np.nan
    if day.month in (8,10) and pd.isna(excess): raise ValueError('缺少该期事前超额，请指定 --car 百分数')
    x=d.copy()
    for k,v in dict(roe_q=roe,roe_yoy=np.clip(roe-lag(4,'roe_q'),-100,100),np_yoy=growth(profit,old,10),
                    q_np_share=profit/ttm if ttm>0 and last>0 else np.nan,prior=prior,car=excess).items():
        x.at[i,k]=v
    result=score(x,day).loc[i]
    print(f"模拟 {period.date()} 单季归母 {profit/10000:.4f}亿元，同比 {result.np_yoy:.2%}，ROE {roe:.3f}%，事前超额 {excess:.2%}，综合 {result.综合分:.2f} ({result.有效维度}/5)")
    print(' | '.join(f'{label} {result[k+"_分"]:.2f}' for k,label in LABELS.items()))

    return result

def main():
    p=argparse.ArgumentParser()
    p.add_argument('stocks',nargs='*')
    p.add_argument('--holdings',help='UTF-8 CSV，code 列为股票代码或简称')
    p.add_argument('--out',help='选中股票的缓存明细 CSV')
    p.add_argument('--period',type=pd.Timestamp)
    g=p.add_mutually_exclusive_group()
    for key in ['yoy','profit','cumulative']: g.add_argument('--'+key,nargs='+',type=float)
    p.add_argument('--roe',type=float)
    p.add_argument('--car',type=float)
    args=p.parse_args()
    m,d,day=load()
    print('离线快照',m['as_of'],'行情',m['trade_date'],'最新入样公告',m['latest_announcement'],'超额行情截至',m['car_through'],'样本',len(d))
    print('当前使用双控' if day.month in (8,10) else '当前使用基础分，双控仅作对照','| nan / NaT 表示缺失')
    if args.holdings: args.stocks+=pd.read_csv(args.holdings,dtype=str,encoding='utf-8-sig')['code'].dropna().str.strip().tolist()
    mode=next((k for k in ['yoy','profit','cumulative'] if getattr(args,k)),None)
    if not args.stocks or (mode and len(args.stocks)!=1): p.error('请输入股票，情景模拟每次限一只')
    if not mode and any(k is not None for k in [args.period,args.car,args.roe]):p.error('情景参数需要同时指定利润或增速')
    ids=[]
    for t in args.stocks:
        try: i=resolve(d,t)
        except ValueError as e: print(e);continue
        ids.append(i)
        show(d,i)
    if not ids:p.error('没有匹配的股票')
    if args.out:d.loc[ids].to_csv(args.out,index=False,encoding='utf-8-sig')
    if mode:
        print('假设其他公司、预约、行业、市值及评分月份不变，ROE采用','权益估算' if args.roe is None else '输入值')
        for value in getattr(args,mode):
            try:simulate(d,ids[0],day,args.period or d.loc[ids[0],'pe'],mode,value,args.roe,args.car)
            except ValueError as e:p.error(str(e))
if __name__=='__main__':main()
