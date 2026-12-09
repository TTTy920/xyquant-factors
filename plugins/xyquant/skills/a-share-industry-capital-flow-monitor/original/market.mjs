const DAY_MS = 86_400_000;
const MAX_RANGE_DAYS = 3660;
export const MAX_RESULT_ROWS = 1500;

export function inputError(message) {
  return Object.assign(new Error(message), { code: 'FINANCE_INPUT' });
}

function validDate(value) {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const timestamp = Date.parse(`${value}T00:00:00Z`);
  return Number.isFinite(timestamp) && new Date(timestamp).toISOString().slice(0, 10) === value;
}

export function prepareRange({ start_date, end_date, frequency = 'daily' }) {
  if (!validDate(start_date) || !validDate(end_date) || start_date < '1900-01-01') {
    throw inputError('日期须为有效的 YYYY-MM-DD，起始日期须在 1900-01-01 或之后。');
  }
  if (end_date < start_date) throw inputError('结束日期须等于或晚于开始日期。');
  if ((Date.parse(end_date) - Date.parse(start_date)) / DAY_MS + 1 > MAX_RANGE_DAYS) {
    throw inputError(`单次查询区间最多 ${MAX_RANGE_DAYS} 个自然日，请分段查询。`);
  }
  if (!['daily', 'weekly', 'monthly'].includes(frequency)) {
    throw inputError('频率须为 daily、weekly 或 monthly。');
  }
  return { start_date, end_date, frequency };
}

export async function withReadSnapshot(db, operation) {
  const conn = await db.getConnection();
  try {
    await conn.query('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ');
    await conn.query('START TRANSACTION READ ONLY');
    try {
      return await operation(conn);
    } finally {
      await conn.rollback();
    }
  } finally {
    conn.release();
  }
}

export async function queryMarketSeries(conn, range) {
  const interval = {
    weekly: 'YEARWEEK(TradingDay, 3)',
    monthly: 'EXTRACT(YEAR_MONTH FROM TradingDay)',
  }[range.frequency];
  const dates = interval
    ? `SELECT MAX(TradingDay) AS TradingDay FROM available_dates GROUP BY ${interval}`
    : 'SELECT TradingDay FROM available_dates';
  const [rows] = await conn.execute(
    `WITH detail_dates AS (
       SELECT DISTINCT TradingDay
       FROM gildata.mt_tradingdetail
       WHERE TradingDay >= ? AND TradingDay < DATE_ADD(?, INTERVAL 1 DAY)
     ), available_dates AS (
       SELECT d.TradingDay
       FROM detail_dates AS d
       WHERE EXISTS (
         SELECT 1
         FROM gildata.mt_tradingdetail AS f
         JOIN gildata.secumain AS s ON s.InnerCode = f.InnerCode
         WHERE f.TradingDay = d.TradingDay
           AND s.SecuCategory = 1 AND s.SecuMarket IN (83, 90, 18)
       )
     ), selected_dates AS (${dates})
     SELECT DATE_FORMAT(d.TradingDay, '%Y-%m-%d') AS trading_date,
            CAST(SUM(f.FinanceValue) AS CHAR) AS market_financing_balance_yuan,
            COUNT(*) AS market_reported_stock_count,
            COUNT(f.FinanceValue) AS market_observed_stock_count
     FROM selected_dates AS d
     JOIN gildata.mt_tradingdetail AS f ON f.TradingDay = d.TradingDay
     JOIN gildata.secumain AS s ON s.InnerCode = f.InnerCode
     WHERE s.SecuCategory = 1 AND s.SecuMarket IN (83, 90, 18)
     GROUP BY d.TradingDay
     ORDER BY d.TradingDay
     LIMIT ${MAX_RESULT_ROWS + 1}`,
    [range.start_date, range.end_date],
  );
  if (rows.length > MAX_RESULT_ROWS) {
    throw inputError(`单次查询最多返回 ${MAX_RESULT_ROWS} 个交易日，请缩短区间或改用周频、月频。`);
  }
  return rows;
}

export function decimalUnits(value, places = 4) {
  const [, sign, integer, fraction = ''] = String(value).match(/^(-?)(\d+)(?:\.(\d+))?$/);
  if (fraction.length > places) throw new RangeError('Unexpected decimal precision');
  const amount = BigInt(integer) * 10n ** BigInt(places) + BigInt(fraction.padEnd(places, '0'));
  return sign ? -amount : amount;
}

export function formatDecimal(units, places = 4) {
  const sign = units < 0n ? '-' : '';
  const digits = (units < 0n ? -units : units).toString().padStart(places + 1, '0');
  return `${sign}${digits.slice(0, -places)}.${digits.slice(-places)}`;
}

export function percentOf(numerator, denominator) {
  if (numerator == null || denominator == null) return null;
  const total = decimalUnits(denominator);
  if (total <= 0n) return null;
  const amount = decimalUnits(numerator);
  const magnitude = amount < 0n ? -amount : amount;
  const scaled = (magnitude * 100_000_000n * 2n + total) / (total * 2n);
  return formatDecimal(amount < 0n ? -scaled : scaled, 6);
}
