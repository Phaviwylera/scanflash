import test from 'node:test';
import assert from 'node:assert/strict';
import handler from '../api/agent.js';

function response() {
  return { code: 200, headers: {}, setHeader(k, v) { this.headers[k] = v; }, status(code) { this.code = code; return this; }, json(body) { this.body = body; return this; } };
}

test('unconfigured proxy fails closed; no client credential requested', async () => {
  delete process.env.AGENT_API_BASE_URL;
  delete process.env.AGENT_API_TOKEN;
  const res = response();
  await handler({ method: 'GET' }, res);
  assert.equal(res.code, 503);
  assert.equal(res.body.configured, false);
  assert.equal(res.headers['Cache-Control'], 'no-store');
});

test('proxy fixes upstream path and supplies server-only credentials', async () => {
  process.env.AGENT_API_BASE_URL = 'https://agent.example/ignored';
  process.env.AGENT_API_TOKEN = 'private-test-token';
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    assert.equal(url.toString(), 'https://agent.example/v1/dashboard');
    assert.equal(options.headers.Authorization, 'Bearer private-test-token');
    return { ok: true, json: async () => ({ execution_enabled: false }) };
  };
  try {
    const res = response();
    await handler({ method: 'GET', query: { url: 'https://attacker.example' } }, res);
    assert.equal(res.code, 200);
    assert.deepEqual(res.body, { execution_enabled: false });
    const mutation = response();
    await handler({ method: 'POST' }, mutation);
    assert.equal(mutation.code, 405);
  } finally {
    globalThis.fetch = originalFetch;
    delete process.env.AGENT_API_BASE_URL;
    delete process.env.AGENT_API_TOKEN;
  }
});
