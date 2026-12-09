// Local adapter only. Original tool validation, calculations and workbook export run in memory.
import { writeFile, mkdir } from 'node:fs/promises';
import { resolve, join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { createRequire } from 'node:module';
import { createFinancingMcpServer, loadSnapshotQueries } from '../original/server.mjs';
import { getSectorPanelResource, renderSectorPanelFragment } from '../original/dashboard/panel-app.mjs';

const require = createRequire(new URL('../original/package.json', import.meta.url));
const { Client } = await import(pathToFileURL(require.resolve('@modelcontextprotocol/sdk/client/index.js')));
const { InMemoryTransport } = await import(pathToFileURL(require.resolve('@modelcontextprotocol/sdk/inMemory.js')));
const panels = new Set(['observe_sw_industry_capital', 'get_sector_capital_panel']);
const modes = new Set([...panels, 'get_financing_review', 'query_sw_industry_financing', 'query_stock_sample_financing']);

export async function run({ mode, parameters = {}, dataDir, outputDir }) {
  if (!modes.has(mode)) throw new Error('Unsupported local entry point');
  if (!dataDir || !outputDir) throw new Error('dataDir and outputDir are required');
  dataDir = resolve(dataDir); outputDir = resolve(outputDir);
  await mkdir(outputDir, { recursive: true });
  // This is an export engine already supported by the original workbook code.
  process.env.A_SHARE_FINANCING_WORKBOOK_ENGINE = 'exceljs';
  const queries = await loadSnapshotQueries({ dataDir, requirePanelData: panels.has(mode) });
  const server = createFinancingMcpServer(null, queries, { workbookDirectory: outputDir });
  const client = new Client({ name: 'xyquant-local-capital-flow', version: '1' });
  const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
  try {
    await server.connect(serverTransport);
    await client.connect(clientTransport);
    const result = await client.callTool({ name: mode, arguments: parameters }, undefined, { timeout: 300000 });
    if (result.isError) throw new Error(result.content?.filter(i => i.type === 'text').map(i => i.text).join('\n') || 'Original query failed');
    const data = result.structuredContent;
    if (!data) throw new Error('Original query returned no structured result');
    let html = null;
    if (panels.has(mode)) {
      if (!data.workbook?.path || data.workbook.error) throw new Error(data.workbook?.error || 'Excel export failed');
      html = join(outputDir, mode + '.html');
      const empty = await renderSectorPanelFragment(null);
      const fragment = await renderSectorPanelFragment(data);
      // Replace the exact original fragment, retaining the original document shell and scripts.
      const full = (await getSectorPanelResource()).replace(empty, () => fragment);
      await writeFile(html, full, 'utf8');
    }
    const json = join(outputDir, mode + '.json');
    await writeFile(json, JSON.stringify(data, null, 2) + '\n', 'utf8');
    return { status: 'ok', mode, result: json, ...(html ? { html, excel: data.workbook.path } : {}) };
  } finally {
    await client.close();
    await server.close();
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  try {
    const chunks = [];
    for await (const chunk of process.stdin) chunks.push(chunk);
    console.log(JSON.stringify(await run(JSON.parse(Buffer.concat(chunks).toString('utf8')))));
  } catch (error) {
    console.error(JSON.stringify({ status: 'error', message: error.message }));
    process.exitCode = 1;
  }
}
