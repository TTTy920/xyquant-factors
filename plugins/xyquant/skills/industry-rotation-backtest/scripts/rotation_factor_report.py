"""Five-group and top-N factor studies on the existing execution engine."""
from rotation_study import run_portfolio_study


def run_factor_study(data, field, start, end, top_n=6, *, source='builtin',
                     direction='lower', rebalance='workbook', fee_bps=0, client_factors=None,
                     universe=None):
    base={'mode':'custom','start':start,'end':end,
          'factors':[{'source':source,'field':field,'direction':direction,'weight':1}],
          'allocation':{'method':'equal'},'rebalance':rebalance,
          'missing_policy':'error','fee_bps':fee_bps,'include_comprehensive':False}
    if universe is not None:
        base['universe'] = universe
    top=run_portfolio_study(data,dict(base,top_n=top_n),client_factors)
    return {'field':field,'status':'ok',**top,
            'note':'排名重建的独立组合，不是原始因子序列或综合策略收益贡献。'}


def evaluation_rows(results):
    """Flat tables keep group and TOP-N results on identical comparison columns."""
    overall,annual,monthly=[],[],[]
    for factor in results:
        if factor.get('status')!='ok':
            continue
        portfolios=[(g['label'],g) for g in factor['groups']]+[('多头行业组合',factor)]
        for label,p in portfolios:
            ev=p['evaluation']
            def flatten(row):
                flat={**{key:p[key] for key in ['universe','universe_label'] if key in p},
                      'factor':factor['field'],'portfolio':label}
                for key,value in row.items():
                    if isinstance(value,dict):
                        for k,v in value.items():
                            flat[key+'_'+k]=v
                    else:
                        flat[key]=value
                return flat
            overall.append(flatten(ev['overall']))
            annual.extend(flatten(row) for row in ev['annual'])
            monthly.extend(flatten(row) for row in ev['monthly'])
    return overall,annual,monthly


def performance_rows(result):
    """Present the same six measures for portfolio, benchmark and excess."""
    evaluation=result['evaluation']
    def rows(summary):
        common={**{key:result[key] for key in ['universe','universe_label'] if key in result},
                **{key:summary[key] for key in ['year','partial_year','year_scope_note',
                'first_return_date','last_return_date'] if key in summary}}
        for series,win_key,count_key in [
                ('portfolio','portfolio_monthly_win_rate','complete_months'),
                ('benchmark','benchmark_monthly_win_rate','benchmark_month_observations'),
                ('excess_daily_difference_compounded','monthly_excess_win_rate','relative_month_observations')]:
            stats=summary.get(series)
            row={**common,'series':series,'benchmark_name':'中证800R',
                 'status':'ok' if stats else 'unavailable'}
            for key in ['total_return','annualized_return_252','annualized_volatility_252',
                        'max_drawdown','return_risk_ratio','return_drawdown_ratio','return_observations']:
                row[key]=stats.get(key) if stats else None
            row['monthly_win_rate']=summary.get(win_key)
            row['complete_months']=summary.get(count_key,0)
            if stats is None:
                row['unavailable_reason']=summary.get('benchmark_unavailable_reason') or '没有可计算的收益观察值。'
            yield row
    return (list(rows(evaluation['overall'])),
            [row for year in evaluation['annual'] for row in rows(year)],
            [dict(row, **{key:result[key] for key in ['universe','universe_label'] if key in result})
             for row in evaluation['monthly']])
