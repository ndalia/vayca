const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const ts = require('typescript');
const { QueryClient } = require('@tanstack/react-query');

function harness() {
  const cache = new Map();
  const queryClient = new QueryClient();
  const secure = new Map();
  const runtime = { fetch: async () => ({ ok: true, status: 200, json: async () => ({}) }) };
  function load(name) {
    if (cache.has(name)) return cache.get(name);
    const filename = path.join(__dirname, '..', 'lib', `${name}.ts`);
    const { outputText } = ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
    });
    const exports = {};
    cache.set(name, exports);
    vm.runInNewContext(
      outputText,
      {
        exports,
        process,
        Promise,
        fetch: (...args) => runtime.fetch(...args),
        require: (id) => {
          if (id === 'expo-secure-store')
            return {
              getItemAsync: async (key) => secure.get(key) ?? null,
              setItemAsync: async (key, value) => secure.set(key, value),
              deleteItemAsync: async (key) => secure.delete(key),
            };
          if (id === './query-client') return { queryClient };
          if (id === './store') return load('store');
          return require(id);
        },
      },
      { filename },
    );
    return exports;
  }
  return { api: load('api'), store: load('store').useWorkflowStore, queryClient, runtime, secure };
}

test('switch, logout and current-session 401 clear all principal caches', async () => {
  const { api, store, queryClient, runtime } = harness();
  for (const transition of ['switch', 'logout', '401']) {
    await api.setSessionToken('account-A');
    store.setState({ cameraRollPhotos: [{ uri: 'PRIVATE_SENTINEL' }], account: { id: 'A' } });
    queryClient.setQueryData(['trips'], ['PRIVATE_SENTINEL']);
    if (transition === 'switch') await api.setSessionToken('account-B');
    if (transition === 'logout') await api.logout();
    if (transition === '401') {
      runtime.fetch = async () => ({ ok: false, status: 401, json: async () => ({}) });
      await assert.rejects(api.apiRequest('/v1/me'));
    }
    assert.equal(store.getState().account, null);
    assert.equal(store.getState().cameraRollPhotos.length, 0);
    assert.equal(queryClient.getQueryData(['trips']), undefined);
  }
});

test('late private responses and old-session 401 cannot populate or log out a new session', async () => {
  const { api, runtime, secure } = harness();
  for (const status of [200, 401]) {
    await api.setSessionToken('account-A');
    let finish;
    let started;
    const ready = new Promise((resolve) => {
      started = resolve;
    });
    runtime.fetch = () => {
      started();
      return new Promise((resolve) => {
        finish = resolve;
      });
    };
    const pending = api.apiRequest('/v1/trips');
    await ready;
    await api.setSessionToken('account-B');
    finish({ ok: status === 200, status, json: async () => ({ secret: 'PRIVATE_SENTINEL' }) });
    await assert.rejects(pending, /Session changed/);
    assert.equal(await api.getSessionToken(), 'account-B');
    assert.equal(secure.get('vayca.session'), 'account-B');
  }
});

test('a switch during token loading rejects before dispatch and rejects old camera-roll results', async () => {
  const { api, runtime, store } = harness();
  await api.setSessionToken('A');
  const revision = store.getState().sessionRevision;
  let calls = 0;
  runtime.fetch = async () => {
    calls++;
    return { ok: true, status: 200, json: async () => ({}) };
  };
  const pending = api.apiRequest('/v1/trips');
  const switching = api.setSessionToken('B');
  await assert.rejects(pending, /Session changed/);
  await switching;
  assert.equal(calls, 0);
  assert.equal(store.getState().setCameraRoll([{ uri: 'PRIVATE_SENTINEL' }], [], revision), false);
  assert.equal(store.getState().cameraRollPhotos.length, 0);
  assert.equal(store.getState().setCameraRoll([], [], store.getState().sessionRevision), true);
});

test('late logout never clears a newer account', async () => {
  const { api, runtime } = harness();
  await api.setSessionToken('A');
  let finish;
  let started;
  const ready = new Promise((resolve) => {
    started = resolve;
  });
  runtime.fetch = () => {
    started();
    return new Promise((resolve) => {
      finish = resolve;
    });
  };
  const pending = api.logout();
  await ready;
  await api.setSessionToken('B');
  finish({ ok: true, status: 200, json: async () => ({}) });
  assert.equal(await pending, false);
  assert.equal(await api.getSessionToken(), 'B');
});
