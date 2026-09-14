'use strict';

const $ = (id) => document.getElementById(id);
const state = { report: null };
const currency = new Intl.NumberFormat('en-US', {
  style: 'currency',
  currency: 'USD',
  minimumFractionDigits: 4,
  maximumFractionDigits: 6,
});
const integer = new Intl.NumberFormat('en-US');

function money(value) {
  return currency.format(Number(value || 0));
}

function reportCostUnavailable(data) {
  return Number(data?.totals?.unpriced_model_calls || 0) > 0;
}

function costText(value, unavailable = false) {
  return unavailable || value == null ? 'Unavailable' : money(value);
}

function itemCostText(item, unavailable = false) {
  return costText(
    item?.cost_usd,
    unavailable || item?.cost_status === 'unknown' || item?.cost_status === 'unavailable',
  );
}

function number(value) {
  return integer.format(Number(value || 0));
}

function percent(value) {
  return value == null ? '—' : `${Number(value).toFixed(1)}%`;
}

function duration(value) {
  return value == null ? '—' : `${number(value)} ms`;
}

function shortId(value) {
  if (!value) return '—';
  const text = String(value);
  return text.length > 18 ? `${text.slice(0, 8)}…${text.slice(-6)}` : text;
}

function when(value) {
  return value ? new Date(value).toLocaleString() : '—';
}

function clear(id) {
  const node = $(id);
  node.replaceChildren();
  return node;
}

function cell(text, className = '') {
  const node = document.createElement('td');
  node.textContent = text == null || text === '' ? '—' : String(text);
  if (className) node.className = className;
  return node;
}

function row(values, className = '') {
  const node = document.createElement('tr');
  if (className) node.className = className;
  values.forEach((value) => node.append(value instanceof Node ? value : cell(value[0], value[1])));
  return node;
}

function emptyRow(target, message, columns) {
  const empty = document.createElement('tr');
  const cellNode = cell(message, 'empty');
  cellNode.colSpan = columns;
  empty.append(cellNode);
  target.append(empty);
}

function button(text, action, value, className = 'link-button') {
  const node = document.createElement('button');
  node.type = 'button';
  node.className = className;
  node.dataset[action] = value;
  node.textContent = text;
  return node;
}

function userCell(user) {
  const cellNode = document.createElement('td');
  const trigger = button(user.display_name || 'Unknown user', 'userId', user.user_id);
  trigger.title = user.user_id || '';
  cellNode.append(trigger);
  const details = document.createElement('span');
  details.className = 'subline';
  details.textContent =
    [user.contact, user.channel, user.provider].filter(Boolean).join(' · ') ||
    shortId(user.user_id);
  cellNode.append(details);
  return cellNode;
}

function userText(user) {
  return user?.display_name || user?.user_name || user?.contact || shortId(user?.user_id);
}

function matches(value, query) {
  return String(value || '')
    .toLowerCase()
    .includes(query);
}

function searchableUser(user, query) {
  return (
    !query ||
    [user.display_name, user.user_name, user.contact, user.user_id].some((value) =>
      matches(value, query),
    )
  );
}

function populateSelect(id, items, label, value) {
  const select = $(id);
  const current = value || select.value;
  select.replaceChildren(new Option(label, ''));
  items.forEach((item) => select.append(new Option(item.label, item.value)));
  select.value = items.some((item) => item.value === current) ? current : '';
}

function populateFilters(data) {
  populateSelect(
    'user-filter',
    (data.users || []).map((user) => ({
      label: `${user.display_name} · ${user.contact || shortId(user.user_id)}`,
      value: user.user_id,
    })),
    'All users',
    data.filters?.user_id,
  );
  populateSelect(
    'provider-filter',
    (data.by_provider || []).map((item) => ({ label: item.label, value: item.label })),
    'All providers',
    data.filters?.provider,
  );
  populateSelect(
    'task-filter',
    (data.by_task || []).map((item) => ({ label: item.label, value: item.label })),
    'All tasks',
    data.filters?.task,
  );
  $('status-filter').value = data.filters?.status || '';
}

function renderMetrics(data) {
  const totals = data.totals || {};
  const health = data.observability || {};
  const costUnavailable = reportCostUnavailable(data);
  const metrics = [
    [
      'Known estimate',
      costText(totals.known_cost_usd, costUnavailable),
      `${number(totals.events)} measured events`,
    ],
    [
      'Model calls',
      number(totals.model_calls),
      `${costText(totals.model_cost_usd, costUnavailable)} model estimate`,
    ],
    [
      'Provider calls',
      number(totals.provider_calls),
      `${number(totals.runs)} runs · ${number(totals.users)} users`,
    ],
    [
      'Success rate',
      percent(health.success_rate_pct),
      `${number(health.failed_events)} failed · ${number(health.pending_events)} pending`,
    ],
    ['Average latency', duration(health.avg_latency_ms), 'Measured call latency'],
    ['Retries', number(health.retries), `${number(health.escalations)} escalations`],
    [
      'Input / output',
      `${number(totals.input_tokens)} / ${number(totals.output_tokens)}`,
      'Tokens recorded',
    ],
    [
      'Unpriced calls',
      number(totals.unpriced_model_calls),
      'Unknown pricing is never treated as free',
    ],
  ];
  const target = clear('metrics');
  metrics.forEach(([label, value, detail]) => {
    const node = document.createElement('div');
    node.className = 'metric';
    const labelNode = document.createElement('div');
    labelNode.className = 'metric-label';
    labelNode.textContent = label;
    const valueNode = document.createElement('div');
    valueNode.className = 'metric-value';
    valueNode.textContent = value;
    const detailNode = document.createElement('div');
    detailNode.className = 'metric-detail';
    detailNode.textContent = detail;
    node.append(labelNode, valueNode, detailNode);
    target.append(node);
  });
}

function renderBars(targetId, items, labelFor, valueFor, unavailable = false) {
  const target = clear(targetId);
  if (!items.length) {
    const empty = document.createElement('p');
    empty.className = 'empty';
    empty.textContent = 'No measured usage in this window.';
    target.append(empty);
    return;
  }
  const max = Math.max(...items.map((item) => Number(valueFor(item) || 0)), 0.00000001);
  items.forEach((item) => {
    const wrapper = document.createElement('div');
    wrapper.className = 'bar-row';
    const label = document.createElement('div');
    label.className = 'bar-label';
    const name = document.createElement('span');
    name.textContent = labelFor(item);
    const amount = document.createElement('span');
    amount.textContent = itemCostText(item, unavailable);
    label.append(name, amount);
    const track = document.createElement('div');
    track.className = 'bar-track';
    const fill = document.createElement('div');
    fill.className = 'bar-fill';
    fill.style.width = `${Math.max(2, (Number(valueFor(item) || 0) / max) * 100)}%`;
    track.append(fill);
    wrapper.append(label, track);
    target.append(wrapper);
  });
}

function renderDaily(data) {
  renderBars(
    'daily',
    [...(data.daily || [])].reverse(),
    (item) => `${item.date} · ${number(item.events)} events`,
    (item) => item.cost_usd,
    reportCostUnavailable(data),
  );
}

function renderProviders(data) {
  const target = clear('providers');
  const items = data.by_provider || [];
  const costUnavailable = reportCostUnavailable(data);
  if (!items.length) {
    const empty = document.createElement('p');
    empty.className = 'empty';
    empty.textContent = 'No measured provider usage in this window.';
    target.append(empty);
    return;
  }
  const max = Math.max(...items.map((item) => Number(item.cost_usd || 0)), 0.00000001);
  items.forEach((item) => {
    const wrapper = document.createElement('div');
    wrapper.className = 'bar-row';
    const label = document.createElement('div');
    label.className = 'bar-label';
    const filter = button(item.label, 'provider', item.label, 'link-button bar-link');
    const amount = document.createElement('span');
    amount.textContent = itemCostText(item, costUnavailable);
    label.append(filter, amount);
    const track = document.createElement('div');
    track.className = 'bar-track';
    const fill = document.createElement('div');
    fill.className = 'bar-fill';
    fill.style.width = `${Math.max(2, (Number(item.cost_usd || 0) / max) * 100)}%`;
    track.append(fill);
    wrapper.append(label, track);
    target.append(wrapper);
  });
}

function renderCoverage(data) {
  const target = clear('coverage');
  target.hidden = false;
  const strong = document.createElement('strong');
  strong.textContent = 'Scope: ';
  target.append(strong, document.createTextNode((data.coverage?.measured || []).join(' · ')));
  const missing = document.createElement('span');
  missing.className = 'coverage-missing';
  missing.textContent = `Not connected: ${(data.coverage?.not_connected || []).join(' · ')}`;
  target.append(missing);
}

function renderTables(data) {
  const query = $('search').value.trim().toLowerCase();
  const costUnavailable = reportCostUnavailable(data);
  const tasks = clear('tasks');
  (data.by_task || []).forEach((item) => {
    if (!matches(item.label, query)) return;
    tasks.append(
      row([
        [item.label],
        [number(item.calls)],
        [number(item.input_tokens + item.output_tokens)],
        [itemCostText(item, costUnavailable), 'money'],
      ]),
    );
  });
  if (!tasks.children.length) emptyRow(tasks, 'No matching task data.', 4);

  const tools = clear('tools');
  (data.by_tool || []).forEach((item) => {
    if (!matches(item.label, query)) return;
    tools.append(
      row([
        [item.label],
        [number(item.events)],
        [number(item.calls)],
        [itemCostText(item, costUnavailable), 'money'],
      ]),
    );
  });
  if (!tools.children.length) emptyRow(tools, 'No matching tool data.', 4);

  const users = clear('users');
  (data.users || []).forEach((user) => {
    if (!searchableUser(user, query)) return;
    users.append(
      row([
        userCell(user),
        [number(user.runs)],
        [percent(user.success_rate_pct)],
        [duration(user.avg_latency_ms)],
        [number(user.retries)],
        [itemCostText(user, costUnavailable), 'money'],
      ]),
    );
  });
  if (!users.children.length) emptyRow(users, 'No matching users.', 6);

  const runs = clear('runs');
  (data.runs || []).forEach((run) => {
    if (
      ![run.id, run.task, run.status, run.user_name, run.contact, run.user_id].some((value) =>
        matches(value, query),
      )
    )
      return;
    const trace = button('Open trace', 'runId', run.id, 'link-button');
    runs.append(
      row([
        [shortId(run.id), 'id'],
        [userText(run)],
        [
          `${run.task || '—'} · ${run.status || '—'}`,
          run.status === 'failed' ? 'status-cell failed' : 'status-cell',
        ],
        [number(run.steps)],
        [duration(run.latency_ms)],
        [itemCostText(run, costUnavailable), 'money'],
        trace,
      ]),
    );
  });
  if (!runs.children.length) emptyRow(runs, 'No matching runs.', 7);

  const events = clear('events');
  (data.events || []).forEach((event) => {
    if (
      ![
        event.user_name,
        event.contact,
        event.user_id,
        event.run_id,
        event.provider,
        event.product,
        event.task,
      ].some((value) => matches(value, query))
    )
      return;
    const user = document.createElement('td');
    user.textContent = userText(event);
    const provider = document.createElement('td');
    provider.textContent = `${event.provider || '—'} · ${event.product || '—'}`;
    const run = event.run_id
      ? button(shortId(event.run_id), 'runId', event.run_id, 'link-button id')
      : cell('—');
    events.append(
      row([
        [when(event.occurred_at), 'muted'],
        user,
        provider,
        [event.task],
        [itemCostText({ cost_usd: event.amount_usd, cost_status: event.cost_status }), 'money'],
        [event.status || '—', event.status === 'failed' ? 'status-cell failed' : 'status-cell'],
      ]),
    );
    events.lastElementChild.children[0].title = event.run_id || '';
    events.lastElementChild.children[1].title = event.user_id || '';
    events.lastElementChild.children[2].append(document.createTextNode(' '));
    events.lastElementChild.children[2].append(run);
  });
  if (!events.children.length) emptyRow(events, 'No matching usage events.', 6);
}

function traceField(label, value) {
  const field = document.createElement('div');
  field.className = 'trace-field';
  const labelNode = document.createElement('span');
  labelNode.className = 'trace-label';
  labelNode.textContent = label;
  const valueNode = document.createElement('strong');
  valueNode.textContent = value == null || value === '' ? '—' : String(value);
  field.append(labelNode, valueNode);
  return field;
}

function renderTrace(trace) {
  const run = trace.run || {};
  $('trace-title').textContent = `${shortId(run.id)} · ${run.task || 'run'}`;
  const summary = clear('trace-summary');
  [
    ['User', `${run.user_name || 'Unknown user'} · ${run.contact || shortId(run.user_id)}`],
    ['Status', run.status],
    ['Cost', itemCostText(run)],
    ['Latency', duration(run.latency_ms)],
    ['Events', number(run.events)],
    ['Steps', number(run.steps)],
    ['Retries', number(run.retries)],
    ['Redaction', run.redaction_status],
  ].forEach(([label, value]) => summary.append(traceField(label, value)));

  const timeline = clear('trace-timeline');
  (trace.timeline || []).forEach((item, index) => {
    const entry = document.createElement('article');
    entry.className = 'trace-item';
    const heading = document.createElement('div');
    heading.className = 'trace-item-heading';
    const title = document.createElement('strong');
    title.textContent = `${item.sequence == null ? index + 1 : item.sequence}. ${item.tool || item.kind || 'event'}`;
    const status = document.createElement('span');
    status.className = item.status === 'failed' ? 'status-cell failed' : 'status-cell';
    status.textContent = item.status || 'recorded';
    heading.append(title, status);
    const details = document.createElement('div');
    details.className = 'trace-item-details';
    [
      ['Kind', item.kind],
      ['Provider', item.provider],
      ['Model', item.model],
      ['Outcome', item.outcome],
      ['Cost', itemCostText(item)],
      ['Latency', duration(item.latency_ms)],
      ['Retries', item.retry_count],
      ['Redaction', item.redaction_status],
      ['Request ID', item.provider_request_id],
      ['Error', item.error_code],
      ['Created', when(item.created_at)],
    ].forEach(([label, value]) => details.append(traceField(label, value)));
    entry.append(heading, details);
    timeline.append(entry);
  });
  if (!timeline.children.length) {
    const empty = document.createElement('p');
    empty.className = 'empty';
    empty.textContent = 'No trace steps were recorded for this run.';
    timeline.append(empty);
  }
  $('trace-privacy').textContent = trace.privacy?.reason || 'Raw inputs and outputs are withheld.';
}

function queryParams() {
  const params = new URLSearchParams({ days: $('window').value });
  [
    ['user_id', 'user-filter'],
    ['provider', 'provider-filter'],
    ['task', 'task-filter'],
    ['status', 'status-filter'],
  ].forEach(([key, id]) => {
    if ($(id).value) params.set(key, $(id).value);
  });
  return params;
}

async function load() {
  $('status').className = 'status';
  $('status').textContent = 'Loading cost data…';
  try {
    const response = await fetch(`/v1/admin/costs?${queryParams()}`, {
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
    });
    if (!response.ok) throw new Error(`Cost report unavailable (${response.status})`);
    state.report = await response.json();
    populateFilters(state.report);
    renderMetrics(state.report);
    renderDaily(state.report);
    renderProviders(state.report);
    renderCoverage(state.report);
    renderTables(state.report);
    $('status').textContent =
      `Updated just now · ${state.report.window.days}-day window · ${number(state.report.totals.events)} events in scope`;
  } catch (error) {
    $('status').className = 'status error';
    $('status').textContent = error instanceof Error ? error.message : 'Cost report unavailable.';
  }
}

async function openTrace(runId) {
  const dialog = $('trace-dialog');
  $('trace-title').textContent = 'Loading trace…';
  clear('trace-summary');
  clear('trace-timeline');
  $('trace-privacy').textContent = '';
  dialog.showModal();
  try {
    const response = await fetch(`/v1/admin/runs/${encodeURIComponent(runId)}`, {
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
    });
    if (!response.ok) throw new Error(`Trace unavailable (${response.status})`);
    renderTrace(await response.json());
  } catch (error) {
    $('trace-title').textContent = 'Trace unavailable';
    $('trace-privacy').textContent = error instanceof Error ? error.message : 'Trace unavailable.';
  }
}

document.addEventListener('click', (event) => {
  const target = event.target.closest('[data-run-id], [data-user-id], [data-provider]');
  if (!target) return;
  if (target.dataset.runId) openTrace(target.dataset.runId);
  if (target.dataset.userId) {
    $('user-filter').value = target.dataset.userId;
    load();
  }
  if (target.dataset.provider) {
    $('provider-filter').value = target.dataset.provider;
    load();
  }
});

$('refresh').addEventListener('click', load);
$('window').addEventListener('change', load);
['user-filter', 'provider-filter', 'task-filter', 'status-filter'].forEach((id) =>
  $(id).addEventListener('change', load),
);
$('search').addEventListener('input', () => state.report && renderTables(state.report));
$('clear-filters').addEventListener('click', () => {
  $('search').value = '';
  ['user-filter', 'provider-filter', 'task-filter', 'status-filter'].forEach(
    (id) => ($(id).value = ''),
  );
  load();
});
$('close-trace').addEventListener('click', () => $('trace-dialog').close());
load();
