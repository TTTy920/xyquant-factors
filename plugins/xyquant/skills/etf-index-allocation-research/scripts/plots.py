"""Local figures using exactly the weights and dates returned by the analysis."""
from pathlib import Path
import numpy as np


def setup():
    import matplotlib
    matplotlib.use('Agg')
    from matplotlib import font_manager, pyplot as plt
    available={f.name for f in font_manager.fontManager.ttflist}
    names=[n for n in ('PingFang SC','Microsoft YaHei','SimHei','Noto Sans CJK SC','WenQuanYi Zen Hei','Arial Unicode MS') if n in available]
    plt.rcParams.update({'font.family':'sans-serif','font.sans-serif':names+['DejaVu Sans'],
                         'axes.unicode_minus':False,'axes.spines.top':False,'axes.spines.right':False,
                         'font.size':11,'figure.facecolor':'white','axes.facecolor':'white'})
    return plt


def render(action, result, folder):
    plt=setup();folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    if action=='snapshot':
        rows=[r for r in result['industries'] if r['weight'] is not None]
        fig,ax=plt.subplots(figsize=(10,max(4,len(rows)*.34+2)))
        ax.barh([r['sector'] for r in rows],[r['weight'] for r in rows],color=['#99a3b4' if r['sector']=='未分类' else '#2463a6' for r in rows])
        ax.invert_yaxis();ax.set_xlabel('行业权重（%）')
        for i,r in enumerate(rows):ax.annotate(f"{r['weight']:.2f}%",(r['weight'],i),xytext=(4,0),textcoords='offset points',va='center',fontsize=9)
        ax.margins(x=.18)
        title=f"{result['index_code']} 行业配置 · {result['snapshot_date']}"
        filename='行业权重.png'
    elif action=='compare':
        rows=[r for r in result['changes'] if r['change_bp'] is not None]
        rows.sort(key=lambda r:r['change_bp'])
        fig,ax=plt.subplots(figsize=(10,max(4,len(rows)*.34+2)))
        ax.barh([r['sector'] for r in rows],[r['change_bp'] for r in rows],color=['#be4a49' if r['change_bp']>=0 else '#3c8b73' for r in rows])
        ax.axvline(0,color='#506079',linewidth=.8);ax.set_xlabel('行业权重变化（基点，比较期减基期）')
        title=f"{result['before']['index_code']} 行业变化\n{result['before']['snapshot_date']} → {result['after']['snapshot_date']}"
        filename='行业变化.png'
    elif action=='compare_indices':
        rows=result['changes']
        rows=sorted(rows,key=lambda r:(r['before_weight'] is None,-(r['before_weight'] or 0),r['sector']))
        fig,ax=plt.subplots(figsize=(11,max(4,len(rows)*.43+2)))
        y=np.arange(len(rows))
        ax.barh(y-.18,[r['before_weight'] if r['before_weight'] is not None else np.nan for r in rows],height=.35,color='#2463a6',label=result['base']['index_code'])
        ax.barh(y+.18,[r['after_weight'] if r['after_weight'] is not None else np.nan for r in rows],height=.35,color='#82aacd',label=result['comparison']['index_code'])
        ax.set_yticks(y,[r['sector'] for r in rows]);ax.invert_yaxis();ax.legend();ax.set_xlabel('行业权重（%）')
        title=f"跨指数行业配置 · {result['base']['snapshot_date']}"
        filename='跨指数行业配置.png'
    elif action=='history':
        fig,ax=plt.subplots(figsize=(11,5))
        points=result['points'];y=[p['weight'] if p['weight'] is not None else np.nan for p in points]
        ax.plot(range(len(points)),y,color='#2463a6',marker='o',linewidth=2)
        stride=max(1,len(points)//18);ticks=list(range(0,len(points),stride))
        if len(points)-1 not in ticks:ticks.append(len(points)-1)
        ax.set_xticks(ticks,[points[i]['month'] for i in ticks],rotation=45,ha='right')
        ax.set_ylabel('行业权重（%）');ax.grid(axis='y',color='#e4e9f0')
        title=f"{result['index_code']} · {result['sector']} 月度权重（缺期留空）"
        filename='行业权重趋势.png'
    else:return []
    mode=result.get('classification_mode') or result.get('after',result.get('base',{})).get('classification_mode')
    if mode=='previous_month':title='暂估 · '+title
    ax.set_title(title,pad=16)
    fig.text(.01,.01,'权重口径：'+('可比归一化值' if result['weight_basis']=='normalized' else '原始已知权重')+'；未提供的值不补零',fontsize=9,color='#64748b')
    fig.tight_layout(rect=(0,.035,1,1));target=folder/filename;fig.savefig(target,dpi=160);plt.close(fig)
    return [str(target.resolve())]
