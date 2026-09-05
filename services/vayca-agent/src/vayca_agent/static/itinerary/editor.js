'use strict';
const $ = (id) => document.getElementById(id);
const expectedTrip = new URLSearchParams(location.search).get('trip');
const storageKey = 'vayca.itinerary' + (expectedTrip ? ':' + expectedTrip : '');
let token = location.hash.slice(1) || sessionStorage.getItem(storageKey) || '';
if (location.hash) {
  history.replaceState(null, '', location.pathname + location.search);
  sessionStorage.setItem(storageKey, token);
}
// A second WhatsApp link can be a same-document navigation in a reused browser tab.
addEventListener('hashchange', () => {
  if (location.hash) location.reload();
});
addEventListener('pageshow', (event) => {
  if (event.persisted) location.reload();
});
let view,
  editing = null,
  requestId = null,
  loading = false;
const form = $('plan-form');
const element = (tag, text, cls) => {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};
async function api(path = '', options = {}) {
  const response = await fetch('/itinerary/api' + path, {
    ...options,
    cache: 'no-store',
    headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' },
  });
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401) {
      token = '';
      sessionStorage.removeItem(storageKey);
      $('workspace').hidden = true;
    }
    const detail = Array.isArray(data.detail)
      ? data.detail.map((e) => e.msg).join('\n')
      : data.detail;
    throw new Error(detail || 'Unable to save. Please try again.');
  }
  return data;
}
async function load() {
  if (loading) return;
  loading = true;
  $('workspace').hidden = true;
  $('trip-name').textContent = 'Loading your itinerary…';
  $('dates').textContent = '';
  try {
    view = await api();
    if (expectedTrip && view.trip.id !== expectedTrip) {
      throw new Error(
        'This link does not match the loaded trip. Request a fresh link in WhatsApp.',
      );
    }
    $('message').textContent = '';
    $('workspace').hidden = false;
    $('trip-name').textContent = view.trip.name;
    $('dates').textContent = view.trip.starts_on + ' — ' + view.trip.ends_on;
    $('subtitle').textContent = 'Ideas, plans and reservations. Times are local to each item.';
    const current = $('day').value;
    $('day').replaceChildren(new Option('All days', 'all'));
    const days = [
      ...new Set(view.items.map((item) => item.starts_local?.slice(0, 10)).filter(Boolean)),
    ].sort();
    days.forEach((day) => $('day').add(new Option(day, day)));
    $('day').add(new Option('Unscheduled', 'unscheduled'));
    if ([...$('day').options].some((o) => o.value === current)) $('day').value = current;
    $('warnings').replaceChildren(...view.warnings.map((warning) => element('p', warning)));
    render();
  } catch (error) {
    $('message').textContent = error.message;
  } finally {
    loading = false;
  }
}
function render() {
  const timeline = $('timeline');
  timeline.replaceChildren();
  const selected = $('day').value,
    groups = new Map();
  view.items.forEach((item) => {
    const day = item.starts_local?.slice(0, 10) || 'unscheduled';
    if (selected !== 'all' && selected !== day) return;
    if (!groups.has(day)) groups.set(day, []);
    groups.get(day).push(item);
  });
  for (const [day, items] of [...groups].sort(([a], [b]) => a.localeCompare(b))) {
    const section = element('section', null, 'day-section');
    section.append(
      element('h2', day === 'unscheduled' ? 'UNSCHEDULED IDEAS & PLANS' : day, 'day-heading'),
    );
    items.forEach((item) => {
      const row = element(
        'article',
        null,
        'plan ' + (item.status === 'cancelled' ? 'cancelled' : ''),
      );
      const clock = element('div', item.starts_local?.slice(11, 16) || '—', 'clock');
      clock.append(element('span', item.timezone.replaceAll('_', ' '), 'zone'));
      const detail = element('div');
      detail.append(element('h3', item.title));
      if (item.location) detail.append(element('p', item.location));
      detail.append(
        element(
          'span',
          item.status === 'imported' ? 'Imported · check source booking' : item.status,
          'status',
        ),
      );
      if (item.duration_minutes) detail.append(element('p', item.duration_minutes + ' minutes'));
      if (item.kind === 'flight' && item.ends_local) {
        detail.append(
          element(
            'p',
            'Arrives ' +
              item.ends_local.replace('T', ' · ') +
              ' · ' +
              item.arrival_timezone.replaceAll('_', ' '),
          ),
        );
      }
      if (item.note) detail.append(element('p', item.note, 'plan-note'));
      row.append(clock, detail);
      if (item.editable) {
        const button = element('button', 'Edit', 'quiet');
        button.setAttribute('aria-label', 'Edit ' + item.title);
        button.addEventListener('click', () => openEditor(item));
        row.append(button);
      }
      section.append(row);
    });
    timeline.append(section);
  }
  if (!groups.size)
    timeline.append(
      element('p', 'Nothing planned here yet. Add a plan, or leave room to explore.', 'empty'),
    );
}
function openEditor(item = null) {
  editing = item;
  requestId = crypto.randomUUID();
  form.reset();
  $('form-error').textContent = '';
  $('editor-title').textContent = item?.id ? 'Edit plan' : 'Add a plan';
  [
    'title',
    'kind',
    'status',
    'location',
    'starts_local',
    'duration_minutes',
    'timezone',
    'note',
  ].forEach((key) => {
    if (item && item[key] != null) form.elements[key].value = item[key];
  });
  if (!item?.timezone) form.elements.timezone.value = view.trip.timezone;
  $('editor').showModal();
  form.elements.title.focus();
}
form.addEventListener('submit', async (event) => {
  event.preventDefault();
  $('save').disabled = true;
  $('form-error').textContent = '';
  const data = Object.fromEntries(new FormData(form));
  data.starts_local ||= null;
  data.duration_minutes = data.duration_minutes ? Number(data.duration_minutes) : null;
  if (editing?.id) data.expected_revision = editing.revision;
  else data.request_id = requestId;
  try {
    await api(editing?.id ? '/items/' + editing.id : '/items', {
      method: editing?.id ? 'PUT' : 'POST',
      body: JSON.stringify(data),
    });
    $('editor').close();
    await load();
    $('message').textContent = 'Plan saved.';
  } catch (error) {
    $('form-error').textContent = error.message;
  } finally {
    $('save').disabled = false;
  }
});
$('close').addEventListener('click', () => $('editor').close());
$('cancel').addEventListener('click', () => $('editor').close());
$('day').addEventListener('change', render);
$('add').addEventListener('click', () => openEditor());
$('refresh').addEventListener('click', load);
function refreshOnReturn() {
  if (token && document.visibilityState === 'visible' && !$('editor').open) load();
}
addEventListener('focus', refreshOnReturn);
document.addEventListener('visibilitychange', refreshOnReturn);
$('research-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  $('research-button').disabled = true;
  $('research-message').textContent = 'Checking current web sources…';
  $('options').replaceChildren();
  try {
    const result = await api('/recommendations', {
      method: 'POST',
      body: JSON.stringify({ query: $('research-query').value }),
    });
    $('research-message').textContent = result.notice;
    result.options.forEach((option) => {
      const row = element('article', null, 'option');
      row.append(element('h3', option.title), element('p', option.reason));
      const source = element('a', 'Source: ' + option.source_title);
      source.href = option.source_url;
      source.target = '_blank';
      source.rel = 'noopener noreferrer';
      row.append(source);
      const button = element('button', 'Add as an idea', 'quiet');
      button.addEventListener('click', () =>
        openEditor({
          title: option.title,
          status: 'idea',
          kind: option.kind,
          location: option.location,
          note: option.reason + '\nSource: ' + option.source_url,
        }),
      );
      row.append(document.createElement('br'), button);
      $('options').append(row);
    });
  } catch (error) {
    $('research-message').textContent = error.message;
  } finally {
    $('research-button').disabled = false;
  }
});
if (token) load();
else $('message').textContent = 'Send “open itinerary” in WhatsApp for a private link.';
