import offline_guard
"""固定动作的独立计算进程；所有写操作限制在本skill目录。"""
import argparse,contextlib,json,os,sys,uuid
from pathlib import Path
ROOT=Path(os.environ['XYQUANT_FUTURES_RUNTIME']).resolve()
for name in ['cache','results','tmp','mpl']:(ROOT/'_runtime'/name).mkdir(parents=True,exist_ok=True)
sys.dont_write_bytecode=True
os.environ.update(PYTHONDONTWRITEBYTECODE='1',MPLCONFIGDIR=str(ROOT/'_runtime/mpl'),TMPDIR=str(ROOT/'_runtime/tmp'))
import tempfile
tempfile.tempdir=str(ROOT/'_runtime/tmp')

def guard(event,args):
    paths=[]
    if event=='open':
        path,mode,flags=args
        if (flags or 0)&(os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND):paths=[path]
    elif event in ['os.remove','os.rmdir','os.mkdir','os.chmod','os.rename','os.symlink','os.link']:
        paths=args[:2] if event in ['os.rename','os.symlink','os.link'] else args[:1]
    for p in paths:
        if isinstance(p,(str,bytes,os.PathLike)) and str(p)!='/dev/null' and not Path(p).resolve().is_relative_to(ROOT):
            raise PermissionError('只允许写入指定skill目录')
sys.addaudithook(guard)
import member_offline as member
import research
import attribution
import store
store.pin_active()

def execute(action,params,out):
    if action=='universe':return member.catalog()
    if action=='diagnose':return member.diagnose(output_dir=out,**params)
    if action=='roll_hedge':
        import roll_hedge
        return roll_hedge.calculate(**params)
    if action=='crowding':
        d=member.run(params['symbol'],mode='crowding',date=params.get('date'),windows=params.get('windows') or [60,120,250],output_dir=str(out))
        return d
    if action=='heatmap':
        d=member.run(params['symbol'],mode='heatmap',date=params.get('date'),lookback=params.get('lookback',10),scope=params.get('scope','dominant'),contract=params.get('contract'),output_dir=str(out))
        return {'image_path':d['heatmap']['image_path'],'image_only':True}
    if action=='member_pair':
        lookback=params.get('lookback',10)
        d=member.run(params['symbol'],mode='heatmap',date=params.get('date'),lookback=lookback,output_dir=str(out))
        import pandas as pd
        net=pd.read_csv(out/(d['symbol']+'_会员净持仓.csv'),index_col=0)
        a,b=params['member_a'],params['member_b']
        if a not in net or b not in net:raise member.PublicError('指定会员不在完整样本中，可用会员：'+'、'.join(net.columns))
        import matplotlib;matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        fig,ax=plt.subplots(figsize=(9,4.5));net[[a,b]].plot(ax=ax);fig.tight_layout();p=out/'两家会员净持仓.png';fig.savefig(p,dpi=140);plt.close(fig)
        correlation=net[a].corr(net[b])
        return {'symbol':d['symbol'],'as_of':d['actual_date'],'lookback':lookback,'members':[a,b],'correlation':float(correlation) if pd.notna(correlation) else None,'series':net[[a,b]].reset_index().values.tolist(),'image_path':str(p),'meaning':'净持仓水平相关，非持仓增量或自营观点；常数序列相关性不可计算时返回空值'}
    if action=='signals':return research.signals(**params)
    if action=='basis_history':return research.basis_history(**params)
    if action=='compare':return research.compare(**params,out=out)
    if action=='attribution':return attribution.calculate(**params)
    if action in ['board','pairs']:
        board_keys=['date','annualization','vol_window','min_days']
        snapshot=research.board(**{k:v for k,v in params.items() if k in board_keys})
        (out/'合约快照.json').write_text(json.dumps(snapshot,ensure_ascii=False,allow_nan=False))
        if action=='board':return snapshot
        if action=='pairs':return research.rank_pairs(snapshot,**{k:v for k,v in params.items() if k in ['mode','basis','cost_bps','total_notional','top_n']})
    raise member.PublicError('不支持的动作')

def main():
    p=argparse.ArgumentParser();p.add_argument('action',choices=['universe','diagnose','roll_hedge','crowding','heatmap','member_pair','signals','compare','basis_history','board','pairs','attribution']);a=p.parse_args()
    out=ROOT/'_runtime/results'/uuid.uuid4().hex;out.mkdir()
    try:
        params=json.load(sys.stdin)
        with contextlib.redirect_stdout(sys.stderr):result=execute(a.action,params,out)
        import store
        if isinstance(result,dict):result['publication']={'snapshot':store.manifest()['snapshot'],'created_at':store.manifest()['created_at']}
        print(json.dumps({'ok':True,'result':result},ensure_ascii=False,allow_nan=False))
    except member.PublicError as e:print(json.dumps({'ok':False,'error':str(e)},ensure_ascii=False))
    except Exception as e:
        print('内部计算异常类型：'+type(e).__name__,file=sys.stderr)
        print(json.dumps({'ok':False,'error':'计算未完成，请管理员检查行情覆盖、数据源或计算环境；未返回内部配置。'},ensure_ascii=False))
if __name__=='__main__':main()
