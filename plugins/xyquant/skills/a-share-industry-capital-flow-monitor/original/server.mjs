import { readFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { McpServer, ResourceTemplate } from '@modelcontextprotocol/sdk/server/mcp.js';
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import mysql from 'mysql2/promise';
import { z } from 'zod';
import { createSectorCapitalQuery, MAX_PANEL_SESSIONS } from './capital-flows.mjs';
import { getSectorPanelResource, MONITOR_TITLE, RESOURCE_MIME_TYPE, RESOURCE_URI } from './dashboard/panel-app.mjs';
import {
  DEFAULT_WORKBOOK_DIR, exportWorkbookInWorker, LEGACY_WORKBOOK_FILENAME, WORKBOOK_FILENAME, WORKBOOK_MIME_TYPE,
  WORKBOOK_VERSION,
} from './dashboard/sector-workbook.mjs';
import { queryIndustry } from './industry.mjs';
import { inputError } from './market.mjs';
import { getFinancingReview } from './review.mjs';
import { querySample } from './sample.mjs';

const seriesInputs = {
  start_date: z.string().date().describe('开始日期 YYYY-MM-DD，包含当天'),
  end_date: z.string().date().describe('结束日期 YYYY-MM-DD，包含当天'),
  frequency: z.enum(['daily', 'weekly', 'monthly']).default('daily')
    .describe('日频、周频或月频。周频和月频取查询区间内每期最后一个可用交易日。'),
};

const panelLookback = z.number().int().min(1).max(MAX_PANEL_SESSIONS).optional()
  .describe(`没有指定开始日期时取最近多少个交易日，默认 20，最多 ${MAX_PANEL_SESSIONS}`);

export const DEFAULT_SNAPSHOT_DATA_DIR = fileURLToPath(new URL('./data/', import.meta.url));

const readOnlyAnnotations = {
  readOnlyHint: true,
  destructiveHint: false,
  idempotentHint: true,
  openWorldHint: false,
};

async function financingResult(query) {
  try {
    const result = await query();
    return {
      structuredContent: result,
      content: [{ type: 'text', text: JSON.stringify(result) }],
    };
  } catch (error) {
    return {
      isError: true,
      content: [{
        type: 'text',
        text: error?.code === 'FINANCE_INPUT'
          ? error.message
          : '读取融资数据失败。请检查当前数据源是否可用。',
      }],
    };
  }
}

export function createFinancingMcpServer(db, queries = {}, {
  workbookDirectory = process.env.A_SHARE_FINANCING_WORKBOOK_DIR || DEFAULT_WORKBOOK_DIR,
  exposeWorkbookPath = true,
} = {}) {
  const server = new McpServer({
    name: 'a-share-financing',
    title: MONITOR_TITLE,
    version: '0.1.0',
    description: '输入申万一级或二级行业和日期区间，即可查看融资余额及杠杆率、超大单成交额占比和净流入占比、龙虎榜披露净额及上榜个股数。结果以交互面板和 Excel 呈现，标明各指标的数据截止日，并提供五年分位和申万一级排名。查询一级行业时，可展开下属行业贡献和逐日明细。',
  }, {
    instructions: [
      `${MONITOR_TITLE} 单次最多查 ${MAX_PANEL_SESSIONS} 个交易日，未指定起始日和交易日数时默认最近 20 个交易日。`,
      '单个申万一级用 observe_sw_industry_capital。申万二级和板块比较用 get_sector_capital_panel。纯融资复盘用 get_financing_review。',
      '按交易日数传 lookback_sessions，按日历区间传 start_date 和 end_date。资金动向查询展示面板、标出各项数据截止日，并交付同次查询的 Excel。一级查询的 Excel 包含二级逐日明细。',
      '用户问怎么用时，给出下面三种问法。',
      '「查看申万一级电子截至 2026-12-08 的近 40 个交易日。展示资金面板，标出各项数据截止日，并给我带二级行业逐日明细的 Excel。」',
      '「查询申万一级银行从 2026-11-11 到 2026-12-08 的资金动向，给我面板和 Excel。」',
      '「查看申万二级元件近 20 个交易日的资金动向，给我面板和 Excel。」',
    ].join('\n'),
  });
  const noSnapshotHistory = () => { throw inputError('当前数据快照不包含此工具所需的明细，请连接 MySQL 数据源。'); };
  const industryQuery = queries.industryQuery ?? (db ? args => queryIndustry(db, args) : noSnapshotHistory);
  const sampleQuery = queries.sampleQuery ?? (db ? args => querySample(db, args) : noSnapshotHistory);
  const reviewQuery = queries.reviewQuery ?? (args => getFinancingReview(db, args));

  server.registerTool('query_sw_industry_financing', {
    title: '查询申万行业融资余额',
    description: '按历史行业归属查询申万一级或二级行业的融资余额及其占同期全市场 A 股融资余额的比例。',
    annotations: readOnlyAnnotations,
    inputSchema: {
      level: z.number().int().min(1).max(2).describe('1 为申万一级，2 为申万二级'),
      industries: z.array(z.string().trim().min(1).max(50)).min(1).max(150).optional()
        .describe('精确行业名称或代码列表，省略时查询该层级全部行业'),
      ...seriesInputs,
    },
  }, (args) => financingResult(() => industryQuery(args)));

  server.registerTool('query_stock_sample_financing', {
    title: '查询自定义股票样本融资余额',
    description: '查询指定股票样本的合计融资余额及其占同期全市场 A 股融资余额的比例。',
    annotations: readOnlyAnnotations,
    inputSchema: {
      stock_codes: z.array(z.string().trim().regex(/^\d{6}\.([Ss][Hh]|[Ss][Zz]|[Bb][Jj])$/)).min(1).max(200)
        .describe('最多 200 个带交易所后缀的 A 股股票代码，如 600519.SH、000858.SZ 或 920002.BJ'),
      ...seriesInputs,
    },
  }, (args) => financingResult(() => sampleQuery(args)));

  server.registerTool('get_financing_review', {
    title: '生成 A 股融资资金复盘',
    description: '汇总市场融资余额，以及申万行业近 1、4、12 周余额变化与占比变化，返回行业前后榜与完整排名。',
    annotations: readOnlyAnnotations,
    inputSchema: {
      as_of_date: z.string().date().optional().describe('截至日期 YYYY-MM-DD，省略时用数据源中的最近交易日'),
      level: z.union([z.literal(1), z.literal(2)]).default(1).describe('1 为申万一级，2 为申万二级'),
      parent_industry: z.string().trim().min(1).max(50).optional().describe('一级行业名称或代码，仅在查询二级时使用'),
      rank_by: z.enum(['balance_change_yuan', 'balance_change_pct']).default('balance_change_yuan')
        .describe('按余额变化额或变化率排名'),
      rank_window_weeks: z.union([z.literal(1), z.literal(4), z.literal(12)]).default(1).describe('排名使用的周数'),
      top_n: z.number().int().min(1).max(20).default(5).describe('榜首与榜尾各返回的最多行业数'),
    },
  }, (args) => financingResult(() => {
    if (args.parent_industry && args.level !== 2) {
      throw inputError('指定一级父行业时，请使用 level=2 查询该行业下的二级行业。');
    }
    return reviewQuery(args);
  }));

  if (queries.sectorFlowQuery) {
    const workbookDir = resolve(workbookDirectory);
    const workbookUri = 'finance://workbooks/';
    async function sectorResult(query) {
      const result = await financingResult(query);
      if (result.isError) return result;
      try {
        const { version, filename, path } = await exportWorkbookInWorker(result.structuredContent, workbookDir);
        const uri = workbookUri + version + '/' + encodeURIComponent(filename);
        result.structuredContent.workbook = {
          filename, ...(exposeWorkbookPath ? { path } : {}), uri, mime_type: WORKBOOK_MIME_TYPE,
        };
        result.content.push({ type: 'resource_link', uri, name: filename,
          title: '行业资金数据 Excel', mimeType: WORKBOOK_MIME_TYPE });
      } catch {
        result.structuredContent.workbook = { error: 'Excel 导出失败。请检查导出运行库和输出目录。' };
        result.content.push({ type: 'text', text: result.structuredContent.workbook.error });
      }
      return result;
    }
    async function readWorkbook(uri, path) {
      try {
        const bytes = await readFile(path);
        return { contents: [{ uri: uri.href, mimeType: WORKBOOK_MIME_TYPE, blob: bytes.toString('base64') }] };
      } catch (error) {
        if (exposeWorkbookPath) throw error;
        throw inputError('无法读取该 Excel 文件。');
      }
    }
    server.registerResource('行业资金数据 Excel', new ResourceTemplate(workbookUri + '{version}/{filename}', { list: undefined }),
      { mimeType: WORKBOOK_MIME_TYPE }, (uri, { version, filename }) => {
        const decoded = typeof filename === 'string' ? decodeURIComponent(filename) : '';
        if (typeof version !== 'string' || !WORKBOOK_VERSION.test(version) ||
            !WORKBOOK_FILENAME.test(decoded)) throw inputError('无效的 Excel 文件名。');
        return readWorkbook(uri, join(workbookDir, version, decoded));
      });
    server.registerResource('行业资金数据 Excel 历史文件', new ResourceTemplate(workbookUri + '{filename}', { list: undefined }),
      { mimeType: WORKBOOK_MIME_TYPE }, (uri, { filename }) => {
        if (typeof filename !== 'string' || !LEGACY_WORKBOOK_FILENAME.test(filename)) throw inputError('无效的 Excel 文件名。');
        return readWorkbook(uri, join(workbookDir, filename));
      });
    server.registerResource(`${MONITOR_TITLE} Dashboard`, RESOURCE_URI, { mimeType: RESOURCE_MIME_TYPE }, async () => ({
      contents: [{ uri: RESOURCE_URI, mimeType: RESOURCE_MIME_TYPE, text: await getSectorPanelResource() }],
    }));
    server.registerTool('get_sector_capital_panel', {
      title: '诊断行业资金动向',
      description: '展示融资余额及流通市值占比、超大单成交额和净流入占比、龙虎榜披露净额及上榜个股数量，并交付所选行业的 Excel 数据。',
      annotations: readOnlyAnnotations,
      _meta: { ui: { resourceUri: RESOURCE_URI } },
      inputSchema: {
        industries: z.array(z.string().trim().min(1).max(50)).min(1).max(31).optional()
          .describe('精确行业名或代码，未指定层级时，一级行业自动包含下属二级'),
        level: z.union([z.literal(1), z.literal(2)]).optional(),
        parent_industry: z.string().trim().min(1).max(50).optional().describe('指定一级父行业，查看其下二级'),
        start_date: z.string().date().optional(),
        end_date: z.string().date().optional().describe('省略时优先对齐主选行业三项指标的最后共同交易日'),
        lookback_sessions: panelLookback,
        include_all_industries: z.boolean().optional().describe('省略行业时加载全部申万一级和二级，用于切换行业'),
      },
    }, args => sectorResult(() => queries.sectorFlowQuery(args)));
    server.registerTool('observe_sw_industry_capital', {
      title: '观察申万一级行业近期资金动向',
      description: '在对话中展示指定申万一级行业的资金面板，并交付包含二级行业逐日明细的 Excel。默认最近 20 个交易日。',
      annotations: readOnlyAnnotations,
      _meta: { ui: { resourceUri: RESOURCE_URI } },
      inputSchema: {
        industry: z.string().trim().min(1).max(50).describe('申万一级行业完整名称或代码，例如电子、银行、270000'),
        start_date: z.string().date().optional(),
        end_date: z.string().date().optional().describe('区间截止日期，省略时取该行业最新有数据的交易日'),
        lookback_sessions: panelLookback,
      },
    }, ({ industry, ...range }) => sectorResult(() => queries.sectorFlowQuery({
      ...range, industries: [industry], require_level1: true, latest_available: true,
    })));
  }

  return server;
}

function createMysqlPool() {
  const user = process.env.MYSQL_USER;
  const port = Number(process.env.MYSQL_PORT ?? '3306');
  if (!user?.trim()) {
    throw inputError('请通过 MYSQL_USER 指定 MySQL 只读账号，或通过 --snapshot 指定数据快照。');
  }
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw inputError('MYSQL_PORT 须为 1 至 65535 的整数。');
  }

  return mysql.createPool({
    host: process.env.MYSQL_HOST || '127.0.0.1',
    port,
    user,
    password: process.env.MYSQL_PASSWORD ?? '',
    charset: 'utf8mb4',
    dateStrings: true,
    connectionLimit: 4,
    queueLimit: 16,
    connectTimeout: 10_000,
  });
}

async function readSnapshot(file) {
  const content = await readFile(file, 'utf8');
  return JSON.parse(content.replace(/^\uFEFF/, ''));
}

export async function loadSnapshotQueries({
  dataDir = DEFAULT_SNAPSHOT_DATA_DIR,
  industryFile = join(dataDir, 'industry-financing-snapshot.json'),
  stockFile = join(dataDir, 'stock-financing-snapshot.json'),
  requirePanelData = false,
} = {}) {
  const { appendIndustrySnapshot, createSnapshotQueries } = await import('./snapshot.mjs');
  async function readSidecar(name, required = false) {
    try {
      return await readSnapshot(join(dataDir, `${name}.json`));
    } catch (error) {
      if (required || error.code !== 'ENOENT') throw error;
      return undefined;
    }
  }

  const [baseSnapshot, stockSnapshot, update] = await Promise.all([
    readSnapshot(industryFile),
    stockFile === null ? undefined : readSnapshot(stockFile),
    readSidecar('industry-financing-update'),
  ]);
  const snapshot = appendIndustrySnapshot(baseSnapshot, update);
  const queries = createSnapshotQueries(snapshot, stockSnapshot);
  let sectorQuery;
  const getSectorQuery = () => sectorQuery ??= Promise.all([
    readSidecar('super-orders', requirePanelData), readSidecar('dragon-tiger', requirePanelData),
    readSidecar('super-orders-bank-update'), readSidecar('dragon-tiger-update'),
    readSidecar('super-orders-level1-update'), readSidecar('dragon-tiger-level1-update'),
    readSidecar('super-orders-electronics-level2-update'), readSidecar('dragon-tiger-level2-update'),
    readSidecar('dragon-tiger-stock-ids'), readSidecar('beijing-industry-turnover'),
    readSidecar('super-orders-gross-history'), readSidecar('super-orders-net-history'),
    readSidecar('super-orders-secondary-net-history'),
  ]).then(([orders, leaderboard, bankOrders, bankLeaderboard, level1Orders, level1Leaderboard,
    electronicsLevel2Orders, level2Leaderboard, dragonTigerStocks, beijingTurnover, grossOrderHistory, netOrderHistory,
    secondaryNetOrderHistory]) => createSectorCapitalQuery(snapshot, orders, leaderboard, {
    orderUpdates: [bankOrders, level1Orders, electronicsLevel2Orders],
    leaderboardUpdates: [bankLeaderboard, level1Leaderboard, level2Leaderboard],
    dragonTigerStocks, beijingTurnover, grossOrderHistory, netOrderHistory, secondaryNetOrderHistory,
  }));
  if (requirePanelData) await getSectorQuery();
  queries.sectorFlowQuery = async args => (await getSectorQuery())(args);
  return queries;
}

async function startServer() {
  const args = process.argv.slice(2);
  const [mode, file, stockOption, stockFile] = args;
  let db;
  let server;
  try {
    if (mode === '--snapshot' && file?.trim() && (args.length === 2
      || (args.length === 4 && stockOption === '--stock-snapshot' && stockFile?.trim()))) {
      const queries = await loadSnapshotQueries({ industryFile: file, stockFile: stockFile ?? null });
      server = createFinancingMcpServer(null, queries);
    } else if (args.length === 0) {
      db = createMysqlPool();
      server = createFinancingMcpServer(db);
    } else {
      throw inputError('本地数据快照模式用法为 node server.mjs --snapshot <行业快照> [--stock-snapshot <个股快照>]。');
    }
  } catch (error) {
    const message = mode === '--snapshot' ? '无法读取融资数据快照。' : '无法初始化 MySQL 连接池。';
    console.error(error?.code === 'FINANCE_INPUT' ? error.message : message);
    process.exitCode = 1;
    await db?.end();
    return;
  }

  let closing;
  const close = () => {
    closing ??= server.close().finally(() => db?.end());
    return closing;
  };
  const shutdown = () => {
    close().catch(() => {
      console.error('关闭融资查询服务失败。');
      process.exitCode = 1;
    });
  };

  try {
    await server.connect(new StdioServerTransport());
    process.stdin.once('end', shutdown);
    process.once('SIGINT', shutdown);
    process.once('SIGTERM', shutdown);
  } catch {
    console.error('启动融资查询服务失败。');
    process.exitCode = 1;
    shutdown();
  }
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  await startServer();
}
