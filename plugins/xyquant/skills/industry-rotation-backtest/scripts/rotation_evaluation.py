"""Calendar-year, monthly and holding-period evaluation of simulated portfolios.

No portfolio is reset at a year boundary. All figures use the supplied daily
returns; benchmark gaps and unfinished holding periods remain explicit.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd


def _iso(value):
    return pd.Timestamp(value).strftime('%Y-%m-%d') if value is not None else None


def _stats(returns):
    r = np.asarray(returns, dtype=float)
    if not np.isfinite(r).all() or (r <= -1).any():
        raise ValueError('收益含缺失、非有限值或不高于-100%，不能计算复利与风险指标。')
    path = np.r_[1., np.cumprod(1 + r)]
    if not np.isfinite(path).all() or (path <= 0).any():
        raise ValueError('复利净值非有限或非正，不能计算绩效。')
    n = len(r)
    std = float(np.std(r, ddof=1)) if n > 1 else None
    annualized = float(path[-1] ** (252 / n) - 1) if n else None
    if annualized is not None and not math.isfinite(annualized):
        raise ValueError('年化收益超出可计算范围。')
    volatility = std * math.sqrt(252) if std is not None else None
    drawdown = float(1 - np.min(path / np.maximum.accumulate(path)))
    return {'total_return': float(path[-1] - 1),
            'annualized_return_252': annualized,
            'annualized_volatility_252': volatility,
            'max_drawdown': drawdown,
            'return_risk_ratio': annualized / volatility if n > 1 and volatility > 1e-15 else None,
            'return_drawdown_ratio': annualized / drawdown if annualized is not None and drawdown > 1e-15 else None,
            'sharpe_rf0': float(np.mean(r) / std * math.sqrt(252)) if std is not None and std > 1e-15 else None,
            'return_observations': n,
            'daily_win_rate': float(np.mean(r > 0)) if n else None}


def _periods(frame, signals, calendar):
    periods = []
    for i, signal in enumerate(signals):
        next_signal = signals[i + 1] if i + 1 < len(signals) else None
        end = next_signal if next_signal is not None else (frame.index.max() if len(frame) else signal)
        expected = calendar[(calendar > signal) & (calendar <= end)]
        observed = frame[(frame.index > signal) & (frame.index <= end)]
        reasons = []
        if next_signal is None:
            reasons.append('没有下一调仓日，持有期尚未确认结束')
        if not len(observed):
            reasons.append('区间内无收益观察')
        if len(expected) and len(observed) and observed.index.min() > expected.min():
            reasons.append('报告起点截断持有期')
        if next_signal is not None and (not len(expected) or not expected.isin(frame.index).all()):
            reasons.append('未覆盖完整调仓间交易日')
        complete = not reasons
        portfolio = _stats(observed['return'])['total_return'] if len(observed) else None
        benchmark_ok = len(observed) > 0 and observed['benchmark_return'].notna().all()
        benchmark = _stats(observed['benchmark_return'])['total_return'] if benchmark_ok else None
        excess = portfolio - benchmark if portfolio is not None and benchmark is not None else None
        periods.append({'signal_date': _iso(signal), 'next_signal_date': _iso(next_signal),
                        'first_return_date': _iso(observed.index.min()) if len(observed) else None,
                        'last_return_date': _iso(observed.index.max()) if len(observed) else None,
                        'return_observations': len(observed),
                        'expected_return_observations': len(expected) if next_signal is not None else None,
                        'complete': complete, 'incomplete_reasons': reasons,
                        'portfolio_return': portfolio, 'benchmark_return': benchmark,
                        'arithmetic_total_return_difference': excess,
                        'absolute_win': bool(portfolio > 0) if complete else None,
                        'relative_win': bool(excess > 0) if complete and excess is not None else None})
    return periods


def _months(frame, calendar, initial=None):
    months = []
    initial_month = pd.Timestamp(initial).to_period('M') if initial is not None else None
    for month, observed in frame.groupby(frame.index.to_period('M')):
        start, end = month.start_time.normalize(), month.end_time.normalize()
        expected = calendar[(calendar >= start) & (calendar <= end)]
        first_weekday = pd.offsets.BusinessDay().rollforward(start)
        last_weekday = pd.offsets.BusinessDay().rollback(end)
        head_confirmed = calendar.min() < start or expected.min() <= first_weekday
        tail_confirmed = calendar.max() > end or expected.max() >= last_weekday
        reasons = []
        if not head_confirmed:
            reasons.append('行情日历未确认月初边界')
        if not tail_confirmed:
            reasons.append('行情日历未确认月末边界')
        if month == initial_month:
            reasons.append('初始现金建仓月缺少建仓日的完整市场收益；初始费用不补足该日市场收益')
        if not expected.isin(observed.index).all():
            reasons.append('未覆盖该月行情日历全部交易日（含报告截断或初始化日剔除）')
        complete = not reasons
        portfolio = _stats(observed['return'])['total_return']
        benchmark_ok = observed['benchmark_return'].notna().all()
        benchmark = _stats(observed['benchmark_return'])['total_return'] if benchmark_ok else None
        difference = portfolio - benchmark if benchmark_ok else None
        daily_difference = (_stats(observed['return'] - observed['benchmark_return'])['total_return']
                            if benchmark_ok else None)
        months.append({'month': str(month), 'first_return_date': _iso(observed.index.min()),
                       'last_return_date': _iso(observed.index.max()),
                       'return_observations': len(observed), 'expected_return_observations': len(expected),
                       'complete': complete, 'incomplete_reasons': reasons,
                       'portfolio_return': portfolio, 'benchmark_return': benchmark,
                       'benchmark_unavailable_reason': None if benchmark_ok else '中证800R缺少该月所列区间完整收益；未填补。',
                       'arithmetic_total_return_difference': difference,
                       'daily_difference_compounded_return': daily_difference,
                       'absolute_win': bool(portfolio > 0) if complete else None,
                       'benchmark_win': bool(benchmark > 0) if complete and benchmark_ok else None,
                       'relative_win': bool(difference > 0) if complete and benchmark_ok else None})
    return months


def _summary(frame, periods, months=()):
    p = _stats(frame['return'])
    benchmark_ok = len(frame) > 0 and frame['benchmark_return'].notna().all()
    b = _stats(frame['benchmark_return']) if benchmark_ok else None
    daily_difference = frame['return'] - frame['benchmark_return'] if benchmark_ok else None
    e = _stats(daily_difference) if benchmark_ok else None
    complete = [row for row in periods if row['complete']]
    relative = [row for row in complete if row['relative_win'] is not None]
    complete_months = [row for row in months if row['complete']]
    benchmark_months = [row for row in complete_months if row['benchmark_win'] is not None]
    relative_months = [row for row in complete_months if row['relative_win'] is not None]
    return {'first_return_date': _iso(frame.index.min()) if len(frame) else None,
            'last_return_date': _iso(frame.index.max()) if len(frame) else None,
            'portfolio': p, 'benchmark': b, 'excess_daily_difference_compounded': e,
            'benchmark_unavailable_reason': None if benchmark_ok else '中证800R缺少该段完整收益，或该段无收益观察；未以零收益或外部行情填补。',
            'arithmetic_total_return_difference': p['total_return'] - b['total_return'] if b is not None else None,
            'excess_daily_win_rate': float(np.mean(daily_difference > 0)) if benchmark_ok else None,
            'complete_holding_periods': len(complete),
            'holding_period_win_rate': float(np.mean([row['absolute_win'] for row in complete])) if complete else None,
            'relative_holding_period_observations': len(relative),
            'holding_period_excess_win_rate': float(np.mean([row['relative_win'] for row in relative])) if relative else None,
            'complete_months': len(complete_months),
            'portfolio_monthly_win_rate': float(np.mean([row['absolute_win'] for row in complete_months])) if complete_months else None,
            'benchmark_month_observations': len(benchmark_months),
            'benchmark_monthly_win_rate': float(np.mean([row['benchmark_win'] for row in benchmark_months])) if benchmark_months else None,
            'relative_month_observations': len(relative_months),
            'monthly_excess_win_rate': float(np.mean([row['relative_win'] for row in relative_months])) if relative_months else None}


def evaluate_result(result, trading_calendar):
    """Evaluate one run_model result; rates and return differences are decimals."""
    calendar = pd.DatetimeIndex(trading_calendar).sort_values()
    if calendar.empty or calendar.has_duplicates or calendar.isna().any():
        raise ValueError('评估需要非空、不重复的交易日历。')
    raw = pd.DataFrame(result.get('daily', []))
    if raw.empty or not {'date', 'return'}.issubset(raw):
        raise ValueError('回测结果缺少日度收益。')
    raw.index = pd.DatetimeIndex(pd.to_datetime(raw['date'], errors='raise'))
    if raw.index.has_duplicates or not raw.index.isin(calendar).all():
        raise ValueError('回测收益日期重复或不在行情日历中。')
    raw = raw.sort_index()
    expected_dates = calendar[(calendar >= raw.index.min()) & (calendar <= raw.index.max())]
    if not expected_dates.isin(raw.index).all():
        raise ValueError('回测日度结果缺少区间内交易日，不能跳过后计算绩效。')
    raw['return'] = pd.to_numeric(raw['return'], errors='raise')
    raw['benchmark_return'] = pd.to_numeric(raw.get('benchmark_return', pd.Series(np.nan, index=raw.index)), errors='raise')
    valid_benchmark = raw['benchmark_return'].dropna()
    if not np.isfinite(valid_benchmark).all() or (valid_benchmark <= -1).any():
        raise ValueError('中证800R收益非有限或不高于-100%。')
    excluded = raw.get('is_baseline', pd.Series(False, index=raw.index)).fillna(False).astype(bool)
    start, end = pd.Timestamp(result['requested_start']), pd.Timestamp(result['requested_end'])
    excluded |= (raw.index < start) | (raw.index > end)
    initial = None
    if result.get('baseline_kind') == 'initial_cash':
        initial = pd.Timestamp(result['first_signal'])
        costs = pd.to_numeric(raw.get('transaction_cost', pd.Series(0., index=raw.index)), errors='raise')
        excluded |= (raw.index == initial) & (raw['return'] == 0) & (costs == 0)
    frame = raw.loc[~excluded]
    # Never silently drop an invalid portfolio day; benchmark gaps alone remain
    # reportable as an unavailable comparison.
    _stats(frame['return'])
    signals = sorted({pd.Timestamp(row['rebalance_date']) for row in result.get('holdings', [])})
    periods = _periods(frame, signals, calendar)
    months = _months(frame, calendar, initial)
    overall = _summary(frame, periods, months)
    annual = []
    for year, block in frame.groupby(frame.index.year):
        year = int(year)
        year_start, year_end = pd.Timestamp(year=year, month=1, day=1), pd.Timestamp(year=year, month=12, day=31)
        year_calendar = calendar[calendar.year == year]
        first_weekday = pd.offsets.BusinessDay().rollforward(year_start)
        last_weekday = pd.offsets.BusinessDay().rollback(year_end)
        head_confirmed = calendar.min() < year_start or year_calendar.min() <= first_weekday
        tail_confirmed = calendar.max() > year_end or year_calendar.max() >= last_weekday
        complete_year = (head_confirmed and tail_confirmed and year_calendar.isin(block.index).all()
                         and (initial is None or initial.year != year))
        eligible = [row for row in periods if row['complete'] and
                    pd.Timestamp(row['first_return_date']).year == year and
                    pd.Timestamp(row['last_return_date']).year == year]
        year_months = [row for row in months if int(row['month'][:4]) == year]
        annual.append({'year': year, 'partial_year': not bool(complete_year),
                       'year_scope_note': '完整行情年度' if complete_year else '仅所列日期的部分年度，不视为完整全年。',
                       **_summary(block, eligible, year_months)})
    return {'evaluation_version': 'monthly-metrics-v1',
            'overall': overall, 'annual': annual, 'monthly': months, 'holding_periods': periods,
            'definitions': {
                'units': '收益、风险、胜率和累计收益差均为小数比例；累计收益差乘100后显示为百分点。',
                'benchmark': '工作簿中证800R（中证800全收益），缺失时只报告有据可算的组合表现。',
                'risk': '年化252交易日；波动为日收益样本标准差×sqrt(252)；夏普假设无风险收益为0，日均/日标准差×sqrt(252)，日标准差不高于1e-15时不定义。',
                'return_risk_ratio': '收益风险比=252日年化复合收益/252日年化波动；不同于夏普或信息比率。少于2个收益观察或分母不高于1e-15时为null；负收益保留负比值。',
                'return_drawdown_ratio': '收益回撤比=252日年化复合收益/区间最大回撤（正损失幅度）；无收益观察或分母不高于1e-15时为null；负收益保留负比值。',
                'drawdown': '每个统计区间以期初1为基点、用完整日收益路径重算回撤，显示正的损失幅度；年度划分不重新建仓。',
                'daily_win_rate': '日收益严格大于0的交易日数/有效收益日数；零收益计非胜日，基点和零费用初始现金建仓日不计观察。',
                'excess_daily_win_rate': '组合日收益严格大于同期中证800R的天数/可完整比较的收益天数；平局不计胜。',
                'excess': '每日差复利为prod(1+r组合-r基准)-1；累计收益差为prod(1+r组合)-prod(1+r基准)，两者分列，均不是净值比。',
                'holding_period': '信号日收盘后至下次调仓日收盘（含末日）；无下一调仓或报告首尾截断不计完整期胜率。年度胜率仅含收益日期完全落在该年的完整周期，跨年周期仅计全区间。',
                'holding_period_win_rate': '完整持有期组合累计收益>0为绝对胜；组合累计收益>同期基准累计收益为相对胜，平局不胜，分别列分母。',
                'monthly_returns': '沿连续日收益按自然月复利，不重置组合；每月列实际收益起止日。月内累计收益差与每日差复利分列，月度相对胜负按前者判断。',
                'complete_month': '仅覆盖该月行情日历全部交易日且日历月初、月末边界均已确认才计完整月；边界用跨月行情或可确认的首末工作日，不推断缺失节假日。初始现金建仓月缺少建仓日完整市场收益，无论费用是否为零均为部分月；费用仍计入收益。不完整月仍展示已有区间收益但不计胜率。',
                'monthly_win_rate': '组合/基准月度胜率=完整月累计收益严格大于0的月数/可计算的完整月数；相对月度胜率=组合月累计收益严格大于同期中证800R的完整月数/基准完整的可比月数。平局非胜。complete_months、benchmark_month_observations、relative_month_observations分别为分母；年度仅计该年完整月，缺基准月仍可计组合胜率。',
                'partial_year': '查询不覆盖该年全部可见交易日，行情日历未确认年初/年末边界，或该年包含初始现金建仓日时标为部分年度；初始费用仍计入收益，不视为完整市场收益日；不推断缺失节假日。',
                'initial_cost': '初次建仓若有非零费用，计入当日及当年组合收益；持有期统计从信号日收盘后起算。',
            }}
