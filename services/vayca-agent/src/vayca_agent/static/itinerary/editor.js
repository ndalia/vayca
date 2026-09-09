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
function dayText(value, options = { weekday: 'short', month: 'short', day: 'numeric' }) {
  return new Intl.DateTimeFormat('en-US', { ...options, timeZone: 'UTC' }).format(
    new Date(value.slice(0, 10) + 'T12:00:00Z'),
  );
}
function clockText(value) {
  return value
    ? new Intl.DateTimeFormat('en-US', {
        hour: 'numeric',
        minute: '2-digit',
        timeZone: 'UTC',
      }).format(new Date(value + 'Z'))
    : 'Anytime';
}
function durationText(minutes) {
  return [
    Math.floor(minutes / 60) ? Math.floor(minutes / 60) + 'h' : '',
    minutes % 60 ? (minutes % 60) + 'm' : '',
  ]
    .filter(Boolean)
    .join(' ');
}
function mapsLinks(item, previous) {
  const place = (plan) =>
    plan && plan.kind !== 'flight' && plan.status !== 'cancelled'
      ? (plan.location || '').trim()
      : '';
  const destination = place(item);
  if (!destination) return [];
  // Only location text is shared: never titles, companions, notes, or private trip tokens.
  const links = [
    {
      label: 'Open in Google Maps',
      url:
        'https://www.google.com/maps/search/?' +
        new URLSearchParams({ api: '1', query: destination }),
    },
    {
      label: 'Directions here',
      url: 'https://www.google.com/maps/dir/?' + new URLSearchParams({ api: '1', destination }),
    },
  ];
  const origin = place(previous);
  if (
    origin &&
    origin.toLowerCase() !== destination.toLowerCase() &&
    item.starts_local &&
    previous.starts_local &&
    item.starts_local.slice(0, 10) === previous.starts_local.slice(0, 10) &&
    item.timezone === previous.timezone &&
    item.status !== 'idea' &&
    previous.status !== 'idea'
  ) {
    links.push({
      label: 'From previous stop',
      url:
        'https://www.google.com/maps/dir/?' +
        new URLSearchParams({ api: '1', origin, destination }),
    });
  }
  return links.filter((link) => link.url.length <= 2048);
}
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
    $('dates').textContent =
      dayText(view.trip.starts_on, { month: 'short', day: 'numeric' }) +
      (view.trip.ends_on !== view.trip.starts_on
        ? ' - ' + dayText(view.trip.ends_on, { month: 'short', day: 'numeric' })
        : '') +
      ', ' +
      view.trip.starts_on.slice(0, 4);
    const flights = view.items.filter((item) => item.kind === 'flight').length;
    const plans = view.items.length - flights;
    $('subtitle').textContent = [
      flights ? `${flights} flight${flights === 1 ? '' : 's'}` : '',
      plans ? `${plans} plan${plans === 1 ? '' : 's'}` : 'Room for a little adventure',
    ]
      .filter(Boolean)
      .join(' · ');
    const current = $('day').value;
    $('day').replaceChildren(new Option('All days', 'all'));
    const days = [
      ...new Set(view.items.map((item) => item.starts_local?.slice(0, 10)).filter(Boolean)),
    ].sort();
    days.forEach((day) => $('day').add(new Option(dayText(day), day)));
    $('day').add(new Option('Unscheduled', 'unscheduled'));
    if ([...$('day').options].some((o) => o.value === current)) $('day').value = current;
    $('warnings').replaceChildren(...view.warnings.map((warning) => element('p', warning)));
    render();
    renderRecommendations(view.recommendations);
  } catch (error) {
    $('message').textContent = error.message;
  } finally {
    loading = false;
  }
}
function render() {
  const timeline = $('timeline');
  const expanded = new Set(
    [...timeline.querySelectorAll('details[open]')].map((row) => row.dataset.itemId),
  );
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
      element('h2', day === 'unscheduled' ? 'Someday, maybe' : dayText(day), 'day-heading'),
    );
    items.forEach((item, index) => {
      const flight = item.kind === 'flight';
      const row = element(
        'details',
        null,
        `plan ${flight ? 'flight' : 'outing'} ${item.status === 'cancelled' ? 'cancelled' : ''}`,
      );
      row.dataset.itemId = item.id;
      row.open = expanded.has(item.id);
      const summary = element('summary');
      const icon = element(
        'span',
        flight ? '✈' : item.kind === 'dining' ? '🍴' : item.kind === 'hotel' ? '⌂' : '◇',
        'item-icon',
      );
      icon.setAttribute('aria-hidden', 'true');
      const copy = element('div', null, 'summary-copy');
      copy.append(element('h3', flight && item.location ? item.location : item.title));
      copy.append(
        element(
          'p',
          [
            [clockText(item.starts_local), item.timezone_label].filter(Boolean).join(' '),
            flight ? item.title : item.location,
          ]
            .filter(Boolean)
            .join(' · '),
          'summary-meta',
        ),
      );
      if (['idea', 'cancelled'].includes(item.status))
        copy.append(element('span', item.status, 'status'));
      const chevron = element('span', null, 'chevron');
      chevron.setAttribute('aria-hidden', 'true');
      summary.append(icon, copy, chevron);
      const detail = element('div', null, 'plan-detail');
      const clocks = element('div', null, 'detail-clocks');
      for (const [label, value, zone] of [
        [flight ? 'Departure' : 'When', item.starts_local, item.timezone_label],
        [flight ? 'Arrival' : 'Until', item.ends_local, item.arrival_timezone_label],
      ]) {
        if (!value) continue;
        const cell = element('div');
        cell.append(
          element('span', label, 'detail-label'),
          element('strong', clockText(value)),
          element('span', dayText(value), 'detail-date'),
          element('span', zone || '', 'zone'),
        );
        clocks.append(cell);
      }
      detail.append(clocks);
      if (item.duration_minutes)
        detail.append(
          element('p', durationText(item.duration_minutes) + (flight ? ' scheduled' : ' planned')),
        );
      detail.append(
        element(
          'p',
          item.status === 'imported'
            ? 'From your booking. Check airline for live updates.'
            : item.status,
          'detail-status',
        ),
      );
      if (item.note) detail.append(element('p', item.note, 'plan-note'));
      const links = mapsLinks(item, items[index - 1]);
      if (links.length) {
        const maps = element('div', null, 'map-links');
        links.forEach(({ label, url }) => {
          const link = element('a', label, 'quiet');
          link.href = url;
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
          link.setAttribute('aria-label', label + ' for ' + item.title + ' (opens Google Maps)');
          maps.append(link);
        });
        detail.append(
          maps,
          element('p', 'Uses your saved location; confirm the match in Maps.', 'hint'),
        );
      }
      if (item.editable) {
        const button = element('button', 'Edit', 'quiet');
        button.setAttribute('aria-label', 'Edit ' + item.title);
        button.addEventListener('click', () => openEditor(item));
        detail.append(button);
      }
      row.append(summary, detail);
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
function renderRecommendations(result) {
  $('options').replaceChildren();
  $('research-message').textContent = result?.notice || '';
  if (result?.questions) {
    const answers = {};
    const ask = (index) => {
      $('options').replaceChildren();
      const question = result.questions[index];
      $('options').append(element('p', question.text));
      question.options.forEach((label, choice) => {
        const button = element('button', label, 'quiet');
        button.addEventListener('click', async () => {
          answers[question.key] = question.values[choice];
          if (index + 1 < result.questions.length) return ask(index + 1);
          $('options').replaceChildren();
          $('research-message').textContent = 'Building your days from nearby places…';
          try {
            renderRecommendations(
              await api('/recommendations', {
                method: 'POST',
                body: JSON.stringify({ query: result.query, sightseeing: answers }),
              }),
            );
          } catch (error) {
            $('research-message').textContent = error.message;
          }
        });
        $('options').append(button);
      });
    };
    ask(0);
    return;
  }
  if (!result?.options?.length) return;
  document.querySelector('.research').open = true;
  const renderOption = (option, container, suggestedDate, scheduled) => {
    const row = element('article', null, 'option');
    row.append(element('h3', option.title), element('p', option.reason));
    if (scheduled) {
      const clock = (value) =>
        new Date(value).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
      row.append(
        element(
          'p',
          `${clock(scheduled.starts_local)}–${clock(scheduled.ends_local)} · ~${scheduled.visit_minutes} min visit`,
        ),
      );
      row.append(
        element(
          'p',
          (scheduled.travel_source === 'unknown_transfer'
            ? 'Transfer to this stop needs checking · '
            : scheduled.travel_minutes
              ? `~${scheduled.travel_minutes} min estimated walk/buffer from previous stop · `
              : '') +
            (scheduled.hours_status === 'regular_hours'
              ? 'Fits regular hours; confirm for your date.'
              : 'Opening hours need checking.'),
          'optional',
        ),
      );
    }
    const source = element('a', 'Source: ' + option.source_title);
    source.href = option.source_url;
    source.target = '_blank';
    source.rel = 'noopener noreferrer';
    row.append(source);
    const actions = element('div', null, 'option-actions');
    if (option.kind === 'dining' && option.reservation_url) {
      const reserve = element('a', 'Reserve ↗', 'reserve');
      reserve.href = option.reservation_url;
      reserve.target = '_blank';
      reserve.rel = 'noopener noreferrer';
      reserve.setAttribute('aria-label', 'Reserve at ' + option.title + ' (external booking page)');
      actions.append(reserve);
    } else if (option.kind === 'dining') {
      row.append(element('p', 'No booking link verified. Check the venue website.', 'optional'));
    }
    const button = element('button', 'Add as an idea', 'quiet');
    button.addEventListener('click', () =>
      openEditor({
        title: option.title,
        status: 'idea',
        kind: option.kind,
        location: option.location,
        note:
          (suggestedDate ? 'Suggested day: ' + suggestedDate + '\n' : '') +
          (scheduled
            ? `Provisional time: ${scheduled.starts_local.slice(11)}–${scheduled.ends_local.slice(11)}; confirm hours and travel.\n`
            : '') +
          option.reason +
          '\nSource: ' +
          option.source_url,
      }),
    );
    actions.append(button);
    row.append(actions);
    container.append(row);
  };
  if (result.itinerary) {
    const draft = result.itinerary;
    $('research-message').textContent =
      `${draft.planned_count} of ${draft.target_count} new stops. ` +
      (draft.interest_summary ? `Your focus: ${draft.interest_summary}. ` : '') +
      draft.notice;
    draft.days.forEach((day) => {
      const group = element('details');
      group.append(
        element('summary', dayText(day.date) + ' · ' + day.option_indices.length + ' ideas'),
      );
      if (day.existing_item_ids.length)
        group.append(
          element('p', day.existing_item_ids.length + ' existing plans kept; see your timeline.'),
        );
      if (day.unfilled_stops)
        group.append(
          element(
            'p',
            day.unfilled_stops +
              ' open slots — no more nearby places fit the checked time windows.',
          ),
        );
      (day.warnings || []).forEach((warning) => group.append(element('p', warning, 'optional')));
      day.option_indices.forEach((index) =>
        renderOption(
          result.options[index],
          group,
          day.date,
          day.schedule?.find((stop) => stop.option_index === index),
        ),
      );
      $('options').append(group);
    });
  } else {
    result.options.forEach((option) => renderOption(option, $('options')));
  }
}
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
    renderRecommendations(result);
  } catch (error) {
    $('research-message').textContent = error.message;
  } finally {
    $('research-button').disabled = false;
  }
});
if (token) load();
else $('message').textContent = 'Send “open itinerary” in WhatsApp for a private link.';
