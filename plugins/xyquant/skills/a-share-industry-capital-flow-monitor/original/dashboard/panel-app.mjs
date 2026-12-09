import { readFile } from 'node:fs/promises';
import { analyzeSectorFlows } from './sector-analysis.mjs';
import { buildSectorObservation, buildSectorOverview } from './sector-observation.mjs';

export const RESOURCE_URI = 'ui://a-share-financing/sector-capital.html';
export const RESOURCE_MIME_TYPE = 'text/html;profile=mcp-app';
export const MONITOR_TITLE = 'A-Share Industry Capital Flow Monitor';

export async function renderSectorPanelFragment(data) {
  const template = await readFile(new URL('./sector-capital.html', import.meta.url), 'utf8');
  const json = JSON.stringify(data).replaceAll('<', '\\u003c');
  return template.replace('__CAPITAL_FLOW_TITLE__', MONITOR_TITLE)
    .replace('__CAPITAL_FLOW_ANALYSIS__', () =>
    `((buildSectorObservation, buildSectorOverview) => ${analyzeSectorFlows.toString()})(${buildSectorObservation.toString()}, ${buildSectorOverview.toString()})`)
    .replace('__CAPITAL_FLOW_DATA__', () => json);
}

export async function getSectorPanelResource() {
  const fragment = await renderSectorPanelFragment(null);
  return `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>${MONITOR_TITLE}</title><style>
:root{color-scheme:light dark;--font-size-base:14px;--background:light-dark(#fff,#161818);--foreground:light-dark(#172222,#f1f4f4);--muted:light-dark(#f1f5f5,#222a2a);--muted-foreground:light-dark(#4f6262,#aebdbc);--border:light-dark(#d5e0df,#3c4c4b);--input:var(--border);--primary:var(--foreground);--primary-foreground:var(--background);--card:var(--muted);--card-foreground:var(--foreground);--accent:var(--muted);--accent-foreground:var(--foreground);--ring:light-dark(#447b7c,#80bfbd);--blue:light-dark(#205d99,#9bc3f2);--green:light-dark(#146a58,#6cd2ad);--orange:light-dark(#934527,#f3ad85);--purple:light-dark(#744497,#d7aef0);--red:light-dark(#ae3d4a,#ffa3ad);--viz-series-1:var(--blue);--viz-series-2:var(--green);--viz-series-3:var(--purple)}
:root[data-theme="dark"]{color-scheme:dark}:root[data-theme="light"]{color-scheme:light}
*{box-sizing:border-box}body{margin:0;padding:12px;font:400 var(--font-size-base)/1.45 system-ui,sans-serif;background:var(--background);color:var(--foreground)}
h1,h2,h3,p{margin:0}h1{font-size:1.42rem;font-weight:500}h2,h3{font-size:1rem;font-weight:500}.text-small{font-size:.875rem}.text-muted{color:var(--muted-foreground)}.tabular-nums{font-variant-numeric:tabular-nums}
.viz-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,170px),1fr));gap:10px}.viz-row,.viz-controls{display:flex;align-items:center;flex-wrap:wrap;gap:8px}.card{border:1px solid var(--border);background:var(--card);color:var(--card-foreground);padding:12px;border-radius:10px}.viz-stat-value{font-size:1.45rem;font-weight:500}.form-label{display:grid;gap:4px}.form-select,.form-control,.btn{font:inherit;color:inherit;border:1px solid var(--input);background:var(--background);padding:5px 8px;border-radius:6px;min-width:0}.btn-primary{color:var(--primary-foreground);background:var(--primary)}.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
.table{width:100%;border-collapse:collapse}.table-responsive{overflow-x:auto}.table td,.table th{padding:6px;border-bottom:1px solid var(--border);text-align:start}.table .text-end{text-align:end}.text-nowrap{white-space:nowrap}
</style></head><body>${fragment}
<script>
(() => {
  if (window.parent === window) return;
  const root = document.getElementById('sector-capital-panel');
  let initialized = false;
  let lastHeight = 0;
  const post = (method, params, id) => window.parent.postMessage({ jsonrpc:'2.0', method, ...(params ? {params} : {}), ...(id ? {id} : {}) }, '*');
  const applyTheme = context => {
    if (context?.theme === 'light' || context?.theme === 'dark') document.documentElement.dataset.theme = context.theme;
  };
  function reportSize() {
    if (!initialized) return;
    const height = Math.ceil(document.body.getBoundingClientRect().height);
    if (height === lastHeight) return;
    lastHeight = height;
    post('ui/notifications/size-changed', { height });
  }
  window.addEventListener('message', event => {
    if (event.source !== window.parent || event.data?.jsonrpc !== '2.0') return;
    const { id, method, result, params } = event.data;
    if (id === 1 && result?.protocolVersion) {
      initialized = true;
      applyTheme(result.hostContext);
      post('ui/notifications/initialized');
      new ResizeObserver(reportSize).observe(document.body);
    } else if (initialized && method === 'ui/notifications/host-context-changed') {
      applyTheme(params);
    } else if (initialized && method === 'ui/notifications/tool-result') {
      const data = params?.structuredContent;
      if (data?.dates && data?.series) root?.dispatchEvent(new CustomEvent('capital-flow-data', { detail: data }));
    }
  });
  post('ui/initialize', {
    appInfo: { name: 'sector-capital-panel', version: '1.0.0' },
    appCapabilities: {}, protocolVersion: '2026-01-26',
  }, 1);
})();
</script></body></html>`;
}
