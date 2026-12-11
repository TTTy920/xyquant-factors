import { readFileSync } from 'node:fs';
import { accountCopy } from './account.mjs';

export const name = 'xyquant-mcp';
export const inject = ['mcpManager', 'credentials'];

const SERVER_NAME = 'xyquant';
const CREDENTIAL_KEY = 'mcp-client/xyquant';
const API_KEY_REFERENCE = 'XYQUANT_API_KEY';

export function apply(ctx) {
  const { mcpServers } = JSON.parse(readFileSync(new URL('../mcp.json', import.meta.url), 'utf8'));
  const { name: packageName } = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'));
  const server = mcpServers[SERVER_NAME];
  if (server?.type !== 'streamable-http' || new URL(server.url).protocol !== 'https:') {
    throw new Error('XYQuant requires its configured HTTPS Streamable HTTP MCP endpoint.');
  }

  const supportsOAuth = typeof ctx.mcpManager.startAuthorization === 'function';
  ctx.mcpManager.register(SERVER_NAME, {
    transport: 'streamable-http',
    url: server.url,
    ...(supportsOAuth
      ? { oauth: { credentialKey: CREDENTIAL_KEY } }
      : { headers: { Authorization: 'Bearer ${credential:' + API_KEY_REFERENCE + '}' } }),
    toolLoading: 'on-demand',
  });

  if (supportsOAuth) {
    ctx.inject(['mcpAccounts'], scope => {
      scope.effect(() => scope.mcpAccounts.register({
        server: SERVER_NAME, packageName, copy: accountCopy,
      }), 'xyquant: account on the Plugins page');
    });
  }

  ctx.inject(['systemPrompt'], scope => {
    const connection = supportsOAuth
      ? '需要数据但尚未连接时，请用户在 Harness 插件页打开 XYQuant 并完成网站登录授权。'
      : '此 Harness 版本通过 API Key 连接 XYQuant。需要数据但尚未连接时，请用户在 Harness 的凭据管理中设置 XYQUANT_API_KEY，或由启动进程提供同名环境变量；不要要求用户把密钥贴到对话中。';
    scope.systemPrompt.section({
      name: 'xyquant-connection',
      order: scope.systemPrompt.getSectionOrder('MCP_SERVERS'),
      text: `XYQuant 的远程数据工具使用 mcp__xyquant__ 前缀，可通过 Harness 的按需工具加载入口调用。${connection} 在 Harness 中使用宿主的连接入口，无需运行针对其他客户端的登录脚本。无需远程数据的本地技能可以独立使用。`,
    });
  });
}
