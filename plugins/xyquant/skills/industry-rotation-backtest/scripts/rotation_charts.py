"""Portable NAV charts built exclusively from the exported daily observations."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd


_ENGLISH_FIELDS = {
    '技术面排名':'Technical rank', '基本面排名':'Fundamental rank',
    '资金流排名':'Fund flow rank', '宏观效应排名':'Macro response rank',
    '内生动量排名':'Internal momentum rank', '动量溢出排名':'Spillover momentum rank',
    '领先个股动量排名':'Leading-stock momentum rank', '真实业绩排名':'Realized earnings rank',
    '分析师预测排名':'Analyst expectations rank', '窄基ETF资金流排名':'ETF share-change rank',
    '机构资金流向排名':'Institutional flow rank', '综合排名':'Composite rank',
    '行业轮动策略':'Industry rotation strategy',
}
_COLORS = ['#166534', '#2563eb', '#a16207', '#9333ea', '#dc2626']


def chart_series(result):
    """Keep the reported base and first return; excess is daily-difference compounding."""
    frame = pd.DataFrame(result.get('daily', []))
    if frame.empty or not {'date','period_nav','return'}.issubset(frame):
        raise ValueError('净值图需要日度date、period_nav和return，不能用汇总收益拼造走势。')
    frame.index = pd.DatetimeIndex(pd.to_datetime(frame['date'], errors='raise'))
    if frame.index.has_duplicates or frame.index.isna().any():
        raise ValueError('净值图日期缺失或重复。')
    frame = frame.sort_index()
    nav = pd.to_numeric(frame['period_nav'], errors='raise')
    if nav.isna().any() or not np.isfinite(nav).all() or (nav<=0).any():
        raise ValueError('组合净值缺失、非有限或非正，不能绘图。')
    baseline = frame.get('is_baseline', pd.Series(False,index=frame.index)).fillna(False).astype(bool)
    if baseline.sum()>1 or (baseline.any() and not baseline.iloc[0]):
        raise ValueError('净值图基点必须是唯一的首行。')
    if baseline.any() and not np.isclose(nav.iloc[0],1.,atol=1e-10,rtol=0):
        raise ValueError('区间净值基点不是1，不能与表格口径混用。')
    returns = pd.to_numeric(frame['return'], errors='raise')
    observed = returns.loc[~baseline]
    if observed.isna().any() or not np.isfinite(observed).all() or (observed<=-1).any():
        raise ValueError('日收益缺失或非法，不能绘图。')
    expected = pd.Series(np.cumprod(1+returns.where(~baseline,0.)),index=frame.index)
    if not np.allclose(expected,nav,atol=1e-9,rtol=1e-9):
        raise ValueError('日收益与区间净值无法对账，不能绘制不同口径的曲线。')
    out = pd.DataFrame({'portfolio':nav},index=frame.index)
    bnav = pd.to_numeric(frame.get('benchmark_nav',pd.Series(np.nan,index=frame.index)),errors='raise')
    bvalid = bnav.dropna()
    if not np.isfinite(bvalid).all() or (bvalid<=0).any():
        raise ValueError('基准净值非法，不能绘图。')
    breturn = pd.to_numeric(frame.get('benchmark_return',pd.Series(np.nan,index=frame.index)),errors='raise')
    bobs = breturn.loc[~baseline]
    complete = bool(bnav.notna().all() and bobs.notna().all())
    if complete:
        if not np.isfinite(bobs).all() or (bobs<=-1).any():
            raise ValueError('基准日收益非法，不能绘图。')
        expected_b = pd.Series(np.cumprod(1+breturn.where(~baseline,0.)),index=frame.index)
        if not np.allclose(expected_b,bnav,atol=1e-9,rtol=1e-9):
            raise ValueError('基准日收益与区间净值无法对账。')
        diff = (returns-breturn).where(~baseline,0.)
        if (diff<=-1).any():
            raise ValueError('日超额收益不高于-100%，不能绘制正净值复利曲线。')
        excess = (1+diff).cumprod()
        if not np.isfinite(excess).all() or (excess<=0).any():
            raise ValueError('超额复利净值非法。')
        out['benchmark'] = bnav
        out['excess'] = excess
    return out


def _plotting():
    # Queries without daily data do not depend on the optional plotting runtime.
    try:
        import matplotlib
        matplotlib.use('Agg')
        from matplotlib import pyplot as plt, dates as mdates, font_manager
    except ImportError as exc:
        raise ValueError('生成净值图需要matplotlib；请在运行环境执行 python -m pip install -r requirements.txt。') from exc
    preferred = ['Microsoft YaHei','SimHei','Noto Sans CJK SC','Source Han Sans SC',
                 'PingFang SC','Heiti SC','WenQuanYi Micro Hei','Arial Unicode MS']
    available = {f.name for f in font_manager.fontManager.ttflist}
    font = next((name for name in preferred if name in available),None)
    return matplotlib,plt,mdates,font


def _field_label(field, chinese, fallback='Custom factor'):
    field = str(field)
    if chinese or field.isascii():
        return field[:70]
    return _ENGLISH_FIELDS.get(field,fallback)


def _base_note(result, chinese):
    date = str(result.get('baseline_close') or result['daily'][0]['date'])[:10]
    if result.get('baseline_kind')=='initial_cash':
        return (f'基点：{date}初始资金=1；首日费用计入，未抹去首日收益。' if chinese else
                f'Base: initial cash = 1 on {date}; first-day costs are retained.')
    return (f'基点：{date}收盘净值=1；保留区间首个交易日收益。' if chinese else
            f'Base: close NAV = 1 on {date}; the first period return is retained.')


def export_charts(result, out):
    """Return real PNG/SVG paths and auditable line endpoints for report export."""
    if 'results' in result:
        portfolios = [(f'factor-{i:02d}',r) for i,r in enumerate(result['results'],1)
                      if r.get('status')=='ok' and r.get('daily')]
    elif result.get('daily'):
        portfolios = [('portfolio',result)]
    else:
        return []
    if not portfolios:
        return []
    matplotlib,plt,mdates,font = _plotting()
    chinese = font is not None
    out = Path(out).expanduser().resolve()
    out.mkdir(parents=True,exist_ok=True)
    manifest=[]
    settings={'font.family':font or 'DejaVu Sans','axes.unicode_minus':False,
              'svg.fonttype':'path','font.size':10,'axes.formatter.useoffset':False,
              'text.usetex':False,'text.parse_math':False}
    with matplotlib.rc_context(settings):
        for prefix,p in portfolios:
            field = p.get('field') or p.get('chart_label') or p.get('model',{}).get('name') or 'Portfolio'
            shown = _field_label(field,chinese,'Custom factor' if p.get('field') else 'Portfolio')
            frame = chart_series(p)
            start,end=frame.index[0].strftime('%Y-%m-%d'),frame.index[-1].strftime('%Y-%m-%d')
            requested_start=p.get('requested_start',start)
            requested_end=p.get('requested_end',end)
            base_note=_base_note(p,chinese)
            top_label='多头行业组合' if chinese else 'Long industry portfolio'
            bench_label='中证800全收益' if chinese else 'CSI 800 Total Return'
            source=p.get('source',result.get('source',{}))
            fee=p.get('model',{}).get('fee_bps',0)
            subtitle=(f'测试区间 {requested_start} — {requested_end}  |  单边费用 {fee:g} bps' if chinese else
                      f'Test period {requested_start} — {requested_end}  |  One-way fee {fee:g} bps')

            def draw(kind,title,curves,note,colors):
                fig,ax=plt.subplots(figsize=(11.8,6.1),facecolor='white')
                fig.subplots_adjust(left=.085,right=.975,top=.80,bottom=.255)
                fig.text(.085,.94,shown+' | '+title,fontsize=15,weight='bold',ha='left',parse_math=False)
                fig.text(.085,.885,subtitle,fontsize=10,color='#596579',ha='left',parse_math=False)
                records=[]
                for i,(label,series) in enumerate(curves):
                    ax.plot(series.index,series.values,label=label,color=colors[i%len(colors)],
                            linewidth=2.5 if i==0 else 1.65,alpha=1 if i==0 else .9,
                            marker='o' if len(series)==1 else None)
                    records.append({'label':label,'first_date':series.index[0].strftime('%Y-%m-%d'),
                                    'last_date':series.index[-1].strftime('%Y-%m-%d'),
                                    'first_nav':float(series.iloc[0]),'last_nav':float(series.iloc[-1]),
                                    'observations':len(series)})
                ax.axhline(1.,color='#94a3b8',linestyle='--',linewidth=.9,zorder=0)
                ax.set_ylabel('净值（基点=1）' if chinese else 'NAV (base = 1)')
                locator=mdates.AutoDateLocator(minticks=3,maxticks=7)
                ax.xaxis.set_major_locator(locator)
                ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator))
                ax.grid(axis='y',color='#e2e8f0',linewidth=.75)
                ax.spines[['top','right']].set_visible(False)
                ax.spines[['left','bottom']].set_color('#cbd5e1')
                ax.tick_params(colors='#334155',labelsize=9)
                ax.margins(x=.015,y=.10)
                ax.legend(loc='upper left',bbox_to_anchor=(0.,-.14),ncol=min(len(curves),5),
                          frameon=False,fontsize=9,borderaxespad=0.)
                fig.text(.085,.095,base_note,fontsize=9,color='#475569',ha='left',parse_math=False)
                fig.text(.085,.05,note,fontsize=8.5,color='#475569',ha='left',parse_math=False)
                png=out/f'{prefix}-{kind}.png'
                svg=out/f'{prefix}-{kind}.svg'
                try:
                    fig.savefig(png,dpi=160,facecolor='white')
                    fig.savefig(svg,facecolor='white')
                finally:
                    plt.close(fig)
                manifest.append({'field':str(field),'name':shown+' | '+title,'kind':kind,
                                 'path':str(png),'svg_path':str(svg),'date_from':start,'date_to':end,
                                 'requested_start':requested_start,'requested_end':requested_end,
                                 'base_note':base_note,'note':note,'series':records,
                                 'font':font or 'DejaVu Sans','language':'zh' if chinese else 'en',
                                 'source_sha256':source.get('sha256')})

            groups=p.get('groups',[])
            if groups:
                curves=[]
                for g in groups:
                    gs=chart_series(g)
                    if not gs.index.equals(frame.index) or g.get('baseline_close')!=p.get('baseline_close'):
                        raise ValueError('分组净值日期或基点与TOP组合不同，不能合并绘图。')
                    curves.append((g.get('label',f'G{g["group"]}'),gs['portfolio']))
                draw('groups-nav','五分组净值' if chinese else 'Five-group NAV',curves,
                     'G1为排序最优组，G5为最弱组；各组等权调仓，期间权重随收益漂移。' if chinese else
                     'G1: best factor rank; G5: weakest. Equal-weight at rebalances; weights drift between them.',_COLORS)
            curves=[(top_label,frame['portfolio'])]
            if 'benchmark' in frame:
                curves.append((bench_label,frame['benchmark']))
                note='组合与基准使用同一基点；曲线使用完整日度净值，未按年重置。' if chinese else 'Portfolio and benchmark share one base; daily NAV stays continuous across years.'
            else:
                note='基准数据不完整：仅展示组合，不绘制基准或超额净值。' if chinese else 'Benchmark unavailable/incomplete: portfolio only; no benchmark or excess NAV is fabricated.'
            draw('portfolio-nav',f'{top_label}与基准净值' if chinese else f'{top_label} vs benchmark NAV',curves,note,['#1d4ed8','#64748b'])
            if 'excess' in frame:
                draw('excess-nav','复利超额净值' if chinese else 'Compounded excess NAV',
                     [('每日收益差复利' if chinese else 'Daily return-difference compounding',frame['excess'])],
                     '超额净值 = ∏(1 + 组合日收益 − 基准日收益)；不是组合/基准净值比。' if chinese else
                     'Excess NAV = product(1 + portfolio return − benchmark return); not a NAV ratio.',['#7c3aed'])
    return manifest
