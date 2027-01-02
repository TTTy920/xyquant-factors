"""One renderer for local reports and reassembled MCP results."""
from pathlib import Path
import json
from uuid import uuid4

def output(report,folder=None,no_plot=False):
    from product_scope import guard_report
    report = guard_report(report)
    if not folder:
        print(json.dumps(report,allow_nan=False,ensure_ascii=False))
        return
    action=report['action']
    if action not in ('resolve','holdings','profile','compare','changes','history'):
        raise ValueError('未知报告类型')
    out=Path(folder).resolve()/(action+'-'+uuid4().hex[:8])
    out.mkdir(parents=True,exist_ok=False)
    fallback=action=='compare' and report.get('status')!='ok' and (report.get('fund') or {}).get('status')=='ok'
    kind='profile' if fallback else action
    chart=out/('heatmap.png' if action=='history' else 'fund_profile.png' if fallback else 'allocation.png')
    summary={'status':report['status'],'reason':report.get('reason'),'result_path':str(out/'result.json')}
    summary['result']=summary['result_path']
    if report.get('scope_note'):
        summary['scope_note']=report['scope_note']
    if fallback:
        summary['available']='仅基金侧持仓和行业分布'
        summary['benchmark_coverage']=(report.get('quality') or {}).get('coverage')
    if not no_plot and kind in ('compare','profile','changes','history') and (fallback or report.get('status')=='ok'):
        try:
            if action=='history':
                from heatmap import render
                ok=render(report,chart)
            else:
                from plots import render
                ok=render(kind,report,chart)
            if ok and chart.is_file() and chart.stat().st_size>0:
                summary['chart_path']=str(chart)
                if fallback:summary['chart_note']='仅展示基金行业配置，未计算相对基准偏离。'
            else:summary['chart_note']='未生成图，请检查中文字体及可绘制的记录。'
        except (ImportError,RuntimeError,OSError,ValueError) as exc:
            summary['chart_note']='图形不可用，已保留数值结果。'+str(exc)
    body=dict(report)
    if 'chart_path' in summary:body['chart']=chart.name
    if 'chart_note' in summary:body['chart_note']=summary['chart_note']
    (out/'result.json').write_text(json.dumps(body,allow_nan=False,ensure_ascii=False,indent=2),'utf-8')
    from report import build_note
    note=build_note(report,body.get('chart'))
    (out/'report.md').write_text(note,'utf-8')
    summary['report_path']=str(out/'report.md')
    print(json.dumps(summary,ensure_ascii=False))
