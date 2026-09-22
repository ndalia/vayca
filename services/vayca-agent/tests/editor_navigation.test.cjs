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

test('personalized context renders safe preference and social copy', () => {
  const b = browser();
  const node = (tag = 'div') => ({
    tag,
    children: [],
    className: '',
    hidden: true,
    textContent: '',
    append(...children) {
      this.children.push(...children);
    },
    replaceChildren(...children) {
      this.children = children;
    },
  });
  const text = (value) =>
    [value.textContent, ...(value.children || []).map(text)].filter(Boolean).join(' ');
  b.context.document.createElement = node;
  b.nodes['traveler-context'] = node();
  b.nodes['traveler-context-items'] = node();
  vm.runInContext(
    `view = { personalization: {
      preferences: [{ kind: 'pace', text: 'relaxed mornings' }],
      social: [{ type: 'recommendation', place_id: 'private-place-id',
        category: 'dining', recommended_by: 'Maya' }]
    }}; renderTravelerContext()`,
    b.context,
  );
  const rendered = text(b.nodes['traveler-context-items']);
  assert.equal(b.nodes['traveler-context'].hidden, false);
  assert.match(rendered, /relaxed mornings/);
  assert.match(rendered, /Maya recommended a dining stop/);
  assert.doesNotMatch(rendered, /private-place-id/);
});

test('timeline social copy is matched by place without exposing the place id', () => {
  const b = browser();
  assert.equal(
    vm.runInContext(
      `itemSocialCopy(
        { place_id: 'place-koffee' },
        { social: [{ type: 'recommendation', place_id: 'place-koffee', recommended_by: 'Maya' }] }
      )`,
      b.context,
    ),
    'Maya recommended this',
  );
  assert.equal(
    vm.runInContext(
      `itemSocialCopy(
        { place_id: 'place-other' },
        { social: [{ type: 'recommendation', place_id: 'place-koffee', recommended_by: 'Maya' }] }
      )`,
      b.context,
    ),
    null,
  );
});

test('private trip cover uses an owned source photo while shared views stay photo-free', async () => {
  const owner = browser('?trip=trip-a', '#owner-token');
  owner.nodes['trip-cover'] = { hidden: true };
  owner.nodes['trip-cover-image'] = {
    removeAttribute() {},
    addEventListener() {},
    src: '',
    alt: '',
  };
  owner.nodes['trip-cover-caption'] = { textContent: '' };
  owner.context.URL.createObjectURL = () => 'blob:trip-cover';
  owner.context.URL.revokeObjectURL = () => {};
  owner.context.fetch = async (url, options) => {
    owner.context.coverRequest = { url, options };
    return {
      ok: true,
      headers: { get: () => 'image/jpeg' },
      blob: async () => new Blob(['cover']),
    };
  };
  await vm.runInContext(
    `(async () => {
      view = { items: [
        { id: 'cancelled', title: 'Old photo', status: 'cancelled', photo_available: true },
        { id: 'item-a', title: 'Koffee Mameya', status: 'planned', photo_available: true }
      ] };
      await appendPrivateTripCover();
    })()`,
    owner.context,
  );
  assert.equal(owner.context.coverRequest.url, '/itinerary/api/items/item-a/photo');
  assert.equal(owner.context.coverRequest.options.headers.Authorization, 'Bearer owner-token');
  assert.equal(owner.nodes['trip-cover'].hidden, false);
  assert.equal(owner.nodes['trip-cover-image'].src, 'blob:trip-cover');
  assert.equal(owner.nodes['trip-cover-caption'].textContent, 'Source photo · Koffee Mameya');

  const shared = browser('?trip=trip-a', '#share:shared-token');
  shared.nodes['trip-cover'] = { hidden: true };
  shared.nodes['trip-cover-image'] = { removeAttribute() {} };
  shared.nodes['trip-cover-caption'] = { textContent: '' };
  shared.context.fetch = async () => {
    throw new Error('shared view requested private photo');
  };
  await vm.runInContext(
    `(async () => {
      view = { items: [{ id: 'item-a', title: 'Koffee Mameya', status: 'planned', photo_available: true }] };
      await appendPrivateTripCover();
    })()`,
    shared.context,
  );
  assert.equal(shared.nodes['trip-cover'].hidden, true);
});

test('private item photos load after the day section is attached', () => {
  const sectionStart = source.indexOf("const section = element('section'");
  const itemLoop = source.indexOf('items.forEach((item, index) => {', sectionStart);
  const sectionAttach = source.indexOf('timeline.append(section);', sectionStart);
  assert.ok(sectionAttach >= 0 && sectionAttach < itemLoop);
});

test('quick replan prompts fill the existing change request without submitting it', () => {
  const b = browser();
  const input = {
    value: '',
    focus() {
      this.focused = true;
    },
    setSelectionRange(start, end) {
      this.selection = [start, end];
    },
  };
  b.nodes['replan-text'] = input;
  vm.runInContext(`setReplanPrompt("We're tired")`, b.context);
  assert.equal(input.value, "We're tired");
  assert.equal(input.focused, true);
  assert.deepEqual(input.selection, [11, 11]);
});

test('today summary follows the trip timezone and ignores cancelled plans', () => {
  const b = browser();
  const summary = JSON.parse(
    vm.runInContext(
      `JSON.stringify(todaySummary(
        { timezone: 'Asia/Tokyo', starts_on: '2026-10-08', ends_on: '2026-10-15' },
        [
          { kind: 'activity', status: 'planned', starts_local: '2026-10-08T10:30',
            location: 'Shibuya', title: 'Shibuya' , travel_minutes: 12 },
          { kind: 'dining', status: 'booked', starts_local: '2026-10-08T19:30',
            location: 'Ebisu', title: 'Dinner', travel_minutes: 9 },
          { kind: 'activity', status: 'cancelled', starts_local: '2026-10-08T14:00',
            location: 'Skipped', title: 'Skipped', travel_minutes: 99 }
        ],
        new Date('2026-10-07T15:00:00Z')
      ))`,
      b.context,
    ),
  );
  assert.deepEqual(summary, {
    date: '2026-10-08',
    stops: 2,
    flights: 0,
    transitMinutes: 21,
    fixed: 1,
    from: 'Shibuya',
    to: 'Ebisu',
  });
});

test('live flight copy ignores stale evidence and keeps only safe logistics', () => {
  const b = browser();
  assert.equal(
    vm.runInContext(
      `liveFlightText({ evidence: 'fresh', flight_number: 'UA218', status: 'delayed',
        delay_minutes: 45, departure_terminal: '2', departure_gate: 'B12',
        provider: 'private-provider' })`,
      b.context,
    ),
    'UA218 · delayed · 45 min delay · Terminal 2 · Gate B12',
  );
  assert.equal(
    vm.runInContext(
      `liveFlightText({ evidence: 'stale', flight_number: 'UA218', status: 'cancelled' })`,
      b.context,
    ),
    null,
  );
});

test('live day state identifies the current stop, next stop, and evidence-bound leave time', () => {
  const b = browser();
  const state = JSON.parse(
    vm.runInContext(
      `JSON.stringify(liveDayState(
        { timezone: 'Asia/Tokyo', starts_on: '2026-09-22', ends_on: '2026-09-24' },
        [
          { title: 'Koffee Mameya', location: 'Shibuya', starts_local: '2026-09-22T10:30',
            ends_local: '2026-09-22T11:30', status: 'planned' },
          { title: 'Omotesando', location: 'Omotesando', starts_local: '2026-09-22T12:00',
            ends_local: '2026-09-22T13:30', travel_minutes: 13, status: 'planned' },
          { title: 'Daikanyama', location: 'Daikanyama', starts_local: '2026-09-22T14:00',
            ends_local: '2026-09-22T16:00', travel_minutes: 10, status: 'planned' },
          { title: 'Cancelled', location: 'Shibuya', starts_local: '2026-09-22T17:00',
            ends_local: '2026-09-22T18:00', status: 'cancelled' }
        ],
        new Date('2026-09-22T03:15:00Z')
      ))`,
      b.context,
    ),
  );
  assert.equal(state.current.title, 'Omotesando');
  assert.equal(state.next.title, 'Daikanyama');
  assert.equal(state.leaveBy, 830);
  assert.equal(state.leaveNow, false);
  assert.equal(state.travelMinutes, 10);
  assert.equal(
    vm.runInContext('liveNowText(' + JSON.stringify(state) + ')', b.context),
    'Now · Omotesando · Next · Daikanyama at 2:00 PM · Leave by 1:50 PM · 10 min estimate',
  );
});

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
    access_mode: 'edit',
    expires_in_seconds: 7776000,
  });
  b.nodes['share-audience-group'].checked = false;
  b.nodes['share-audience-link'].checked = true;
  await vm.runInContext('createShare()', b.context);
  assert.deepEqual(JSON.parse(calls[2].options.body), {
    audience: 'link',
    access_mode: 'view',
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
