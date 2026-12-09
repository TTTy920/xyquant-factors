import { industrySeries, validateIndustries } from './industry.mjs';
import { decimalUnits, formatDecimal, inputError, percentOf, prepareRange, queryMarketSeries, withReadSnapshot } from './market.mjs';

const WINDOWS = [1, 4, 12];
const MAX_BASE_DATE_LAG = 14;

export function normalizeReviewOptions({
  as_of_date,
  level = 1,
  parent_industry,
  rank_by = 'balance_change_yuan',
  rank_window_weeks = 1,
  top_n = 5,
} = {}) {
  if (as_of_date !== undefined) prepareRange({ start_date: as_of_date, end_date: as_of_date });
  if (level !== 1 && level !== 2) throw inputError('申万行业层级须为 1 或 2。');
  if (parent_industry !== undefined) {
    if (level !== 2) throw inputError('请将 level 设为 2，再指定一级行业进行下钻。');
    if (typeof parent_industry !== 'string' || !parent_industry.trim() || parent_industry.trim().length > 50) {
      throw inputError('parent_industry 须为有效的申万一级行业名称或代码。');
    }
  }
  if (!['balance_change_yuan', 'balance_change_pct'].includes(rank_by) || !WINDOWS.includes(rank_window_weeks)) {
    throw inputError('请指定余额变化额或变化率，并选择 1、4 或 12 周作为排序区间。');
  }
  if (!Number.isInteger(top_n) || top_n < 1 || top_n > 20) throw inputError('top_n 须为 1 至 20 的整数。');
  return { as_of_date, level, parent_industry: parent_industry?.trim(), rank_by, rank_window_weeks, top_n };
}

function daysBefore(date, days) {
  const value = new Date(`${date}T00:00:00Z`);
  value.setUTCDate(value.getUTCDate() - days);
  return value.toISOString().slice(0, 10);
}

export function getReviewDates(asOfDate, market) {
  const available = market.filter(row => row.market_financing_balance_yuan != null)
    .map(row => row.trading_date).sort().reverse();
  return {
    as_of_date: asOfDate,
    base_dates: Object.fromEntries(WINDOWS.map(weeks => {
      if (!asOfDate) return [weeks, null];
      const target = daysBefore(asOfDate, weeks * 7);
      const earliest = daysBefore(target, MAX_BASE_DATE_LAG);
      return [weeks, available.find(date => date <= target && date >= earliest) ?? null];
    })),
  };
}

function difference(current, baseline, places = 4) {
  if (current == null || baseline == null) return null;
  return formatDecimal(decimalUnits(current, places) - decimalUnits(baseline, places), places);
}

function compareDecimal(a, b, places = 4) {
  const order = decimalUnits(a, places) - decimalUnits(b, places);
  return order > 0n ? 1 : order < 0n ? -1 : 0;
}

function combineIndustryAliases(rows) {
  const byDate = new Map();
  for (const row of rows) {
    if (!byDate.has(row.trading_date)) byDate.set(row.trading_date, new Map());
    const day = byDate.get(row.trading_date);
    const previous = day.get(row.industry_code);
    const observed = row.observed_stock_count == null ? null : Number(row.observed_stock_count);
    const reported = row.reported_stock_count == null ? null : Number(row.reported_stock_count);
    const nameCount = reported ?? observed ?? 0;
    if (!previous) {
      day.set(row.industry_code, { ...row, observed_stock_count: observed, reported_stock_count: reported, nameCount });
      continue;
    }
    const amount = previous.financing_balance_yuan;
    previous.financing_balance_yuan = amount == null || row.financing_balance_yuan == null
      ? amount ?? row.financing_balance_yuan
      : formatDecimal(decimalUnits(amount) + decimalUnits(row.financing_balance_yuan));
    if (nameCount > previous.nameCount || (nameCount === previous.nameCount && row.industry_name < previous.industry_name)) {
      previous.industry_name = row.industry_name;
      previous.nameCount = nameCount;
    }
    previous.reported_stock_count = previous.reported_stock_count == null || reported == null
      ? null : previous.reported_stock_count + reported;
    previous.observed_stock_count = previous.observed_stock_count == null || observed == null
      ? null : previous.observed_stock_count + observed;
  }
  return byDate;
}

function describeWindows(dates, changes) {
  return Object.fromEntries(WINDOWS.map(weeks => [weeks, { base_date: dates.base_dates[weeks], ...changes(weeks) }]));
}

function summarizeIndustryChanges(ranking, weeks) {
  const values = ranking.map(row => row.windows[weeks].balance_change_yuan).filter(value => value !== null)
    .map(value => decimalUnits(value)).sort((a, b) => a > b ? 1 : a < b ? -1 : 0);
  const middle = Math.floor(values.length / 2);
  const median = !values.length ? null
    : values.length % 2 ? values[middle] * 10n : (values[middle] + values[middle - 1]) * 5n;
  return {
    comparable_industry_count: values.length,
    rising_industry_count: values.filter(value => value > 0n).length,
    falling_industry_count: values.filter(value => value < 0n).length,
    median_industry_balance_change_yuan: median === null ? null : formatDecimal(median, 5),
  };
}

export function buildFinancingReview(options, dates, market, industryRows, classificationCoverage = []) {
  const args = normalizeReviewOptions(options);
  const { level, rank_by, rank_window_weeks, top_n } = args;
  const marketByDate = new Map(market.map(row => [row.trading_date, row]));
  const marketRow = marketByDate.get(dates.as_of_date);
  const marketBalance = marketRow?.market_financing_balance_yuan ?? null;
  const industriesByDate = combineIndustryAliases(industryRows);
  const latest = industriesByDate.get(dates.as_of_date) ?? new Map();

  const ranking = [...latest.values()].map(row => {
    const amount = row.financing_balance_yuan;
    const share = percentOf(amount, marketBalance);
    return {
      industry_code: row.industry_code,
      industry_name: row.industry_name,
      financing_balance_yuan: amount,
      financing_balance_share_pct: share,
      reported_stock_count: row.reported_stock_count,
      observed_stock_count: row.observed_stock_count,
      windows: describeWindows(dates, weeks => {
        const baseDate = dates.base_dates[weeks];
        const base = industriesByDate.get(baseDate)?.get(row.industry_code)?.financing_balance_yuan;
        const baseShare = percentOf(base, marketByDate.get(baseDate)?.market_financing_balance_yuan);
        const change = difference(amount, base);
        return {
          balance_change_yuan: change,
          balance_change_pct: percentOf(change, base),
          share_change_pp: difference(share, baseShare, 6),
        };
      }),
    };
  });
  const metric = row => row.windows[rank_window_weeks][rank_by];
  ranking.sort((a, b) => {
    const valueA = metric(a);
    const valueB = metric(b);
    if (valueA === null || valueB === null) {
      if (valueA !== valueB) return valueA === null ? 1 : -1;
      return a.industry_code.localeCompare(b.industry_code);
    }
    return compareDecimal(valueB, valueA, rank_by === 'balance_change_pct' ? 6 : 4)
      || a.industry_code.localeCompare(b.industry_code);
  });
  const comparable = ranking.filter(row => metric(row) !== null);
  const topSize = Math.min(top_n, Math.ceil(comparable.length / 2));
  const bottomSize = Math.min(top_n, comparable.length - topSize);
  const warnings = [];
  if (!dates.as_of_date) warnings.push('截至指定日期没有可用的融资余额。');
  else if (!ranking.length) warnings.push('截至交易日没有匹配的行业融资余额。');
  if (dates.as_of_date && WINDOWS.some(weeks => dates.base_dates[weeks] === null)) {
    warnings.push('部分窗口缺少临近基期，变化指标为空。');
  }
  if (ranking.length > comparable.length) warnings.push('可比数据不足的行业仍列于完整表。');
  if (classificationCoverage.some(row => row.unclassified_stock_count > 0 || row.ambiguous_classification_stock_count > 0)) {
    warnings.push('部分股票行业归属缺失或冲突，其余额仍计入市场分母。');
  }

  return {
    requested_as_of_date: args.as_of_date ?? null,
    ...dates,
    level,
    parent_industry: args.parent_industry ?? null,
    rank_by,
    rank_window_weeks,
    top_n,
    amount_unit: 'CNY',
    share_unit: '%',
    share_change_unit: '百分点',
    source: 'gildata.mt_tradingdetail',
    denominator_scope: '同日聚源融资明细中沪深京 A 股融资余额合计',
    summary: {
      market_financing_balance_yuan: marketBalance,
      market_reported_stock_count: marketRow?.market_reported_stock_count ?? null,
      market_observed_stock_count: marketRow?.market_observed_stock_count ?? null,
      industry_count: ranking.length,
      windows: describeWindows(dates, weeks => {
        const baseline = marketByDate.get(dates.base_dates[weeks])?.market_financing_balance_yuan;
        const change = difference(marketBalance, baseline);
        return {
          market_balance_change_yuan: change,
          market_balance_change_pct: percentOf(change, baseline),
          ...summarizeIndustryChanges(ranking, weeks),
        };
      }),
    },
    top: comparable.slice(0, topSize),
    bottom: bottomSize ? comparable.slice(-bottomSize).reverse() : [],
    ranking,
    classification_coverage: classificationCoverage,
    warnings,
  };
}

export async function getFinancingReview(db, options) {
  const args = normalizeReviewOptions(options);
  return withReadSnapshot(db, async conn => {
    if (args.parent_industry) await validateIndustries(conn, 1, [args.parent_industry]);
    const [dateRows] = await conn.execute(
      `SELECT DATE_FORMAT(f.TradingDay, '%Y-%m-%d') AS trading_date
       FROM gildata.mt_tradingdetail AS f
       JOIN gildata.secumain AS s ON s.InnerCode = f.InnerCode
       WHERE s.SecuCategory = 1 AND s.SecuMarket IN (83, 90, 18) AND f.FinanceValue IS NOT NULL
         ${args.as_of_date === undefined ? '' : 'AND f.TradingDay < DATE_ADD(?, INTERVAL 1 DAY)'}
       ORDER BY f.TradingDay DESC LIMIT 1`,
      args.as_of_date === undefined ? [] : [args.as_of_date],
    );
    const asOfDate = dateRows[0]?.trading_date ?? null;
    if (!asOfDate) return buildFinancingReview(args, getReviewDates(null, []), [], []);

    const market = await queryMarketSeries(conn, prepareRange({
      start_date: daysBefore(asOfDate, 12 * 7 + MAX_BASE_DATE_LAG), end_date: asOfDate,
    }));
    const dates = getReviewDates(asOfDate, market);
    const points = [asOfDate, ...Object.values(dates.base_dates).filter(Boolean)];
    const grouped = await industrySeries(conn, args.level, null, [...new Set(points)], args.parent_industry ?? null);
    const coverage = grouped.filter(row => row.industry_code === null).map(row => ({
      trading_date: row.trading_date,
      classified_stock_count: Number(row.classified_stock_count),
      unclassified_stock_count: Number(row.unclassified_stock_count),
      ambiguous_classification_stock_count: Number(row.ambiguous_classification_stock_count),
    }));
    return buildFinancingReview(args, dates, market, grouped.filter(row => row.industry_code !== null), coverage);
  });
}
