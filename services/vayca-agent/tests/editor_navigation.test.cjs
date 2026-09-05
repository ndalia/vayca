// Run with: node --test services/vayca-agent/tests/editor_navigation.test.cjs
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { test } = require('node:test');
const vm = require('node:vm');
const source = readFileSync(
  require('node:path').join(__dirname, '../src/vayca_agent/static/itinerary/editor.js'),
  'utf8',
);

function browser(search = '', hash = '', stored = {}) {
  const events = {},
    nodes = {},
    storage = new Map(Object.entries(stored));
  let reloads = 0;
  const context = vm.createContext({
    URLSearchParams,
    location: {
      search,
      hash,
      pathname: '/itinerary',
      reload() {
        reloads++;
      },
    },
    history: {
      replaceState(_state, _title, url) {
        context.replacedUrl = url;
        context.location.hash = '';
      },
    },
    sessionStorage: {
      getItem: (key) => storage.get(key),
      setItem: (key, value) => storage.set(key, value),
      removeItem: (key) => storage.delete(key),
    },
    addEventListener: (event, handler) => {
      events[event] = handler;
    },
    document: {
      visibilityState: 'visible',
      addEventListener: (event, handler) => {
        events[event] = handler;
      },
      getElementById: (id) => (nodes[id] ||= { addEventListener() {}, hidden: true }),
    },
    fetch: () => new Promise(() => {}),
  });
  vm.runInContext(source, context);
  return { context, events, nodes, storage, reloads: () => reloads };
}

test('trip links replace old tab credentials and reload same-document or restored views', () => {
  const b = browser('?trip=stl', '#stl-token', { 'vayca.itinerary': 'sea-token' });
  assert.equal(vm.runInContext('token', b.context), 'stl-token');
  assert.equal(b.context.replacedUrl, '/itinerary?trip=stl');
  assert.equal(b.storage.get('vayca.itinerary:stl'), 'stl-token');
  b.context.location.hash = '#next-token';
  b.events.hashchange();
  assert.equal(b.reloads(), 1);
  b.events.pageshow({ persisted: false });
  assert.equal(b.reloads(), 1);
  b.events.pageshow({ persisted: true });
  assert.equal(b.reloads(), 2);
  const fresh = browser('?trip=stl', '', { 'vayca.itinerary:sea': 'sea-token' });
  assert.equal(vm.runInContext('token', fresh.context), '');
});

test('a mismatched or failed trip load never leaves the previous workspace visible', async () => {
  const b = browser('?trip=stl');
  b.nodes.workspace = { hidden: false };
  b.context.fetch = async () => ({ ok: true, json: async () => ({ trip: { id: 'sea' } }) });
  await vm.runInContext('load()', b.context);
  assert.equal(b.nodes.workspace.hidden, true);
  assert.match(b.nodes.message.textContent, /does not match/);
  b.nodes.workspace.hidden = false;
  b.context.fetch = async () => {
    throw new Error('Offline');
  };
  await vm.runInContext('load()', b.context);
  assert.equal(b.nodes.workspace.hidden, true);
});

test('returning from WhatsApp refreshes the existing link without interrupting an edit', () => {
  const b = browser('?trip=stl', '#stl-token');
  vm.runInContext('var refreshCount = 0; load = () => { refreshCount++; };', b.context);
  b.events.focus();
  b.events.visibilitychange();
  assert.equal(vm.runInContext('refreshCount', b.context), 2);
  b.nodes.editor.open = true;
  b.events.focus();
  assert.equal(vm.runInContext('refreshCount', b.context), 2);
  b.nodes.editor.open = false;
  b.context.document.visibilityState = 'hidden';
  b.events.visibilitychange();
  assert.equal(vm.runInContext('refreshCount', b.context), 2);
});

test('compact date and time labels preserve local clocks across midnight', () => {
  const b = browser();
  assert.equal(vm.runInContext("clockText('2026-09-24T23:30')", b.context), '11:30 PM');
  assert.equal(vm.runInContext("clockText('2026-09-25T00:20')", b.context), '12:20 AM');
  assert.equal(vm.runInContext("dayText('2026-09-25T00:20')", b.context), 'Fri, Sep 25');
  assert.equal(vm.runInContext('clockText(null)', b.context), 'Anytime');
  assert.equal(vm.runInContext('durationText(90)', b.context), '1h 30m');
});

test('free map links encode only locations and safely limit consecutive-stop directions', () => {
  const b = browser('?trip=private-trip', '#private-token');
  const item = {
    kind: 'dining',
    status: 'planned',
    location: 'Cafe & Bar, Seattle #2',
    title: 'Private lunch with Claire',
    note: 'Secret reservation',
    starts_local: '2026-09-11T13:00',
    timezone: 'America/Los_Angeles',
  };
  const previous = { ...item, location: 'Museum, Seattle', starts_local: '2026-09-11T10:00' };
  function links(current = item, prior = previous) {
    b.context.mapItem = current;
    b.context.mapPrevious = prior;
    return vm.runInContext('mapsLinks(mapItem, mapPrevious)', b.context);
  }
  const result = links();
  assert.equal(result.length, 3);
  const search = new URL(result[0].url);
  assert.equal(search.origin, 'https://www.google.com');
  assert.equal(search.searchParams.get('api'), '1');
  assert.equal(search.searchParams.get('query'), item.location);
  assert.equal(new URL(result[1].url).searchParams.get('origin'), null);
  assert.equal(new URL(result[2].url).searchParams.get('origin'), previous.location);
  assert.equal(new URL(result[2].url).searchParams.get('destination'), item.location);
  assert.doesNotMatch(JSON.stringify(result), /Claire|Secret|private/);
  for (const patch of [{ kind: 'flight' }, { status: 'cancelled' }, { location: '  ' }])
    assert.equal(links({ ...item, ...patch }).length, 0);
  for (const prior of [
    undefined,
    { ...previous, kind: 'flight' },
    { ...previous, status: 'cancelled' },
    { ...previous, status: 'idea' },
    { ...previous, location: '' },
    { ...previous, starts_local: '2026-09-10T10:00' },
    { ...previous, timezone: 'America/Chicago' },
    { ...previous, location: item.location },
  ]) {
    b.context.mapPrevious = prior;
    b.context.mapItem = item;
    assert.equal(vm.runInContext('mapsLinks(mapItem, mapPrevious)', b.context).length, 2);
  }
  assert.equal(links({ ...item, starts_local: null }).length, 2);
  assert.equal(links({ ...item, location: '東'.repeat(300) }).length, 0);
});
