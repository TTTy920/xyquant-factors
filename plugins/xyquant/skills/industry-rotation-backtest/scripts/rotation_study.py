"""Comparable TOP, five-group and full-universe rotation studies."""
from __future__ import annotations

from copy import deepcopy
import pandas as pd

from rotation_backtest import run_model, _simulate, _metrics
from rotation_evaluation import evaluate_result


STUDY_VERSION = 'full-portfolio-study-v1'


def _iso(value):
    return pd.Timestamp(value).strftime('%Y-%m-%d')


def _equal_weight_result(data, top, pools):
    """Use the same simulator and report window; reset the whole pool at each signal."""
    metadata = {key: top[key] for key in ['universe', 'universe_label']}
    targets = {}
    records = []
    for day, codes in sorted(pools.items()):
        codes = sorted(codes)
        if not codes or len(codes) != len(set(codes)):
            raise ValueError('行业等权基准的当期候选池为空或重复。')
        targets[pd.Timestamp(day)] = pd.Series(1 / len(codes), index=codes)
        records.extend({**metadata, 'rebalance_date': _iso(day), 'industry': code,
                        'target_weight': 1 / len(codes), 'rank': None,
                        'composite_score': None, 'source_rows': {},
                        'signal_dates': {'strategy_schedule': _iso(day)},
                        'carried_into_period': pd.Timestamp(day) < pd.Timestamp(top['requested_start'])}
                       for code in codes)
    end = pd.Timestamp(top['requested_end'])
    fee = top['model'].get('fee_bps', 0)
    full = _simulate(data.prices, targets, end, fee)
    base = pd.Timestamp(top['baseline_close'])
    days = pd.DatetimeIndex([r['date'] for r in top['daily']])
    if not days.isin(full.index).all():
        raise ValueError('行业等权与TOP组合的报告基点或交易日期不一致。')
    initial = top['baseline_kind'] == 'initial_cash'
    baseline = 1. if initial else float(full.loc[base, 'nav'])
    daily = []
    for original in top['daily']:
        day = pd.Timestamp(original['date'])
        row = full.loc[day]
        daily.append({**metadata, 'date': _iso(day), 'nav': float(row['nav']),
                      'period_nav': float(row['nav'] / baseline),
                      'return': float(row['return']),
                      'transaction_cost': float(row['transaction_cost']),
                      'benchmark_nav': original.get('benchmark_nav'),
                      'benchmark_return': original.get('benchmark_return'),
                      'is_baseline': original.get('is_baseline', False)})
    window = full.loc[top['first_return_date']:top['last_return_date']]
    result = {key: top[key] for key in ['universe', 'universe_label', 'source', 'requested_start', 'requested_end',
               'baseline_close', 'baseline_kind', 'first_return_date', 'last_return_date']}
    result.update(model={'mode': 'equal_weight_benchmark', 'name': '行业等权', 'universe': top['universe'],
                         'start': top['requested_start'], 'end': top['requested_end'],
                         'allocation': {'method': 'equal'}, 'fee_bps': fee,
                         'rebalance': 'strategy_schedule'},
                  first_signal=_iso(min(targets)), warmup_rebalance_date=_iso(min(targets)),
                  baseline_nav=baseline, daily=daily, holdings=records,
                  metrics=_metrics(window['nav'].values, baseline, not initial or bool(fee)),
                  diagnostics={'candidate_pools': [{'date': _iso(day), 'industries': sorted(codes)}
                                                   for day, codes in sorted(pools.items())]},
                  assumptions=['每个策略调仓日对当期全部候选行业重新等权，期间权重随价格漂移。',
                               '使用与TOP组合相同的行情、调仓时序、区间与单边费率。',
                               '等权基准随完整研究重建，model为构造说明而非独立回测输入。'])
    result['evaluation'] = evaluate_result(result, data.prices.index)
    return result


def _comparison_evaluation(data, top, benchmark):
    baseline = {r['date']: r for r in benchmark['daily']}
    if set(baseline) != {r['date'] for r in top['daily']}:
        raise ValueError('等权基准与TOP日收益无法按相同日期比较。')
    comparison = dict(top)
    comparison['daily'] = [dict(r, benchmark_return=baseline[r['date']]['return'],
                               benchmark_nav=baseline[r['date']]['period_nav']) for r in top['daily']]
    ev = evaluate_result(comparison, data.prices.index)
    # Labels in the shared evaluator are specific to its default benchmark.
    def relabel(value):
        if isinstance(value, str):
            return value.replace('中证800R（中证800全收益）', '行业等权基准').replace('中证800R', '行业等权基准')
        if isinstance(value, list):
            return [relabel(x) for x in value]
        if isinstance(value, dict):
            return {k: relabel(v) for k, v in value.items()}
        return value
    return relabel(ev)


def run_portfolio_study(data, config, client_factors=None):
    """Run the requested model unchanged, plus comparable groups and benchmarks."""
    top = run_model(data, config, client_factors)
    if top['model']['mode'] == 'workbook':
        base = {'mode': 'custom', 'start': config['start'], 'end': config['end'],
                'universe': top['universe'],
                'factors': [{'source': 'builtin', 'field': '综合排名', 'direction': 'lower', 'weight': 1}],
                'rebalance': 'workbook', 'missing_policy': 'error', 'fee_bps': 0,
                'include_comprehensive': False}
        top_label = config.get('name', '行业轮动策略')
        report_signals = {r['rebalance_date'] for r in top['holdings']}
        pools = {_iso(day): sorted(g['行业代码'].unique()) for day, g in data.signals.groupby('调仓日期')
                 if _iso(day) in report_signals}
    else:
        base = deepcopy(config)  # Keep original decimal ratios, not normalized display weights.
        base['universe'] = top['universe']
        if 'group_selection' in config:
            top_label = config.get('name', f'指定分组G{config["group_selection"]["group"]}')
        else:
            top_label = config.get('name', f'TOP{top["model"]["top_n"]}')
        report_signals = {r['rebalance_date'] for r in top['holdings']}
        pools = {r['date']: r['industries'] for r in top['diagnostics'].get('candidate_pools', [])
                 if r['date'] in report_signals}
    if set(pools) != report_signals:
        raise ValueError('无法完整确认每个调仓日的候选行业池，不能构造等权比较。')
    base.pop('top_n', None)
    base.pop('group_selection', None)
    base['allocation'] = {'method': 'equal'}
    groups = []
    too_small = [day for day, codes in pools.items() if len(codes) < 5]
    reason = None
    if too_small:
        reason = f'{too_small[0]}候选池不足5个行业，不能构成五个非空组；保留TOP和等权结果。'
    else:
        for group in range(1, 6):
            result = run_model(data, dict(base, group_selection={'groups': 5, 'group': group}), client_factors)
            if [r['date'] for r in result['daily']] != [r['date'] for r in top['daily']]:
                raise ValueError('分组与TOP的基点或报告日历不一致。')
            groups.append({'group': group, 'label': f'G{group}', **result})
    equal_weight = _equal_weight_result(data, top, pools)
    top.update(groups=groups, equal_weight=equal_weight,
               evaluation_equal_weight=_comparison_evaluation(data, top, equal_weight),
               top_label=top_label, study_version=STUDY_VERSION,
               grouping_status='unavailable' if reason else 'ok', grouping_unavailable_reason=reason,
               grouping={'count': 5, 'best_group': 'G1', 'worst_group': 'G5',
                         'method': '按同一合成排名从优到劣尽量均分；同分按代码，组内等权。',
                         'missing_policy': base.get('missing_policy', 'error'),
                         'weights_between_rebalances': 'drift'},
               equal_weight_definition='每次策略调仓，将当期全部候选行业重新等权；费率与TOP一致。')
    return top


def _series(study):
    for group in study.get('groups', []):
        yield group['label'], group['label'], group['evaluation'], 'portfolio', 'portfolio_monthly_win_rate', 'complete_months'
    yield 'top', '多头行业组合', study['evaluation'], 'portfolio', 'portfolio_monthly_win_rate', 'complete_months'
    yield 'equal_weight', '行业等权', study['equal_weight']['evaluation'], 'portfolio', 'portfolio_monthly_win_rate', 'complete_months'
    yield 'benchmark_800r', '中证800R', study['evaluation'], 'benchmark', 'benchmark_monthly_win_rate', 'benchmark_month_observations'
    yield 'excess_equal_weight', '多头相对行业等权超额', study['evaluation_equal_weight'], 'excess_daily_difference_compounded', 'monthly_excess_win_rate', 'relative_month_observations'
    yield 'excess_800r', '多头相对中证800R超额', study['evaluation'], 'excess_daily_difference_compounded', 'monthly_excess_win_rate', 'relative_month_observations'


def study_rows(study):
    """Flat complete tables for report and Excel consumers; fractions remain decimals."""
    summary, annual, monthly = [], [], []
    metadata = {key: study[key] for key in ['universe', 'universe_label'] if key in study}
    for key, label, ev, member, win_key, count_key in _series(study):
        def flatten(row):
            stats = row.get(member)
            output = {**metadata, 'series_key': key, 'series_label': label,
                      'status': 'ok' if stats else 'unavailable',
                      **{k: row[k] for k in ['year', 'partial_year', 'year_scope_note',
                         'first_return_date', 'last_return_date'] if k in row}}
            for k in ['total_return', 'annualized_return_252', 'annualized_volatility_252',
                      'max_drawdown', 'return_risk_ratio', 'return_drawdown_ratio', 'return_observations']:
                output[k] = stats.get(k) if stats else None
            output.update(monthly_win_rate=row.get(win_key), complete_months=row.get(count_key, 0))
            if stats is None:
                output['unavailable_reason'] = row.get('benchmark_unavailable_reason') or '没有收益观察。'
            return output
        summary.append(flatten(ev['overall']))
        annual.extend(flatten(row) for row in ev['annual'])
        for row in ev['monthly']:
            if member == 'portfolio':
                value, win = row['portfolio_return'], row['absolute_win']
            elif member == 'benchmark':
                value, win = row['benchmark_return'], row['benchmark_win']
            else:
                value, win = row['daily_difference_compounded_return'], row['relative_win']
            monthly.append({**metadata, 'series_key': key, 'series_label': label, 'month': row['month'],
                            'return': value, 'win': win,
                            **{k: row[k] for k in ['complete', 'incomplete_reasons', 'first_return_date',
                               'last_return_date', 'return_observations']}})
    return summary, annual, monthly
