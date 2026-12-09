import { decimalUnits, formatDecimal, inputError, percentOf, prepareRange, queryMarketSeries, withReadSnapshot } from './market.mjs';

const MAX_SAMPLE_SIZE = 200;
const EXCHANGE_SUFFIXES = { 18: 'BJ', 83: 'SH', 90: 'SZ' };

export function normalizeStockCodes(stockCodes) {
  if (!Array.isArray(stockCodes) || stockCodes.length === 0 || stockCodes.length > MAX_SAMPLE_SIZE) {
    throw inputError(`请提供 1 至 ${MAX_SAMPLE_SIZE} 个股票代码。`);
  }

  const normalized = stockCodes.map(code => {
    const value = typeof code === 'string' ? code.trim().toUpperCase() : '';
    if (!/^\d{6}\.(SH|SZ|BJ)$/.test(value)) {
      throw inputError('股票代码须为六位数字和交易所后缀，例如 600519.SH、000001.SZ、920002.BJ。');
    }
    return value;
  });

  return [...new Set(normalized)];
}

export function summarizeSample(data) {
  const first = data.at(0);
  const last = data.at(-1);
  const firstBalance = first?.sample_financing_balance_yuan;
  const lastBalance = last?.sample_financing_balance_yuan;
  const change = firstBalance == null || lastBalance == null || first === last
    ? null : formatDecimal(decimalUnits(lastBalance) - decimalUnits(firstBalance));
  return {
    first_date: first?.trading_date ?? null,
    last_date: last?.trading_date ?? null,
    balance_change_yuan: change,
    balance_change_pct: percentOf(change, firstBalance),
  };
}

async function resolveStockCodes(connection, stockCodes) {
  const plainCodes = [...new Set(stockCodes.map(code => code.slice(0, 6)))];
  const placeholders = plainCodes.map(() => '?').join(', ');
  const [rows] = await connection.execute(`
    SELECT InnerCode AS inner_code, SecuCode AS stock_code, SecuMarket AS exchange
    FROM gildata.secumain
    WHERE SecuCategory = 1
      AND SecuMarket IN (18, 83, 90)
      AND SecuCode IN (${placeholders})
  `, plainCodes);

  const requested = new Set(stockCodes);
  const resolved = new Map();
  for (const row of rows) {
    const code = `${row.stock_code}.${EXCHANGE_SUFFIXES[row.exchange]}`;
    if (!requested.has(code)) continue;
    if (resolved.has(code)) {
      throw inputError(`代码 ${code} 对应多条 A 股证券记录，无法唯一确认样本。`);
    }
    resolved.set(code, row.inner_code);
  }

  const unknown = stockCodes.filter(code => !resolved.has(code));
  if (unknown.length > 0) {
    throw inputError(`证券主表中找不到以下 A 股代码，请检查市场后缀或证券代码：${unknown.join('、')}。`);
  }
  return stockCodes.map(code => resolved.get(code));
}

async function querySampleSeries(connection, stockIds, market, range) {
  if (market.length === 0) return new Map();

  const stockPlaceholders = stockIds.map(() => '?').join(', ');
  const datePlaceholders = market.map(() => '?').join(', ');
  const [rows] = await connection.execute(`
    SELECT DATE_FORMAT(d.TradingDay, '%Y-%m-%d') AS trading_date,
           CAST(SUM(d.FinanceValue) AS CHAR) AS sample_financing_balance_yuan,
           COUNT(*) AS sample_reported_stock_count,
           COUNT(d.FinanceValue) AS sample_observed_stock_count
    FROM gildata.mt_tradingdetail AS d
    WHERE d.InnerCode IN (${stockPlaceholders})
      AND d.TradingDay >= ?
      AND d.TradingDay < DATE_ADD(?, INTERVAL 1 DAY)
      AND DATE(d.TradingDay) IN (${datePlaceholders})
    GROUP BY DATE_FORMAT(d.TradingDay, '%Y-%m-%d')
  `, [...stockIds, range.start_date, range.end_date, ...market.map(row => row.trading_date)]);

  return new Map(rows.map(row => [row.trading_date, row]));
}

export async function querySample(db, args) {
  const range = prepareRange(args);
  const stockCodes = normalizeStockCodes(args.stock_codes);

  return withReadSnapshot(db, async connection => {
    const stockIds = await resolveStockCodes(connection, stockCodes);
    const market = await queryMarketSeries(connection, range);
    const sample = await querySampleSeries(connection, stockIds, market, range);

    const data = market.map(marketRow => {
      const sampleRow = sample.get(marketRow.trading_date);
      const financing = sampleRow?.sample_financing_balance_yuan ?? null;
      return {
        ...marketRow,
        sample_financing_balance_yuan: financing,
        financing_balance_share_pct: percentOf(financing, marketRow.market_financing_balance_yuan),
        sample_reported_stock_count: Number(sampleRow?.sample_reported_stock_count ?? 0),
        sample_observed_stock_count: Number(sampleRow?.sample_observed_stock_count ?? 0),
      };
    });

    const warnings = [];
    if (data.length === 0) {
      warnings.push('所选区间内无可用的 A 股融资明细日期。');
    } else if (data.some(row => row.sample_observed_stock_count < stockCodes.length)) {
      warnings.push('部分日期的样本股没有非空融资余额，例如当时未上市、未纳入融资标的或源数据缺失。余额仅按已披露的数据相加。');
    }

    return {
      ...range,
      amount_unit: 'CNY',
      share_unit: '%',
      source: 'gildata.mt_tradingdetail',
      denominator_scope: '同日聚源融资明细中沪深京 A 股融资余额合计',
      stock_codes: stockCodes,
      sample_stock_count: stockCodes.length,
      summary: summarizeSample(data),
      warnings,
      data,
    };
  });
}
