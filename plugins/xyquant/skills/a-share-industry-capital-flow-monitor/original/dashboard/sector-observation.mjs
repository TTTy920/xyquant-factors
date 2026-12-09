export function buildSectorObservation(panel, sector, period, { units, amount }) {
  if (sector?.level !== 1) return null;
  const series = panel.series[sector.code];
  const dates = panel.dates;
  const dataDate = index => dates[index] ?? null;
  const asNumber = value => value == null || !Number.isFinite(Number(value)) ? null : Number(value);
  const sumYuan = (values, indices) => indices.length
    ? amount(indices.reduce((total, index) => total + units(values[index]), 0n)) : null;
  const has = (values, index) => asNumber(values?.[index]) !== null;

  const latestLeverage = period.length ? dates.findLastIndex((_, index) =>
    index <= period.at(-1) && series.leverage?.[index] != null) : -1;
  const leverage = latestLeverage < 0 ? panel.prior_leverage?.[sector.code] ?? { asOf: null }
    : { asOf: dataDate(latestLeverage), ...series.leverage[latestLeverage] };
  const grossIndices = period.filter(index => has(series.super_orders_gross, index));
  const shareIndices = grossIndices.filter(index => asNumber(series.super_orders_turnover?.[index]) > 0);
  const ordersNetIndices = period.filter(index => has(series.super_orders, index));
  const matching = shareIndices.filter(index => has(series.super_orders, index));
  const grossYuan = sumYuan(series.super_orders_gross, grossIndices);
  const shareGrossYuan = sumYuan(series.super_orders_gross, shareIndices);
  const turnoverYuan = sumYuan(series.super_orders_turnover, shareIndices);
  const sharePct = Number(turnoverYuan) > 0 ? Number(shareGrossYuan) / Number(turnoverYuan) * 100 : null;
  const reference = panel.prior_orders?.[sector.code] ?? [];
  const priorObservations = [...reference, ...dates.slice(0, period[0] ?? 0).map((date, index) => [
    date, series.super_orders_gross?.[index], series.super_orders_turnover?.[index],
  ])].filter(([, gross, turnover]) => asNumber(gross) !== null && asNumber(turnover) > 0);
  const priorWindow = shareIndices.length ? priorObservations.slice(-shareIndices.length) : [];
  const priorSum = column => Number(priorWindow.reduce((total, row) => total + units(row[column]), 0n));
  const priorSharePct = priorWindow.length && priorWindow.length === shareIndices.length
    ? priorSum(1) / priorSum(2) * 100 : null;
  const shareChangePp = priorSharePct === null ? null : sharePct - priorSharePct;
  const superOrders = {
    asOf: dataDate(grossIndices.at(-1)), grossYuan, turnoverYuan, netYuan: sumYuan(series.super_orders, ordersNetIndices),
    netComparableYuan: sumYuan(series.super_orders, matching), sharePct, priorSharePct, shareChangePp,
    grossDays: grossIndices.length, shareDays: shareIndices.length, netDays: ordersNetIndices.length, netComparableDays: matching.length,
    priorStartDate: priorWindow[0]?.[0] ?? null, priorEndDate: priorWindow.at(-1)?.[0] ?? null,
    netAsOf: dataDate(ordersNetIndices.at(-1)),
  };

  const dragonIndices = period.filter(index => has(series.dragon_tiger, index));
  const stockDays = dragonIndices.length && dragonIndices.every(index => has(series.dragon_tiger_count, index))
    ? dragonIndices.reduce((total, index) => total + Number(series.dragon_tiger_count[index]), 0) : null;
  const dragonTiger = {
    asOf: dataDate(dragonIndices.at(-1)), netYuan: sumYuan(series.dragon_tiger, dragonIndices), stockDays,
    observedDays: dragonIndices.length,
  };

  return {
    industryName: sector.name,
    period: { startDate: dataDate(period[0]), endDate: dataDate(period.at(-1)), sessions: period.length },
    leverage, superOrders, dragonTiger,
  };
}

export function buildSectorOverview(series, dates, period, { units, amount, ranks = {} }) {
  if (!series || !period.length) return null;

  const first = period[0];
  const last = period.at(-1);
  const rawAmount = (key, index) => units(series[key]?.[index]);
  const sumAmount = (key, indices) => indices.reduce((sum, index) => sum + (rawAmount(key, index) ?? 0n), 0n);
  const decimal = value => value == null || value === '' || !Number.isFinite(Number(value)) ? null : Number(value);
  const weightedShare = key => {
    const comparable = period.filter(index => rawAmount('super_orders_turnover', index) > 0n);
    const turnover = sumAmount('super_orders_turnover', comparable);
    const numerator = sumAmount(key, comparable);
    return turnover > 0n ? Number(numerator) / Number(turnover) : 0;
  };
  function metricRow(key, label, type, read, includeChange, periodValue) {
    const values = period.map(read);
    const firstObserved = values.findIndex(value => value !== null);
    const lastObserved = values.findLastIndex(value => value !== null);
    const latest = values[lastObserved] ?? null;
    const format = type === 'amount' ? amount : value => value;
    const zero = type === 'amount' ? 0n : 0;
    return {
      key, label, type,
      latest: format(latest ?? zero),
      firstDate: dates[period[firstObserved]] ?? null,
      latestDate: dates[period[lastObserved]] ?? null,
      latestIndex: period[lastObserved],
      change: includeChange && latest !== null ? format(latest - values[firstObserved]) : null,
      period: periodValue,
      values: values.map(value => format(value ?? zero)),
    };
  }
  const ratioRow = (key, label, periodValue, fallback) => {
    const read = index => {
      const pct = decimal(series[key]?.[index] ?? fallback?.(index));
      return pct == null ? null : pct / 100;
    };
    return metricRow(key, label, 'ratio', read, true, periodValue);
  };
  const listed = new Set(period.flatMap(index => series.dragon_tiger_stock_ids?.[index] ?? []));
  const rows = [
    metricRow('balance', '融资余额', 'amount', index => rawAmount('balance', index), true, null),
    ratioRow('financing_leverage_pct', '融资余额流通市值占比', null, index => series.leverage?.[index]?.pct),
    ratioRow('super_orders_gross_turnover_pct', '超大单成交额占比', weightedShare('super_orders_gross')),
    ratioRow('super_orders_net_turnover_pct', '超大单净流入占比', weightedShare('super_orders')),
    metricRow('dragon_tiger', '龙虎榜披露净额', 'amount', index => rawAmount('dragon_tiger', index),
      false, amount(sumAmount('dragon_tiger', period))),
    metricRow('dragon_tiger_count', '龙虎榜上榜个股数量', 'count', index => decimal(series.dragon_tiger_count?.[index]),
      false, listed.size),
  ];
  return {
    startDate: dates[first], endDate: dates[last],
    rows: rows.map(({ latestIndex, ...row }) => {
      const hasHistory = row.key !== 'dragon_tiger' && row.key !== 'dragon_tiger_count';
      const history = hasHistory ? series.historical_percentiles?.[row.key] : null;
      const samples = hasHistory ? series.historical_percentile_samples?.[row.key] : null;
      return {
        ...row,
        rank: ranks[row.key] ?? null,
        historicalPercentile: history?.[latestIndex] ?? null,
        historyDays: samples?.[latestIndex] ?? null,
        historicalPercentileValues: hasHistory ? period.map(index => history?.[index] ?? null) : null,
        historicalPercentileSampleDays: hasHistory ? period.map(index => samples?.[index] ?? null) : null,
      };
    }),
  };
}
