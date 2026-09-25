// Run with: node --test services/vayca-agent/tests/editor_navigation.test.cjs
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { test } = require('node:test');
const vm = require('node:vm');
const source = readFileSync(
  require('node:path').join(__dirname, '../src/vayca_agent/static/itinerary/editor.js'),
  'utf8',
);

test('offline replay quarantines another trip and legacy operations before sending', async () => {
  const b = browser('?trip=trip-b', '#token-b');
  b.context.sent = [];
  b.context.quarantined = [];
  await vm.runInContext(
    `(async () => {
    view = { trip: { id: 'trip-b', actor_user_id: 'actor-b', access_id: null,
      access_mode: 'owner' }, items: [] };
    const common = { schemaVersion: 2, status: 'queued', actorUserId: 'actor-b',
      accessId: null, accessMode: 'owner', credentialId: await snapshotId(),
      path: '/reorder', method: 'POST' };
    const rows = [
      { ...common, requestId: 'a', tripId: 'trip-a', body: { trip_id: 'trip-a' } },
      { ...common, requestId: 'legacy', tripId: 'trip-b', schemaVersion: 1, body: {} },
      { ...common, requestId: 'wrong-actor', tripId: 'trip-b', actorUserId: 'actor-a', body: {} },
      { ...common, requestId: 'b', tripId: 'trip-b', body: { trip_id: 'trip-b' } }
    ];
    offlineDb = async () => ({ transaction: () => ({ objectStore: () => ({}) }) });
    offlineRequest = async () => rows;
    updateMutation = async (row) => quarantined.push(row.requestId);
    fetch = async (url, options) => {
      sent.push({ url, options });
      return { ok: false, status: 503 };
    };
    await flushMutations();
  })()`,
    b.context,
  );
  assert.deepEqual(Array.from(b.context.quarantined), ['a', 'legacy', 'wrong-actor']);
  assert.equal(b.context.sent.length, 1);
  assert.equal(JSON.parse(b.context.sent[0].options.body).trip_id, 'trip-b');
  assert.equal(b.context.sent[0].options.headers.Authorization, 'Bearer token-b');
});

function browser(search = '', hash = '', stored = {}) {
  const events = {},
    nodes = {},
    storage = new Map(Object.entries(stored));
  let reloads = 0;
  const context = vm.createContext({
    URLSearchParams,
    URL,
    location: {
      search,
      hash,
      pathname: '/itinerary',
      origin: 'http://test',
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
    setInterval: () => 0,
    clearInterval: () => {},
    document: {
      visibilityState: 'visible',
      addEventListener: (event, handler) => {
        events[event] = handler;
      },
      getElementById: (id) =>
        (nodes[id] ||= {
          addEventListener() {},
          dataset: {},
          hidden: true,
          querySelectorAll: () => [],
        }),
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
  assert.deepEqual(
    Array.from(vm.runInContext("tripDates('2026-09-01', '2026-09-03')", b.context)),
    ['2026-09-01', '2026-09-02', '2026-09-03'],
  );
});

test('live trip status shows the current stop, next stop, and saved departure estimate', () => {
  const b = browser();
  b.nodes.day.value = 'all';
  vm.runInContext(
    `Date.now = () => Date.parse('2026-10-08T06:00:00Z');
    view = {
      trip: { timezone: 'Asia/Tokyo', status: 'planned', access_mode: 'owner' },
      items: [
        { id: 'lunch', title: 'Afuri', starts_local: '2026-10-08T14:00',
          starts_at: '2026-10-08T14:00:00+09:00', ends_at: '2026-10-08T15:30:00+09:00',
          timezone: 'Asia/Tokyo', timezone_label: 'JST', status: 'planned' },
        { id: 'dinner', title: 'Dinner', starts_local: '2026-10-08T18:30',
          starts_at: '2026-10-08T18:30:00+09:00', ends_at: '2026-10-08T20:00:00+09:00',
          timezone: 'Asia/Tokyo', timezone_label: 'JST', travel_minutes: 20,
          travel_mode: 'train', status: 'planned' },
      ],
    };`,
    b.context,
  );

  vm.runInContext('updateNowStatus()', b.context);

  assert.equal(b.nodes['now-status'].hidden, false);
  assert.match(b.nodes['now-status'].textContent, /Now · Afuri/);
  assert.match(b.nodes['now-status'].textContent, /Up next · Dinner at 6:30 PM JST/);
  assert.match(b.nodes['now-status'].textContent, /leave around 6:10 PM/);
  assert.match(b.nodes['now-status'].textContent, /saved train estimate/);
  assert.match(b.nodes['now-status'].textContent, /not live tracking/);
  assert.equal(b.nodes['now-actions'].hidden, false);
});

test('an open-ended current stop remains active until its next scheduled stop begins', () => {
  const b = browser();
  b.nodes.day.value = 'all';
  vm.runInContext(
    `Date.now = () => Date.parse('2026-10-08T06:00:00Z');
    view = {
      trip: { timezone: 'UTC', status: 'planned', access_mode: 'owner' },
      items: [
        { id: 'current', title: 'Current stop', starts_local: '2026-10-08T05:40',
          starts_at: '2026-10-08T05:40:00Z', timezone: 'UTC', status: 'planned' },
        { id: 'next', title: 'Next stop', starts_local: '2026-10-08T07:00',
          starts_at: '2026-10-08T07:00:00Z', ends_at: '2026-10-08T08:00:00Z',
          timezone: 'UTC', status: 'planned' },
      ],
    };`,
    b.context,
  );

  vm.runInContext('updateNowStatus()', b.context);
  assert.match(b.nodes['now-status'].textContent, /Now · Current stop/);
  assert.equal(b.nodes['now-actions'].hidden, false);

  vm.runInContext(
    "Date.now = () => Date.parse('2026-10-08T07:00:00Z'); updateNowStatus()",
    b.context,
  );
  assert.match(b.nodes['now-status'].textContent, /Now · Next stop/);
});

test('Live Now keeps an explicitly overnight stop current after local midnight', () => {
  const b = browser();
  b.nodes.day.value = '2026-10-09';
  vm.runInContext(
    `Date.now = () => Date.parse('2026-10-09T00:15:00Z');
    view = {
      trip: { timezone: 'UTC', status: 'planned', access_mode: 'owner' },
      items: [
        { id: 'overnight', title: 'Overnight stop', starts_local: '2026-10-08T23:30',
          starts_at: '2026-10-08T23:30:00Z', ends_at: '2026-10-09T01:00:00Z',
          timezone: 'UTC', status: 'planned' },
        { id: 'next', title: 'After midnight stop', starts_local: '2026-10-09T01:30',
          starts_at: '2026-10-09T01:30:00Z', ends_at: '2026-10-09T02:00:00Z',
          timezone: 'UTC', status: 'planned' },
      ],
    };`,
    b.context,
  );

  vm.runInContext('updateNowStatus()', b.context);

  assert.match(b.nodes['now-status'].textContent, /Now · Overnight stop/);
  assert.match(b.nodes['now-status'].textContent, /Up next · After midnight stop at 1:30 AM/);
});

test('live weather shows provider time and failure state without changing the itinerary', async () => {
  const b = browser('?trip=stl', '#stl-token');
  b.nodes['now-weather-status'] = { hidden: true, textContent: '' };
  b.nodes['now-weather-check'] = { disabled: false, textContent: 'Check local weather' };
  vm.runInContext(
    `view = { trip: { access_mode: 'owner', revision: 'rev-1' } };
    api = async (path) => ({
      status: 'stale', stop_title: 'Afuri', forecast_for: 'today',
      forecast: { summary: 'light rain', temperature_c: 19.5,
        precipitation_probability: 0.7, fetched_at: '2026-10-08T06:00:00Z', source: 'Open-Meteo' }
    });`,
    b.context,
  );

  await vm.runInContext('checkLiveWeather()', b.context);
  assert.match(b.nodes['now-weather-status'].textContent, /Near Afuri/);
  assert.match(b.nodes['now-weather-status'].textContent, /today's outlook/);
  assert.match(b.nodes['now-weather-status'].textContent, /light rain · 20°C · 70% rain chance/);
  assert.match(b.nodes['now-weather-status'].textContent, /may be out of date · Open-Meteo/);
  assert.match(b.nodes['now-weather-status'].textContent, /refreshes while this trip is open/);
  assert.equal(b.nodes['now-weather-check'].disabled, false);
  assert.equal(vm.runInContext('weatherOptInRevision', b.context), 'rev-1');

  vm.runInContext("liveWeather = { status: 'unavailable' }; renderLiveWeather()", b.context);
  assert.match(b.nodes['now-weather-status'].textContent, /Weather is unavailable/);
  assert.match(b.nodes['now-weather-status'].textContent, /has not changed/);
});

test('periodic itinerary refresh stays quiet and pauses during user interaction', async () => {
  const b = browser('?trip=stl', '#stl-token');
  vm.runInContext(
    `loading = false;
    var refreshOptions = [];
    view = { trip: { id: 'trip-a' } };
    load = (options) => refreshOptions.push(options);`,
    b.context,
  );

  await vm.runInContext('refreshLiveWhenIdle()', b.context);
  assert.equal(vm.runInContext('refreshOptions.length', b.context), 1);
  assert.equal(vm.runInContext('refreshOptions[0].quiet', b.context), true);
  vm.runInContext('pendingReorder = true', b.context);
  await vm.runInContext('refreshLiveWhenIdle()', b.context);
  assert.equal(vm.runInContext('refreshOptions.length', b.context), 1);
  vm.runInContext('pendingReorder = false', b.context);
  vm.runInContext('document.activeElement = { matches: () => true }', b.context);
  await vm.runInContext('refreshLiveWhenIdle()', b.context);
  assert.equal(vm.runInContext('refreshOptions.length', b.context), 1);
  vm.runInContext('document.activeElement = {};', b.context);
  await vm.runInContext('refreshLiveWhenIdle()', b.context);
  assert.equal(vm.runInContext('refreshOptions.length', b.context), 1);
  vm.runInContext('document.activeElement = null; document.querySelector = () => ({})', b.context);
  await vm.runInContext('refreshLiveWhenIdle()', b.context);
  assert.equal(vm.runInContext('refreshOptions.length', b.context), 1);
  vm.runInContext(
    "document.querySelector = undefined; document.visibilityState = 'hidden'",
    b.context,
  );
  await vm.runInContext('refreshLiveWhenIdle()', b.context);
  assert.equal(vm.runInContext('refreshOptions.length', b.context), 1);
  vm.runInContext(
    "document.visibilityState = 'visible'; lastLiveInteractionAt = Date.now()",
    b.context,
  );
  await vm.runInContext('refreshLiveWhenIdle()', b.context);
  assert.equal(vm.runInContext('refreshOptions.length', b.context), 1);
});

test('quiet loads claim the loading slot and recheck interaction after queue preflight', async () => {
  const b = browser('?trip=stl', '#stl-token');
  let finishQueue;
  let apiCalls = 0;
  vm.runInContext(
    `loading = false;
    view = { trip: { id: 'stl', revision: 'rev-1' }, items: [] };
    var selectedMemory = 'loved';
    var renderCount = 0;
    render = () => { selectedMemory = ''; renderCount++; };`,
    b.context,
  );
  b.context.queuedMutations = () => new Promise((resolve) => (finishQueue = resolve));
  b.context.api = () => {
    apiCalls++;
    return Promise.reject(new Error('offline'));
  };

  const quietLoad = vm.runInContext('load({ quiet: true })', b.context);
  await Promise.resolve();
  assert.equal(vm.runInContext('loading', b.context), true);
  await vm.runInContext('load()', b.context);
  assert.equal(apiCalls, 0);
  b.events.pointerdown();
  b.context.document.activeElement = {};
  finishQueue([]);
  await quietLoad;
  await new Promise((resolve) => setTimeout(resolve, 0));

  assert.equal(apiCalls, 0);
  assert.equal(vm.runInContext('selectedMemory', b.context), 'loved');
  assert.equal(vm.runInContext('renderCount', b.context), 0);
});

test('a quiet refresh keeps the saved view while offline edits are queued', async () => {
  const b = browser('?trip=stl', '#stl-token');
  vm.runInContext(
    `loading = false;
    pendingReorder = false;
    queuedMutations = async () => [{ status: 'queued' }];`,
    b.context,
  );

  const result = await vm.runInContext('load({ quiet: true })', b.context);
  assert.equal(result, null);
  assert.equal(vm.runInContext('loading', b.context), false);
});

test('weather refresh stays opted in only for the trip revision the traveler checked', async () => {
  const b = browser('?trip=stl', '#stl-token');
  vm.runInContext(
    `loading = false;
    view = { trip: { id: 'trip-a', revision: 'rev-1', access_mode: 'owner' } };
    var weatherChecks = 0;
    var refreshOptions = [];
    api = async () => { weatherChecks++; return { status: 'available', forecast: {} }; };
    load = async (options) => { refreshOptions.push(options); return { trip: { revision: 'rev-1' } }; };
    weatherOptInRevision = 'rev-1';`,
    b.context,
  );

  await vm.runInContext('refreshLiveWhenIdle()', b.context);
  assert.equal(vm.runInContext('weatherChecks', b.context), 1);
  assert.equal(vm.runInContext('refreshOptions.length', b.context), 1);
  assert.equal(vm.runInContext('refreshOptions[0].quiet', b.context), true);
});

test('a late weather response cannot opt a newer trip revision into refresh', async () => {
  const b = browser('?trip=stl', '#stl-token');
  b.nodes['now-weather-status'] = { hidden: true, textContent: '' };
  b.nodes['now-weather-check'] = { disabled: false, textContent: 'Check local weather' };
  let resolveWeather;
  b.context.weatherResponse = new Promise((resolve) => (resolveWeather = resolve));
  vm.runInContext(
    `view = { trip: { id: 'trip-a', revision: 'rev-1', access_mode: 'owner' } };
    api = () => weatherResponse;`,
    b.context,
  );
  const checking = vm.runInContext('checkLiveWeather()', b.context);
  await Promise.resolve();
  vm.runInContext("view.trip.revision = 'rev-2'", b.context);
  resolveWeather({ status: 'available', forecast: {} });
  await checking;

  assert.equal(vm.runInContext('weatherOptInRevision', b.context), null);
  assert.equal(vm.runInContext('liveWeather', b.context), null);
});

test('a quiet refresh discards an older agenda response after a saved mutation', async () => {
  const b = browser('?trip=stl', '#stl-token');
  b.context.console = console;
  for (const id of [
    'workspace',
    'trip-name',
    'dates',
    'message',
    'subtitle',
    'add',
    'day',
    'warnings',
    'timeline',
    'sync-status',
  ]) {
    b.nodes[id] = {
      hidden: false,
      textContent: '',
      value: 'all',
      options: [],
      replaceChildren(...children) {
        this.options = children;
      },
      add(option) {
        this.options.push(option);
      },
      querySelectorAll: () => [],
    };
  }
  b.context.Option = function (label, value) {
    return { label, value };
  };
  vm.runInContext(
    `loading = false;
    view = { trip: { id: 'stl', revision: 'rev-1' }, items: [] };
    writeSnapshot = async () => {};
    renderDayTabs = renderRecommendations = renderReplan = renderQuestionOptions = renderMap = render = () => {};
    flushMutations = async () => {};`,
    b.context,
  );
  let resolveOldAgenda;
  let agendaReads = 0;
  let markAgendaStarted;
  const agendaStarted = new Promise((resolve) => (markAgendaStarted = resolve));
  const response = (data) => ({ ok: true, json: async () => data });
  b.context.fetch = async (url, options = {}) => {
    if (url.endsWith('/items')) return response({});
    agendaReads++;
    if (agendaReads === 1) {
      const pending = new Promise((resolve) => (resolveOldAgenda = resolve));
      markAgendaStarted();
      return pending;
    }
    return response({
      trip: {
        id: 'stl',
        revision: 'rev-2',
        name: 'Paris trip',
        destination: 'Paris',
        starts_on: '2026-09-24',
        ends_on: '2026-09-24',
        timezone: 'UTC',
        status: 'planned',
        access_mode: 'owner',
      },
      items: [],
      warnings: [],
    });
  };

  const refresh = vm.runInContext('load({ quiet: true })', b.context);
  await agendaStarted;
  await vm.runInContext("api('/items', { method: 'POST', body: '{}' })", b.context);
  await vm.runInContext('load()', b.context);
  resolveOldAgenda(response({ trip: { id: 'stl', revision: 'rev-1' }, items: [], warnings: [] }));
  await refresh;
  await new Promise((resolve) => setTimeout(resolve, 0));

  assert.equal(agendaReads, 2);
  assert.equal(vm.runInContext('view.trip.revision', b.context), 'rev-2');
});

test('a quiet refresh does not rerender while the traveler interacts during the request', async () => {
  const b = browser('?trip=stl', '#stl-token');
  let resolveAgenda;
  let markApiStarted;
  const apiStarted = new Promise((resolve) => (markApiStarted = resolve));
  vm.runInContext(
    `loading = false;
    view = { trip: { id: 'stl', revision: 'rev-1' }, items: [] };
    queuedMutations = async () => [];
    var renderCount = 0;
    render = () => renderCount++;`,
    b.context,
  );
  b.context.api = () =>
    new Promise((resolve) => {
      resolveAgenda = resolve;
      markApiStarted();
    });

  const refresh = vm.runInContext('load({ quiet: true })', b.context);
  await apiStarted;
  b.events.pointerdown();
  resolveAgenda({ trip: { id: 'stl', revision: 'rev-2' }, items: [], warnings: [] });
  const result = await refresh;

  assert.equal(result, null);
  assert.equal(vm.runInContext('view.trip.revision', b.context), 'rev-1');
  assert.equal(vm.runInContext('renderCount', b.context), 0);
});

test('a queued follow-up refresh waits for the traveler to finish interacting', async () => {
  const b = browser('?trip=stl', '#stl-token');
  let resolveAgenda;
  let markRequestStarted;
  let requestCount = 0;
  const requestStarted = new Promise((resolve) => (markRequestStarted = resolve));
  vm.runInContext(
    `loading = false;
    view = { trip: { id: 'stl', revision: 'rev-1' }, items: [] };
    queuedMutations = async () => [];
    var selectedMemory = 'loved';
    var renderCount = 0;
    render = () => { selectedMemory = ''; renderCount++; };`,
    b.context,
  );
  b.context.api = () => {
    requestCount++;
    markRequestStarted();
    return new Promise((resolve) => (resolveAgenda = resolve));
  };

  const initialLoad = vm.runInContext('load({ quiet: true })', b.context);
  await requestStarted;
  await vm.runInContext('load()', b.context);
  b.events.pointerdown();
  resolveAgenda({ trip: { id: 'stl', revision: 'rev-2' }, items: [], warnings: [] });
  await initialLoad;
  await new Promise((resolve) => setTimeout(resolve, 0));

  assert.equal(requestCount, 1);
  assert.equal(vm.runInContext('view.trip.revision', b.context), 'rev-1');
  assert.equal(vm.runInContext('selectedMemory', b.context), 'loved');
  assert.equal(vm.runInContext('renderCount', b.context), 0);
});

test('a quiet refresh preserves an open post-trip choice while its snapshot saves', async () => {
  const b = browser('?trip=stl', '#stl-token');
  let finishSnapshot;
  let startSnapshot;
  const snapshotStarted = new Promise((resolve) => (startSnapshot = resolve));
  vm.runInContext(
    `loading = false;
    view = { trip: { id: 'stl', revision: 'rev-1' }, items: [] };
    liveWeather = { status: 'available' };
    weatherOptInRevision = 'rev-1';
    queuedMutations = async () => [];
    var selectedMemory = 'loved';
    render = () => { selectedMemory = ''; };
    renderLiveWeather = () => {};`,
    b.context,
  );
  b.context.api = async () => ({
    trip: { id: 'stl', revision: 'rev-2' },
    items: [],
    warnings: [],
  });
  b.context.writeSnapshot = () => {
    startSnapshot();
    return new Promise((resolve) => (finishSnapshot = resolve));
  };

  const refresh = vm.runInContext('load({ quiet: true })', b.context);
  await snapshotStarted;
  b.events.pointerdown();
  finishSnapshot();
  const result = await refresh;

  assert.equal(result, null);
  assert.equal(vm.runInContext('view.trip.revision', b.context), 'rev-1');
  assert.equal(vm.runInContext('selectedMemory', b.context), 'loved');
  assert.equal(vm.runInContext('weatherOptInRevision', b.context), 'rev-1');
});

test('a quiet refresh does not roll back a local edit made while its snapshot saves', async () => {
  const b = browser('?trip=stl', '#stl-token');
  let finishSnapshot;
  let startSnapshot;
  const snapshotStarted = new Promise((resolve) => (startSnapshot = resolve));
  vm.runInContext(
    `loading = false;
    view = { trip: { id: 'stl', revision: 'rev-1' }, items: [] };
    liveWeather = { status: 'available' };
    weatherOptInRevision = 'rev-1';
    queuedMutations = async () => [];
    renderLiveWeather = () => {};`,
    b.context,
  );
  b.context.api = async () => ({
    trip: { id: 'stl', revision: 'rev-2' },
    items: [],
    warnings: [],
  });
  b.context.writeSnapshot = () => {
    startSnapshot();
    return new Promise((resolve) => (finishSnapshot = resolve));
  };

  const refresh = vm.runInContext('load({ quiet: true })', b.context);
  await snapshotStarted;
  vm.runInContext("localMutationVersion++; view.items.push({ id: 'offline-added' })", b.context);
  finishSnapshot();
  const result = await refresh;

  assert.equal(result, null);
  assert.equal(vm.runInContext('view.trip.revision', b.context), 'rev-2');
  assert.equal(vm.runInContext('view.items[0].id', b.context), 'offline-added');
  assert.equal(vm.runInContext('weatherOptInRevision', b.context), null);
  assert.equal(vm.runInContext('liveWeather', b.context), null);
});

test('saved proposals overlapping the same sourced stop are treated as already saved', () => {
  const b = browser();
  const duplicate = vm.runInContext(
    `isSavedProposalDuplicate(
      { title: 'Hortus Botanicus', kind: 'activity', place_id: 'hortus' },
      { starts_local: '2026-09-25T09:00', ends_local: '2026-09-25T11:00' },
      [{ title: 'Hortus Botanicus', kind: 'activity', place_id: 'hortus',
        starts_local: '2026-09-25T10:00', ends_local: '2026-09-25T12:00', status: 'planned' }]
    )`,
    b.context,
  );
  assert.equal(duplicate, true);
});

test('shared itinerary fragments use a separate view-only authorization prefix', () => {
  const b = browser('?trip=shared', '#share:share-token');
  assert.equal(vm.runInContext('token', b.context), 'share-token');
  assert.equal(vm.runInContext('authorizationToken()', b.context), 'share:share-token');
  assert.equal(b.storage.get('vayca.itinerary:shared:shared'), 'share-token');
});

test('invitation fragments use a bearer token, persist per trip, and stay off the agenda', async () => {
  const b = browser('?trip=multi', '#invite:claim-token', {
    'vayca.itinerary:multi': 'owner-token',
    'vayca.itinerary:shared:multi': 'share-token',
  });
  for (const id of [
    'trip-hero',
    'invitation-panel',
    'invitation-message',
    'invitation-preview',
    'invitation-trip',
    'invitation-details',
    'invitation-access',
    'invitation-claims',
    'invitation-expires',
    'invitation-command',
    'workspace',
    'share-trip',
    'masthead-private',
  ])
    b.nodes[id] = { hidden: true, textContent: '', addEventListener() {} };
  const requests = [];
  b.context.fetch = async (url, options) => {
    requests.push({ url, options });
    return {
      ok: true,
      json: async () => ({
        preview: {
          trip_name: 'Vietnam + Thailand',
          destination: 'Vietnam · Thailand',
          days: 8,
          inviter_name: 'Neha',
        },
        access_mode: 'edit',
        max_claims: 100,
        expires_at: '2026-10-08T23:00:00+00:00',
      }),
    };
  };
  await vm.runInContext('loadInvitation()', b.context);
  assert.equal(vm.runInContext('token', b.context), '');
  assert.equal(b.storage.get('vayca.itinerary:invite:multi'), 'claim-token');
  assert.equal(b.storage.get('vayca.itinerary:multi'), undefined);
  assert.equal(b.storage.get('vayca.itinerary:shared:multi'), undefined);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, '/itinerary/api/invitation');
  assert.equal(requests[0].options.headers.Authorization, 'Bearer invite:claim-token');
  assert.doesNotMatch(requests[0].url, /\?/);
  assert.equal(b.nodes['trip-hero'].hidden, true);
  assert.equal(b.nodes['invitation-trip'].textContent, 'Vietnam + Thailand');
  assert.match(b.nodes['invitation-details'].textContent, /8 days/);
  assert.equal(b.nodes['invitation-access'].textContent, 'Edit plans');
  assert.equal(b.nodes['invitation-claims'].textContent, 'Up to 100 verified recipients');
  assert.equal(b.nodes['invitation-command'].textContent, 'accept trip claim-token');
});

test('invitation and share links survive refresh and explicit mode switches choose one credential', () => {
  const invitation = browser('?trip=multi', '', { 'vayca.itinerary:invite:multi': 'claim-token' });
  assert.equal(vm.runInContext('initialInviteToken', invitation.context), 'claim-token');
  assert.equal(vm.runInContext('token', invitation.context), '');
  assert.equal(vm.runInContext('sharedAccess', invitation.context), false);

  const owner = browser('?trip=multi', '#owner-token', {
    'vayca.itinerary:shared:multi': 'share-token',
    'vayca.itinerary:invite:multi': 'claim-token',
  });
  assert.equal(owner.storage.get('vayca.itinerary:shared:multi'), undefined);
  assert.equal(owner.storage.get('vayca.itinerary:invite:multi'), undefined);
  assert.equal(owner.storage.get('vayca.itinerary:multi'), 'owner-token');

  const shared = browser('?trip=multi', '#share:share-token', {
    'vayca.itinerary:multi': 'owner-token',
    'vayca.itinerary:invite:multi': 'claim-token',
  });
  assert.equal(shared.storage.get('vayca.itinerary:multi'), undefined);
  assert.equal(shared.storage.get('vayca.itinerary:invite:multi'), undefined);
  assert.equal(shared.storage.get('vayca.itinerary:shared:multi'), 'share-token');
});

test('share choices send recipient access and lifetime while link shares stay view-only', async () => {
  const b = browser('?trip=multi', '#owner-token');
  for (const id of [
    'share-audience-link',
    'share-audience-person',
    'share-audience-group',
    'share-recipient',
    'share-access-view',
    'share-access-edit',
    'share-lifetime',
    'create-share-link',
    'share-message',
    'share-url',
    'share-result',
    'share-list-message',
  ])
    b.nodes[id] = {
      hidden: true,
      textContent: '',
      value: '',
      checked: false,
      addEventListener() {},
    };
  b.nodes['share-audience-group'].checked = true;
  b.nodes['share-access-edit'].checked = true;
  b.nodes['share-lifetime'].value = '7776000';
  b.context.renderShareList = () => {};
  const calls = [];
  b.context.api = async (path, options) => {
    calls.push({ path, options });
    return path === '/share'
      ? { share_url: 'http://test/itinerary?trip=multi#invite:group-token', expires_at: null }
      : { shares: [] };
  };
  await vm.runInContext('createShare()', b.context);
  assert.deepEqual(JSON.parse(calls[0].options.body), {
    audience: 'group',
    recipient_user_id: null,
    access_mode: 'edit',
    allow_save: false,
    allow_copy: false,
    expires_in_seconds: 7776000,
  });
  b.nodes['share-audience-group'].checked = false;
  b.nodes['share-audience-link'].checked = true;
  await vm.runInContext('createShare()', b.context);
  assert.deepEqual(JSON.parse(calls[2].options.body), {
    audience: 'link',
    recipient_user_id: null,
    access_mode: 'view',
    allow_save: false,
    allow_copy: false,
    expires_in_seconds: 7776000,
  });
  b.nodes['share-audience-group'].checked = false;
  b.nodes['share-audience-person'].checked = true;
  b.nodes['share-recipient'].value = 'friend-user-id';
  await vm.runInContext('createShare()', b.context);
  assert.deepEqual(JSON.parse(calls[4].options.body), {
    audience: 'person',
    recipient_user_id: 'friend-user-id',
    access_mode: 'edit',
    allow_save: false,
    allow_copy: false,
    expires_in_seconds: 7776000,
  });
});

test('preserve and reset replace the private fragment and send the rotation flag', async () => {
  const b = browser('?trip=multi', '#owner-token');
  for (const id of [
    'preserve-private-link',
    'reset-private-links',
    'preserve-message',
    'private-url',
    'share-list-message',
  ])
    b.nodes[id] = { hidden: true, textContent: '', value: '', addEventListener() {} };
  b.context.renderShareList = () => {};
  b.context.load = async () => {};
  const calls = [];
  b.context.api = async (path, options) => {
    calls.push({ path, options });
    if (path === '/preserve')
      return {
        url:
          calls.length === 1
            ? 'http://test/itinerary?trip=multi#preserved-token'
            : 'http://test/itinerary?trip=multi#rotated-token',
      };
    return { shares: [] };
  };
  await vm.runInContext('preservePrivateLink(false)', b.context);
  assert.deepEqual(JSON.parse(calls[0].options.body), { rotate: false });
  assert.equal(vm.runInContext('token', b.context), 'preserved-token');
  assert.equal(b.storage.get('vayca.itinerary:multi'), 'preserved-token');
  await vm.runInContext('preservePrivateLink(true)', b.context);
  assert.deepEqual(JSON.parse(calls[2].options.body), { rotate: true });
  assert.equal(vm.runInContext('token', b.context), 'rotated-token');
  assert.equal(b.context.replacedUrl, '/itinerary?trip=multi');
});

test('scheduled duplicate places are grouped without dropping individual plans', () => {
  const b = browser();
  const groups = JSON.parse(
    vm.runInContext(
      `JSON.stringify(displayPlaceGroups([
        { place_id: 'place-1', location: 'Gallery', starts_local: '2026-10-01T10:00', kind: 'activity', status: 'planned' },
        { place_id: 'place-1', location: 'Gallery', starts_local: '2026-10-01T12:00', kind: 'activity', status: 'planned' },
        { location: '  Cafe  ', starts_local: '2026-10-01T14:00', kind: 'dining', status: 'planned' },
        { location: 'Cafe', starts_local: '2026-10-01T15:00', kind: 'activity', status: 'planned' },
        { kind: 'flight', location: 'Gallery', starts_local: '2026-10-01T18:00', status: 'imported' }
      ]))`,
      b.context,
    ),
  );
  assert.deepEqual(
    groups.map(({ key, count }) => ({ key, count })),
    [
      { key: 'location:gallery', count: 2 },
      { key: 'location:gallery', count: 2 },
      { key: 'location:cafe', count: 2 },
      { key: 'location:cafe', count: 2 },
      { key: null, count: 0 },
    ],
  );
});

test('stale proposed cards do not repeat a saved stop at the same time and place', () => {
  const b = browser();
  b.context.savedStop = {
    title: 'Rijksmuseum',
    location: 'Museumstraat 1, 1071 XX Amsterdam, Netherlands',
    starts_local: '2030-06-18T09:00',
    status: 'planned',
  };
  b.context.proposedStop = {
    title: ' Rijksmuseum ',
    location: 'Museumstraat 1, 1071 XX Amsterdam, Netherlands',
  };
  b.context.schedule = { starts_local: '2030-06-18T09:00' };
  assert.equal(
    vm.runInContext('isSavedProposalDuplicate(proposedStop, schedule, [savedStop])', b.context),
    true,
  );
  b.context.schedule = { starts_local: '2030-06-18T10:00' };
  assert.equal(
    vm.runInContext('isSavedProposalDuplicate(proposedStop, schedule, [savedStop])', b.context),
    false,
  );
  b.context.schedule = { starts_local: '2030-06-18T09:00' };
  b.context.proposedStop.location = 'Nieuwezijds Voorburgwal 1, Amsterdam, Netherlands';
  assert.equal(
    vm.runInContext('isSavedProposalDuplicate(proposedStop, schedule, [savedStop])', b.context),
    false,
  );
});

test('day chapter numbers count calendar days from trip start across years and DST', () => {
  const b = browser();
  b.context.document.createElement = (tag) => ({
    tag,
    children: [],
    append(...children) {
      this.children.push(...children);
    },
    setAttribute() {},
    addEventListener() {},
  });
  for (const [start, day, label] of [
    ['2026-10-01', '2026-10-02', 'DAY 02'],
    ['2026-12-31', '2027-01-02', 'DAY 03'],
    ['2026-03-07', '2026-03-09', 'DAY 03'],
  ]) {
    vm.runInContext(`view = {trip: {starts_on: '${start}'}}`, b.context);
    const header = vm.runInContext(`dayHeader('${day}', '1 saved')`, b.context);
    assert.equal(header.children[0].textContent, label);
    assert.equal(header.children[2].children[0].dateTime, day);
  }
});

test('day headers expose the planner cluster reason', () => {
  const b = browser();
  b.context.document.createElement = (tag) => ({
    tag,
    children: [],
    append(...children) {
      this.children.push(...children);
    },
    setAttribute() {},
  });
  vm.runInContext("view = {trip: {starts_on: '2026-10-01'}}", b.context);
  const header = vm.runInContext(
    "dayHeader('2026-10-01', '2 saved · 3 proposed', {destination: 'London', cluster_label: 'Near Louvre Museum', cluster_reason: 'walkability'})",
    b.context,
  );
  assert.equal(header.children[1].children[1].textContent, ' · London');
  assert.equal(header.children[3].textContent, 'Near Louvre Museum · walkable cluster');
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

test('accepting a suggestion preserves local schedule, duration, provenance and idea fallback', () => {
  const b = browser();
  b.context.suggestion = {
    title: 'Museum',
    kind: 'activity',
    location: 'Paris',
    reason: 'Art',
    source_url: 'https://example.com/museum',
  };
  b.context.schedule = {
    starts_local: '2026-10-01T09:00',
    ends_local: '2026-10-01T11:00',
    visit_minutes: 120,
    travel_minutes: 18,
    travel_mode: 'walking',
    travel_source: 'estimated_walking',
  };
  const plan = vm.runInContext(
    "recommendationPlan(suggestion, '2026-10-01', schedule, 'Europe/Paris')",
    b.context,
  );
  assert.equal(plan.status, 'planned');
  assert.equal(plan.starts_local, '2026-10-01T09:00');
  assert.equal(plan.duration_minutes, 120);
  assert.equal(plan.travel_minutes, 18);
  assert.equal(plan.travel_mode, 'walking');
  assert.equal(plan.travel_source, 'estimated_walking');
  assert.equal(plan.timezone, 'Europe/Paris');
  assert.match(plan.note, /confirm hours and travel/);
  assert.match(plan.note, /https:\/\/example.com\/museum/);
  const idea = vm.runInContext(
    "recommendationPlan(suggestion, null, null, 'Europe/Paris')",
    b.context,
  );
  assert.equal(idea.status, 'idea');
  assert.equal(idea.starts_local, null);
  assert.equal(idea.duration_minutes, null);
  assert.equal(idea.place_id, null);
  assert.equal(idea.latitude, null);
  const mapped = vm.runInContext(
    "recommendationPlan({ ...suggestion, place_id: 'ChIJmuseum123', latitude: 48.8584, longitude: 2.2945 }, null, null, 'Europe/Paris')",
    b.context,
  );
  assert.deepEqual(
    [mapped.place_id, mapped.latitude, mapped.longitude],
    ['ChIJmuseum123', 48.8584, 2.2945],
  );
  b.context.canonicalSuggestion = {
    ...b.context.suggestion,
    place_id: 'ChIJmuseum123',
    canonical_place_id: '6f43d483-a2a6-455f-90f2-0a2f7d987392',
    provenance: {
      provider: 'google_places',
      provider_id: 'ChIJmuseum123',
      recommendation_request_id: 'a2f4cd13-6fb9-4b72-9d43-5f64c66374c1',
    },
  };
  const canonicalPlan = vm.runInContext(
    "recommendationPlan(canonicalSuggestion, null, null, 'Europe/Paris')",
    b.context,
  );
  assert.equal(canonicalPlan.provenance.canonical_place_id, '6f43d483-a2a6-455f-90f2-0a2f7d987392');
  assert.equal(canonicalPlan.provenance.provider_id, 'ChIJmuseum123');
  assert.equal(
    canonicalPlan.provenance.recommendation_request_id,
    'a2f4cd13-6fb9-4b72-9d43-5f64c66374c1',
  );
  const coordinateFallback = vm.runInContext(
    "recommendationPlan({ ...suggestion, location: 'See Google Maps', latitude: 48.8584, longitude: 2.2945 }, null, null, 'Europe/Paris')",
    b.context,
  );
  assert.equal(coordinateFallback.location, '48.8584,2.2945');
});

test('Google embeds use scoped locations, preserve route order and exclude private fields', () => {
  const b = browser();
  b.context.stops = [
    {
      kind: 'activity',
      google_place_id: 'places/ChIJmuseum123',
      place_id: 'provider-museum-id',
      location: 'Museum, Paris',
      title: 'Private companion',
      note: 'Secret note',
    },
    { kind: 'dining', location: 'Cafe & Bar, Paris' },
    { kind: 'activity', location: 'Garden, Paris' },
    { kind: 'flight', location: 'SEA → CDG' },
    { kind: 'activity', status: 'cancelled', location: 'Cancelled place' },
  ];
  const result = vm.runInContext(
    "embedUrl(stops, 'Paris', 'embed-only-key', 'walking')",
    b.context,
  );
  const url = new URL(result);
  assert.equal(url.origin, 'https://www.google.com');
  assert.equal(url.pathname, '/maps/embed/v1/directions');
  assert.equal(url.searchParams.get('origin'), 'place_id:ChIJmuseum123');
  assert.equal(url.searchParams.get('waypoints'), 'Cafe & Bar, Paris, Paris');
  assert.equal(url.searchParams.get('destination'), 'Garden, Paris, Paris');
  assert.equal(url.searchParams.get('mode'), 'walking');
  assert.ok(!result.includes('Private') && !result.includes('Secret') && !result.includes('SEA'));
  assert.equal(vm.runInContext("embedUrl(stops, 'Paris', null)", b.context), null);
  const transitUrl = new URL(
    vm.runInContext("embedUrl(stops, 'Paris', 'key', 'transit')", b.context),
  );
  assert.equal(transitUrl.pathname, '/maps/embed/v1/directions');
  assert.equal(transitUrl.searchParams.get('mode'), 'walking');
  assert.equal(transitUrl.searchParams.get('waypoints'), 'Cafe & Bar, Paris, Paris');
  assert.equal(
    new URL(
      vm.runInContext("embedUrl(stops.slice(0, 2), 'Paris', 'key', 'transit')", b.context),
    ).searchParams.get('mode'),
    'transit',
  );
  assert.equal(
    new URL(vm.runInContext("embedUrl(stops.slice(0, 1), 'Paris', 'key')", b.context)).pathname,
    '/maps/embed/v1/place',
  );
  assert.equal(vm.runInContext("dayText('2026-10-01', {weekday:'long'})", b.context), 'Thursday');
  assert.equal(vm.runInContext("dayText('2026-10-03', {weekday:'long'})", b.context), 'Saturday');
});

test('Google embeds fall back from provider IDs to coordinates and then addresses', () => {
  const b = browser();
  b.context.coordinateStops = [
    { kind: 'activity', place_id: 'fsq-cafe', latitude: '48.8584', longitude: '2.2945' },
    { kind: 'dining', place_id: 'internal-cafe', location: 'Cafe, Paris' },
    {
      kind: 'activity',
      place_id: 'bad-place-id',
      latitude: 91,
      longitude: 181,
      location: 'Louvre, Paris',
    },
    {
      kind: 'activity',
      place_id: 'empty-coordinates',
      latitude: '',
      longitude: null,
      location: 'Opera, Paris',
    },
  ];
  assert.deepEqual(
    Array.from(vm.runInContext("mapLocations(coordinateStops, 'Paris')", b.context)),
    ['48.8584,2.2945', 'Cafe, Paris, Paris', 'Louvre, Paris, Paris', 'Opera, Paris, Paris'],
  );
});

test('day maps list every mapped stop without exposing private notes or titles', () => {
  const b = browser();
  const node = (tag) => ({
    tag,
    children: [],
    textContent: '',
    append(...children) {
      this.children.push(...children);
    },
    setAttribute() {},
  });
  b.context.document.createElement = node;
  vm.runInContext("view = { trip: { destination: 'Paris' }, maps_embed_key: null }", b.context);
  b.context.listStops = [
    {
      kind: 'dining',
      location: 'See Google Maps',
      latitude: 48.8584,
      longitude: 2.2945,
      title: 'Private dinner',
    },
    {
      kind: 'activity',
      location: 'Museum, Paris',
      title: 'Private companion',
      note: 'Secret note',
    },
    { kind: 'activity', location: 'museum, paris', title: 'Another source card' },
    { kind: 'flight', location: 'SEA → CDG', title: 'Flight' },
  ];
  const figure = vm.runInContext('dayMap(listStops)', b.context);
  const caption = figure.children[0];
  const stopList = caption.children.find((child) => child.tag === 'ol');
  assert.deepEqual(
    stopList.children.map((child) => child.textContent),
    ['48.8584,2.2945', 'Museum, Paris'],
  );
  const link = caption.children.find((child) => child.tag === 'a');
  assert.equal(new URL(link.href).searchParams.get('query'), '48.8584,2.2945');
  assert.doesNotMatch(JSON.stringify(figure), /Private|Secret|SEA/);
});

test('visited map layer uses only owner-recorded visited stops', () => {
  const b = browser();
  const node = (tag, dataset = {}) => ({
    tag,
    dataset,
    children: [],
    classList: { add() {} },
    textContent: '',
    append(...children) {
      this.children.push(...children);
    },
    replaceChildren(...children) {
      this.children = children;
    },
    setAttribute(name, value) {
      this[name] = value;
    },
    addEventListener() {},
    querySelector: () => null,
    querySelectorAll: () => [],
  });
  const visitedButton = node('button', { mapFilter: 'visited' });
  const planButton = node('button', { mapFilter: 'plan' });
  b.nodes['map-filters'] = {
    querySelector: (selector) => (selector.includes('visited') ? visitedButton : null),
    querySelectorAll: () => [planButton, visitedButton],
  };
  b.nodes['map-day'] = {
    value: '2026-10-01',
    replaceChildren(...options) {
      this.children = options;
    },
  };
  b.nodes['map-content'] = node('div');
  b.nodes['map-title'] = node('h2');
  b.nodes['map-summary'] = node('p');
  b.nodes['map-message'] = node('p');
  b.context.document.createElement = node;
  b.context.Option = function (text, value) {
    this.textContent = text;
    this.value = value;
  };
  vm.runInContext(
    `view = {
      maps_embed_key: null,
      trip: {
        destination: 'Paris', starts_on: '2026-10-01', ends_on: '2026-10-01',
        timezone: 'UTC', memory_captured: true,
        memory_summary: [
          { item_id: 'visited', action: 'visited' },
          { item_id: 'loved', action: 'loved' },
          { item_id: 'visited-again', action: 'visited' }
        ]
      },
      items: [
        { id: 'visited', kind: 'activity', status: 'planned', title: 'Louvre',
          location: 'Louvre, Paris', starts_local: '2026-10-01T10:00' },
        { id: 'loved', kind: 'dining', status: 'planned', title: 'Cafe',
          location: 'Cafe, Paris', starts_local: '2026-10-01T12:00' },
        { id: 'visited-again', kind: 'activity', status: 'planned', title: 'Notre-Dame',
          location: 'Notre-Dame, Paris', starts_local: '2026-10-01T14:00',
          travel_minutes: 16, travel_mode: 'walking' }
      ]
    };
    mapFilter = 'visited';
    renderMap();`,
    b.context,
  );

  assert.equal(visitedButton.hidden, false);
  assert.equal(b.nodes['map-title'].textContent, 'Visited stops');
  const sheet = b.nodes['map-content'].children[1];
  const route = sheet.children.find((child) => child.tag === 'ol');
  assert.equal(route.children.length, 2);
  assert.equal(route.children[0].children[2].children[0].textContent, 'Louvre');
  assert.equal(route.children[1].children[2].children.length, 2);
  assert.equal(
    sheet.children[0].textContent,
    '2 stops · saved travel estimates are hidden for filtered routes',
  );
  assert.equal(b.nodes['map-summary'].textContent, '2 stops you marked visited on this day.');
});

test('post-trip photo remains behind the owner-selected reveal button', () => {
  const b = browser();
  let photoRequests = 0;
  const node = (tag = 'div') => ({
    tag,
    hidden: true,
    disabled: false,
    textContent: '',
    dataset: {},
    children: [],
    append(...children) {
      this.children.push(...children);
    },
    replaceChildren(...children) {
      this.children = children;
    },
    removeAttribute(name) {
      delete this[name];
    },
    setAttribute(name, value) {
      this[name] = value;
    },
    addEventListener() {},
    classList: { add() {} },
  });
  b.context.document.createElement = node;
  for (const id of [
    'post-trip-memory',
    'memory-photo-image',
    'show-memory-photo',
    'memory-photo-status',
    'post-trip-memory-photo',
    'post-trip-memory-story-title',
    'post-trip-memory-story-dates',
    'post-trip-memory-intro',
    'post-trip-memory-form',
    'post-trip-memory-recap',
    'post-trip-memory-route',
    'post-trip-memory-route-title',
    'post-trip-memory-map',
  ])
    b.nodes[id] = node();
  b.context.fetch = async () => {
    photoRequests++;
    return { ok: false };
  };
  vm.runInContext(
    `view = {
      trip: {
        id: 'completed-trip', access_mode: 'owner', status: 'completed',
        memory_captured: true, memory_photo_available: true, memory_summary: [],
        name: 'A slow weekend', destination: 'Paris',
        starts_on: '2026-09-10', ends_on: '2026-09-12'
      },
      items: []
    };
    renderPostTripMemory();`,
    b.context,
  );

  assert.equal(photoRequests, 0);
  assert.equal(b.nodes['show-memory-photo'].hidden, false);
  assert.equal(b.nodes['show-memory-photo'].disabled, false);
  assert.equal(b.nodes['memory-photo-image'].hidden, true);
});

test('day approval uses one atomic endpoint and retries with the same idempotency ID', async () => {
  const b = browser();
  const calls = [];
  let fail = true;
  b.context.fetch = async (url, request) => {
    const body = JSON.parse(request.body);
    calls.push({ url, body });
    if (body.request_id === '00000000-0000-0000-0000-000000000002' && fail) {
      fail = false;
      return { ok: false, status: 503, json: async () => ({ detail: 'Try again' }) };
    }
    return { ok: true, json: async () => ({ status: 'approved' }) };
  };
  b.context.draft = { draft_id: 'draft-1', version: 4 };
  const approvalId = '00000000-0000-0000-0000-000000000002';
  b.context.approvalId = approvalId;
  await assert.rejects(
    vm.runInContext("saveDay(draft, '2026-09-11', approvalId)", b.context),
    /Try again/,
  );
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/itinerary/api/drafts/draft-1/days/2026-09-11/approve');
  assert.deepEqual(calls[0].body, { draft_version: 4, request_id: approvalId });
  await vm.runInContext("saveDay(draft, '2026-09-11', approvalId)", b.context);
  assert.equal(calls.length, 2);
  assert.deepEqual(calls[1].body, calls[0].body);
});

test('online mutations carry the current trip, actor, access and mode binding', async () => {
  const b = browser('?trip=trip-1');
  vm.runInContext(
    "view = { trip: { id: 'trip-1', actor_user_id: 'actor-1', access_id: 'access-1', access_mode: 'edit', revision: '2026-09-11T10:00:00+00:00' } }",
    b.context,
  );
  let requestBody;
  b.context.fetch = async (_url, request) => {
    requestBody = JSON.parse(request.body);
    return { ok: true, json: async () => ({ ok: true }) };
  };
  await vm.runInContext(
    "api('/reorder', { method: 'POST', body: JSON.stringify({ day: '2026-09-11', item_ids: ['a'], expected_revision: view.trip.revision, request_id: '00000000-0000-0000-0000-000000000003' }) })",
    b.context,
  );
  assert.deepEqual(
    {
      trip_id: requestBody.trip_id,
      actor_user_id: requestBody.actor_user_id,
      access_id: requestBody.access_id,
      access_mode: requestBody.access_mode,
    },
    {
      trip_id: 'trip-1',
      actor_user_id: 'actor-1',
      access_id: 'access-1',
      access_mode: 'edit',
    },
  );
});

test('reorder helper moves a stop before or after another stop without losing the rest', () => {
  const b = browser();
  b.context.orderItems = [{ id: 'a' }, { id: 'b' }, { id: 'c' }];
  assert.deepEqual(
    Array.from(vm.runInContext("reorderItems(orderItems, 'c', 'a', true)", b.context)).map(
      (item) => item.id,
    ),
    ['c', 'a', 'b'],
  );
  assert.deepEqual(
    Array.from(vm.runInContext("reorderItems(orderItems, 'a', 'c', false)", b.context)).map(
      (item) => item.id,
    ),
    ['b', 'c', 'a'],
  );
});

test('friend visit counts label the matching route stops', () => {
  const b = browser();
  assert.equal(vm.runInContext('friendVisitLabel(1)', b.context), '♥ Shared by a friend');
  assert.equal(vm.runInContext('friendVisitLabel(3)', b.context), '♥ 3 friends went here');
  assert.equal(vm.runInContext('friendVisitLabel(0)', b.context), '');
});

test('numbered map stop opens its itinerary day and friend count stays a badge', () => {
  const b = browser();
  const makeNode = (tag, textContent = '', className = '') => ({
    tag,
    textContent: textContent || '',
    className,
    dataset: {},
    children: [],
    listeners: {},
    append(...children) {
      this.children.push(...children);
    },
    replaceChildren(...children) {
      this.children = children;
    },
    setAttribute(name, value) {
      this[name] = value;
    },
    addEventListener(name, listener) {
      this.listeners[name] = listener;
    },
    classList: { add() {} },
  });
  b.context.document.createElement = makeNode;
  b.context.syncMapDays = () => {};
  b.context.stopLocation = () => true;
  b.context.mapLocations = () => ['Louvre, Paris'];
  b.context.dayMap = () => null;
  const stop = {
    dataset: { itemId: 'stop-1' },
    querySelector: () => ({
      focus() {
        stop.focused = true;
      },
    }),
    scrollIntoView() {
      this.scrolled = true;
    },
  };
  b.nodes.day = { value: '' };
  b.nodes['day-tabs'] = { replaceChildren() {}, setAttribute() {} };
  b.nodes.timeline = { querySelectorAll: () => [stop] };
  b.context.renderDayTabs = () => {};
  b.context.render = () => {};
  b.context.setSection = (section) => {
    b.context.openedSection = section;
  };
  const friendsFilter = makeNode('button');
  friendsFilter.dataset.mapFilter = 'friends';
  b.nodes['map-filters'] = {
    querySelector: () => friendsFilter,
    querySelectorAll: () => [friendsFilter],
  };
  b.nodes['map-day'] = { value: '2026-10-03', replaceChildren() {} };
  b.nodes['map-content'] = makeNode('div');
  b.nodes['map-title'] = makeNode('h2');
  b.nodes['map-summary'] = makeNode('p');
  b.nodes['map-message'] = makeNode('p');
  b.context.view = {
    maps_embed_key: null,
    trip: {
      destination: 'Paris',
      actor_user_id: 'owner-1',
      memory_captured: false,
      starts_on: '2026-10-03',
      ends_on: '2026-10-03',
      timezone: 'Europe/Paris',
    },
    items: [
      {
        id: 'stop-1',
        status: 'planned',
        title: 'Louvre',
        location: 'Louvre, Paris',
        starts_local: '2026-10-03T10:00',
        friend_visit_count: 2,
      },
    ],
  };
  vm.runInContext(`view = ${JSON.stringify(b.context.view)}`, b.context);
  vm.runInContext("mapFilter = 'friends'; renderMap()", b.context);
  const sheet = b.nodes['map-content'].children.find(
    (child) => child.className === 'map-route-sheet',
  );
  const route = sheet.children.find((child) => child.className === 'map-route');
  const [numberButton, , detail] = route.children[0].children;
  const friendBadge = detail.children.find((child) => child.className === 'friend-visit-label');
  assert.equal(numberButton.tag, 'button');
  assert.equal(friendBadge.tag, 'span');
  numberButton.listeners.click();
  assert.equal(b.nodes.day.value, '2026-10-03');
  assert.equal(b.context.openedSection, 'plan');
  assert.equal(stop.open, true);
  assert.equal(stop.focused, true);
  assert.equal(stop.scrolled, true);
});

test('saved map idea opens and focuses its matching saved card', () => {
  const b = browser();
  const makeNode = (tag, textContent = '', className = '') => ({
    tag,
    textContent: textContent || '',
    className,
    dataset: {},
    children: [],
    append(...children) {
      this.children.push(...children);
    },
    replaceChildren(...children) {
      this.children = children;
    },
    focus() {
      this.focused = true;
    },
    scrollIntoView() {
      this.scrolled = true;
    },
  });
  b.context.document.createElement = makeNode;
  b.nodes['saved-ideas'] = makeNode('div');
  b.context.view = {
    items: [
      { id: 'idea-1', status: 'idea', title: 'Canal Saint-Martin stroll', location: 'Paris' },
    ],
  };
  vm.runInContext(`view = ${JSON.stringify(b.context.view)}; renderSavedIdeas()`, b.context);
  b.context.setSection = (section) => {
    b.context.openedSection = section;
  };
  vm.runInContext('openMapStop(view.items[0])', b.context);
  const [card] = b.nodes['saved-ideas'].children;
  assert.equal(card.dataset.itemId, 'idea-1');
  assert.equal(b.context.openedSection, 'saved');
  assert.equal(card.focused, true);
  assert.equal(card.scrolled, true);
});

test('one-tap trip preservation posts an empty private memory with the current revision', async () => {
  const b = browser('?trip=trip-1');
  vm.runInContext(
    "view = { trip: { id: 'trip-1', actor_user_id: 'owner-1', access_id: null, access_mode: 'owner', revision: 'rev-7' } }; load = async () => {}",
    b.context,
  );
  let request;
  b.context.fetch = async (url, options) => {
    request = { url, body: JSON.parse(options.body) };
    return { ok: true, json: async () => ({ shared_items: 0 }) };
  };
  const button = { id: 'preserve-trip-memory', disabled: false };
  const formButton = { id: 'save-trip-memories', disabled: false };
  b.nodes['preserve-trip-memory'] = button;
  b.nodes['save-trip-memories'] = formButton;
  b.context.preserveButton = button;
  await vm.runInContext("saveTripMemories(preserveButton, [], 'skip', false)", b.context);
  assert.equal(request.url, '/itinerary/api/trip/memories');
  assert.deepEqual(request.body, {
    expected_revision: 'rev-7',
    items: [],
    pace_decision: 'skip',
    share_with_friends: false,
  });
  assert.equal(button.disabled, true);
  assert.equal(formButton.disabled, true);
  assert.equal(
    b.nodes['post-trip-memory-message'].textContent,
    'Completed trip preserved privately. No place feedback was added.',
  );
  assert.equal(
    b.nodes.message.textContent,
    'Completed trip preserved privately. No place feedback was added.',
  );
});

test('trip memory save choices cannot race and discard selected feedback', async () => {
  const b = browser('?trip=trip-1');
  vm.runInContext(
    "view = { trip: { id: 'trip-1', actor_user_id: 'owner-1', access_id: null, access_mode: 'owner', revision: 'rev-7' } }; load = async () => {}",
    b.context,
  );
  let finishFetch;
  let requests = 0;
  b.context.fetch = () => {
    requests++;
    return new Promise((resolve) => {
      finishFetch = resolve;
    });
  };
  const preserveButton = { id: 'preserve-trip-memory', disabled: false };
  const formButton = { id: 'save-trip-memories', disabled: false };
  b.nodes['preserve-trip-memory'] = preserveButton;
  b.nodes['save-trip-memories'] = formButton;
  b.context.preserveButton = preserveButton;
  b.context.formButton = formButton;
  const preserve = vm.runInContext(
    "saveTripMemories(preserveButton, [], 'skip', false)",
    b.context,
  );
  assert.equal(preserveButton.disabled, true);
  assert.equal(formButton.disabled, true);
  await vm.runInContext(
    "saveTripMemories(formButton, [{ item_id: 'stop-1', action: 'visited' }], 'balanced', true)",
    b.context,
  );
  assert.equal(requests, 1);
  finishFetch({ ok: true, json: async () => ({ shared_items: 0 }) });
  await preserve;
  assert.equal(requests, 1);
});

test('completed trip story keeps itinerary stops and overlays recorded memories', () => {
  const b = browser();
  b.context.storyItems = [
    {
      id: 'later',
      title: 'Later stop',
      location: 'Original location',
      status: 'planned',
      starts_local: '2026-09-10T13:00',
      plan_order: 2,
    },
    {
      id: 'first',
      title: 'First stop',
      status: 'planned',
      starts_local: '2026-09-10T09:00',
      plan_order: 1,
    },
    { id: 'idea', title: 'Saved idea', status: 'idea', starts_local: '2026-09-10T10:00' },
    {
      id: 'cancelled',
      title: 'Cancelled stop',
      status: 'cancelled',
      starts_local: '2026-09-10T11:00',
    },
    { id: 'flight', title: 'Flight', kind: 'flight', starts_local: '2026-09-10T07:00' },
  ];
  b.context.savedStoryMemories = [
    {
      item_id: 'later',
      title: 'Canonical later stop',
      location: 'Canonical location',
      action: 'loved',
    },
  ];
  const story = vm.runInContext(
    'postTripStoryStops(storyItems, savedStoryMemories, true)',
    b.context,
  );
  assert.deepEqual(
    Array.from(story, (stop) => [stop.item_id, stop.title, stop.action]),
    [
      ['flight', 'Flight', 'flight'],
      ['first', 'First stop', 'unmarked'],
      ['later', 'Later stop', 'loved'],
    ],
  );
  assert.equal(story[2].location, 'Original location');
});
