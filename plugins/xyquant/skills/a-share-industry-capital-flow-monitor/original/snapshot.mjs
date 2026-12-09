import { normalizeIndustries } from './industry.mjs';
import { decimalUnits, formatDecimal, inputError, MAX_RESULT_ROWS, percentOf, prepareRange } from './market.mjs';
import { buildFinancingReview, getReviewDates, normalizeReviewOptions } from './review.mjs';
import { normalizeStockCodes, summarizeSample } from './sample.mjs';

export const INDUSTRY_SOURCE = '聚源日度融资余额及申万行业历史快照';
const STOCK_SOURCE = '聚源 TradingDetail.csv 和 SecuMain.csv 个股融资快照';
export const INDUSTRY_STANDARD = '聚源申万2021分类 Standard=41，按融资交易日的历史归属';
export const DENOMINATOR_SCOPE = '同日聚源快照中沪深京 A 股及境内存托凭证融资余额合计';
const UPDATED_DENOMINATOR_SCOPE = '同日行业融资底稿中沪深京 A 股及境内存托凭证融资余额合计';

function asAmount(value) {
  return value == null ? null : value.toFixed(4);
}

export function hasSnapshotBalance(row) {
  return row?.[0] != null && (row[5] == null || row[5] > 0);
}

export function appendIndustrySnapshot(snapshot, update) {
  if (!update) return snapshot;
  const baseEnd = snapshot.dates.at(-1);
  const { days, lineage } = update;
  if (baseEnd !== update.base_end_date || !days?.length || !lineage?.length || !update.source) {
    throw new Error('行业融资增量快照与历史日期不匹配。');
  }
  const sameCodes = (codes, groups) => codes === undefined || (codes.length === groups.length
    && codes.every((code, index) => code === groups[index].code));
  if (!sameCodes(update.level1_codes, snapshot.level1) || !sameCodes(update.level2_codes, snapshot.level2)) {
    throw new Error('行业融资增量快照与历史行业代码或顺序不符。');
  }
  for (const [index, day] of days.entries()) {
    if (day.date <= (index ? days[index - 1].date : baseEnd)
      || day.level1?.length !== snapshot.level1.length || day.level2?.length !== snapshot.level2.length
      || day.market?.length !== 8 || day.unclassified?.length !== 6
      || lineage.filter(segment => day.date >= segment.start_date && day.date <= segment.end_date).length !== 1) {
      throw new Error(`行业融资增量快照的日期、口径或分类不完整（${day.date}）。`);
    }
  }
  return {
    ...snapshot,
    dates: [...snapshot.dates, ...days.map(day => day.date)],
    market: [...snapshot.market, ...days.map(day => day.market)],
    level1Rows: [...snapshot.level1Rows, ...days.map(day => day.level1)],
    level2Rows: [...snapshot.level2Rows, ...days.map(day => day.level2)],
    unclassified: [...snapshot.unclassified, ...days.map(day => day.unclassified)],
    update_source: update.source,
    update_base_end_date: baseEnd,
    complete_float_dates: new Set(days.filter(day => day.complete_float_coverage === true).map(day => day.date)),
    lineage: [
      {
        start_date: snapshot.dates[0], end_date: baseEnd,
        financing_source: '聚源历史融资明细', float_source: '聚源流通市值',
        industry_classification: '交易日有效的聚源申万 2021 行业归属',
      },
      ...lineage,
    ],
  };
}

export function describeIndustrySnapshot(snapshot) {
  const updated = snapshot.update_source != null;
  const source = updated ? `${INDUSTRY_SOURCE}及${snapshot.update_source}` : INDUSTRY_SOURCE;
  return {
    ...describeSnapshot(snapshot.dates, source),
    denominator_scope: updated ? UPDATED_DENOMINATOR_SCOPE : DENOMINATOR_SCOPE,
    industry_standard: updated ? '申万2021分类，历史归属及沿用区间见数据口径' : INDUSTRY_STANDARD,
    ...(updated ? { lineage: snapshot.lineage } : {}),
  };
}

function datedIndexes(dates, { start_date, end_date, frequency }) {
  const buckets = new Map();
  for (const [index, date] of dates.entries()) {
    if (date < start_date || date > end_date) continue;
    let key = date;
    if (frequency === 'monthly') key = date.slice(0, 7);
    if (frequency === 'weekly') {
      const monday = new Date(`${date}T00:00:00Z`);
      monday.setUTCDate(monday.getUTCDate() - (monday.getUTCDay() + 6) % 7);
      key = monday.toISOString().slice(0, 10);
    }
    buckets.set(key, index);
  }
  if (buckets.size > MAX_RESULT_ROWS) {
    throw inputError(`单次查询最多返回 ${MAX_RESULT_ROWS} 个交易日，请缩短区间或改用周频、月频。`);
  }
  return [...buckets.values()];
}

function describeSnapshot(dates, source) {
  return {
    data_source: 'snapshot',
    data_start_date: dates[0],
    data_as_of: dates.at(-1),
    amount_unit: 'CNY',
    share_unit: '%',
    source,
    denominator_scope: DENOMINATOR_SCOPE,
  };
}

function rangeWarnings({ start_date, end_date }, dates) {
  if (start_date < dates[0] || end_date > dates.at(-1)) {
    return [`当前快照覆盖 ${dates[0]} 至 ${dates.at(-1)}，结果包含覆盖期内可用的交易日。`];
  }
  return [];
}

export function snapshotMarketRow(snapshot, index) {
  const values = snapshot.market[index];
  return {
    trading_date: snapshot.dates[index],
    market_financing_balance_yuan: asAmount(values[2]),
    market_reported_stock_count: null,
    market_observed_stock_count: values[7],
  };
}

function snapshotCoverage(snapshot, index) {
  const market = snapshot.market[index];
  const unclassified = snapshot.unclassified[index];
  const unclassifiedCount = unclassified[5];
  const fromUpdate = snapshot.update_base_end_date != null && snapshot.dates[index] > snapshot.update_base_end_date;
  return {
    trading_date: snapshot.dates[index],
    classified_stock_count: market[7] != null && unclassifiedCount != null ? market[7] - unclassifiedCount : null,
    unclassified_stock_count: unclassifiedCount,
    ambiguous_classification_stock_count: fromUpdate ? null : 0,
    unclassified_financing_balance_yuan: hasSnapshotBalance(unclassified) ? asAmount(unclassified[0]) : null,
    ambiguous_classification_financing_balance_yuan: null,
  };
}

export function snapshotRows(snapshot, level, indices, selected) {
  const groups = level === 1 ? snapshot.level1 : snapshot.level2;
  const values = level === 1 ? snapshot.level1Rows : snapshot.level2Rows;
  return indices.flatMap(index => selected.map(groupIndex => {
    const group = groups[groupIndex];
    const item = values[index][groupIndex];
    return {
      trading_date: snapshot.dates[index],
      industry_code: group.code,
      industry_name: group.name,
      financing_balance_yuan: hasSnapshotBalance(item) ? asAmount(item[0]) : null,
      reported_stock_count: null,
      observed_stock_count: item[5],
    };
  }));
}

function findIndustryIndices(groups, selected, level) {
  const unknown = selected?.filter(key => !groups.some(group => group.code === key || group.name === key));
  if (unknown?.length) throw inputError(`申万${level === 1 ? '一级' : '二级'}行业快照中未识别到${unknown.join('、')}。`);
  return groups.flatMap((group, index) => !selected || selected.includes(group.code) || selected.includes(group.name) ? [index] : []);
}

export function createSnapshotQueries(snapshot, stockSnapshot) {
  if (!snapshot?.dates?.length || !snapshot.level1?.length || !snapshot.level2?.length
    || [snapshot.market, snapshot.level1Rows, snapshot.level2Rows, snapshot.unclassified]
      .some(series => series?.length !== snapshot.dates.length)) {
    throw new Error('融资行业快照的表结构不完整。');
  }
  const { dates } = snapshot;
  const industryMetadata = describeIndustrySnapshot(snapshot);
  const market = dates.map((_, index) => snapshotMarketRow(snapshot, index));
  const dateIndices = new Map(dates.map((date, index) => [date, index]));

  function reviewQuery(options) {
    const args = normalizeReviewOptions(options);
    const asOfDate = dates.findLast(date => date <= (args.as_of_date ?? dates.at(-1))) ?? null;
    const reviewDates = getReviewDates(asOfDate, market);
    const selectedDates = [...new Set([asOfDate, ...Object.values(reviewDates.base_dates)].filter(Boolean))];
    const indices = selectedDates.map(date => dateIndices.get(date));
    const groups = args.level === 1 ? snapshot.level1 : snapshot.level2;
    let parentCode;
    if (args.parent_industry) {
      const [index] = findIndustryIndices(snapshot.level1, [args.parent_industry], 1);
      parentCode = snapshot.level1[index].code;
    }
    const industryIndices = groups.flatMap((group, index) => !parentCode || group.parent_code === parentCode ? [index] : []);
    const rows = snapshotRows(snapshot, args.level, indices, industryIndices);
    const coverage = indices.map(index => snapshotCoverage(snapshot, index));
    const result = buildFinancingReview(args, reviewDates, market, rows, coverage);
    const warnings = [...result.warnings];
    if (args.as_of_date && args.as_of_date > dates.at(-1)) {
      warnings.push(`请求日期晚于快照最后交易日 ${dates.at(-1)}，复盘使用快照内最新可用数据。`);
    }
    return { ...result, ...industryMetadata, warnings };
  }

  function industryQuery(args) {
    const { level } = args;
    if (level !== 1 && level !== 2) throw inputError('申万行业层级须为 1 或 2。');
    const range = prepareRange(args);
    const industries = normalizeIndustries(args.industries);
    const indices = datedIndexes(dates, range);
    const selected = findIndustryIndices(level === 1 ? snapshot.level1 : snapshot.level2, industries, level);
    const marketRows = indices.map(index => ({ ...market[index], ...snapshotCoverage(snapshot, index) }));
    const data = snapshotRows(snapshot, level, indices, selected).filter(row => row.financing_balance_yuan !== null)
      .map(row => {
        const total = market[dateIndices.get(row.trading_date)].market_financing_balance_yuan;
        return {
          ...row,
          market_financing_balance_yuan: total,
          financing_balance_share_pct: percentOf(row.financing_balance_yuan, total),
        };
      });
    if (data.length > MAX_RESULT_ROWS) {
      throw inputError(`单次查询最多返回 ${MAX_RESULT_ROWS} 条行业记录，请缩短区间、减少行业或改用周频、月频。`);
    }
    const warnings = rangeWarnings(range, dates);
    if (!marketRows.length) warnings.push('所选区间内无行业快照数据。');
    else if (!data.length) warnings.push('所选行业在区间内无可用融资余额。');
    if (marketRows.some(row => row.unclassified_stock_count > 0)) {
      warnings.push('归属缺失的股票计入市场分母，逐日覆盖情况见 market。');
    }
    return {
      ...range,
      ...industryMetadata,
      level,
      industries,
      industries_without_data: (industries ?? []).filter(key => !data.some(row => row.industry_code === key || row.industry_name === key)),
      warnings,
      market: marketRows,
      data,
    };
  }

  return { reviewQuery, industryQuery, sampleQuery: stockSnapshot ? createSampleQuery(stockSnapshot) : undefined };
}

function createSampleQuery(snapshot) {
  if (snapshot?.schema_version !== 1 || !snapshot.rows?.length || !snapshot.instruments?.length) {
    throw new Error('个股融资快照的表结构不完整。');
  }
  const dates = snapshot.rows.map(row => row.trading_date);
  const stockNames = new Set(snapshot.instruments);
  const metadata = {
    ...describeSnapshot(dates, snapshot.source ?? STOCK_SOURCE),
    ...(snapshot.denominator_scope ? { denominator_scope: snapshot.denominator_scope } : {}),
    ...(snapshot.lineage?.length ? { lineage: snapshot.lineage } : {}),
  };

  return function sampleQuery(args) {
    const range = prepareRange(args);
    const stockCodes = normalizeStockCodes(args.stock_codes);
    const unknown = stockCodes.filter(code => !stockNames.has(code));
    if (unknown.length) throw inputError(`个股快照证券主表中找不到以下代码：${unknown.join('、')}。`);
    const data = datedIndexes(dates, range).map(index => {
      const { stock_balances, ...market } = snapshot.rows[index];
      const matching = stockCodes.filter(code => Object.hasOwn(stock_balances, code));
      const amounts = matching.map(code => stock_balances[code]).filter(value => value !== null);
      const amount = amounts.length ? formatDecimal(amounts.reduce((sum, value) => sum + decimalUnits(value), 0n)) : null;
      return {
        ...market,
        sample_financing_balance_yuan: amount,
        financing_balance_share_pct: percentOf(amount, market.market_financing_balance_yuan),
        sample_reported_stock_count: matching.length,
        sample_observed_stock_count: amounts.length,
      };
    });
    const warnings = rangeWarnings(range, dates);
    if (!data.length) warnings.push('所选区间内无个股快照数据。');
    else if (data.some(row => row.sample_observed_stock_count < stockCodes.length)) {
      warnings.push('部分样本股没有非空融资余额，合计仅使用快照中的可得值。');
    }
    return { ...range, ...metadata, stock_codes: stockCodes, sample_stock_count: stockCodes.length,
      summary: summarizeSample(data), warnings, data };
  };
}
