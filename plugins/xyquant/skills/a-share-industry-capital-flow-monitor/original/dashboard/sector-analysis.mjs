import { buildSectorObservation, buildSectorOverview } from './sector-observation.mjs';

export function analyzeSectorFlows(panel, { sectorCode = panel.default_sector_code, start, end } = {}) {
  const channels = ['financing', 'super_orders', 'dragon_tiger'];
  const catalogue = [...(panel.peer_sectors ?? []), ...panel.sectors];
  const selected = panel.sectors.find(sector => sector.code === sectorCode);
  const series = code => panel.series[code] ?? panel.peer_series?.[code];
  const dates = panel.dates;
  const period = dates.flatMap((date, index) => (!start || date >= start) && (!end || date <= end) ? [index] : []);

  function units(value) {
    if (value == null) return null;
    const match = /^(-?)(\d+)(?:\.(\d{1,4}))?$/.exec(String(value));
    if (!match) return null;
    const [, sign, whole, fraction = ''] = match;
    const magnitude = BigInt(whole) * 10_000n + BigInt(fraction.padEnd(4, '0'));
    return sign ? -magnitude : magnitude;
  }

  function amount(value) {
    if (value === null) return null;
    const magnitude = (value < 0n ? -value : value).toString().padStart(5, '0');
    return `${value < 0n ? '-' : ''}${magnitude.slice(0, -4)}.${magnitude.slice(-4)}`;
  }

  function complete(code, index) {
    const row = series(code);
    return channels.every(key => units(row?.[key]?.[index]) !== null);
  }

  function totalsFor(code, indices) {
    const row = series(code);
    return Object.fromEntries(channels.map(key => [key, indices.length
      ? indices.reduce((sum, index) => sum + (units(row?.[key]?.[index]) ?? 0n), 0n) : null]));
  }

  function formatAmounts(values) {
    return Object.fromEntries(channels.map(key => [key, amount(values[key])]));
  }

  function direction(values) {
    if (values.every(value => value > 0n)) return 'positive';
    if (values.every(value => value < 0n)) return 'negative';
    if (values.some(value => value > 0n) && values.some(value => value < 0n)) return 'divergent';
    return 'neutral';
  }

  const common = period.filter(index => complete(sectorCode, index));
  const rawTotals = totalsFor(sectorCode, common);
  const directionCounts = { positive: 0, negative: 0, divergent: 0, neutral: 0 };
  let latestDivergence = null;
  for (const index of common) {
    const row = Object.fromEntries(channels.map(key => [key, units(series(sectorCode)[key][index])]));
    const kind = direction(Object.values(row));
    directionCounts[kind] += 1;
    if (kind === 'divergent') latestDivergence = { date: dates[index], amounts: formatAmounts(row) };
  }

  const parentCode = selected?.level === 2 ? selected.parent_code : selected?.code;
  const level1 = catalogue.filter(sector => sector.level === 1);
  const parentName = level1.find(sector => sector.code === parentCode)?.name ?? null;
  const rankDates = parentName ? period.filter(index => level1.every(sector => complete(sector.code, index))) : [];
  const comparable = rankDates.length ? level1.map(sector => totalsFor(sector.code, rankDates)) : [];
  const target = totalsFor(parentCode, rankDates);
  const peers = Object.fromEntries(channels.map(key => {
    const higher = comparable.filter(row => row[key] > target[key]).length;
    const tied = comparable.filter(row => row[key] === target[key]).length;
    const lower = comparable.length - higher - tied;
    return [key, { rank: comparable.length ? higher + 1 : null, count: comparable.length, higher, tied, lower }];
  }));
  const level1Ranking = {
    sectorCode: parentCode ?? null,
    sectorName: parentName,
    universeCount: level1.length,
    dates: rankDates.map(index => dates[index]),
    peers,
  };

  const order = (left, right) => left === right ? 0 : left > right ? 1 : -1;
  const parentIndex = level1.findIndex(sector => sector.code === parentCode);
  function rankMetric(valueOf, basis, compare = order) {
    if (parentIndex < 0) return null;
    const values = level1.map(sector => valueOf(series(sector.code)));
    if (values.some(value => value == null)) return null;
    const ownValue = values[parentIndex];
    const standings = values.map(value => compare(value, ownValue));
    return {
      rank: 1 + standings.filter(value => value > 0).length,
      tied: standings.filter(value => value === 0).length,
      count: values.length,
      basis,
    };
  }
  function rankBasis(label, indices) {
    const first = dates[indices[0]];
    const last = dates[indices.at(-1)];
    const range = first === last ? first : `${first} 至 ${last}`;
    return `${label} · ${range}${indices.length > 1 ? ` · ${indices.length} 个交易日` : ''}`;
  }
  function previousRank(channel, label) {
    return peers[channel].rank == null ? null : { ...peers[channel], basis: rankBasis(label, rankDates) };
  }
  function rankableLeverage(row, index) {
    const value = row?.financing_leverage_rankable_pct?.[index];
    return value == null || !Number.isFinite(Number(value)) ? null : Number(value);
  }
  const leverageDate = period.findLast(index => level1.every(sector => rankableLeverage(series(sector.code), index) !== null));
  const shareDates = rankDates.filter(index => level1.every(sector => {
    const row = series(sector.code);
    return units(row?.super_orders_gross?.[index]) !== null && units(row?.super_orders_turnover?.[index]) > 0n;
  }));
  const stockDates = rankDates.filter(index => level1.every(sector =>
    Array.isArray(series(sector.code)?.dragon_tiger_stock_ids?.[index])));
  const overviewRanks = {
    balance: previousRank('financing', '累计融资余额变动'),
    financing_leverage_pct: leverageDate === undefined ? null : rankMetric(
      row => rankableLeverage(row, leverageDate), rankBasis('最新可比融资余额流通市值占比', [leverageDate])),
    super_orders_gross_turnover_pct: shareDates.length ? rankMetric(row => ({
      gross: shareDates.reduce((sum, index) => sum + units(row.super_orders_gross[index]), 0n),
      turnover: shareDates.reduce((sum, index) => sum + units(row.super_orders_turnover[index]), 0n),
    }), rankBasis('区间超大单成交额占比', shareDates), (left, right) =>
      order(left.gross * right.turnover, right.gross * left.turnover)) : null,
    super_orders_net_turnover_pct: previousRank('super_orders', '累计超大单净额'),
    dragon_tiger: previousRank('dragon_tiger', '累计龙虎榜披露净额'),
    dragon_tiger_count: stockDates.length ? rankMetric(row => new Set(
      stockDates.flatMap(index => row.dragon_tiger_stock_ids[index]),
    ).size, rankBasis('区间去重上榜个股数量', stockDates)) : null,
  };

  const children = catalogue.filter(sector => sector.level === 2 && sector.parent_code === parentCode)
    .sort((left, right) => left.code.localeCompare(right.code));
  let attribution = null;
  if (parentName && children.length) {
    const parent = totalsFor(parentCode, period);
    const rawChildren = children.map(sector => ({
      code: sector.code, name: sector.name, amounts: totalsFor(sector.code, period),
    }));
    const residual = Object.fromEntries(channels.map(key => [key, period.length
      ? parent[key] - rawChildren.reduce((sum, row) => sum + row.amounts[key], 0n) : null]));
    attribution = {
      parentCode, parentName,
      dates: period.map(index => dates[index]),
      children: rawChildren.map(row => {
        const childSeries = series(row.code);
        const overview = Array.isArray(childSeries?.balance)
          ? buildSectorOverview(childSeries, dates, period, { units, amount }) : null;
        const metrics = overview?.rows.map(({ values, rank, historicalPercentileValues, historicalPercentileSampleDays, ...metric }) =>
          metric) ?? [];
        return { ...row, amounts: formatAmounts(row.amounts), metrics };
      }),
      parentAmounts: formatAmounts(parent),
      residualAmounts: formatAmounts(residual),
    };
  }

  let recentComparison = null;
  if (common.length >= 10) {
    const priorDays = common.slice(-10, -5);
    const recentDays = common.slice(-5);
    const prior = totalsFor(sectorCode, priorDays);
    const recent = totalsFor(sectorCode, recentDays);
    recentComparison = {
      priorDates: priorDays.map(index => dates[index]),
      recentDates: recentDays.map(index => dates[index]),
      priorAmounts: formatAmounts(prior), recentAmounts: formatAmounts(recent),
      reversed: channels.filter(key => (prior[key] > 0n && recent[key] < 0n) || (prior[key] < 0n && recent[key] > 0n)),
    };
  }

  const pattern = { positive: 'all_positive', negative: 'all_negative', divergent: 'divergent', neutral: 'flat_or_partial' };
  const diagnostics = {
    commonDates: common.map(index => dates[index]),
    periodDays: period.length,
    pattern: common.length ? pattern[direction(Object.values(rawTotals))] : 'no_data',
    totals: formatAmounts(rawTotals), directionCounts, latestDivergence,
    peerScope: '申万一级行业',
    peerCount: comparable.length, peers, level1Ranking, attribution, recentComparison,
  };
  return {
    ...diagnostics,
    observation: buildSectorObservation(panel, selected, period, { units, amount }),
    overview: buildSectorOverview(series(sectorCode), dates, period, { units, amount, ranks: overviewRanks }),
  };
}
