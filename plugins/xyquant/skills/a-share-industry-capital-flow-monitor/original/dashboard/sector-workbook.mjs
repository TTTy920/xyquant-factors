import { createHash } from 'node:crypto';
import { mkdir, mkdtemp, rename, rm } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { isMainThread, parentPort, Worker, workerData } from 'node:worker_threads';
import { analyzeSectorFlows } from './sector-analysis.mjs';

export const WORKBOOK_MIME_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';
export const DEFAULT_WORKBOOK_DIR = fileURLToPath(new URL('../exports/', import.meta.url));
export const LEGACY_WORKBOOK_FILENAME = /^sector-capital-\d+-\d{4}-\d{2}-\d{2}-\d{4}-\d{2}-\d{2}-[a-f0-9]{16}\.xlsx$/;
export const WORKBOOK_VERSION = /^[a-f0-9]{16}$/;
export const WORKBOOK_FILENAME = /^申万[一二]级_[\p{L}\p{N}\p{M}()（） ·_-]{1,60}_资金观察_\d{8}-\d{8}\.xlsx$/u;
const FONT = 'Helvetica Neue';
const DARK_BLUE = '#233B50';
const FORMATS = {
  amount: '#,##0.00" 亿元"',
  count: '#,##0" 只"',
  ratio: '0.00%',
  points: '0.00" 个百分点"',
  integer: '#,##0',
  date: 'yyyy-mm-dd',
};
const YUAN_PER_HUNDRED_MILLION = 100_000_000;
const DATE_EPOCH = Date.UTC(1899, 11, 30);

export async function loadWorkbookTools() {
  const configured = process.env.A_SHARE_FINANCING_WORKBOOK_NODE_MODULES;
  const packageRoots = configured ? [resolve(configured, '..')] : [
    resolve(dirname(process.execPath), '..'),
    join(homedir(), '.cache', 'codex-runtimes', 'codex-primary-runtime', 'dependencies', 'node'),
  ];
  for (const root of packageRoots) {
    const locate = createRequire(pathToFileURL(join(root, 'package.json')));
    let entry;
    try {
      entry = locate.resolve('@oai/artifact-tool');
    } catch (error) {
      if (error.code !== 'MODULE_NOT_FOUND') throw error;
      continue;
    }
    return import(pathToFileURL(entry).href);
  }
  throw new Error('未找到 Excel 导出运行库。');
}

function formatType(type, change = false) {
  return change && type === 'ratio' ? 'points' : type;
}

function cellValue(value, type) {
  if (value == null) return null;
  const number = Number(value);
  if (type === 'amount') return number / YUAN_PER_HUNDRED_MILLION;
  if (type === 'points') return number * 100;
  return number;
}

function dateValue(date) {
  return date == null ? null : (Date.parse(date) - DATE_EPOCH) / 86_400_000;
}

function metricCells(metric) {
  return [
    cellValue(metric.latest, metric.type),
    dateValue(metric.latestDate),
    cellValue(metric.change, formatType(metric.type, true)),
    cellValue(metric.period, metric.type),
    metric.historicalPercentile,
    metric.historyDays,
  ];
}

function addArtifactSheet(workbook, { name, title, context, headers, rows, widths, tableName, formats, centeredColumns = [] }) {
  const sheet = workbook.worksheets.add(name);
  const width = headers.length;
  const header = sheet.getRangeByIndexes(5, 1, 1, width);
  const data = sheet.getRangeByIndexes(6, 1, rows.length, width);
  const used = sheet.getRangeByIndexes(1, 0, rows.length + 5, width + 1);
  sheet.showGridLines = false;
  used.format.verticalAlignment = 'center';
  used.format.font = { name: FONT, size: 10, color: '#1F2933' };
  sheet.getRange('A:A').format.columnWidth = 2.83203125;
  sheet.getRange('A6').values = [['x']];
  sheet.getRange('A6').format.font.color = '#808080';
  sheet.getRange('B2').values = [[title]];
  sheet.getRange('B2').format.font = { name: FONT, size: 14, color: DARK_BLUE, bold: true };
  sheet.getRangeByIndexes(1, 1, 1, width).format.borders = { bottom: { style: 'thin', color: '#336B87' } };
  sheet.getRange('B3').values = [[name]];
  sheet.getRange('B5').values = [[context]];
  sheet.getRange('B5').format.font = { name: FONT, size: 10, color: '#526577', italic: true };
  header.values = [headers];
  data.values = rows;
  if (tableName) {
    const table = sheet.tables.add(header.resize(rows.length + 1, width), true, tableName);
    table.style = 'TableStyleLight1';
    sheet.freezePanes.freezeRows(6);
  }
  header.format.fill = '#F2F2F2';
  header.format.font = { name: FONT, size: 10, bold: true, color: DARK_BLUE };
  header.format.horizontalAlignment = 'center';
  header.format.rowHeight = 14;
  data.format.rowHeight = 14;
  widths.forEach((columnWidth, index) => {
    header.getCell(0, index).format.columnWidthPx = columnWidth;
  });
  for (const { column, row, type } of formats) {
    const range = row === undefined ? data.getColumn(column) : data.getCell(row, column);
    range.setNumberFormat(FORMATS[type]);
    range.format.horizontalAlignment = 'right';
  }
  for (const index of centeredColumns) data.getColumn(index).format.horizontalAlignment = 'center';
}

function color(hex) {
  return { argb: `FF${hex.slice(1)}` };
}

function addPortableSheet(workbook, { name, title, context, headers, rows, widths, tableName, formats, centeredColumns = [] }) {
  const view = { showGridLines: false };
  const sheet = workbook.addWorksheet(name, { views: [tableName ? { ...view, state: 'frozen', ySplit: 6 } : view] });
  const font = { name: FONT, size: 10, color: color('#1F2933') };
  const titleFont = { ...font, color: color(DARK_BLUE), bold: true };
  sheet.getColumn(1).width = 2.83203125;
  widths.forEach((width, index) => { sheet.getColumn(index + 2).width = (width - 5) / 7; });
  sheet.getCell('A6').value = 'x';
  sheet.getCell('A6').font = { ...font, color: color('#808080') };
  sheet.getCell('B2').value = title;
  sheet.getCell('B2').font = { ...titleFont, size: 14 };
  for (let index = 0; index < headers.length; index++) {
    sheet.getCell(2, index + 2).border = { bottom: { style: 'thin', color: color('#336B87') } };
  }
  sheet.getCell('B3').value = name;
  sheet.getCell('B3').font = font;
  sheet.getCell('B5').value = context;
  sheet.getCell('B5').font = { ...font, color: color('#526577'), italic: true };
  if (tableName) {
    sheet.addTable({
      name: tableName, ref: 'B6', headerRow: true, style: { theme: 'TableStyleLight1' },
      columns: headers.map(name => ({ name, filterButton: true })), rows,
    });
  } else {
    headers.forEach((value, column) => { sheet.getCell(6, column + 2).value = value; });
    rows.forEach((values, row) => values.forEach((value, column) => { sheet.getCell(row + 7, column + 2).value = value; }));
  }
  sheet.getRow(6).height = 14;
  for (let index = 0; index < headers.length; index++) {
    const cell = sheet.getCell(6, index + 2);
    cell.font = titleFont;
    cell.fill = { type: 'pattern', pattern: 'solid', fgColor: color('#F2F2F2') };
    cell.alignment = { horizontal: 'center', vertical: 'middle' };
  }
  rows.forEach((_, index) => {
    const row = sheet.getRow(index + 7);
    row.height = 14;
    row.font = font;
    row.alignment = { vertical: 'middle' };
    for (const column of centeredColumns) row.getCell(column + 2).alignment = { horizontal: 'center', vertical: 'middle' };
  });
  for (const { column, row, type } of formats) {
    const start = row ?? 0;
    const stop = row === undefined ? rows.length : row + 1;
    for (let index = start; index < stop; index++) {
      const cell = sheet.getCell(index + 7, column + 2);
      cell.numFmt = FORMATS[type];
      cell.alignment = { horizontal: 'right', vertical: 'middle' };
    }
  }
}

function summaryFormats(metrics, offset) {
  return [
    { column: offset + 1, type: 'date' },
    { column: offset + 4, type: 'ratio' },
    { column: offset + 5, type: 'integer' },
    ...metrics.flatMap((metric, row) => [
      { row, column: offset, type: metric.type },
      { row, column: offset + 2, type: formatType(metric.type, true) },
      { row, column: offset + 3, type: metric.type },
    ]),
  ];
}

function dailySheet({ name, title, context, sectors, dates, tableName }) {
  const metrics = sectors[0].overview.rows;
  const histories = metrics.filter(metric => metric.historicalPercentileValues);
  return {
    name, title, context, tableName,
    headers: ['交易日', '行业代码', '行业名称', ...metrics.map(metric => metric.label),
      ...histories.map(metric => metric.label + '五年分位')],
    rows: sectors.flatMap(({ code, name, overview }) => dates.map((date, index) => [
      dateValue(date), String(code), name,
      ...overview.rows.map(metric => cellValue(metric.values[index], metric.type)),
      ...overview.rows.filter(metric => metric.historicalPercentileValues)
        .map(metric => metric.historicalPercentileValues[index]),
    ])),
    widths: [108, 92, 130, 120, 178, 147, 147, 148, 160, 135, 220, 180, 180],
    centeredColumns: [1],
    formats: [
      { column: 0, type: 'date' },
      ...metrics.map((metric, index) => ({ column: index + 3, type: metric.type })),
      ...histories.map((_, index) => ({ column: index + 3 + metrics.length, type: 'ratio' })),
    ],
  };
}

function workbookSheets(panel) {
  const sector = panel.sectors.find(row => row.code === panel.default_sector_code);
  const analysis = panel.analysis ?? analyzeSectorFlows(panel);
  const { rows: metrics, startDate, endDate } = analysis.overview;
  const context = `${startDate} 至 ${endDate}（${panel.dates.length} 个交易日）`;
  const periodHeaders = ['最新值', '数据截止日', '区间变动', '区间加权或合计', '五年分位', '分位样本日数'];
  const summary = {
    name: '区间指标', title: `${sector.name}资金观察`, context,
    headers: ['指标', ...periodHeaders, '申万一级排名', '可比行业数', '同名次行业数', '排名统计口径'],
    rows: metrics.map(metric => [metric.label, ...metricCells(metric), metric.rank?.rank ?? null,
      metric.rank?.count ?? null, metric.rank?.tied ?? null, metric.rank?.basis ?? null]),
    widths: [185, 114, 108, 126, 122, 94, 111, 111, 103, 116, 490],
    formats: [...summaryFormats(metrics, 1), ...[7, 8, 9].map(column => ({ column, type: 'integer' }))],
  };
  const sheets = [summary, dailySheet({
    name: '每日明细', title: `${sector.name}每日指标`, context,
    sectors: [{ ...sector, overview: analysis.overview }], dates: panel.dates, tableName: 'SectorDaily',
  })];

  const children = Number(sector.level) === 1
    ? (analysis.attribution?.children ?? []).filter(child => child.metrics.length) : [];
  if (children.length) {
    sheets.push({
      name: '二级行业贡献', title: `${sector.name}下属行业区间指标`, context, tableName: 'ChildInterval',
      headers: ['二级行业代码', '二级行业', '指标', ...periodHeaders],
      rows: children.flatMap(child => child.metrics.map(metric => [String(child.code), child.name, metric.label,
        ...metricCells(metric)])),
      widths: [112, 126, 184, 114, 108, 126, 122, 95, 111],
      formats: summaryFormats(children.flatMap(child => child.metrics), 3),
    }, dailySheet({
      name: '二级行业逐日明细', title: `${sector.name}下属行业每日指标`, context, tableName: 'ChildDaily',
      sectors: children.map(child => ({
        ...child, overview: analyzeSectorFlows(panel, { sectorCode: child.code }).overview,
      })),
      dates: panel.dates,
    }));
  }
  return sheets;
}

export function buildSectorWorkbook(panel, Workbook) {
  const workbook = Workbook.create();
  for (const sheet of workbookSheets(panel)) addArtifactSheet(workbook, sheet);
  workbook.recalculate();
  return workbook;
}

export async function exportSectorWorkbook(panel, outputDir = DEFAULT_WORKBOOK_DIR) {
  const sector = panel.sectors.find(row => row.code === panel.default_sector_code);
  const level = Number(sector.level) === 1 ? '申万一级' : '申万二级';
  const name = [...sector.name.normalize('NFC').trim().replace(/[^\p{L}\p{N}\p{M}()（） ·_-]/gu, '_')]
    .slice(0, 60).join('') || sector.code;
  const start = panel.dates[0].replaceAll('-', '');
  const end = panel.dates.at(-1).replaceAll('-', '');
  const filename = `${level}_${name}_资金观察_${start}-${end}.xlsx`;
  if (!WORKBOOK_FILENAME.test(filename)) throw new Error('无效的行业或区间。');
  const version = createHash('sha256').update(JSON.stringify(panel)).digest('hex').slice(0, 16);
  const directory = resolve(outputDir, version);
  const path = join(directory, filename);
  await mkdir(directory, { recursive: true });
  const temp = await mkdtemp(join(directory, '.capital-xlsx-'));
  try {
    const pending = join(temp, filename);
    const engine = process.env.A_SHARE_FINANCING_WORKBOOK_ENGINE ?? 'artifact-tool';
    if (engine === 'exceljs') {
      const { Workbook } = await import('exceljs-community');
      const workbook = new Workbook();
      for (const sheet of workbookSheets(panel)) addPortableSheet(workbook, sheet);
      await workbook.xlsx.writeFile(pending);
    } else if (engine === 'artifact-tool') {
      const { Workbook, SpreadsheetFile } = await loadWorkbookTools();
      await (await SpreadsheetFile.exportXlsx(buildSectorWorkbook(panel, Workbook))).save(pending);
    } else {
      throw new Error('不支持的 Excel 导出引擎。');
    }
    await rename(pending, path);
    return { filename, path, version };
  } finally {
    await rm(temp, { recursive: true, force: true });
  }
}

export function exportWorkbookInWorker(panel, outputDir) {
  return new Promise((resolveWorkbook, reject) => {
    const worker = new Worker(new URL(import.meta.url), {
      workerData: { panel, outputDir }, execArgv: [], stdout: true, stderr: true,
    });
    worker.stdout.resume();
    worker.stderr.resume();
    worker.once('message', resolveWorkbook);
    worker.once('error', reject);
    worker.once('exit', code => reject(new Error(`Excel 导出进程退出（${code}）。`)));
  });
}

if (!isMainThread && workerData?.panel) {
  parentPort.postMessage(await exportSectorWorkbook(workerData.panel, workerData.outputDir));
}
