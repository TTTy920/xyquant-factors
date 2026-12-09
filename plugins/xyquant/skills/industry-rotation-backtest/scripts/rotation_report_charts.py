"""Daily NAV charts for the full portfolio study."""
from pathlib import Path

import numpy as np
import pandas as pd

from rotation_charts import chart_series, _plotting


def portfolio_items(study):
    return [(g['label'],g) for g in study.get('groups',[])]+[('top',study)]+(
        [('equal_weight',study['equal_weight'])] if study.get('equal_weight') else [])


def daily_frames(study):
    top=chart_series(study)
    frame=pd.DataFrame(index=top.index)
    for key,p in portfolio_items(study):
        series=chart_series(p)
        if not series.index.equals(top.index) or p.get('baseline_close')!=study.get('baseline_close'):
            raise ValueError('报告组合净值日期或基点不一致，不能拼接比较。')
        frame[key]=series['portfolio']
    if 'benchmark' in top:
        frame['benchmark_800r']=top['benchmark']
        frame['excess_800r']=top['excess']
    if study.get('equal_weight'):
        tr=pd.DataFrame(study['daily']).set_index('date')
        er=pd.DataFrame(study['equal_weight']['daily']).set_index('date')
        tr.index=pd.to_datetime(tr.index);er.index=pd.to_datetime(er.index)
        diff=pd.to_numeric(tr['return'])-pd.to_numeric(er['return'])
        baseline=tr.get('is_baseline',pd.Series(False,index=tr.index)).fillna(False).astype(bool)
        diff=diff.where(~baseline,0.)
        if diff.isna().any() or not np.isfinite(diff).all() or (diff<=-1).any():
            raise ValueError('相对行业等权日收益不可计算，不能绘制超额净值。')
        frame['excess_equal_weight']=(1+diff).cumprod().reindex(frame.index)
    return frame


def export_study_charts(study,out,prefix,labels):
    frame=daily_frames(study)
    matplotlib,plt,mdates,font=_plotting()
    out=Path(out);manifest=[]
    english={'top':'Long industry portfolio','equal_weight':'Equal-weight industries','benchmark_800r':'CSI 800 total return',
             'excess_equal_weight':'Long vs equal weight','excess_800r':'Long vs CSI 800'}
    shown=lambda k: labels.get(k,k) if font else english.get(k,k)
    settings={'font.family':font or 'DejaVu Sans','axes.unicode_minus':False,'svg.fonttype':'path',
              'text.usetex':False,'text.parse_math':False,'font.size':10}
    colors=['#1757B5','#D88128','#697B90','#168277','#9B55A5']
    with matplotlib.rc_context(settings):
        def draw(kind,data,keys,title):
            keys=[k for k in keys if k in data and data[k].notna().any()]
            if not keys:return
            fig,ax=plt.subplots(figsize=(11.8,5.7))
            fig.subplots_adjust(left=.09,right=.97,bottom=.26,top=.84)
            records=[]
            for i,key in enumerate(keys):
                s=data[key].dropna()
                ax.plot(s.index,s.values,lw=2.,color=colors[i%len(colors)],
                        marker='o' if len(s)==1 else None,label=shown(key))
                records.append({'series_key':key,'first':float(s.iloc[0]),'last':float(s.iloc[-1]),'points':len(s)})
            ax.grid(axis='y',color='#E1E7EF');ax.grid(axis='x',visible=False)
            for side in ['top','right']:ax.spines[side].set_visible(False)
            for side in ['left','bottom']:ax.spines[side].set_color('#C7D1DF')
            locator=mdates.AutoDateLocator(minticks=4,maxticks=9)
            ax.xaxis.set_major_locator(locator);ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator))
            ax.axhline(1,color='#BCC8D5',ls='--',lw=.8)
            ax.set_ylabel('净值（同基点）' if font else 'NAV')
            ax.legend(loc='upper left',bbox_to_anchor=(0,-.15),ncol=min(len(keys),5),frameon=False,fontsize=9)
            fig.text(.09,.94,title,fontsize=17,fontweight='bold',color='#173958',ha='left')
            fig.text(.09,.88,f'{study["requested_start"]} — {study["requested_end"]}',color='#536579',fontsize=10)
            png=out/f'{prefix}-{kind}.png';svg=out/f'{prefix}-{kind}.svg'
            try:
                fig.savefig(png,dpi=160,facecolor='white');fig.savefig(svg,facecolor='white')
            finally:plt.close(fig)
            manifest.append({'kind':kind,'name':title,'path':str(png.resolve()),'svg_path':str(svg.resolve()),
                             'series':records,'date_from':str(data.index.min().date()),'date_to':str(data.index.max().date()),
                             'source_sha256':study.get('source',{}).get('sha256')})
        draw('groups-nav',frame,[f'G{i}' for i in range(1,6)],'五分组净值走势' if font else 'Five-group NAV')
        draw('portfolio-nav',frame,['top','equal_weight','benchmark_800r'],'多头行业组合及基准净值' if font else 'Long industry portfolio and benchmarks')
        draw('excess-nav',frame,['excess_equal_weight','excess_800r'],'多头行业组合超额净值' if font else 'Long industry portfolio excess NAV')
    return manifest,frame
