import {
  inputError,
  MAX_RESULT_ROWS,
  percentOf,
  prepareRange,
  queryMarketSeries,
  withReadSnapshot,
} from './market.mjs';

function industryHistory(level, includeParent = false) {
  const columns = level === 1 ? 'FirstIndustry' : 'SecondIndustry';
  const parentColumns = includeParent
    ? ', TRIM(FirstIndustryCode) AS parent_code, TRIM(FirstIndustryName) AS parent_name'
    : '';
  return `
    SELECT CompanyCode, InfoPublDate AS effective_start, CancelDate AS effective_end,
           TRIM(${columns}Code) AS industry_code, TRIM(${columns}Name) AS industry_name,
           0 AS source_priority${parentColumns}
    FROM gildata.lc_exgindustry
    WHERE Standard = 38
    UNION ALL
    SELECT CompanyCode, EffectiveDate AS effective_start, CancelDate AS effective_end,
           TRIM(${columns}Code) AS industry_code, TRIM(${columns}Name) AS industry_name,
           1 AS source_priority${parentColumns}
    FROM gildata.lc_stibexgindustry
    WHERE Standard = 38`;
}

function placeholders(values) {
  return values.map(() => '?').join(', ');
}

export function normalizeIndustries(industries) {
  if (industries === undefined) return null;
  if (!Array.isArray(industries) || industries.length < 1 || industries.length > 150
    || industries.some((item) => typeof item !== 'string' || !item.trim() || item.trim().length > 50)) {
    throw inputError('请提供 1 至 150 个有效的行业代码或名称，或省略 industries 查询全部。');
  }
  return [...new Set(industries.map((item) => item.trim()))];
}

export async function validateIndustries(conn, level, industries) {
  if (!industries) return;
  const [rows] = await conn.execute(
    `SELECT DISTINCT industry_code, industry_name
     FROM (${industryHistory(level)}) AS industry_history
     WHERE industry_code IN (${placeholders(industries)})
        OR industry_name IN (${placeholders(industries)})`,
    [...industries, ...industries],
  );
  const known = new Set(rows.flatMap((row) => [row.industry_code, row.industry_name]));
  const unknown = industries.filter((industry) => !known.has(industry));
  if (unknown.length) {
    throw inputError(`申万${level === 1 ? '一级' : '二级'}行业历史记录中未识别到${unknown.join('、')}。`);
  }
}

export async function industrySeries(conn, level, industries, dates, parentIndustry = null) {
  if (!dates.length) return [];
  const selection = industries
    ? `AND (industry_code IN (${placeholders(industries)})
          OR industry_name IN (${placeholders(industries)}))`
    : '';
  const parentSelection = parentIndustry === null ? '' : 'AND (parent_code = ? OR parent_name = ?)';
  const parentFromHistory = parentIndustry === null ? '' : ', h.parent_code, h.parent_name';
  const parentFromCandidates = parentIndustry === null ? '' : ', parent_code, parent_name';
  const aggregateParent = parentIndustry === null
    ? ''
    : ', MIN(parent_code) AS parent_code, MIN(parent_name) AS parent_name';
  const [rows] = await conn.execute(
    `WITH security_days AS (
       SELECT f.TradingDay, f.InnerCode, f.FinanceValue, s.CompanyCode,
              s.SecuMarket, s.ListedSector
       FROM gildata.mt_tradingdetail AS f
       JOIN gildata.secumain AS s ON s.InnerCode = f.InnerCode
       WHERE f.TradingDay IN (${placeholders(dates)})
         AND s.SecuCategory = 1 AND s.SecuMarket IN (83, 90, 18)
     ), industry_history AS (${industryHistory(level, parentIndustry !== null)}
     ), candidates AS (
       SELECT DISTINCT d.TradingDay, d.InnerCode, d.FinanceValue,
              h.source_priority, h.industry_code, h.industry_name${parentFromHistory}
       FROM security_days AS d
       LEFT JOIN industry_history AS h
         ON h.CompanyCode = d.CompanyCode
        AND (h.source_priority = 0 OR (d.SecuMarket = 83 AND d.ListedSector = 7))
        AND h.effective_start <= d.TradingDay
        AND (h.effective_end IS NULL OR h.effective_end > d.TradingDay)
        AND h.industry_code <> '' AND h.industry_name <> ''
     ), ranked_candidates AS (
       SELECT TradingDay, InnerCode, FinanceValue, industry_code, industry_name,
              DENSE_RANK() OVER (
                PARTITION BY TradingDay, InnerCode ORDER BY source_priority DESC
              ) AS source_rank${parentFromCandidates}
       FROM candidates
     ), stock_assignments AS (
       SELECT TradingDay, InnerCode, MAX(FinanceValue) AS FinanceValue,
              COUNT(industry_code) AS assignment_count,
              MIN(industry_code) AS industry_code, MIN(industry_name) AS industry_name${aggregateParent}
       FROM ranked_candidates
       WHERE source_rank = 1
       GROUP BY TradingDay, InnerCode
     ), grouped_industries AS (
       SELECT TradingDay, industry_code, industry_name,
              CAST(SUM(FinanceValue) AS CHAR) AS financing_balance_yuan,
              COUNT(*) AS reported_stock_count, COUNT(FinanceValue) AS observed_stock_count
       FROM stock_assignments
       WHERE assignment_count = 1 ${selection} ${parentSelection}
       GROUP BY TradingDay, industry_code, industry_name
       ORDER BY TradingDay, industry_code, industry_name
       LIMIT ${MAX_RESULT_ROWS + 1}
     )
     SELECT DATE_FORMAT(TradingDay, '%Y-%m-%d') AS trading_date, industry_code, industry_name,
            financing_balance_yuan, reported_stock_count, observed_stock_count,
            NULL AS classified_stock_count, NULL AS unclassified_stock_count,
            NULL AS ambiguous_classification_stock_count,
            NULL AS unclassified_financing_balance_yuan,
            NULL AS ambiguous_classification_financing_balance_yuan
     FROM grouped_industries
     UNION ALL
     SELECT DATE_FORMAT(TradingDay, '%Y-%m-%d'), NULL, NULL, NULL, NULL, NULL,
            SUM(assignment_count = 1), SUM(assignment_count = 0), SUM(assignment_count > 1),
            CAST(SUM(CASE WHEN assignment_count = 0 THEN FinanceValue END) AS CHAR),
            CAST(SUM(CASE WHEN assignment_count > 1 THEN FinanceValue END) AS CHAR)
     FROM stock_assignments
     GROUP BY TradingDay
     ORDER BY trading_date, industry_code, industry_name`,
    [...dates, ...(industries ?? []), ...(industries ?? []),
      ...(parentIndustry === null ? [] : [parentIndustry, parentIndustry])],
  );
  return rows;
}

export async function queryIndustry(db, args) {
  const { level } = args;
  if (level !== 1 && level !== 2) throw inputError('申万行业层级须为 1 或 2。');
  const industries = normalizeIndustries(args.industries);
  const range = prepareRange(args);

  return withReadSnapshot(db, async (conn) => {
    await validateIndustries(conn, level, industries);
    const market = await queryMarketSeries(conn, range);
    const marketByDate = new Map(market.map((row) => [row.trading_date, row]));
    const grouped = await industrySeries(conn, level, industries, [...marketByDate.keys()]);
    const data = [];
    let incompleteClassification = false;

    for (const row of grouped) {
      const dailyMarket = marketByDate.get(row.trading_date);
      if (row.industry_code === null) {
        Object.assign(dailyMarket, {
          classified_stock_count: Number(row.classified_stock_count),
          unclassified_stock_count: Number(row.unclassified_stock_count),
          ambiguous_classification_stock_count: Number(row.ambiguous_classification_stock_count),
          unclassified_financing_balance_yuan: row.unclassified_financing_balance_yuan,
          ambiguous_classification_financing_balance_yuan: row.ambiguous_classification_financing_balance_yuan,
        });
        incompleteClassification ||= dailyMarket.unclassified_stock_count > 0
          || dailyMarket.ambiguous_classification_stock_count > 0;
        continue;
      }

      const marketBalance = dailyMarket.market_financing_balance_yuan;
      data.push({
        trading_date: row.trading_date,
        industry_code: row.industry_code,
        industry_name: row.industry_name,
        financing_balance_yuan: row.financing_balance_yuan,
        financing_balance_share_pct: percentOf(row.financing_balance_yuan, marketBalance),
        reported_stock_count: Number(row.reported_stock_count),
        observed_stock_count: Number(row.observed_stock_count),
        market_financing_balance_yuan: marketBalance,
      });
    }

    if (data.length > MAX_RESULT_ROWS) {
      throw inputError(`单次查询最多返回 ${MAX_RESULT_ROWS} 条行业记录，请缩短区间、减少行业或改用周频、月频。`);
    }

    const warnings = [];
    const returnedIndustries = new Set(data.flatMap((row) => [row.industry_code, row.industry_name]));
    const industriesWithoutData = (industries ?? []).filter((industry) => !returnedIndustries.has(industry));
    if (!market.length) warnings.push('查询区间内没有可用的沪深京 A 股融资明细。');
    if (market.length && !data.length) warnings.push('所选交易日内没有匹配的行业融资明细。');
    if (incompleteClassification) warnings.push('归属缺失或冲突的股票计入市场分母，逐日覆盖情况见 market。');

    return {
      ...range,
      level,
      industries,
      industry_standard: '聚源申万行业分类 Standard=38，按融资交易日的历史归属',
      amount_unit: 'CNY',
      share_unit: '%',
      source: 'gildata.mt_tradingdetail',
      denominator_scope: '同日聚源融资明细中沪深京 A 股融资余额合计',
      industries_without_data: industriesWithoutData,
      warnings,
      market,
      data,
    };
  });
}
