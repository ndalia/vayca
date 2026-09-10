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
function recommendationPlan(option, suggestedDate, scheduled, timezone) {
  return {
    title: option.title,
    status: scheduled ? 'planned' : 'idea',
    kind: option.kind,
    location: option.location || '',
    starts_local: scheduled?.starts_local || null,
    duration_minutes: scheduled?.visit_minutes || null,
    timezone,
    note: (
      (option.description ? option.description + '\n' : '') +
      (suggestedDate ? 'Suggested day: ' + suggestedDate + '\n' : '') +
      (scheduled ? 'Provisional timing; confirm hours and travel.\n' : '') +
      option.reason +
      '\nSource: ' +
      option.source_url
    ).slice(0, 1000),
  };
}
function distanceKm(a, b) {
  const rad = (degrees) => (degrees * Math.PI) / 180;
  const h =
    Math.sin(rad(b.latitude - a.latitude) / 2) ** 2 +
    Math.cos(rad(a.latitude)) *
      Math.cos(rad(b.latitude)) *
      Math.sin(rad(b.longitude - a.longitude) / 2) ** 2;
  return 12742 * Math.asin(Math.min(1, Math.sqrt(h)));
}
function routeSketch(options) {
  if (
    options.length < 2 ||
    options.some(
      (option) =>
        !Number.isFinite(option.latitude) ||
        !Number.isFinite(option.longitude) ||
        Math.abs(option.latitude) > 90 ||
        Math.abs(option.longitude) > 180,
    )
  )
    return null;
  const figure = element('figure', null, 'route-sketch');
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 320 140');
  svg.setAttribute('role', 'img');
  svg.setAttribute(
    'aria-label',
    'Approximate relative positions of numbered stops; straight lines, not street routes.',
  );
  // ponytail: local geographic sketch; use map tiles only when street-level context is needed.
  const points = options.map((option) => ({
    x:
      (((option.longitude - options[0].longitude + 540) % 360) - 180) *
      Math.cos((options[0].latitude * Math.PI) / 180),
    y: -option.latitude,
  }));
  const minX = Math.min(...points.map((p) => p.x)),
    maxX = Math.max(...points.map((p) => p.x));
  const minY = Math.min(...points.map((p) => p.y)),
    maxY = Math.max(...points.map((p) => p.y));
  const scale = Math.min(260 / (maxX - minX || 0.000001), 80 / (maxY - minY || 0.000001));
  const plotted = points.map((p) => ({
    x: 160 + (p.x - (minX + maxX) / 2) * scale,
    y: 70 + (p.y - (minY + maxY) / 2) * scale,
  }));
  const path = document.createElementNS(svg.namespaceURI, 'polyline');
  path.setAttribute('points', plotted.map((p) => p.x + ',' + p.y).join(' '));
  svg.append(path);
  plotted.forEach((point, index) => {
    const circle = document.createElementNS(svg.namespaceURI, 'circle');
    circle.setAttribute('cx', point.x);
    circle.setAttribute('cy', point.y);
    circle.setAttribute('r', '13');
    const number = document.createElementNS(svg.namespaceURI, 'text');
    number.setAttribute('x', point.x);
    number.setAttribute('y', point.y + 4);
    number.textContent = index + 1;
    svg.append(circle, number);
  });
  figure.append(svg, element('figcaption', 'Approximate layout · straight-line distances', 'hint'));
  const distances = element(
    'p',
    options
      .slice(1)
      .map(
        (option, index) =>
          `${index + 1} → ${index + 2}: ${distanceKm(options[index], option).toFixed(1)} km`,
      )
      .join(' · '),
    'summary-meta',
  );
  figure.append(distances);
  return figure;
}
function renderRecommendations(result) {
  $('options').replaceChildren();
  $('research-message').textContent = result?.notice || '';
  if (result?.questions) {
    const answers = {};
    const ask = (index) => {
      $('options').replaceChildren();
      const question = result.questions[index];
      $('options').append(element('p', question.text));
      const next = async (value) => {
        answers[question.key] = value;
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
          ask(index);
        }
      };
      question.options.forEach((label, choice) => {
        const button = element('button', label, 'quiet');
        button.addEventListener('click', () => next(question.values[choice]));
        $('options').append(button);
      });
      if (question.free_text) {
        const custom = element('form', null, 'question-form');
        const selected = [];
        (question.suggestions || []).forEach((name) => {
          const label = element('label', null, 'sight-choice');
          const checkbox = element('input');
          checkbox.type = 'checkbox';
          checkbox.value = name;
          checkbox.addEventListener('change', () => {
            const index = selected.indexOf(name);
            if (checkbox.checked) selected.push(name);
            else selected.splice(index, 1);
          });
          label.append(checkbox, element('span', name));
          custom.append(label);
        });
        const label = element(
          'label',
          question.key === 'must_see' ? 'Other must-sees (comma-separated)' : 'Your preference',
        );
        const input = element('input');
        input.maxLength = question.key === 'food_preferences' ? 200 : 800;
        input.required = question.key !== 'must_see';
        if (answers[question.key])
          input.value = Array.isArray(answers[question.key])
            ? answers[question.key].join(', ')
            : answers[question.key];
        label.append(input);
        const submit = element('button', 'Continue', 'primary');
        custom.append(label, submit);
        custom.addEventListener('submit', (event) => {
          event.preventDefault();
          let value = input.value.trim();
          if (
            question.key === 'food_preferences' &&
            ['no', 'none', 'skip', 'no food', 'no meals', 'no meal stops'].includes(
              value.toLowerCase(),
            )
          )
            value = 'skip meal stops';
          if (question.key === 'must_see')
            value = [
              ...new Set([
                ...selected,
                ...value
                  .split(/[,;\n]/)
                  .map((name) => name.trim())
                  .filter(Boolean),
              ]),
            ];
          if (question.key === 'transport_mode')
            value = {
              walking: 'walking',
              walk: 'walking',
              transit: 'transit',
              'public transit': 'transit',
              metro: 'metro',
              subway: 'metro',
              métro: 'metro',
              bus: 'bus',
              uber: 'driving',
              taxi: 'driving',
              rideshare: 'driving',
              car: 'driving',
            }[value.toLowerCase()];
          if (
            !value ||
            (Array.isArray(value) && (value.length > 8 || value.some((name) => name.length > 100)))
          ) {
            input.setCustomValidity(
              'Choose a listed transport option, or up to eight place names under 100 characters each.',
            );
            input.reportValidity();
            return;
          }
          next(value);
        });
        input.addEventListener('input', () => input.setCustomValidity(''));
        $('options').append(custom);
      }
    };
    ask(0);
    return;
  }
  if (!result?.options?.length) return;
  document.querySelector('.research').open = true;
  const used = new Set(result.itinerary?.days.flatMap((day) => day.option_indices) || []);
  const renderOption = (option, container, suggestedDate, scheduled, position) => {
    const row = element('article', null, 'plan outing draft-card');
    const heading = element('div', null, 'draft-heading');
    const copy = element('div', null, 'summary-copy');
    copy.append(
      element(
        'span',
        scheduled
          ? (scheduled.meal ? 'LUNCH · ' : 'SUGGESTED · ') +
              clockText(scheduled.starts_local) +
              '–' +
              clockText(scheduled.ends_local)
          : 'UNSCHEDULED IDEA',
        'draft-time',
      ),
      element('h3', option.title),
      element('p', option.location, 'summary-meta'),
    );
    heading.append(element('span', position || '◇', 'item-icon'), copy);
    row.append(
      heading,
      element(
        'p',
        option.description ||
          (option.categories?.length
            ? option.categories[0].replaceAll('_', ' ') + ' · ' + option.location
            : 'A description is not available from this source yet.'),
        'place-description',
      ),
    );
    if (scheduled)
      row.append(
        element(
          'p',
          '~' +
            durationText(scheduled.visit_minutes) +
            ' visit · ' +
            (scheduled.travel_source === 'unknown_transfer'
              ? 'Check transfer to this stop'
              : scheduled.travel_minutes
                ? '~' +
                  scheduled.travel_minutes +
                  ' min estimated ' +
                  {
                    walking: 'walk',
                    transit: 'public transit',
                    metro: 'metro',
                    bus: 'bus',
                    driving: 'taxi/rideshare',
                  }[scheduled.travel_mode || 'walking'] +
                  ' + buffer from previous stop'
                : 'First stop'),
          'summary-meta',
        ),
      );
    const detail = element('details', null, 'draft-evidence');
    detail.append(element('summary', 'Why this place & sources'), element('p', option.reason));
    if (scheduled)
      detail.append(
        element(
          'p',
          scheduled.hours_status === 'regular_hours'
            ? 'Fits regular hours; confirm for your date.'
            : 'Opening hours need checking.',
          'optional',
        ),
      );
    const source = element('a', 'Source: ' + option.source_title);
    source.href = option.source_url;
    source.target = '_blank';
    source.rel = 'noopener noreferrer';
    detail.append(source);
    row.append(detail);
    const actions = element('div', null, 'option-actions');
    const plan = recommendationPlan(option, suggestedDate, scheduled, view.trip.timezone);
    const saveId = crypto.randomUUID();
    const accept = element('button', scheduled ? 'OK, add to plan' : 'Add as an idea', 'primary');
    const feedback = element('p', '', 'hint');
    feedback.setAttribute('role', 'status');
    accept.addEventListener('click', async () => {
      if (!scheduled) return openEditor(plan);
      accept.disabled = true;
      feedback.textContent = 'Saving…';
      try {
        await api('/items', {
          method: 'POST',
          body: JSON.stringify({ ...plan, request_id: saveId }),
        });
        await load();
        $('message').textContent = option.title + ' added to your plan.';
      } catch (error) {
        feedback.textContent = error.message;
        accept.disabled = false;
      }
    });
    const edit = element('button', 'Change details', 'quiet');
    edit.addEventListener('click', () => openEditor(plan));
    actions.append(accept, edit);
    if (suggestedDate) {
      const change = element('button', 'Substitute', 'quiet');
      const choices = element('div', null, 'substitutions');
      choices.hidden = true;
      change.setAttribute('aria-expanded', 'false');
      change.addEventListener('click', () => {
        choices.hidden = !choices.hidden;
        change.setAttribute('aria-expanded', String(!choices.hidden));
      });
      choices.append(
        element(
          'p',
          'What would you like instead? Choose a sourced alternative. Times may shift; review the updated days.',
          'hint',
        ),
      );
      const alternatives = result.options.filter(
        (candidate, index) =>
          !used.has(index) &&
          candidate.kind === option.kind &&
          !view.items.some(
            (item) =>
              item.status !== 'cancelled' &&
              item.title.trim().toLowerCase() === candidate.title.trim().toLowerCase(),
          ),
      );
      alternatives.slice(0, 6).forEach((candidate) => {
        const choose = element('button', candidate.title, 'quiet');
        choose.addEventListener('click', async () => {
          choices.querySelectorAll('button').forEach((button) => (button.disabled = true));
          feedback.textContent = 'Checking how this fits…';
          try {
            renderRecommendations(
              await api('/substitute', {
                method: 'POST',
                body: JSON.stringify({
                  source_url: option.source_url,
                  replacement_url: candidate.source_url,
                }),
              }),
            );
          } catch (error) {
            feedback.textContent = error.message;
            choices.querySelectorAll('button').forEach((button) => (button.disabled = false));
          }
        });
        choices.append(choose);
      });
      if (!alternatives.length)
        choices.append(
          element(
            'p',
            'No unused sourced alternatives remain. Use “Change this plan” below to find a different direction.',
            'hint',
          ),
        );
      actions.append(change);
      row.append(actions, choices);
    } else row.append(actions);
    if (option.kind === 'dining' && option.reservation_url) {
      const reserve = element('a', 'Reserve ↗', 'reserve');
      reserve.href = option.reservation_url;
      reserve.target = '_blank';
      reserve.rel = 'noopener noreferrer';
      reserve.setAttribute('aria-label', 'Reserve at ' + option.title + ' (external booking page)');
      actions.append(reserve);
    }
    row.append(feedback);
    container.append(row);
  };
  if (result.itinerary) {
    const draft = result.itinerary;
    $('research-message').textContent =
      `${draft.planned_count} of ${draft.target_count} new stops. ` +
      (draft.interest_summary ? `Your focus: ${draft.interest_summary}. ` : '') +
      'Suggested times · ' +
      view.trip.timezone;
    if (draft.unfulfilled_must_see?.length)
      $('options').append(
        element('p', 'Could not fit or verify: ' + draft.unfulfilled_must_see.join(', '), 'hint'),
      );
    if (draft.food_summary)
      $('options').append(
        element(
          'p',
          'Food: ' +
            draft.food_summary +
            ' · Getting around: ' +
            (draft.transport_mode || 'walking'),
          'hint',
        ),
      );
    const assumptions = element('details', null, 'draft-evidence');
    assumptions.append(
      element('summary', 'Timing & travel assumptions'),
      element('p', draft.notice),
    );
    $('options').append(assumptions);
    draft.days.forEach((day) => {
      const group = element('section', null, 'day-section draft-day');
      group.append(
        element(
          'h2',
          dayText(day.date) + ' · ' + day.option_indices.length + ' suggestions',
          'day-heading',
        ),
      );
      if (day.existing_item_ids.length)
        group.append(
          element(
            'p',
            day.existing_item_ids.length + ' existing plans kept in your timeline.',
            'hint',
          ),
        );
      const sketch = routeSketch(day.option_indices.map((index) => result.options[index]));
      if (sketch) group.append(sketch);
      day.option_indices.forEach((index, position) =>
        renderOption(
          result.options[index],
          group,
          day.date,
          day.schedule?.find((stop) => stop.option_index === index),
          position + 1,
        ),
      );
      if (day.unfilled_stops)
        group.append(
          element(
            'p',
            day.unfilled_stops +
              ' open slots — no more nearby places fit the checked time windows.',
            'hint',
          ),
        );
      (day.warnings || []).forEach((warning) => group.append(element('p', warning, 'optional')));
      $('options').append(group);
    });
    const changePlan = element('button', 'Change this plan', 'quiet');
    changePlan.addEventListener('click', () => {
      $('research-query').value = 'Plan my trip: ';
      $('research-query').placeholder =
        'What would you like instead? More outdoors, fewer museums…';
      $('research-query').focus();
      $('research-form').scrollIntoView({ block: 'center' });
    });
    $('options').append(changePlan);
  } else result.options.forEach((option) => renderOption(option, $('options')));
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
