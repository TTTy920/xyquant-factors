import { decimalUnits, formatDecimal, inputError, percentOf, prepareRange } from './market.mjs';
import { describeIndustrySnapshot, hasSnapshotBalance, snapshotMarketRow, snapshotRows } from './snapshot.mjs';
import { analyzeSectorFlows } from './dashboard/sector-analysis.mjs';

export const MAX_PANEL_SESSIONS = 120;
const DEFAULT_LOOKBACK = 20;
const HISTORICAL_WINDOW = 1010;
const CHANNELS = ['financing', 'super_orders', 'dragon_tiger'];
const HISTORICAL_METRICS = ['balance', 'financing_leverage_pct', 'super_orders_gross_turnover_pct', 'super_orders_net_turnover_pct'];
const SHSZ_TURNOVER_SCOPE = '沪深 A 股及境内存托凭证';
const SHSZBJ_TURNOVER_SCOPE = '沪深京 A 股及境内存托凭证';

function loadFlowIndex(snapshot, label, supplements) {
  const sources = [snapshot, ...supplements].filter(Boolean);
  const primarySource = sources[0];
  const byCode = new Map();
  const dates = new Set();
  const supplementsByCode = new Map();
  for (const source of sources) {
    if (!Array.isArray(source.rows)) throw inputError(`本地${label}快照的结构不完整。`);
    for (const row of source.rows) {
      if (row.classification_status === 'carried_forward') continue;
      const key = String(row.industry_code);
      if (!byCode.has(key)) byCode.set(key, new Map());
      const series = byCode.get(key);
      if (series.has(row.date)) throw inputError(`${label}快照存在重复的行业交易日。`);
      series.set(row.date, row);
      dates.add(row.date);
      if (source !== snapshot && row.net_yuan != null) {
        if (!supplementsByCode.has(key)) supplementsByCode.set(key, new Map());
        const entries = supplementsByCode.get(key);
        if (!entries.has(source)) entries.set(source, {
          source: source.source, method: source.method, start_date: row.date, end_date: row.date,
        });
        const entry = entries.get(source);
        if (row.date < entry.start_date) entry.start_date = row.date;
        if (row.date > entry.end_date) entry.end_date = row.date;
      }
    }
  }
  return {
    dates: [...dates].sort(),
    byCode,
    metadataFor(code) {
      const validDates = [...(byCode.get(code)?.values() ?? [])].filter(row => row.net_yuan != null)
        .map(row => row.date).sort();
      const entries = [...(supplementsByCode.get(code)?.values() ?? [])];
      return {
        label,
        source: primarySource?.source ?? null,
        method: primarySource?.method ?? null,
        scope: primarySource?.scope ?? null,
        classification_note: primarySource?.classification_note ?? null,
        turnover_method: primarySource?.turnover_method ?? null,
        start_date: validDates[0] ?? null,
        end_date: validDates.at(-1) ?? null,
        ...(entries.length === 1 ? { supplement: entries[0] } : {}),
        ...(entries.length > 1 ? { supplements: entries } : {}),
      };
    },
  };
}

function selectSectors(catalogue, { level, industries, parent_industry, include_all_industries, require_level1 }) {
  let candidates = catalogue.filter(row => level === undefined || row.level === level);
  if (parent_industry) {
    const parent = catalogue.find(row => row.level === 1 && [row.name, row.code].includes(parent_industry));
    if (!parent) throw inputError(`未识别申万一级行业 ${parent_industry}。`);
    candidates = candidates.filter(row => row.parent_code === parent.code);
  }
  if (industries?.length) {
    const selected = new Set(industries.flatMap(industry => {
      const matches = candidates.filter(row => (!require_level1 || row.level === 1) && [row.name, row.code].includes(industry));
      if (!matches.length) throw inputError(`未识别所选范围中的行业 ${industry}。`);
      if (matches.length > 1) throw inputError(`行业名称 ${industry} 匹配多个层级，请使用代码或指定层级。`);
      return matches.map(row => row.code);
    }));
    if (level === undefined && !parent_industry) {
      for (const row of candidates) if (selected.has(row.parent_code)) selected.add(row.code);
    }
    return candidates.filter(row => selected.has(row.code));
  }
  if (include_all_industries || parent_industry || level !== undefined) return candidates;
  const focus = candidates.find(row => row.level === 1 && row.name === '电子') ?? candidates[0];
  return candidates.filter(row => row.code === focus.code || row.parent_code === focus.code);
}

function sumObserved(values) {
  const observed = values.filter(value => value != null);
  return {
    observed_days: observed.length,
    amount_yuan: observed.length ? formatDecimal(observed.reduce((total, value) => total + decimalUnits(value), 0n)) : null,
  };
}

function summarizePanel(series, dates) {
  const matching = dates.map((_, index) => index).filter(index => CHANNELS.every(key => series[key][index] !== null));
  return {
    common_dates: matching.map(index => dates[index]),
    per_channel: Object.fromEntries(CHANNELS.map(key => [key, sumObserved(series[key])])),
    on_common_dates: Object.fromEntries(CHANNELS.map(key => [key, sumObserved(matching.map(index => series[key][index]))])),
  };
}

function allocateSeries(visible, level) {
  const channels = { financing: [], super_orders: [], dragon_tiger: [] };
  if (!visible) return level === 1 ? {
    ...channels, financing_leverage_pct: [], financing_leverage_rankable_pct: [],
    super_orders_gross: [], super_orders_turnover: [], dragon_tiger_stock_ids: [],
  } : channels;
  return {
    ...channels, balance: [], financing_share_pct: [], financing_count: [],
    super_orders_count: [], dragon_tiger_count: [], dragon_tiger_missing_count: [],
    financing_leverage_pct: [], financing_leverage_rankable_pct: [], financing_turnover_pct: [], industry_turnover_yuan: [],
    super_orders_gross: [], super_orders_turnover: [], super_orders_gross_turnover_pct: [], super_orders_net_turnover_pct: [],
    dragon_tiger_stock_ids: [],
  };
}

function loadTurnoverHistory(snapshot, key, label) {
  if (!snapshot) return { dates: [], index: new Map(), values: {} };
  const { dates, source } = snapshot;
  const values = snapshot[key];
  if (!Array.isArray(dates) || dates.some((date, index) => typeof date !== 'string' || (index > 0 && dates[index - 1] >= date))
    || !values || Object.values(values).some(arr => !Array.isArray(arr) || arr.length !== dates.length
      || arr.some(value => value !== null && !Number.isFinite(value)))) {
    throw inputError(`本地历史${label}快照的结构不完整。`);
  }
  return { dates, index: new Map(dates.map((date, index) => [date, index])), values, source };
}

function observationsWithinHistory(values, earliest, end, current) {
  let count = 0;
  let atOrBelow = 0;
  let firstValid = null;
  for (let i = earliest; i < end; i++) {
    const value = values[i];
    if (value == null) continue;
    firstValid ??= i;
    count++;
    if (current != null && value <= current) atOrBelow++;
  }
  return { count, firstValid, percentile: current != null && count ? atOrBelow / count : null };
}

function numericPercentage(numerator, denominator) {
  const n = Number(numerator);
  const d = Number(denominator);
  if (numerator == null || !Number.isFinite(n) || !Number.isFinite(d) || d <= 0) return null;
  return Number((n / d * 100).toFixed(6));
}

function attachHistoryPercentiles(series, targetIndices, historyDates, readPoint) {
  const reference = historyDates.map(readPoint);
  const metrics = HISTORICAL_METRICS.map((metric, index) => {
    const pastValues = reference.map(point => point[index]);
    const points = targetIndices.map((target, i) => {
      const current = series[metric === 'financing_leverage_pct' ? 'financing_leverage_rankable_pct' : metric][i];
      return observationsWithinHistory(pastValues, Math.max(0, target - HISTORICAL_WINDOW), target,
        current == null ? null : Number(current));
    });
    return [metric, points];
  });
  series.historical_percentiles = Object.fromEntries(metrics.map(([metric, points]) => [metric, points.map(point => point.percentile)]));
  series.historical_percentile_samples = Object.fromEntries(metrics.map(([metric, points]) => [metric, points.map(point => point.count)]));
  series.historical_percentile_sample_start_dates = Object.fromEntries(metrics.map(([metric, points]) => [
    metric, points.map(point => point.firstValid === null ? null : historyDates[point.firstValid]),
  ]));
}

function loadDragonTigerIdentities(snapshot) {
  const byCode = new Map();
  if (snapshot && !Array.isArray(snapshot.rows)) throw inputError('本地龙虎榜证券明细快照的结构不完整。');
  for (const row of snapshot?.rows ?? []) {
    if (!Array.isArray(row.observed_stock_ids)) throw inputError('龙虎榜证券明细缺少已核实的个股记录。');
    const ids = row.observed_stock_ids.map(String);
    if (ids.some(id => !id || id === 'undefined' || id === 'null') || new Set(ids).size !== ids.length) {
      throw inputError('龙虎榜证券明细的证券标识无效或重复。');
    }
    const code = String(row.industry_code);
    if (!byCode.has(code)) byCode.set(code, new Map());
    const days = byCode.get(code);
    if (days.has(row.date)) throw inputError('龙虎榜证券明细存在重复的行业交易日。');
    days.set(row.date, ids);
  }
  return byCode;
}

function loadBeijingTurnover(snapshot) {
  const byDate = new Map();
  if (snapshot && !Array.isArray(snapshot.rows)) throw inputError('本地北交所行业成交额快照的结构不完整。');
  for (const row of snapshot?.rows ?? []) {
    if (typeof row.turnover_yuan_by_code !== 'object' || row.turnover_yuan_by_code === null || byDate.has(row.date)) {
      throw inputError('本地北交所行业成交额快照存在无效或重复的交易日。');
    }
    byDate.set(row.date, row.turnover_yuan_by_code);
  }
  return byDate;
}

function scopedTurnover(shszTurnover, beijingTurnover) {
  if (shszTurnover == null) return null;
  return beijingTurnover === undefined ? shszTurnover
    : formatDecimal(decimalUnits(shszTurnover) + decimalUnits(beijingTurnover));
}

function verifiedDragonIdentities(dragon, ids) {
  return dragon?.net_yuan != null && !dragon.missing_stock_count && ids?.length === dragon.observed_stock_count ? ids : null;
}

function readLeveragePoint(finance, dateIndex, industryIndex, rows = finance.level1Rows) {
  const row = rows[dateIndex]?.[industryIndex];
  if (!hasSnapshotBalance(row) || !(row[1] > 0)) return null;
  const completeCoverage = (row[3] > 0 && row[3] === row[4]) || finance.complete_float_dates?.has(finance.dates[dateIndex]) === true;
  return { pct: (row[0] / row[1]) * 100, eligibleCount: row[3], coveredCount: row[4], completeCoverage };
}

function isCompleteLeverage(point) {
  return point?.completeCoverage === true;
}

function leverageWithContext(finance, dateIndex, industryIndex) {
  if (dateIndex === undefined) return null;
  const point = readLeveragePoint(finance, dateIndex, industryIndex);
  if (!point) return null;
  const peerPoints = finance.level1.map((_, index) => readLeveragePoint(finance, dateIndex, index)).filter(isCompleteLeverage);
  const comparable = isCompleteLeverage(point);
  const history = [];
  if (comparable) {
    for (let i = Math.max(0, dateIndex - HISTORICAL_WINDOW); i < dateIndex; i++) {
      const past = readLeveragePoint(finance, i, industryIndex);
      if (isCompleteLeverage(past)) history.push(past.pct);
    }
  }
  return {
    ...point,
    rank: comparable && peerPoints.length === finance.level1.length ? 1 + peerPoints.filter(peer => peer.pct > point.pct).length : null,
    rankCount: peerPoints.length,
    universeCount: finance.level1.length,
    historyPercentile: history.length ? history.filter(value => value <= point.pct).length / history.length * 100 : null,
    historyDays: history.length,
  };
}

export function createSectorCapitalQuery(finance, superOrders, dragonTiger,
  { orderUpdates = [], leaderboardUpdates = [], dragonTigerStocks, beijingTurnover, grossOrderHistory,
    netOrderHistory, secondaryNetOrderHistory } = {}) {
  const parentNames = new Map(finance.level1.map(row => [row.code, row.name]));
  const catalogue = [
    ...finance.level1.map(row => ({ ...row, level: 1 })),
    ...finance.level2.map(row => ({ ...row, level: 2, parent_name: parentNames.get(row.parent_code) })),
  ];
  const financeIndices = new Map(finance.dates.map((date, index) => [date, index]));
  const orders = loadFlowIndex(superOrders, '超大单净额', orderUpdates);
  const leaderboard = loadFlowIndex(dragonTiger, '龙虎榜净买入', leaderboardUpdates);
  const leaderboardIdentities = loadDragonTigerIdentities(dragonTigerStocks);
  const beijingByDate = loadBeijingTurnover(beijingTurnover);
  const grossHistory = loadTurnoverHistory(grossOrderHistory, 'gross_turnover_pct_by_code', '超大单成交额占比');
  const netHistoryByLevel = {
    1: loadTurnoverHistory(netOrderHistory, 'net_turnover_pct_by_code', '一级超大单净流入占比'),
    2: loadTurnoverHistory(secondaryNetOrderHistory, 'net_turnover_pct_by_code', '二级超大单净流入占比'),
  };
  const allDates = [...new Set([...finance.dates, ...orders.dates, ...leaderboard.dates])].sort();
  const percentileCalendar = [...new Set([...allDates, ...grossHistory.dates,
    ...netHistoryByLevel[1].dates, ...netHistoryByLevel[2].dates])].sort();
  const percentileIndices = new Map(percentileCalendar.map((date, index) => [date, index]));
  const previousDates = new Map(allDates.map((date, index) => [date, allDates[index - 1]]));
  const financingPosition = new Map(catalogue.map(row => [row.code, {
    index: (row.level === 1 ? finance.level1 : finance.level2).findIndex(group => group.code === row.code),
    rows: row.level === 1 ? finance.level1Rows : finance.level2Rows,
  }]));
  const metadata = describeIndustrySnapshot(finance);
  const financeSourceFor = date => metadata.lineage?.find(row => date >= row.start_date && date <= row.end_date)?.financing_source;
  const financeTransitions = new Set(finance.dates.filter((date, index) => index > 0
    && financeSourceFor(date) !== financeSourceFor(finance.dates[index - 1])));
  const financingSource = {
    label: '融资余额变动', source: metadata.source, scope: metadata.denominator_scope,
    method: '该交易日融资余额减前一已知市场交易日余额。任一日期缺数据时该日变化留空。',
    leverage_method: '杠杆率为融资余额除以行业全部上市沪深京 A 股及境内存托凭证流通市值。历史分位与同行排名使用流通市值完整记录，历史分位仅比较当天以前的 1010 个市场交易日。',
    start_date: finance.dates[0], end_date: finance.dates.at(-1),
    ...(metadata.lineage ? { lineage: metadata.lineage } : {}),
  };

  return function querySectorCapitalPanel(args = {}) {
    const { start_date, end_date, lookback_sessions = DEFAULT_LOOKBACK } = args;
    if (!Number.isInteger(lookback_sessions) || lookback_sessions < 1 || lookback_sessions > MAX_PANEL_SESSIONS) {
      throw inputError(`近端交易日数量须为 1 至 ${MAX_PANEL_SESSIONS} 的整数。`);
    }
    if (args.level === 1 && args.parent_industry) throw inputError('请使用申万二级查看一级行业的下属行业。');
    if (start_date) prepareRange({ start_date, end_date: start_date });
    if (end_date) prepareRange({ start_date: end_date, end_date });
    if (start_date && end_date) prepareRange({ start_date, end_date });

    const sectors = selectSectors(catalogue, args);
    if (!sectors.length) throw inputError('所选范围无申万行业。');
    const focusSector = sectors.find(row => row.name === '电子') ?? sectors[0];
    const focusCode = focusSector.code;
    const focusOrders = orders.byCode.get(focusCode);
    const focusLeaderboard = leaderboard.byCode.get(focusCode);
    const focusFinance = financingPosition.get(focusCode);
    const newestCommon = allDates.findLast(date => {
      if (focusOrders?.get(date)?.net_yuan == null || focusLeaderboard?.get(date)?.net_yuan == null) return false;
      const index = financeIndices.get(date);
      if (!(index > 0) || finance.dates[index - 1] !== previousDates.get(date)) return false;
      return hasSnapshotBalance(focusFinance.rows[index][focusFinance.index]) && hasSnapshotBalance(focusFinance.rows[index - 1][focusFinance.index]);
    });
    const newestFocus = allDates.findLast(date => financeIndices.has(date)
      || focusOrders?.get(date)?.net_yuan != null || focusLeaderboard?.get(date)?.net_yuan != null);
    const until = end_date ?? (args.latest_available || start_date ? newestFocus : newestCommon ?? newestFocus);
    if (start_date && start_date > until) throw inputError('起始日期之后没有可用的交易日。');
    const dateRange = allDates.filter(date => date <= until && (!start_date || date >= start_date));
    const dates = start_date ? dateRange : dateRange.slice(-lookback_sessions);
    if (dates.length > MAX_PANEL_SESSIONS) throw inputError(`单次面板最多返回 ${MAX_PANEL_SESSIONS} 个交易日，请缩短区间。`);
    if (!dates.length) throw inputError('所选日期区间没有可用的交易日。');
    const historyOffset = Math.max(0, percentileIndices.get(dates[0]) - HISTORICAL_WINDOW);
    const historyDates = percentileCalendar.slice(historyOffset, percentileIndices.get(dates.at(-1)) + 1);
    const historyTargets = dates.map(date => percentileIndices.get(date) - historyOffset);
    const selectedLevel1 = sectors.filter(sector => sector.level === 1);
    const includeBeijingTurnover = selectedLevel1.length > 0
      && dates.every(date => selectedLevel1.every(sector => beijingByDate.get(date)?.[sector.code] != null));
    const focusIncludesBeijing = includeBeijingTurnover && selectedLevel1.some(sector => sector.code === focusCode);
    const latestLeverageDate = finance.dates.findLast((_, index) =>
      isCompleteLeverage(readLeveragePoint(finance, index, focusFinance.index, focusFinance.rows)));
    const sources = {
      financing: {
        ...financingSource,
        leverage_end_date: latestLeverageDate ?? null,
        daily_turnover_scope: focusIncludesBeijing ? SHSZBJ_TURNOVER_SCOPE : SHSZ_TURNOVER_SCOPE,
        daily_turnover_scope_by_level: { 1: includeBeijingTurnover ? SHSZBJ_TURNOVER_SCOPE : SHSZ_TURNOVER_SCOPE, 2: SHSZ_TURNOVER_SCOPE },
        daily_turnover_method: focusIncludesBeijing
          ? '融资余额除以沪深京同一行业、同一交易日的成交额。沪深成交额与北交所成交额分别核实后相加。'
          : '融资余额覆盖沪深京，日成交额分母覆盖同日同一行业的沪深证券。',
        ...(includeBeijingTurnover ? { beijing_turnover_source: beijingTurnover.source ?? null } : {}),
      },
      super_orders: { ...orders.metadataFor(focusCode), daily_turnover_scope: SHSZ_TURNOVER_SCOPE,
        ...(grossHistory.source ? { gross_turnover_history_source: grossHistory.source } : {}),
        ...(netHistoryByLevel[focusSector.level].source ? {
          net_turnover_history_source: netHistoryByLevel[focusSector.level].source,
        } : {}),
        net_turnover_history_source_by_level: { 1: netHistoryByLevel[1].source ?? null, 2: netHistoryByLevel[2].source ?? null },
      },
      dragon_tiger: {
        ...leaderboard.metadataFor(focusCode),
        ...(dragonTigerStocks?.source ? { stock_identity_source: dragonTigerStocks.source } : {}),
      },
    };

    const indices = new Set();
    for (const date of dates) {
      const index = financeIndices.get(date);
      if (index === undefined) continue;
      indices.add(index);
      if (index > 0) indices.add(index - 1);
    }
    const visibleCodes = new Set(sectors.map(row => row.code));
    const parents = new Set(sectors.map(row => row.level === 1 ? row.code : row.parent_code));
    const peerSectors = catalogue.filter(row => !visibleCodes.has(row.code)
      && (row.level === 1 || parents.has(row.parent_code)));
    const includedSectors = [...sectors, ...peerSectors];
    const selectedCodes = new Set(includedSectors.map(row => row.code));
    const byCode = new Map(includedSectors.map(row => [row.code, new Map()]));
    for (const [level, groups] of [[1, finance.level1], [2, finance.level2]]) {
      const selected = groups.flatMap((row, index) => selectedCodes.has(row.code) ? [index] : []);
      for (const row of snapshotRows(finance, level, [...indices], selected)) {
        byCode.get(row.industry_code).set(row.trading_date, row);
      }
    }
    const marketByIndex = new Map([...indices].map(index => [index, snapshotMarketRow(finance, index)]));
    const series = {};
    const peerSeries = {};
    const priorOrders = {};
    const priorLeverage = {};
    const priorFinanceIndex = finance.dates.findLastIndex(date => date < dates[0]);
    const historicalOrderDates = orders.dates.filter(date => date < dates[0]).slice(-MAX_PANEL_SESSIONS);
    for (const { code, level, parent_code } of includedSectors) {
      const visible = visibleCodes.has(code);
      const detailed = visible || (level === 2 && visibleCodes.has(parent_code));
      const result = allocateSeries(detailed, level);
      const usesBeijing = visible && level === 1 && includeBeijingTurnover;
      if (detailed) result.industry_turnover_scope = usesBeijing ? SHSZBJ_TURNOVER_SCOPE : SHSZ_TURNOVER_SCOPE;
      const useObservation = visible && level === 1;
      if (useObservation) {
        result.leverage = [];
        priorOrders[code] = historicalOrderDates.flatMap(date => {
          const row = orders.byCode.get(code)?.get(date);
          return row?.gross_yuan != null && row.turnover_yuan != null ? [[date, row.gross_yuan, row.turnover_yuan]] : [];
        });
        const industryIndex = financingPosition.get(code).index;
        let referenceIndex = priorFinanceIndex;
        while (referenceIndex >= 0 && !readLeveragePoint(finance, referenceIndex, industryIndex)) referenceIndex--;
        if (referenceIndex >= 0) {
          priorLeverage[code] = {
            asOf: finance.dates[referenceIndex], ...leverageWithContext(finance, referenceIndex, industryIndex),
          };
        }
      }
      const dailyFinancing = byCode.get(code);
      const financePosition = financingPosition.get(code);
      const dailyLeaderboardIdentities = leaderboardIdentities.get(code);
      const dailyOrders = orders.byCode.get(code);
      const netHistory = netHistoryByLevel[level];
      for (const date of dates) {
        const index = financeIndices.get(date);
        const today = dailyFinancing.get(date);
        const prior = index > 0 && finance.dates[index - 1] === previousDates.get(date)
          ? dailyFinancing.get(finance.dates[index - 1]) : undefined;
        const amount = today?.financing_balance_yuan ?? null;
        const delta = amount != null && prior?.financing_balance_yuan != null
          ? formatDecimal(decimalUnits(amount) - decimalUnits(prior.financing_balance_yuan)) : null;
        const bigOrder = dailyOrders?.get(date);
        const dragon = leaderboard.byCode.get(code)?.get(date);
        result.financing.push(delta);
        result.super_orders.push(bigOrder?.net_yuan ?? null);
        result.dragon_tiger.push(dragon?.net_yuan ?? null);
        if (detailed || level === 1) {
          const observedLeverage = readLeveragePoint(finance, index, financePosition.index, financePosition.rows);
          const floatMarketCap = financePosition.rows[index]?.[financePosition.index]?.[1];
          const leveragePct = observedLeverage == null ? null : percentOf(amount, floatMarketCap.toFixed(4));
          const rankablePct = isCompleteLeverage(observedLeverage) ? leveragePct : null;
          result.financing_leverage_rankable_pct.push(rankablePct);
          result.financing_leverage_pct.push(detailed ? leveragePct : rankablePct);
          result.super_orders_gross.push(bigOrder?.gross_yuan ?? null);
          result.super_orders_turnover.push(bigOrder?.turnover_yuan ?? null);
          result.dragon_tiger_stock_ids.push(verifiedDragonIdentities(dragon, dailyLeaderboardIdentities?.get(date)));
        }
        if (!detailed) continue;
        result.balance.push(amount);
        result.financing_share_pct.push(percentOf(amount, marketByIndex.get(index)?.market_financing_balance_yuan));
        result.financing_count.push(today?.observed_stock_count ?? null);
        result.super_orders_count.push(bigOrder?.observed_stock_count ?? null);
        result.dragon_tiger_count.push(dragon?.observed_stock_count ?? null);
        result.dragon_tiger_missing_count.push(dragon?.missing_stock_count ?? null);
        const shszTurnover = bigOrder?.turnover_yuan ?? null;
        const industryTurnover = scopedTurnover(shszTurnover,
          usesBeijing ? beijingByDate.get(date)[code] : undefined);
        result.financing_turnover_pct.push(percentOf(amount, industryTurnover));
        result.industry_turnover_yuan.push(industryTurnover);
        result.super_orders_gross_turnover_pct.push(percentOf(bigOrder?.gross_yuan, shszTurnover));
        result.super_orders_net_turnover_pct.push(percentOf(bigOrder?.net_yuan, shszTurnover));
        if (useObservation) {
          result.leverage.push(leverageWithContext(finance, index, financingPosition.get(code).index));
        }
      }
      if (detailed) attachHistoryPercentiles(result, historyTargets, historyDates, date => {
        const index = financeIndices.get(date);
        const sector = financePosition.rows[index]?.[financePosition.index];
        const leverage = readLeveragePoint(finance, index, financePosition.index, financePosition.rows);
        const order = dailyOrders?.get(date);
        const archivedGross = grossHistory.values[code]?.[grossHistory.index.get(date)] ?? null;
        const archivedNet = netHistory.values[code]?.[netHistory.index.get(date)] ?? null;
        return [hasSnapshotBalance(sector) ? sector[0] : null,
          isCompleteLeverage(leverage) ? Number(leverage.pct.toFixed(6)) : null,
          order ? numericPercentage(order.gross_yuan, order.turnover_yuan) : archivedGross,
          order ? numericPercentage(order.net_yuan, order.turnover_yuan) : archivedNet];
      });
      (visible ? series : peerSeries)[code] = result;
    }
    const warnings = [];
    if (!orders.dates.length) warnings.push('本地未加载超大单快照。');
    if (!leaderboard.dates.length) warnings.push('本地未加载龙虎榜快照。');
    const summary = summarizePanel(series[focusCode], dates);
    const financing_source_transition_days = dates.filter(date => financeTransitions.has(date));
    if (financing_source_transition_days.length) {
      warnings.push(`融资余额来源切换日 ${financing_source_transition_days.join('、')} 的余额变动为两个来源数值之差。`);
    }
    if (summary.common_dates.length < dates.length) warnings.push('部分交易日只有部分指标覆盖。');
    if (end_date && end_date > dates.at(-1)) warnings.push(`所选区间的最后可用交易日为 ${dates.at(-1)}。`);
    const output = {
      dates, sectors, series, sources, summary, warnings, financing_source_transition_days, industry_standard: metadata.industry_standard,
      peer_sectors: peerSectors, peer_series: peerSeries, prior_orders: priorOrders, prior_leverage: priorLeverage,
      amount_unit: 'CNY', default_sector_code: focusCode,
      historical_percentile_window_sessions: HISTORICAL_WINDOW,
      default_start_date: dates[0], default_end_date: dates.at(-1),
    };
    return { ...output, analysis: analyzeSectorFlows(output) };
  };
}
