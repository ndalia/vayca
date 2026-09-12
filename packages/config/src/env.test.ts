import assert from 'node:assert/strict';
import test from 'node:test';
import { loadServerEnv } from './index.js';

test('loads safe local defaults without demo data', () => {
  const env = loadServerEnv({});
  assert.equal(env.DEMO_MODE, false);
  assert.equal(env.AI_PROVIDER, 'mock');
});

test('rejects production OpenAI without a key', () => {
  assert.throws(
    () => loadServerEnv({ APP_ENV: 'production', AI_PROVIDER: 'openai' }),
    /OPENAI_API_KEY/,
  );
});

function productionValues(overrides: Record<string, string> = {}) {
  return {
    APP_ENV: 'production',
    PUBLIC_WEB_URL: 'https://app.example.com',
    PUBLIC_API_URL: 'https://api.example.com',
    BETTER_AUTH_URL: 'https://api.example.com',
    BETTER_AUTH_SECRET: 'a-production-secret-that-is-not-local',
    OBJECT_STORAGE_DRIVER: 's3',
    QUEUE_DRIVER: 'cloud_tasks',
    AI_PROVIDER: 'openai',
    OPENAI_API_KEY: 'test-key',
    ...overrides,
  };
}

test('accepts only explicitly configured production infrastructure', () => {
  assert.equal(loadServerEnv(productionValues()).OBJECT_STORAGE_DRIVER, 's3');
  assert.equal(loadServerEnv(productionValues()).QUEUE_DRIVER, 'cloud_tasks');
});

test('rejects demo, mock AI, local storage, local queue, default secret, and HTTP in production', () => {
  for (const [key, value, message] of [
    ['DEMO_MODE', 'true', /DEMO_MODE/],
    ['AI_PROVIDER', 'mock', /AI_PROVIDER=mock/],
    ['OBJECT_STORAGE_DRIVER', 'memory', /OBJECT_STORAGE_DRIVER/],
    ['QUEUE_DRIVER', 'local', /QUEUE_DRIVER/],
    ['BETTER_AUTH_SECRET', 'local-vayca-demo-secret-change-me', /BETTER_AUTH_SECRET/],
    ['PUBLIC_API_URL', 'http://api.example.com', /HTTPS/],
  ] as const) {
    assert.throws(() => loadServerEnv(productionValues({ [key]: value })), message);
  }
});
