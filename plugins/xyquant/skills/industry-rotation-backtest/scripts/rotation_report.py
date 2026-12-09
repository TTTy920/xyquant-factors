"""Portable HTML report and typed Excel evidence from a completed study.

The workbook is an immutable backtest snapshot, not an Excel strategy engine.
All business calculations remain in the tested study/evaluation modules.
"""
from __future__ import annotations

import base64
from datetime import date, datetime
from html import escape
import math
from pathlib import Path

from rotation_report_charts import export_study_charts, portfolio_items


METRICS=[('total_return','区间收益'),('annualized_return_252','年化收益'),
         ('annualized_volatility_252','年化波动'),('max_drawdown','最大回撤'),
         ('return_risk_ratio','收益风险比'),('return_drawdown_ratio','收益回撤比'),
         ('monthly_win_rate','月度胜率'),('complete_months','完整月数')]
RATIOS={'return_risk_ratio','return_drawdown_ratio'}
ORDER=[f'G{i}' for i in range(1,6)]+['top','equal_weight','benchmark_800r','excess_equal_weight','excess_800r']
SOURCE='来源：兴证金工'


def _text(value):
    return '' if value is None else str(value)


def _display(value,key):
    if value is None or isinstance(value,float) and not math.isfinite(value):return '不可计算'
    if key in RATIOS:return f'{value:.2f}'
    if key=='complete_months':return str(int(value))
    return f'{value:.2%}'


def _heat_color(value,limit):
    if value is None:return '#F4F6F8'
    t=min(abs(float(value))/limit,1) if limit else 0
    end=(239,153,149) if value>=0 else (151,184,227)
    return '#'+''.join(f'{round(255+(x-255)*t):02X}' for x in end)


def _table(headers,rows,heat_columns=(),heat_limit=1,row_keys=None):
    html=['<div class="scroll"><table><thead><tr>']
    html.extend('<th>'+escape(_text(h))+'</th>' for h in headers)
    html.append('</tr></thead><tbody>')
    for ri,row in enumerate(rows):
        attr='' if row_keys is None else ' data-series="'+escape(row_keys[ri],quote=True)+'"'
        html.append('<tr'+attr+'>')
        for i,value in enumerate(row):
            style=''
            if i in heat_columns:
                style=' style="background:'+_heat_color(value,heat_limit)+'"'
                value=_display(value,'total_return')
            html.append('<td'+style+'>'+escape(_text(value))+'</td>')
        html.append('</tr>')
    html.append('</tbody></table></div>')
    return ''.join(html)


def _parameters(study):
    model=study.get('model',{})
    rows=[['回测区间',f'{study["requested_start"]} 至 {study["requested_end"]}']]
    universe=model.get('universe') or study.get('source',{}).get('universe')
    if universe:
        from rotation_universe import universe_label
        rows.insert(0,['行业体系',universe_label(universe)])
    if model.get('factors'):
        factors=[]
        for f in model['factors']:
            label=f'{f["field"]}权重{f["weight"]*100:g}%'
            if f.get('source')!='builtin' or f.get('direction')!='lower':
                label+='（'+('数值越小越优' if f['direction']=='lower' else '数值越大越优')+'）'
            factors.append(label)
        rows.append(['因子','；'.join(factors)])
    if model.get('mode') in {'workbook','original'}:rows.append(['模型','兴证金工行业轮动模型'])
    selected=_holding_count(study.get('holdings',[]))
    candidates=_holding_count(study.get('equal_weight',{}).get('holdings',[]))
    rows.append(['选取行业数',selected+'/'+candidates])
    if 'group_selection' in model:rows.append(['指定分组','G'+str(model['group_selection']['group'])])
    allocation=model.get('allocation',{})
    allocation_text='等权' if allocation.get('method')=='equal' else '按排名分配：'+', '.join(f'{w:.2%}' for w in allocation.get('weights',[]))
    if model.get('mode') in {'workbook','original'}:allocation_text='工作簿内行业轮动策略目标权重'
    rows.append(['多头持仓分配',allocation_text])
    if model.get('industries'):rows.append(['限定行业','、'.join(model['industries'])])
    freq={'workbook':'底稿信号日期','signal_dates':'所选因子信号更新日','weekly':'每周末交易日','monthly':'每月末交易日','daily':'每日'}
    rows.extend([['调仓频率',freq.get(model.get('rebalance'),'工作簿内行业轮动策略调仓日')],
                 ['单边交易费用',f'{model.get("fee_bps",0):g} bps']])
    if model.get('missing_policy') in {'available','drop_industry'}:
        rows.append(['缺失处理',{'available':'按可用因子重新归一化','drop_industry':'剔除所需因子缺失行业'}[model['missing_policy']]])
    if model.get('max_signal_age_days') is not None:
        rows.append(['信号最大有效期',f'{model["max_signal_age_days"]}个日历日'])
    return rows


def _holding_count(holdings):
    counts={}
    for h in holdings:counts.setdefault(h['rebalance_date'],set()).add(h['industry'])
    values={len(codes) for codes in counts.values()}
    if not values:return '无法确定'
    return str(next(iter(values))) if len(values)==1 else f'{min(values)}–{max(values)}'


def _top_note(study):
    model=study.get('model',{})
    if model.get('mode') in {'workbook','original'}:
        return '注：多头行业组合按兴证金工行业轮动模型的目标持仓及权重构建。'
    group=model.get('group_selection')
    if group:
        selection=f'综合排名分为{group["groups"]}组后的G{group["group"]}行业'
    else:
        count=_holding_count(study.get('holdings',[]))
        selection=f'综合排名最靠前的{count}个行业'
    allocation=model.get('allocation',{})
    if allocation.get('method')=='equal':rule='等权持有'
    else:rule='按排名依次配置'+ '、'.join(f'{w*100:g}%' for w in allocation.get('weights',[]))
    return f'注：多头行业组合为{selection}，{rule}。'


def _year_label(row):
    return str(row['year'])+('（部分）' if row.get('partial_year') else '')


def _annual_panel(p,index):
    # All rows are delivered in HTML; JavaScript progressively enables filtering.
    # No user-provided label or identifier is interpolated into executable code.
    control=f'annual-filter-{index}'
    parts=['<div class="annual-panel"><div class="filter-control" hidden>',
           f'<label for="{control}">组合：</label><select id="{control}" class="annual-filter">',
           '<option value="all">全部组合</option>']
    available={row['series_key'] for row in p['annual']}
    for key in p['keys']:
        if key not in available:continue
        selected=' selected' if key=='top' else ''
        parts.append(f'<option value="{escape(key,quote=True)}"{selected}>{escape(p["labels"][key])}</option>')
    parts.append('</select></div>')
    parts.append(_table(['年度','组合',*[v for k,v in METRICS]],
        [[_year_label(r),r['series_label'],*[_display(r.get(k),k) for k,v in METRICS]] for r in p['annual']],
        row_keys=[r['series_key'] for r in p['annual']]))
    parts.append('</div>')
    return ''.join(parts)


ANNUAL_FILTER_SCRIPT='''<script>
document.querySelectorAll('.annual-panel').forEach(function (panel) {
    const select = panel.querySelector('.annual-filter');
    const rows = panel.querySelectorAll('tbody tr[data-series]');
    function applyFilter() {
        rows.forEach(function (row) {
            row.hidden = select.value !== 'all' && row.dataset.series !== select.value;
        });
    }
    select.addEventListener('change', applyFilter);
    applyFilter();
    panel.querySelector('.filter-control').hidden = false;
});
</script>'''


def _latest(study):
    rows=[]
    for key,p in portfolio_items(study):
        holdings=p.get('holdings',[])
        if not holdings:continue
        last=max(h['rebalance_date'] for h in holdings)
        for h in holdings:
            if h['rebalance_date']==last:rows.append((key,h))
    return rows


def _prepare(result,out):
    from rotation_study import study_rows
    studies=[r for r in result.get('results',[]) if r.get('status')=='ok' and r.get('study_version')] if 'results' in result else [result]
    prepared=[];charts=[]
    for i,study in enumerate(studies,1):
        summary,annual,monthly=study_rows(study)
        labels={r['series_key']:r['series_label'] for r in summary}
        for key in ORDER:labels.setdefault(key,key)
        name=study.get('field') or study.get('model',{}).get('name') or ('行业轮动策略' if study.get('model',{}).get('mode') in {'workbook','original'} else '自定义行业轮动组合')
        manifest,nav=export_study_charts(study,out,f'study-{i:02d}',labels)
        for item in manifest:item['study']=name
        charts.extend(manifest)
        keys=[k for k in ORDER if k in labels]
        years=sorted({r['year'] for r in annual})
        heat=[]
        for year in years:
            block={r['series_key']:r for r in annual if r['year']==year}
            partial=any(r.get('partial_year',False) for r in block.values())
            heat.append([_year_label({'year':year,'partial_year':partial})]+[block.get(k,{}).get('total_return') for k in keys])
        limit=max([abs(v) for row in heat for v in row[1:] if v is not None]+[.01])
        prepared.append({'name':name,'study':study,'summary':summary,'annual':annual,'monthly':monthly,
                         'labels':labels,'keys':keys,'heat':heat,'heat_limit':limit,'charts':manifest,
                         'nav':nav,'params':_parameters(study),'latest':_latest(study)})
    common_limit=max([p['heat_limit'] for p in prepared]+[.01])
    for p in prepared:p['heat_limit']=common_limit
    return prepared,charts


def _html(prepared,workbook_name):
    parts=['<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>行业轮动回测报告</title>',
           '<style>body{margin:0;background:#f2f5fa;color:#192b40;font-family:"Microsoft YaHei",Arial,sans-serif;line-height:1.65}main{max-width:1380px;margin:24px auto;padding:32px;background:#fff;border-radius:12px}h1{font-size:27px}h2{font-size:21px;margin-top:34px}h3{font-size:17px}p{margin:12px 0}.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:13px}th{background:#193c5d;color:white}th,td{padding:9px 12px;text-align:right;white-space:nowrap;border-bottom:1px solid #dce5ee}th:first-child,td:first-child{text-align:left}tbody tr:nth-child(even){background:#f5f8fc}.note{font-size:13px;color:#57697e}.params td{text-align:left;white-space:normal}.params td:first-child{width:170px}.chart{width:100%;height:auto}a{color:#1d5aa0}footer{border-top:1px solid #dce5ee;margin-top:28px;padding-top:14px;color:#57697e}.compact-holdings td{text-align:left;white-space:normal}.compact-holdings td:first-child{width:130px;white-space:nowrap}.filter-control{margin:12px 0}.annual-filter{font:inherit;color:#192b40;background:#fff;border:1px solid #b7c9da;border-radius:5px;padding:6px 30px 6px 10px;max-width:100%}[hidden]{display:none!important}@media print{body{background:white}main{margin:0;padding:6px}h2{break-after:avoid}.chart{break-inside:avoid}}</style></head><body><main>',
           '<h1>行业轮动回测报告</h1>',f'<p><a href="{escape(workbook_name)}">下载Excel底稿</a></p>']
    if not prepared:parts.append('<p>目前的数据无法给出明确答案：没有可交付的完整回测结果。</p>')
    for index,p in enumerate(prepared,1):
        study=p['study'];labels=p['labels']
        parts.extend(['<section><h2>'+escape(p['name'])+'</h2>','<h3>1. 模型参数及设定</h3><div class="params">',
                      _table(['项目','设定'],p['params']),'</div>'])
        if study.get('grouping_status')=='unavailable':parts.append('<p class="note">五分组不可计算：'+escape(study.get('grouping_unavailable_reason') or '当前数据不支持')+'</p>')
        parts.extend(['<h3>2. 全区间表现</h3>',_table(['组合',*[v for k,v in METRICS]],
                      [[r['series_label'],*[_display(r.get(k),k) for k,v in METRICS]] for r in p['summary']]),
                      '<p class="note">'+escape(_top_note(study))+'</p>',
                      '<h3>3. 分年度收益表现</h3>',_table(['年度',*[labels[k] for k in p['keys']]],p['heat'],range(1,len(p['keys'])+1),p['heat_limit'])])
        missing=[r for r in p['summary'] if r.get('status')=='unavailable']
        if missing:parts.append('<p class="note">'+escape('；'.join(r['series_label']+'：'+r.get('unavailable_reason','目前的数据无法给出明确答案') for r in missing))+'</p>')
        parts.append('<h3>4. 净值走势</h3>')
        for chart in p['charts']:
            encoded=base64.b64encode(Path(chart['path']).read_bytes()).decode('ascii')
            parts.append(f'<img class="chart" alt="{escape(chart["name"])}" src="data:image/png;base64,{encoded}">')
        parts.append('<h3>5. 最新一期持仓</h3>')
        top=[h for key,h in p['latest'] if key=='top']
        if top:
            parts.append('<p>目标配置日期：'+escape(top[0]['rebalance_date'])+'</p>')
            parts.append(_table(['组合名次','行业代码','行业','目标权重'],[[h['rank'],h['industry'],h.get('industry_name',h['industry']),_display(h['target_weight'],'weight')] for h in top]))
        else:parts.append('<p>没有可用的目标持仓记录。</p>')
        other=[(key,h) for key,h in p['latest'] if key!='top']
        if other:
            compact=[]
            for key in ORDER:
                block=[h for k,h in other if k==key]
                if not block:continue
                label=labels[key]
                if not top or block[0]['rebalance_date']!=top[0]['rebalance_date']:
                    label+='（'+block[0]['rebalance_date']+'）'
                ordered=sorted(block,key=lambda h:(h.get('rank') is None,h.get('rank') or 0,str(h['industry'])))
                compact.append([label,'、'.join(h.get('industry_name',h['industry']) for h in ordered)])
            parts.extend(['<h4>分组及行业等权持仓</h4><div class="compact-holdings">',_table(['组合','行业'],compact),'</div>'])
        parts.extend(['<h3>6. 分年度完整回测指标</h3>',_annual_panel(p,index),'</section>'])
    parts.extend([f'<footer>{SOURCE}</footer>','</main>',ANNUAL_FILTER_SCRIPT,'</body></html>'])
    return '\n'.join(parts)


def _safe(value):
    if isinstance(value,str) and value.lstrip().startswith(('=','+','-','@')):return "'"+value
    if isinstance(value,float) and not math.isfinite(value):return None
    if hasattr(value,'to_pydatetime'):return value.to_pydatetime()
    if hasattr(value,'item'):return value.item()
    return value


def _write_workbook(prepared,path):
    from openpyxl import Workbook,load_workbook
    from openpyxl.styles import Alignment,Font,PatternFill,Border,Side
    from openpyxl.formatting.rule import ColorScaleRule
    from openpyxl.utils import get_column_letter
    from openpyxl.workbook.properties import CalcProperties
    wb=Workbook();wb.remove(wb.active)
    wb.calculation=CalcProperties(calcMode='autoNoTable',iterate=True,iterateCount=100,iterateDelta=.001)
    wb._named_styles[0].font=Font(name='Microsoft YaHei',size=10)
    def sheet(name,headers,rows,formats=None):
        ws=wb.create_sheet(name);last=len(headers)+1
        ws.sheet_view.showGridLines=False;ws.sheet_view.zoomScale=90
        ws['B2']=name;ws['B2'].font=Font(name='Microsoft YaHei',size=14,bold=True,color='173958')
        ws['B3']=name;ws['B5']='回测结果快照';ws['B6']=SOURCE if name=='全区间表现' else None
        ws.column_dimensions['A'].width=2
        for col in range(2,last+1):
            ws.column_dimensions[get_column_letter(col)].width=26 if col in (2,3) else 17
            ws.cell(2,col).border=Border(bottom=Side(style='thin',color='B7C9DA'))
        for col,value in enumerate(headers,2):ws.cell(7,col,_safe(value))
        for ri,row in enumerate(rows,8):
            for ci,value in enumerate(row,2):ws.cell(ri,ci,_safe(value))
        for row in ws.iter_rows(min_row=3,max_row=max(ws.max_row,7),min_col=2,max_col=last):
            for cell in row:
                cell.font=Font(name='Microsoft YaHei',size=10,color='192B40')
                cell.alignment=Alignment(vertical='center',horizontal='right' if isinstance(cell.value,(int,float)) else 'left')
                if isinstance(cell.value,(date,datetime)):cell.number_format='yyyy-mm-dd'
        for col in range(2,last+1):
            cell=ws.cell(7,col)
            cell.fill=PatternFill('solid',fgColor='193C5D');cell.font=Font(name='Microsoft YaHei',size=10,bold=True,color='FFFFFF')
            cell.alignment=Alignment(horizontal='center',vertical='center',wrap_text=True)
        ws.row_dimensions[7].height=30
        for row in range(8,ws.max_row+1):
            lines=1
            for col in range(2,last+1):
                cell=ws.cell(row,col)
                if isinstance(cell.value,str):
                    width=ws.column_dimensions[cell.column_letter].width
                    # CJK glyphs use roughly two Latin character widths.
                    length=sum(2 if ord(c)>255 else 1 for c in cell.value)
                    lines=max(lines,math.ceil(length/max(width-2,1)))
                    cell.alignment=Alignment(horizontal='left',vertical='center',wrap_text=True)
            ws.row_dimensions[row].height=14*lines+4
            if row%2==0:
                for col in range(2,last+1):ws.cell(row,col).fill=PatternFill('solid',fgColor='F3F7FB')
        for column,fmt in (formats or {}).items():
            for row in range(8,ws.max_row+1):
                ws.cell(row,column+2).number_format=fmt
                ws.cell(row,column+2).alignment=Alignment(horizontal='right',vertical='center')
        ws.freeze_panes='D8';ws.auto_filter.ref=f'B7:{get_column_letter(last)}{max(7,ws.max_row)}'
        ws.page_setup.orientation='landscape';ws.page_setup.fitToWidth=1;ws.page_setup.fitToHeight=0
        ws.sheet_properties.pageSetUpPr.fitToPage=True
        ws.page_margins.left=ws.page_margins.right=ws.page_margins.top=ws.page_margins.bottom=.25
        ws.print_title_rows='1:7';ws.print_area=f'B2:{get_column_letter(last)}{ws.max_row}'
        return ws
    def metric_values(r):return [r.get(k) for k,v in METRICS]
    def metric_formats(offset):return {offset+i:('0' if k=='complete_months' else '0.00' if k in RATIOS else '0.00%') for i,(k,v) in enumerate(METRICS)}
    summary=[[p['name'],r['series_label'],*metric_values(r)] for p in prepared for r in p['summary']]
    sheet('全区间表现',['模型','组合',*[v for k,v in METRICS]],summary,metric_formats(2))
    heat_rows=[];ranges=[];position=8
    for p in prepared:
        for row in p['heat']:heat_rows.append([p['name'],row[0],*row[1:]])
        ranges.append((position,position+len(p['heat'])-1,p['heat_limit']));position+=len(p['heat'])
    standard_labels=[f'G{i}' for i in range(1,6)]+['多头行业组合','行业等权','中证800R','多头相对行业等权超额','多头相对中证800R超额']
    heat=sheet('年度收益',['模型','年度',*standard_labels],heat_rows,{i:'0.00%' for i in range(2,12)})
    for first,last,limit in ranges:
        if last>=first:heat.conditional_formatting.add(f'D{first}:M{last}',ColorScaleRule(start_type='num',start_value=-limit,start_color='97B8E3',mid_type='num',mid_value=0,mid_color='FFFFFF',end_type='num',end_value=limit,end_color='EF9995'))
    heat['B5']='年度累计收益'
    def as_date(value):return datetime.fromisoformat(str(value)[:10]) if value else None
    annual=[[p['name'],r['year'],r['series_label'],as_date(r.get('first_return_date')),as_date(r.get('last_return_date')),bool(r.get('partial_year')),*metric_values(r)] for p in prepared for r in p['annual']]
    sheet('年度完整指标',['模型','年度','组合','收益起日','收益止日','部分年度',*[v for k,v in METRICS]],annual,metric_formats(6))
    params=sheet('模型参数',['模型','参数','设定'],[[p['name'],*row] for p in prepared for row in p['params']])
    params.column_dimensions['D'].width=95
    for ri in range(8,params.max_row+1):
        lines=max(math.ceil(sum(2 if ord(c)>255 else 1 for c in str(params.cell(ri,col).value or ''))/
                            max(params.column_dimensions[params.cell(ri,col).column_letter].width-2,1)) for col in (2,3,4))
        params.row_dimensions[ri].height=14*max(lines,1)+4
    latest=[];holdings=[];daily=[];monthly=[]
    for p in prepared:
        for key,h in p['latest']:
            latest.append([p['name'],p['labels'][key],datetime.fromisoformat(h['rebalance_date']),h['rank'],h.get('industry_name',h['industry']),h['industry'],h['target_weight']])
        for key,portfolio in portfolio_items(p['study']):
            for h in portfolio.get('holdings',[]):holdings.append([p['name'],p['labels'][key],datetime.fromisoformat(h['rebalance_date']),h['rank'],h.get('industry_name',h['industry']),h['industry'],h['target_weight']])
        for day,row in p['nav'].iterrows():daily.append([p['name'],day,*[row.get(k) for k in ORDER]])
        for row in p['monthly']:
            monthly.append([p['name'],row.get('series_label',p['labels'].get(row['series_key'])),row['month'],row.get('return'),row.get('complete'),row.get('win')])
    holding_headers=['模型','组合','调仓日期','组合名次','行业','行业代码','目标权重']
    sheet('最新持仓',holding_headers,latest,{6:'0.00%'})
    sheet('每期持仓',holding_headers,holdings,{6:'0.00%'})
    sheet('每日净值',['模型','日期',*standard_labels],daily,{i:'0.000000' for i in range(2,12)})
    sheet('月度明细',['模型','组合','月份','月收益','完整月份','获胜'],monthly,{3:'0.00%'})
    wb.active=0;wb.save(path)
    check=load_workbook(path,data_only=False,read_only=True)
    try:
        if check.sheetnames!=wb.sheetnames:raise ValueError('Excel底稿工作表导出不完整。')
        for ws in check:
            for row in ws.iter_rows():
                for cell in row:
                    if cell.data_type in {'f','e'}:raise ValueError('回测结果快照包含非预期公式或Excel错误。')
        if check['每期持仓'].max_row!=len(holdings)+7 or check['每日净值'].max_row!=len(daily)+7:
            raise ValueError('Excel持仓或日度净值导出行数不完整。')
    finally:check.close()


def export_report(result,out):
    """Deliver one self-contained HTML and one Excel workbook, plus real charts."""
    out=Path(out).expanduser().resolve();out.mkdir(parents=True,exist_ok=True)
    prepared,charts=_prepare(result,out)
    workbook=out/'回测底稿.xlsx';report=out/'回测报告.html'
    _write_workbook(prepared,workbook)
    report.write_text(_html(prepared,workbook.name),encoding='utf-8')
    return {'report':str(report),'workbook':str(workbook),'charts':charts,'report_version':'report-delivery-v3'}
