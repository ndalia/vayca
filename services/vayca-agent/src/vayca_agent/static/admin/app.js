'use strict';

const $ = (id) => document.getElementById(id);
const currency = new Intl.NumberFormat('en-US', {
  style: 'currency',
  currency: 'USD',
  minimumFractionDigits: 4,
  maximumFractionDigits: 4,
});
const integer = new Intl.NumberFormat('en-US');

function money(value) {
  return currency.format(Number(value || 0));
}

function number(value) {
  return integer.format(Number(value || 0));
}

function shortId(value) {
  if (!value) return '—';
  const text = String(value);
  return text.length > 18 ? `${text.slice(0, 8)}…${text.slice(-6)}` : text;
}

function cell(text, className = '') {
  const node = document.createElement('td');
  node.textContent = text == null ? '—' : String(text);
  if (className) node.className = className;
  return node;
}

function row(values) {
  const node = document.createElement('tr');
  values.forEach(([text, className]) => node.append(cell(text, className)));
  return node;
}

function clear(id) {
  const node = $(id);
  node.replaceChildren();
  return node;
}

function renderMetrics(data) {
  const totals = data.totals;
  const metrics = [
    ['Known estimate', money(totals.known_cost_usd), `${number(totals.events)} measured events`],
    ['Model calls', number(totals.model_calls), `${money(totals.model_cost_usd)} model estimate`],
    [
      'Provider calls',
      number(totals.provider_calls),
      `${number(totals.runs)} runs · ${number(totals.users)} users`,
    ],
    [
      'Unpriced calls',
      number(totals.unpriced_model_calls),
      'Unknown model pricing is never treated as free',
    ],
  ];
  const target = clear('metrics');
  metrics.forEach(([label, value, detail]) => {
    const node = document.createElement('div');
    node.className = 'metric';
    node.innerHTML = `<div class="metric-label"></div><div class="metric-value"></div><div class="metric-detail"></div>`;
    node.children[0].textContent = label;
    node.children[1].textContent = value;
    node.children[2].textContent = detail;
    target.append(node);
  });
}

function renderProviders(items) {
  const target = clear('providers');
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
    label.innerHTML = '<span></span><span></span>';
    label.children[0].textContent = item.label;
    label.children[1].textContent = money(item.cost_usd);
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
  const target = clear('coverage-list');
  [
    ['Measured here', data.coverage.measured],
    ['Still needs a billing source', data.coverage.not_connected],
  ].forEach(([heading, items]) => {
    const group = document.createElement('div');
    group.className = 'coverage-group';
    const title = document.createElement('h3');
    title.textContent = heading;
    const list = document.createElement('ul');
    items.forEach((item) => {
      const li = document.createElement('li');
      li.textContent = item;
      list.append(li);
    });
    group.append(title, list);
    target.append(group);
  });
  $('coverage').hidden = false;
  $('coverage').replaceChildren();
  const text = document.createElement('span');
  text.innerHTML =
    '<strong>Important:</strong> these are application estimates. They do not include provider credits, account-level retries, or hosting invoices.';
  $('coverage').append(text);
}

function renderTables(data) {
  const tasks = clear('tasks');
  data.by_task.forEach((item) =>
    tasks.append(
      row([
        [item.label],
        [number(item.calls)],
        [number(item.input_tokens + item.output_tokens)],
        [money(item.cost_usd), 'money'],
      ]),
    ),
  );
  if (!data.by_task.length) tasks.append(row([['No data', 'empty'], ['—'], ['—'], ['—']]));

  const tools = clear('tools');
  data.by_tool.forEach((item) =>
    tools.append(
      row([
        [item.label],
        [number(item.events)],
        [number(item.calls)],
        [money(item.cost_usd), 'money'],
      ]),
    ),
  );
  if (!data.by_tool.length) tools.append(row([['No data', 'empty'], ['—'], ['—'], ['—']]));

  const users = clear('users');
  data.by_user.forEach((item) =>
    users.append(
      row([
        [shortId(item.label), 'id'],
        [number(item.events)],
        [number(item.calls)],
        [number(item.input_tokens + item.output_tokens)],
        [money(item.cost_usd), 'money'],
      ]),
    ),
  );
  if (!data.by_user.length) users.append(row([['No data', 'empty'], ['—'], ['—'], ['—'], ['—']]));

  const runs = clear('runs');
  data.runs.forEach((item) =>
    runs.append(
      row([
        [shortId(item.label), 'id'],
        [item.task || '—'],
        [number(item.events)],
        [number(item.input_tokens + item.output_tokens)],
        [money(item.cost_usd), 'money'],
      ]),
    ),
  );
  if (!data.runs.length) runs.append(row([['No data', 'empty'], ['—'], ['—'], ['—'], ['—']]));

  const events = clear('events');
  data.events.forEach((item) => {
    const statusClass = item.status === 'failed' ? 'status-cell failed' : 'status-cell';
    events.append(
      row([
        [item.occurred_at ? new Date(item.occurred_at).toLocaleString() : '—', 'muted'],
        [item.provider],
        [item.product],
        [item.task],
        [money(item.amount_usd), 'money'],
        [item.status || '—', statusClass],
      ]),
    );
  });
  if (!data.events.length)
    events.append(row([['No data', 'empty'], ['—'], ['—'], ['—'], ['—'], ['—']]));
}

async function load() {
  const days = $('window').value;
  $('status').className = 'status';
  $('status').textContent = 'Loading cost data…';
  try {
    const response = await fetch(`/v1/admin/costs?days=${encodeURIComponent(days)}`, {
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
    });
    if (!response.ok) throw new Error(`Cost report unavailable (${response.status})`);
    const data = await response.json();
    renderMetrics(data);
    renderProviders(data.by_provider);
    renderCoverage(data);
    renderTables(data);
    $('status').textContent = `Updated just now · ${days}-day window`;
  } catch (error) {
    $('status').className = 'status error';
    $('status').textContent = error instanceof Error ? error.message : 'Cost report unavailable.';
  }
}

$('refresh').addEventListener('click', load);
$('window').addEventListener('change', load);
load();
