#!/usr/bin/env python3
"""Portable command line interface. No notebook, MCP or private database required."""
import argparse
from datetime import date, datetime
from io import BytesIO
import json
import math
from pathlib import Path
import re
import sys

import numpy as np
import pandas as pd

from rotation_source import workbook_source
from rotation_data import WorkbookData, DIMS, SUBFACTORS
from rotation_factor_report import run_factor_study, evaluation_rows, performance_rows
from rotation_study import run_portfolio_study, study_rows
from rotation_charts import export_charts
from rotation_universe import UniverseData, normalize_universe


def normalize(value):
    if isinstance(value, dict):
        return {str(k): normalize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize(v) for v in value]
    if isinstance(value, (datetime, date, pd.Timestamp)):
        return value.strftime('%Y-%m-%d')
    if isinstance(value, np.generic):
        return normalize(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is pd.NA or value is pd.NaT:
        return None
    return value


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def strict_dates(values, field):
    for v in values:
        if isinstance(v, (datetime, date, pd.Timestamp)) and not pd.isna(v):
            continue
        if not isinstance(v, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', v):
            raise ValueError(f'用户{field}须为完整YYYY-MM-DD或Excel日期，不能省略年份。')
    dates = pd.to_datetime(values, errors='raise')
    if dates.isna().any():
        raise ValueError(f'用户{field}不能缺失。')
    if any(d.time() != datetime.min.time() for d in dates):
        raise ValueError('用户日期存在时分秒；请确认收盘可用日期后按日提供。')
    return dates


def client_data(args, data):
    p = Path(args.client_factors).expanduser().resolve()
    before=(p.stat().st_size,p.stat().st_mtime_ns)
    payload=p.read_bytes()
    if before!=(p.stat().st_size,p.stat().st_mtime_ns):
        raise ValueError('用户因子文件正在更新，请保存完成后重试。')
    if p.suffix.lower() == '.csv':
        frame = pd.read_csv(BytesIO(payload), encoding='utf-8-sig', dtype={'industry': str})
        sheet = None
    elif p.suffix.lower() == '.xlsx':
        if not args.client_sheet:
            with pd.ExcelFile(BytesIO(payload)) as x:
                if len(x.sheet_names) != 1:
                    raise ValueError('用户文件有多个工作表，请通过--client-sheet指定因子表。')
                sheet = x.sheet_names[0]
        else:
            sheet = args.client_sheet
        frame = pd.read_excel(BytesIO(payload), sheet_name=sheet)
    else:
        raise ValueError('用户因子仅接受UTF-8 CSV或xlsx。')
    frame['source_row'] = np.arange(2, len(frame)+2)
    if args.client_column_map:
        mapping = read_json(args.client_column_map)
        frame = frame.rename(columns={v: k for k, v in mapping.items()})
    if frame.columns.duplicated().any():
        raise ValueError('用户因子列名重复或映射冲突。')
    if args.client_layout == 'wide':
        if not args.client_factor:
            raise ValueError('宽表请指定--client-factor因子名称。')
        ids = [c for c in ['date', 'available_date', 'source_row'] if c in frame]
        frame = frame.melt(id_vars=ids, var_name='industry', value_name='value')
        frame['factor'] = args.client_factor
    required = {'date', 'industry', 'factor', 'value'}
    if not required.issubset(frame.columns):
        raise ValueError('用户因子缺少列：' + ','.join(sorted(required-set(frame.columns))))
    frame['date'] = strict_dates(frame['date'], 'date')
    if 'available_date' not in frame:
        if not args.date_is_available:
            raise ValueError('缺少available_date；请确认date就是收盘可用日期后才使用--date-is-available。')
        frame['available_date'] = frame['date']
    frame['available_date'] = strict_dates(frame['available_date'], 'available_date')
    if (frame['available_date'] < frame['date']).any():
        raise ValueError('available_date不能早于因子观测date；date应表示观测日期而不是预测目标日期。')
    frame['value'] = pd.to_numeric(frame['value'], errors='raise')
    if np.isinf(frame['value'].to_numpy(dtype=float)).any():
        raise ValueError('用户因子包含无穷值。')
    if frame['factor'].isna().any() or frame['industry'].isna().any():
        raise ValueError('用户因子名称和行业不能缺失。')
    frame['factor'] = frame['factor'].astype(str)
    names = data.signals[['行业代码', '行业名称']].drop_duplicates()
    lookup = {}
    for code, name in names.itertuples(index=False, name=None):
        for key in [str(code), str(name), str(code).split('.')[0]]:
            lookup.setdefault(key, set()).add(str(code))
    for code in data.prices.columns:
        lookup.setdefault(str(code), set()).add(str(code))
        lookup.setdefault(str(code).split('.')[0], set()).add(str(code))
    if '801230.SI' in data.prices.columns:
        lookup['综合'] = {'801230.SI'}
    def resolve(v):
        key = str(v).strip()
        if key.endswith('.0') and key[:-2].isdigit():
            key = key[:-2]
        if hasattr(data,'resolve'):
            return data.resolve(key,allow_prices=True)
        found = lookup.get(key, set())
        if len(found) != 1:
            raise ValueError(f'用户行业无法唯一匹配：{key}；请明确对应行业代码。')
        return next(iter(found))
    frame['industry'] = frame['industry'].map(resolve)
    if frame.duplicated(['available_date', 'industry', 'factor']).any():
        raise ValueError('用户同一可用日期/行业/因子存在重复记录，不能静默取一条。')
    import hashlib
    provenance = {'file': p.name, 'sheet': sheet, 'sha256': hashlib.sha256(payload).hexdigest(),
                  'date_is_available_confirmed': args.date_is_available,
                  'records': len(frame), 'layout': args.client_layout}
    return frame, provenance


def arguments(argv=None):
    p = argparse.ArgumentParser(description='行业轮动回测：唯一底稿查询、解释和可复现自定义组合')
    p.add_argument('--source', help='本地xlsx路径或HTTPS文件下载地址')
    p.add_argument('--config', help='读取数据源的JSON配置；相对source按配置所在目录解析')
    subs = p.add_subparsers(dest='command', required=True)
    for name in ['metadata','views','history','explain','performance','backtest','factors']:
        s = subs.add_parser(name)
        s.add_argument('--output', help='完整JSON及CSV导出目录')
        if name in ('metadata','backtest','factors'):
            s.add_argument('--universe',help='行业体系：sw_l1申万一级、sw_l2申万二级、citic_l1中信一级、citic_l2中信二级；默认申万一级')
        if name in ('views','history','performance','factors'):
            s.add_argument('--start', required=name in ('views','performance','factors'))
            s.add_argument('--end', required=name in ('performance','factors'))
        if name == 'views':
            s.add_argument('--basis', choices=['signal','return'], default='signal')
        if name in ('history','explain'):
            s.add_argument('--industry', required=name=='history')
        if name == 'history':
            s.add_argument('--held-only', action='store_true')
        if name == 'explain':
            s.add_argument('--date', required=True)
        if name == 'backtest':
            s.add_argument('--model', required=True, help='JSON模型配置')
        if name in ('backtest','factors'):
            s.add_argument('--client-factors')
            s.add_argument('--client-sheet')
            s.add_argument('--client-layout', choices=['long','wide'], default='long')
            s.add_argument('--client-factor', help='宽表对应单个因子名')
            s.add_argument('--client-column-map', help='JSON:标准列名->用户实际列名')
            s.add_argument('--date-is-available', action='store_true', help='仅在用户确认date为收盘可用日后使用')
        if name == 'factors':
            s.add_argument('--fields', help='逗号分隔的工作簿排名列；默认全部维度和细分排名')
            s.add_argument('--top-n', type=int, default=6)
            s.add_argument('--direction',choices=['lower','higher'],help='用户因子必须明确方向；内置排名默认lower')
            s.add_argument('--rebalance',choices=['workbook','weekly','monthly','daily','signal_dates'],help='用户因子必须明确调仓频率；内置默认workbook')
            s.add_argument('--fee-bps',type=float,default=0,help='单边交易费率，单位基点；默认0')
    return p.parse_args(argv)


def selected_universe(args, config=None, default='sw_l1'):
    flag=getattr(args,'universe',None)
    configured=config.get('universe') if isinstance(config,dict) else None
    if flag is not None and configured is not None and normalize_universe(flag)!=normalize_universe(configured):
        raise ValueError('命令行与模型配置的行业体系不一致，请使用同一universe。')
    return normalize_universe(flag if flag is not None else configured if configured is not None else default)


def execute(args, data):
    cfg=None
    if args.command=='backtest':
        cfg=getattr(args,'model_config',None)
        if cfg is None:cfg=read_json(args.model)
        if not isinstance(cfg,dict):raise ValueError('模型配置必须是JSON对象。')
        cfg=dict(cfg)
    if args.command in ('metadata','backtest','factors'):
        universe=selected_universe(args,cfg,getattr(data,'universe_id','sw_l1'))
        if universe!=getattr(data,'universe_id','sw_l1'):
            if not hasattr(data,'for_universe'):raise ValueError('当前数据未加载所选行业体系，请重新读取对应工作簿行情。')
            data=data.for_universe(universe)
        if cfg is not None:cfg['universe']=universe
    if args.command == 'metadata':
        return data.metadata()
    if args.command == 'views':
        return data.views(args.start, args.end, args.basis)
    if args.command == 'history':
        return data.history(args.industry, args.start, args.end, args.held_only)
    if args.command == 'explain':
        return data.explain(args.date, args.industry)
    if args.command == 'performance':
        result=run_portfolio_study(data,{'mode':'workbook','start':args.start,'end':args.end})
        result['chart_label']='行业轮动策略'
        return add_study_names(result,data)
    if args.command == 'backtest':
        if isinstance(cfg,dict) and 'industries' in cfg:
            if not isinstance(cfg['industries'],list):
                raise ValueError('industries须为行业名称或代码列表。')
            cfg['industries']=[data.resolve(x,allow_prices=True) for x in cfg['industries']]
        customer, provenance = client_data(args, data) if args.client_factors else (None, None)
        result = add_study_names(run_portfolio_study(data, cfg, customer), data)
        if provenance:
            result['client_source'] = provenance
        return result
    customer,provenance = client_data(args,data) if args.client_factors else (None,None)
    source='client' if customer is not None else 'builtin'
    if source=='builtin' and not getattr(data,'builtin_factors_available',True):
        raise ValueError('目前的数据无法给出明确答案：所选行业体系没有内置因子，请提供对应历史因子、得分或排名。')
    if source=='client' and (args.direction is None or args.rebalance is None):
        raise ValueError('用户因子测试必须先确认方向和调仓频率，再提供--direction和--rebalance；可用日期也须明确。')
    defaults=sorted(customer['factor'].unique()) if source=='client' else list(dict.fromkeys(list(DIMS)+list(SUBFACTORS)))
    fields = args.fields.split(',') if args.fields else defaults
    results = []
    for field in fields:
        field = field.strip()
        if source=='builtin' and (field not in data.signals or not field.endswith('排名')):
            raise ValueError(f'底稿没有可回测的排名字段：{field}。不能把未导出的原始因子当作可用数据。')
        try:
            result=run_factor_study(data,field,args.start,args.end,args.top_n,source=source,
                                    direction=args.direction or 'lower',rebalance=args.rebalance or 'workbook',
                                    fee_bps=args.fee_bps,client_factors=customer)
            add_study_names(result,data)
            results.append(result)
        except ValueError as exc:
            results.append({'field':field,'status':'unavailable','reason':str(exc)})
    summary,annual,monthly=evaluation_rows(results)
    return {'source':data.source,'client_source':provenance,'kind':'五分组及TOP组合独立因子测试',
            'universe':getattr(data,'universe_id','sw_l1'),
            'not_attribution':True,'note':'独立回测不是综合策略的可加总因子贡献，未使用未导出的单项原始因子。',
            'report_version':'factor-study-v1','factor_summary':summary,'factor_annual':annual,
            'factor_monthly':monthly,'results':results}


def add_industry_names(result, data):
    by_code = {code:g.sort_values('调仓日期') for code,g in data.signals.groupby('行业代码')}
    for row in result.get('holdings',[]):
        code = row['industry']
        history = by_code.get(code)
        if history is not None:
            known = history[history['调仓日期'] <= pd.Timestamp(row['rebalance_date'])]
            label = (known if len(known) else history).iloc[-1]
            row['industry_name'] = label['行业名称']
            row['industry_name_source_date'] = label['调仓日期']
        else:
            row['industry_name'] = getattr(data,'industry_names',{}).get(code,'综合' if code == '801230.SI' else code)
    return result


def add_study_names(result, data):
    add_industry_names(result,data)
    for group in result.get('groups',[]):
        add_industry_names(group,data)
    if result.get('equal_weight'):
        add_industry_names(result['equal_weight'],data)
    return result


def export_result(result, output):
    # Cached results from earlier installations may still contain retired fields.
    pending=[result]
    while pending:
        portfolio=pending.pop()
        for row in portfolio.get('daily',[]):
            row.pop('turnover',None)
        pending.extend(portfolio.get('groups',[]))
        pending.extend(portfolio.get('results',[]))
        if portfolio.get('equal_weight'):
            pending.append(portfolio['equal_weight'])
    out = Path(output).expanduser().resolve()
    # Keep an earlier report intact. In particular, a failed/empty new study
    # must never appear beside successful CSVs from a different run.
    if (out/'result.json').exists():
        out = out/('run-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    out.mkdir(parents=True, exist_ok=True)
    def csv_rows(value, name):
        if isinstance(value,list) and value and all(isinstance(r,dict) for r in value):
            rows=[{k:json.dumps(v,ensure_ascii=False) if isinstance(v,(list,dict)) else v for k,v in r.items()} for r in value]
            df=pd.DataFrame(rows)
            # Preserve text safely when exported CSV is opened in Excel.
            for col in df:
                if pd.api.types.is_object_dtype(df[col].dtype) or pd.api.types.is_string_dtype(df[col].dtype):
                    df[col]=df[col].map(lambda v: "'"+v if isinstance(v,str) and v.startswith(('=','+','-','@')) else v)
            df.to_csv(out/(name+'.csv'),index=False,encoding='utf-8-sig')
    if 'evaluation' in result:
        result['performance_summary'],result['performance_annual'],result['performance_monthly']=performance_rows(result)
    for key in ['daily','holdings','items','records','factor_summary','factor_annual','factor_monthly',
                'performance_summary','performance_annual','performance_monthly']:
        csv_rows(result.get(key),key)
    for i,r in enumerate(result.get('results',[]),1):
        for key in ['daily','holdings']:
            csv_rows(r.get(key),f'factor-{i:02d}-{key}')
        if 'evaluation' in r:
            csv_rows(r['evaluation'].get('holding_periods'),f'factor-{i:02d}-top-holding-periods')
        for g in r.get('groups',[]):
            for key in ['daily','holdings']:
                csv_rows(g.get(key),f'factor-{i:02d}-G{g["group"]}-{key}')
            csv_rows(g.get('evaluation',{}).get('holding_periods'),f'factor-{i:02d}-G{g["group"]}-holding-periods')
    studies=[r for r in result.get('results',[]) if r.get('study_version')]
    if result.get('study_version'):
        studies=[result]
    if studies:
        summary,annual,monthly=[],[],[]
        for i,study in enumerate(studies,1):
            tables=study_rows(study)
            label=study.get('field') or study.get('model',{}).get('name') or study.get('top_label','组合')
            for dest,rows in zip([summary,annual,monthly],tables):
                dest.extend({'model':label,**row} for row in rows)
            prefix=f'study-{i:02d}'
            for key in ['daily','holdings']:
                csv_rows(study.get('equal_weight',{}).get(key),f'{prefix}-equal-weight-{key}')
            for group in study.get('groups',[]):
                for key in ['daily','holdings']:
                    csv_rows(group.get(key),f'{prefix}-G{group["group"]}-{key}')
        result['study_summary'],result['study_annual'],result['study_monthly']=summary,annual,monthly
        for key in ['study_summary','study_annual','study_monthly']:
            csv_rows(result[key],key)
        from rotation_report import export_report
        result['delivery']=export_report(result,out)
        result['charts']=result['delivery']['charts']
    else:
        result['charts']=export_charts(result,out)
    (out/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
    return out


def compact(value):
    if isinstance(value,dict):
        return {k:({'count':len(v),'preview':compact(v[:3]),'complete_in_result_json':True}
                   if isinstance(v,list) and len(v)>8 else compact(v)) for k,v in value.items()}
    if isinstance(value,list):
        return [compact(v) for v in value]
    return value


def main(argv=None):
    if hasattr(sys.stdout,'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    if hasattr(sys.stderr,'reconfigure'):
        sys.stderr.reconfigure(encoding='utf-8')
    args=arguments(argv)
    try:
        with workbook_source(args.source,args.config) as (path,transport):
            cfg=read_json(args.model) if args.command=='backtest' else None
            if args.command=='backtest':
                if not isinstance(cfg,dict):raise ValueError('模型配置必须是JSON对象。')
                args.model_config=cfg
            universe=selected_universe(args,cfg)
            data=WorkbookData(path) if universe=='sw_l1' else UniverseData(path,universe)
            data.source['transport']=transport
            result=normalize(execute(args,data))
        rendered=json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False)
        output=args.output
        has_series=bool(result.get('daily')) or any(r.get('daily') for r in result.get('results',[]))
        if not output and (len(rendered)>24000 or has_series):
            output=str(Path.cwd()/'rotation-results'/datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
        if output:
            out=export_result(result,output)
            print(json.dumps({'result_file':str(out/'result.json'),'summary':compact(result)},ensure_ascii=False,indent=2,allow_nan=False))
        else:
            print(rendered)
        return 0
    except (ValueError, KeyError, OSError) as exc:
        print(json.dumps({'status':'error','message':str(exc)},ensure_ascii=False))
        return 2


if __name__=='__main__':
    raise SystemExit(main())
