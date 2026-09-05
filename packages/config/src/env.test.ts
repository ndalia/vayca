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
