"""Local entry points around the supplied, unchanged backtest and outputs."""
import argparse
import json
from pathlib import Path
import sys

from prepare_data import build_snapshot, write_atomic
from divergence_mcp import queries
from divergence_mcp.snapshot import SnapshotStore, SnapshotUnavailable


def dashboard(snapshot):
    ui=Path(__file__).resolve().parent/'divergence_mcp/ui'
    head=(ui/'shell.html').read_text(encoding='utf-8').split('<body>',1)[0]
    data=json.dumps(snapshot['panel'],ensure_ascii=False,allow_nan=False).replace('&','\\u0026').replace('<','\\u003c').replace('\u2028','\\u2028').replace('\u2029','\\u2029')
    return (head+'<body>\n<script>window.divergencePanelInput=Promise.resolve('+data+');</script>\n'
            +(ui/'dashboard.html').read_text(encoding='utf-8')+'\n</body>\n</html>\n')


def save_report(snapshot, kind, output):
    output.parent.mkdir(parents=True,exist_ok=True)
    if kind=='dashboard':
        output.write_text(dashboard(snapshot),encoding='utf-8')
    else:
        from divergence_mcp.workbook import export_workbook
        output.write_bytes(export_workbook(snapshot))
    return str(output.resolve())


def parser():
    p=argparse.ArgumentParser(description=__doc__)
    commands=p.add_subparsers(dest='command',required=True)
    build=commands.add_parser('build')
    build.add_argument('--inputs',type=Path,required=True)
    build.add_argument('--output',type=Path,required=True)
    build.add_argument('--cutoff')
    for name in ('summary','statistics','episodes','episode','report','dashboard','workbook'):
        cmd=commands.add_parser(name);cmd.add_argument('--snapshot',type=Path,required=True)
        if name in ('statistics','episode'):cmd.add_argument('--windows',type=int,nargs='+')
        if name=='statistics':
            cmd.add_argument('--topic',choices=('credit','scale','style','industry'),default='credit')
            cmd.add_argument('--sector');cmd.add_argument('--states',nargs='+',choices=tuple(queries.STATE_LABELS))
        if name=='episodes':
            cmd.add_argument('--direction',choices=queries.DIRECTIONS)
            cmd.add_argument('--start');cmd.add_argument('--end')
            cmd.add_argument('--limit',type=int,default=20);cmd.add_argument('--offset',type=int,default=0)
        if name=='episode':cmd.add_argument('--id',required=True)
        if name=='report':cmd.add_argument('--output-dir',type=Path,required=True)
        if name in ('dashboard','workbook'):cmd.add_argument('--output',type=Path,required=True)
    return p


def run(args):
    if args.command=='build':
        if args.output.resolve() in {(args.inputs/n).resolve() for n in ('signals.csv','equity.csv','equity_csi2000.csv','equity_industry.csv','bonds.csv')}:
            raise ValueError('输出路径不能覆盖原始CSV')
        snapshot=build_snapshot(args.inputs,args.cutoff);write_atomic(args.output,snapshot)
        return dict(version=snapshot['version'],source_cutoff=snapshot['source_cutoff'],
                    events=len(snapshot['detail']['episodes']),coverage=snapshot['signal']['coverage'],path=str(args.output.resolve()))
    snapshot=SnapshotStore(args.snapshot).get()
    if args.command=='summary':return queries.get_backtest_summary(snapshot)
    if args.command=='statistics':return queries.get_return_statistics(snapshot,topic=args.topic,sector=args.sector,states=args.states,windows=args.windows)
    if args.command=='episodes':return queries.list_divergence_episodes(snapshot,direction=args.direction,start_date=args.start,end_date=args.end,limit=args.limit,offset=args.offset)
    if args.command=='episode':return queries.get_divergence_episode(snapshot,episode_id=args.id,windows=args.windows)
    if args.command=='report':
        return dict(html=save_report(snapshot,'dashboard',args.output_dir/'背离回测.html'),
                    excel=save_report(snapshot,'workbook',args.output_dir/'背离回测.xlsx'),source_cutoff=snapshot['source_cutoff'])
    if args.output.resolve()==args.snapshot.resolve():raise ValueError('输出路径不能覆盖输入快照')
    return dict(path=save_report(snapshot,args.command,args.output),source_cutoff=snapshot['source_cutoff'])


def main():
    args=parser().parse_args()
    try:
        print(json.dumps(run(args),ensure_ascii=False,allow_nan=False))
        return 0
    except (ValueError,OSError,KeyError,SnapshotUnavailable) as exc:
        print(json.dumps({'status':'failed','message':str(exc)},ensure_ascii=False),file=sys.stderr)
        return 1


if __name__=='__main__':
    raise SystemExit(main())
