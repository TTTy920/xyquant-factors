"""Rejoin MCP report pages or read the original XYQuant datasets when running inside that plugin."""
import argparse
import json
from pathlib import Path
import sys
from output import output

def unwrap(obj):
    if isinstance(obj,dict) and 'result' in obj and 'chunk' not in obj:
        obj=obj['result']
    if obj.get('isError'):raise ValueError('MCP 返回错误，请核对原请求。')
    if isinstance(obj.get('structuredContent'),dict):return obj['structuredContent']
    if 'content' in obj:
        return json.loads(next(c['text'] for c in obj['content'] if c.get('type')=='text'))
    return obj

def reassemble(pages):
    parts=[unwrap(page) for page in pages]
    if not parts:raise ValueError('缺少 MCP 响应。')
    parts.sort(key=lambda p:p['offset'])
    first=parts[0]
    keys=('action','report_id','view','data_version','status','total')
    at=0
    content=[]
    for p in parts:
        if any(p[k]!=first[k] for k in keys) or p['offset']!=at or not p['chunk']:
            raise ValueError('报告版本不一致、重复或缺页。')
        at+=len(p['chunk'])
        if at>p['total'] or p['next_offset']!=(at if at<p['total'] else None):
            raise ValueError('分页长度或偏移不一致。')
        content.append(p['chunk'])
    if at!=first['total']:raise ValueError('报告不完整，请继续取得下一页。')
    report=json.loads(''.join(content))
    if (report['action']!=first['action'] or report['status']!=first['status'] or
        report.get('data_version',first['data_version'])!=first['data_version']):
        raise ValueError('内容与报告标识不一致。')
    if (report.get("fund_identity") and report["action"] != "resolve"
            and report.get("analysis_version") not in ("2.0.1", "2.0.2", "2.0.3", "2.0.4")):
        raise ValueError("这份报告的行业计算口径与当前版本不一致。请通过同版分析服务重新取数。")
    report['view']=first['view']
    report['data_version']=first['data_version']
    from product_scope import guard_report
    checked = guard_report(report)
    if (report.get("fund_identity") and report["action"] in ("compare","changes","history")
            and checked["status"] != "lookthrough_required" and report.get("analysis_version") != "2.0.4"):
        raise ValueError("旧版报告未核验产品穿透范围及历史权重，请用新版分析服务重新计算。")
    return checked

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',nargs='?',choices=['resolve','holdings','profile','compare','changes','history'])
    p.add_argument('--pages',type=Path,nargs='+',help='完整响应文件，可为数组或单页')
    p.add_argument('--out-dir',type=Path)
    p.add_argument('--no-plot',action='store_true')
    p.add_argument('--project',type=Path)
    p.add_argument('--scope',choices=['full','heavy'])
    for name in ('fund','date','start','as-of','benchmark'):p.add_argument('--'+name)
    args=p.parse_args()
    try:
        if args.pages:
            if any((args.project,args.action,args.scope,args.fund,args.date,args.start,args.as_of,args.benchmark)):
                p.error('--pages 只与 --out-dir 或 --no-plot 一起使用。')
            pages=[]
            for path in args.pages:
                obj=json.loads(path.read_text(encoding='utf-8-sig'))
                pages.extend(obj if isinstance(obj,list) else [obj])
            report=reassemble(pages)
        else:
            if not args.project or not args.action or not args.fund:p.error('请提供 --pages 或插件查询动作、--project、--fund。')
            from xyquant_reader import request
            report=request(args)
            if report.get('status')=='needs_data':
                print(json.dumps(report,ensure_ascii=False));return 3
        output(report,args.out_dir,args.no_plot)
        return 0
    except (ValueError,KeyError,TypeError,OSError,AttributeError,StopIteration,ImportError) as exc:
        print(json.dumps({'status':getattr(exc,'code','error'),'reason':str(exc)},ensure_ascii=False))
        return 2
if __name__=='__main__':sys.exit(main())
