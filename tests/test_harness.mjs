import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { apply } from '../plugins/xyquant/harness/mcp.mjs';

const expectedUrl = JSON.parse(readFileSync(new URL('../plugins/xyquant/mcp.json', import.meta.url))).mcpServers.xyquant.url;

function host({ oauth, accounts = true }) {
  const servers = new Map();
  const accountRows = new Map();
  const sections = [];
  const cleanup = [];
  const ctx = {
    credentials: {},
    mcpManager: {
      ...(oauth ? { startAuthorization() { throw new Error('Loading must not start authorization'); } } : {}),
      register(name, value) {
        assert.equal(servers.has(name), false);
        servers.set(name, value);
        cleanup.push(() => servers.delete(name));
      },
    },
    ...(accounts ? { mcpAccounts: {
      register(value) {
        accountRows.set(value.server, value);
        return () => accountRows.delete(value.server);
      },
    } } : {}),
    systemPrompt: { getSectionOrder: () => 500, section: value => sections.push(value) },
    inject(keys, callback) { if (keys.every(key => key in this)) callback(this); },
    effect(callback) { cleanup.push(callback()); },
  };
  return { ctx, servers, accountRows, sections, dispose() { cleanup.reverse().forEach(fn => fn()); } };
}

test('OAuth-capable Harness registers a managed connection and account without starting login', () => {
  const h = host({ oauth: true });
  apply(h.ctx);
  const entry = h.servers.get('xyquant');
  assert.equal(entry.url, expectedUrl);
  assert.equal(entry.transport, 'streamable-http');
  assert.equal(entry.toolLoading, 'on-demand');
  assert.deepEqual(entry.oauth, { credentialKey: 'mcp-client/xyquant' });
  assert.equal('headers' in entry, false);
  assert.equal(h.accountRows.get('xyquant').packageName, 'xyquant');
  assert.match(h.sections[0].text, /网站登录授权/);
  h.dispose();
  assert.equal(h.servers.size, 0);
  assert.equal(h.accountRows.size, 0);
});

test('Harness without OAuth uses a credential reference instead of embedding secrets', () => {
  const h = host({ oauth: false });
  apply(h.ctx);
  const entry = h.servers.get('xyquant');
  assert.equal(entry.url, expectedUrl);
  assert.deepEqual(entry.headers, { Authorization: 'Bearer ${credential:XYQUANT_API_KEY}' });
  assert.equal('oauth' in entry, false);
  assert.equal(h.accountRows.size, 0);
  assert.match(h.sections[0].text, /XYQUANT_API_KEY/);
  h.dispose();
  assert.equal(h.servers.size, 0);
});

test('OAuth registration also works without the optional account UI', () => {
  const h = host({ oauth: true, accounts: false });
  apply(h.ctx);
  assert.ok(h.servers.get('xyquant').oauth);
  assert.equal(h.accountRows.size, 0);
  h.dispose();
});
