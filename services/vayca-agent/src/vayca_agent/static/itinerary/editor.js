'use strict';
const $ = (id) => document.getElementById(id);
const expectedTrip = new URLSearchParams(location.search).get('trip');
const initialHash = location.hash.slice(1);
const initialShareToken = initialHash.startsWith('share:') ? initialHash.slice(6) : '';
const hasExplicitShare = initialHash.startsWith('share:');
const hasExplicitInvite = initialHash.startsWith('invite:');
const initialInviteTokenFromHash = hasExplicitInvite ? initialHash.slice(7) : '';
const sharedStorageKey = 'vayca.itinerary:shared' + (expectedTrip ? ':' + expectedTrip : '');
const ownerStorageKey = 'vayca.itinerary' + (expectedTrip ? ':' + expectedTrip : '');
const invitationStorageKey = 'vayca.itinerary:invite' + (expectedTrip ? ':' + expectedTrip : '');
if (initialHash) {
  if (hasExplicitShare) {
    sessionStorage.removeItem(ownerStorageKey);
    sessionStorage.removeItem(invitationStorageKey);
  } else if (hasExplicitInvite) {
    sessionStorage.removeItem(ownerStorageKey);
    sessionStorage.removeItem(sharedStorageKey);
  } else {
    sessionStorage.removeItem(sharedStorageKey);
    sessionStorage.removeItem(invitationStorageKey);
  }
}
const initialInviteToken = hasExplicitInvite
  ? initialInviteTokenFromHash
  : !initialHash
    ? sessionStorage.getItem(invitationStorageKey) || ''
    : '';
const initialOwnerToken = initialHash && !hasExplicitShare && !hasExplicitInvite ? initialHash : '';
const sharedAccess = Boolean(
  !initialInviteToken &&
    (initialShareToken || (!initialHash && sessionStorage.getItem(sharedStorageKey))),
);
const storageKey = sharedAccess ? sharedStorageKey : ownerStorageKey;
let token = initialInviteToken
  ? ''
  : initialShareToken || initialOwnerToken || sessionStorage.getItem(storageKey) || '';
if (location.hash) {
  history.replaceState(null, '', location.pathname + location.search);
  if (initialInviteToken) sessionStorage.setItem(invitationStorageKey, initialInviteToken);
  else if (token) sessionStorage.setItem(storageKey, token);
}
const offlineDbName = 'vayca.itinerary.v1';
const offlineSchemaVersion = 2;
let offlineDbPromise,
  localMutationVersion = 0,
  refreshAfterLoad = false;
function offlineDb() {
  if (typeof indexedDB === 'undefined') return Promise.resolve(null);
  if (!offlineDbPromise)
    offlineDbPromise = new Promise((resolve, reject) => {
      const request = indexedDB.open(offlineDbName, offlineSchemaVersion);
      request.onupgradeneeded = () => {
        const database = request.result;
        if (!database.objectStoreNames.contains('snapshots'))
          database.createObjectStore('snapshots', { keyPath: 'tripId' });
        if (!database.objectStoreNames.contains('mutations'))
          database.createObjectStore('mutations', { keyPath: 'requestId' });
      };
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
  return offlineDbPromise;
}
function offlineRequest(store, action) {
  return new Promise((resolve, reject) => {
    const request = action(store);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}
async function snapshotId() {
  const value = expectedTrip + ':' + token;
  if (typeof crypto !== 'undefined' && crypto.subtle && typeof TextEncoder !== 'undefined') {
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(value));
    return (
      expectedTrip +
      ':' +
      [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, '0')).join('')
    );
  }
  let hash = 0;
  for (const char of value) hash = (hash * 31 + char.charCodeAt(0)) | 0;
  return expectedTrip + ':' + hash.toString(16);
}
function hasOwn(value, key) {
  return Boolean(value && Object.prototype.hasOwnProperty.call(value, key));
}
function currentBinding() {
  const trip = view?.trip;
  if (!trip || !expectedTrip || trip.id !== expectedTrip) return null;
  if (!hasOwn(trip, 'actor_user_id') || !hasOwn(trip, 'access_mode')) return null;
  return {
    tripId: trip.id,
    actorUserId: trip.actor_user_id || null,
    accessId: hasOwn(trip, 'access_id') ? trip.access_id : null,
    accessMode: trip.access_mode || null,
  };
}
function mutationPath(path) {
  return (
    path.startsWith('/items') ||
    path === '/reorder' ||
    path === '/undo' ||
    path === '/replan/accept' ||
    path.startsWith('/drafts/')
  );
}
function boundBody(body) {
  const binding = currentBinding();
  return binding
    ? {
        ...body,
        trip_id: binding.tripId,
        actor_user_id: binding.actorUserId,
        access_id: binding.accessId,
        access_mode: binding.accessMode,
      }
    : body;
}
async function readSnapshot() {
  const db = await offlineDb();
  if (!db || !expectedTrip) return null;
  const id = await snapshotId();
  const snapshot = await offlineRequest(
    db.transaction('snapshots').objectStore('snapshots'),
    (store) => store.get(id),
  );
  const trip = snapshot?.view?.trip;
  return snapshot?.schemaVersion === offlineSchemaVersion &&
    snapshot?.binding?.tripId === expectedTrip &&
    hasOwn(trip, 'actor_user_id') &&
    hasOwn(trip, 'access_mode')
    ? snapshot
    : null;
}
async function writeSnapshot(snapshot) {
  const db = await offlineDb();
  if (!db || !view?.trip?.id) return;
  const binding = currentBinding();
  if (!binding) return;
  const id = await snapshotId();
  const safeView = {
    trip: { ...view.trip },
    items: view.items.map((item) => ({ ...item })),
    warnings: [...(view.warnings || [])],
  };
  await offlineRequest(db.transaction('snapshots', 'readwrite').objectStore('snapshots'), (store) =>
    store.put({
      tripId: id,
      schemaVersion: offlineSchemaVersion,
      binding,
      snapshotVersion: view.trip.revision,
      savedAt: new Date().toISOString(),
      view: safeView,
    }),
  );
}
async function queuedMutations() {
  const db = await offlineDb();
  if (!db) return [];
  const rows = await offlineRequest(db.transaction('mutations').objectStore('mutations'), (store) =>
    store.getAll(),
  );
  const binding = currentBinding();
  if (!binding) return [];
  const credentialId = await snapshotId();
  const eligible = [];
  for (const row of rows) {
    if (!['queued', 'conflict'].includes(row.status)) continue;
    const valid =
      row.schemaVersion === offlineSchemaVersion &&
      row.credentialId === credentialId &&
      row.tripId === binding.tripId &&
      row.actorUserId === binding.actorUserId &&
      row.accessId === binding.accessId &&
      row.accessMode === binding.accessMode;
    if (!valid) {
      row.status = 'quarantined';
      row.quarantineReason = 'legacy_or_different_itinerary_scope';
      row.quarantinedAt = new Date().toISOString();
      await updateMutation(row);
      continue;
    }
    eligible.push(row);
  }
  return eligible;
}
async function queueMutation(path, options) {
  const db = await offlineDb();
  const binding = currentBinding();
  if (!db || !binding) return false;
  const body = JSON.parse(options.body);
  const credentialId = await snapshotId();
  await offlineRequest(db.transaction('mutations', 'readwrite').objectStore('mutations'), (store) =>
    store.put({
      requestId: body.request_id || body.expected_revision + ':' + path,
      schemaVersion: offlineSchemaVersion,
      path,
      method: options.method,
      body,
      baseRevision: body.expected_revision || view.trip.revision,
      tripId: binding.tripId,
      actorUserId: binding.actorUserId,
      accessId: binding.accessId,
      accessMode: binding.accessMode,
      credentialId,
      status: 'queued',
      queuedAt: new Date().toISOString(),
    }),
  );
  return true;
}
async function removeMutation(requestId) {
  const db = await offlineDb();
  if (!db) return;
  await offlineRequest(db.transaction('mutations', 'readwrite').objectStore('mutations'), (store) =>
    store.delete(requestId),
  );
}
function syncText(text) {
  const status = $('sync-status');
  if (status) status.textContent = text;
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
  loading = false,
  savingDay = false,
  reorderMode = false,
  savingReorder = false,
  pendingReorder = false,
  recalculationDay = null,
  pointerDrag = null,
  replanBusy = false,
  askBusy = false,
  replacementTargetId = null;
let assistantMode = 'ask';
const form = $('plan-form');
const replanForm = $('replan-form');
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
function clockAt(timestamp, zone) {
  try {
    return new Intl.DateTimeFormat('en-US', {
      hour: 'numeric',
      minute: '2-digit',
      timeZone: zone || 'UTC',
    }).format(new Date(timestamp));
  } catch {
    return '';
  }
}
function durationText(minutes) {
  return [
    Math.floor(minutes / 60) ? Math.floor(minutes / 60) + 'h' : '',
    minutes % 60 ? (minutes % 60) + 'm' : '',
  ]
    .filter(Boolean)
    .join(' ');
}
function tripDates(start, end) {
  const dates = [];
  const cursor = new Date(start.slice(0, 10) + 'T12:00:00Z');
  const last = new Date(end.slice(0, 10) + 'T12:00:00Z');
  while (cursor <= last) {
    dates.push(cursor.toISOString().slice(0, 10));
    cursor.setUTCDate(cursor.getUTCDate() + 1);
  }
  return dates;
}
function dateAt(timestamp, zone) {
  try {
    return new Intl.DateTimeFormat('en-CA', {
      timeZone: zone || 'UTC',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
    }).format(new Date(timestamp));
  } catch {
    return null;
  }
}
function tripToday() {
  const now = Date.now();
  const scheduled = view.items
    .filter(
      (item) =>
        item.status !== 'cancelled' &&
        item.status !== 'completed' &&
        item.status !== 'idea' &&
        Number.isFinite(Date.parse(item.starts_at || '')),
    )
    .sort((a, b) => Date.parse(a.starts_at) - Date.parse(b.starts_at));
  const distinctStarts = [...new Set(scheduled.map((item) => Date.parse(item.starts_at)))];
  const current = scheduled.find((item) => {
    const startsAt = Date.parse(item.starts_at);
    if (startsAt > now) return false;
    const endsAt = Date.parse(item.ends_at || '');
    const inferredEnd = distinctStarts.find((start) => start > startsAt);
    const currentUntil = Number.isFinite(endsAt) ? endsAt : inferredEnd;
    return currentUntil === undefined || now < currentUntil;
  });
  const next = scheduled.find((item) => Date.parse(item.starts_at) > now);
  return dateAt(now, (current || next)?.timezone || view.trip.timezone) || dateAt(now, 'UTC');
}
let nowStopForActions = null;
let nowStopIsCurrent = false;
let liveWeather = null;
let checkingWeather = false;
let weatherOptInRevision = null;
let lastLiveInteractionAt = 0;
function renderLiveWeather() {
  const status = $('now-weather-status');
  if (!status) return;
  if (!liveWeather) {
    status.hidden = true;
    return;
  }
  status.hidden = false;
  if (!['available', 'stale'].includes(liveWeather.status) || !liveWeather.forecast) {
    status.textContent =
      (liveWeather.message || 'Weather is unavailable right now.') +
      ' Your itinerary has not changed.';
    return;
  }
  const forecast = liveWeather.forecast;
  const details = [forecast.summary];
  if (Number.isFinite(forecast.temperature_c))
    details.push(Math.round(forecast.temperature_c) + '°C');
  if (Number.isFinite(forecast.precipitation_probability))
    details.push(Math.round(forecast.precipitation_probability * 100) + '% rain chance');
  const fetched = forecast.fetched_at ? new Date(forecast.fetched_at) : null;
  const updated =
    fetched && Number.isFinite(fetched.getTime())
      ? new Intl.DateTimeFormat('en-US', { hour: 'numeric', minute: '2-digit' }).format(fetched)
      : 'just now';
  const freshness = liveWeather.status === 'stale' ? ' · may be out of date' : '';
  const source = forecast.source ? ' · ' + forecast.source : '';
  const autoRefresh =
    weatherOptInRevision === view?.trip?.revision ? ' · refreshes while this trip is open' : '';
  const forecastFor =
    liveWeather.forecast_for === 'now'
      ? 'now'
      : liveWeather.forecast_for === 'today'
        ? "today's outlook"
        : liveWeather.forecast_for
          ? 'at ' + clockText(liveWeather.forecast_for) + ' ' + (liveWeather.timezone_label || '')
          : '';
  status.textContent = [
    [liveWeather.stop_title ? 'Near ' + liveWeather.stop_title : 'Local weather', forecastFor]
      .filter(Boolean)
      .join(' '),
    details.join(' · '),
    'updated ' + updated + freshness + source + autoRefresh,
  ].join(' · ');
}
async function checkLiveWeather({ background = false } = {}) {
  if (checkingWeather || !view || view.trip.access_mode === 'view') return;
  checkingWeather = true;
  const checkedRevision = view.trip.revision;
  const checkedTripId = view.trip.id;
  const button = $('now-weather-check');
  if (!background) {
    button.disabled = true;
    button.textContent = 'Checking…';
    liveWeather = null;
    $('now-weather-status').hidden = false;
    $('now-weather-status').textContent = 'Checking local weather…';
  }
  try {
    const result = await api('/live/weather');
    if (view?.trip?.revision !== checkedRevision || view?.trip?.id !== checkedTripId) {
      liveWeather = null;
      return;
    }
    liveWeather = result;
    if (['available', 'stale'].includes(liveWeather.status) && view.trip.revision)
      weatherOptInRevision = checkedRevision;
  } catch (_error) {
    liveWeather = { status: 'unavailable' };
  } finally {
    checkingWeather = false;
    if (!background) {
      button.disabled = false;
      button.textContent = 'Check local weather';
    }
    renderLiveWeather();
  }
}
function updateNowStatus() {
  const status = $('now-status');
  const actions = $('now-actions');
  if (!status || !view?.trip) return;
  const now = Date.now();
  const scheduled = view.items
    .filter((item) => {
      if (
        !item.starts_local ||
        item.status === 'cancelled' ||
        item.status === 'completed' ||
        item.status === 'idea'
      )
        return false;
      const startsAt = Date.parse(item.starts_at || '');
      if (!Number.isFinite(startsAt)) return false;
      const sameDay =
        dateAt(now, item.timezone || view.trip.timezone) === item.starts_local.slice(0, 10);
      const endsAt = Date.parse(item.ends_at || '');
      return sameDay || (startsAt <= now && Number.isFinite(endsAt) && now < endsAt);
    })
    .sort((a, b) => Date.parse(a.starts_at) - Date.parse(b.starts_at));
  const distinctStarts = [...new Set(scheduled.map((item) => Date.parse(item.starts_at)))];
  const current = scheduled.find((item) => {
    const startsAt = Date.parse(item.starts_at);
    if (startsAt > now) return false;
    const endsAt = Date.parse(item.ends_at || '');
    const inferredEnd = distinctStarts.find((start) => start > startsAt);
    const currentUntil = Number.isFinite(endsAt) ? endsAt : inferredEnd;
    return currentUntil === undefined || now < currentUntil;
  });
  const next = scheduled.find((item) => Date.parse(item.starts_at) > now);
  nowStopForActions = current || next || null;
  nowStopIsCurrent = Boolean(current);
  const selectedDay = $('day')?.value;
  const activeOnSelectedDay =
    nowStopIsCurrent &&
    Date.parse(nowStopForActions.ends_at || '') > now &&
    dateAt(now, nowStopForActions.timezone || view.trip.timezone) === selectedDay;
  const showToday =
    selectedDay === 'all' ||
    nowStopForActions?.starts_local?.slice(0, 10) === selectedDay ||
    activeOnSelectedDay;
  const activeTrip = !['completed', 'archived'].includes(view.trip.status);
  const travelMinutes = Number(next?.travel_minutes);
  const leaveAt =
    Number.isFinite(travelMinutes) && travelMinutes > 0
      ? Date.parse(next.starts_at) - travelMinutes * 60_000
      : null;
  const leaveText =
    leaveAt == null
      ? ''
      : ` · leave ${leaveAt <= now ? 'now' : 'around ' + clockAt(leaveAt, next.timezone)} using the saved ${next.travel_mode || 'route'} estimate`;
  const currentText = current ? `Now · ${current.title}` : '';
  const nextText = next
    ? `Up next · ${next.title} at ${clockText(next.starts_local)} ${next.timezone_label || ''}${leaveText}`.trim()
    : '';
  const scheduleText = [currentText, nextText].filter(Boolean).join(' · ');
  const label =
    activeTrip && showToday && scheduleText
      ? `${scheduleText} · based on saved itinerary times, not live tracking.`
      : '';
  if (status.textContent !== label) status.textContent = label;
  status.hidden = !label;
  if (actions) actions.hidden = !label || view.trip.access_mode === 'view';
  renderLiveFlightChanges(activeTrip, selectedDay);
  $('timeline')
    ?.querySelectorAll('details[data-item-id]')
    .forEach((row) => {
      row.querySelector('.now-indicator')?.remove();
      const item =
        selectedDay && selectedDay !== 'unscheduled' && nowStopForActions?.id === row.dataset.itemId
          ? nowStopForActions
          : null;
      if (item) {
        const copy = row.querySelector('.summary-copy');
        const badge = element('span', current ? 'Now' : 'Up next', 'now-indicator');
        badge.setAttribute('aria-label', current ? 'Scheduled now' : 'Next scheduled stop');
        copy?.append(badge);
      }
    });
  renderLiveWeather();
}
function renderLiveFlightChanges(activeTrip, selectedDay) {
  const container = $('live-flight-changes');
  if (!container?.replaceChildren || !view?.trip) return;
  const items = new Map(view.items.map((item) => [item.id, item]));
  const changes = activeTrip
    ? (view.trip.flight_changes || []).filter((change) => {
        const item = items.get(change.item_id);
        return (
          item?.kind === 'flight' &&
          (selectedDay === 'all' || item.starts_local?.slice(0, 10) === selectedDay)
        );
      })
    : [];
  container.replaceChildren();
  container.hidden = !changes.length;
  changes.forEach((change) => {
    const delay = Number(change.delay_minutes);
    const description =
      change.status === 'cancelled'
        ? `Flight ${change.flight_number} was reported cancelled.`
        : change.status === 'diverted'
          ? `Flight ${change.flight_number} was reported diverted.`
          : `Flight ${change.flight_number} was reported delayed${Number.isFinite(delay) && delay >= 15 ? ' by about ' + delay + ' minutes' : ''}.`;
    const row = element('p', null, 'live-flight-change');
    row.append(element('strong', description));
    const observed = Date.parse(change.last_observed_at || '');
    if (Number.isFinite(observed)) {
      const stale = Date.now() - observed > 6 * 60 * 60 * 1000 ? ' · may be out of date' : '';
      row.append(
        element('small', `Provider update: ${new Date(observed).toLocaleString()}${stale}`),
      );
    }
    container.append(row);
  });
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
function authorizationToken() {
  return sharedAccess ? 'share:' + token : token;
}
async function api(path = '', options = {}) {
  const isMutation = Boolean(options.method && options.method !== 'GET' && mutationPath(path));
  if (isMutation) localMutationVersion++;
  const requestOptions = { ...options };
  if (isMutation && typeof options.body === 'string') {
    try {
      requestOptions.body = JSON.stringify(boundBody(JSON.parse(options.body)));
    } catch (_error) {
      requestOptions.body = options.body;
    }
  }
  let response;
  try {
    response = await fetch('/itinerary/api' + path, {
      ...requestOptions,
      cache: 'no-store',
      headers: {
        Authorization: 'Bearer ' + authorizationToken(),
        'Content-Type': 'application/json',
      },
    });
  } catch (error) {
    if (isMutation) {
      const queued = await queueMutation(path, requestOptions);
      if (queued) {
        const offlineError = new Error('Offline. Your VAYCA plan change is queued to sync.');
        offlineError.queued = true;
        throw offlineError;
      }
    }
    throw error;
  }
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
let shareBusy = false;
function shareAudience() {
  if ($('share-audience-person')?.checked) return 'person';
  if ($('share-audience-group')?.checked) return 'group';
  return 'link';
}
function shareAccessMode() {
  return $('share-access-edit')?.checked ? 'edit' : 'view';
}
function syncShareOptions() {
  const audience = shareAudience();
  const edit = $('share-access-edit');
  const view = $('share-access-view');
  const allowSave = $('share-allow-save');
  const allowCopy = $('share-allow-copy');
  const recipientField = $('share-recipient-field');
  const recipient = $('share-recipient');
  if (edit) edit.disabled = audience === 'link';
  if (allowSave) {
    allowSave.disabled = audience === 'link';
    if (allowSave.disabled) allowSave.checked = false;
  }
  if (allowCopy) {
    allowCopy.disabled = audience === 'link';
    if (allowCopy.disabled) allowCopy.checked = false;
  }
  if (audience === 'link' && view) view.checked = true;
  if (recipientField) recipientField.hidden = audience !== 'person';
  if (recipient) recipient.required = audience === 'person';
  const help = $('share-access-help');
  if (help)
    help.textContent =
      audience === 'link'
        ? 'Anyone with a link is view-only. Choose a person or group to grant more access.'
        : audience === 'person'
          ? 'Only the selected WhatsApp identity can claim this invitation. You can revoke access any time.'
          : 'Recipients need a VAYCA account and the invitation. You can revoke access any time.';
}
async function loadShareRecipients() {
  const selector = $('share-recipient');
  if (!selector || selector.dataset.loaded === 'true') return;
  selector.disabled = true;
  selector.replaceChildren(
    Object.assign(document.createElement('option'), { textContent: 'Loading recipients…' }),
  );
  try {
    const result = await api('/share-recipients');
    const recipients = Array.isArray(result.recipients) ? result.recipients : [];
    selector.replaceChildren(
      Object.assign(document.createElement('option'), {
        value: '',
        textContent: recipients.length ? 'Choose a recipient' : 'No linked WhatsApp recipients yet',
      }),
      ...recipients.map((recipient) => {
        const option = document.createElement('option');
        option.value = recipient.user_id;
        option.textContent = recipient.display_name;
        return option;
      }),
    );
    selector.dataset.loaded = 'true';
  } catch (error) {
    selector.replaceChildren(
      Object.assign(document.createElement('option'), {
        value: '',
        textContent: error.message || 'Could not load recipients',
      }),
    );
  } finally {
    selector.disabled = false;
  }
}
function shareAudienceLabel(audience) {
  return (
    { link: 'Anyone with link', person: 'One person', group: 'Whole group' }[audience] || 'Share'
  );
}
function shareAccessLabel(mode) {
  return mode === 'edit' ? 'Edit access' : 'View access';
}
function shareExpiryLabel(share) {
  if (share?.revoked_at) return 'Revoked';
  if (!share?.expires_at) return 'Forever · until revoked';
  const date = new Date(share.expires_at);
  return Number.isNaN(date.valueOf())
    ? 'Expires later'
    : 'Expires ' + date.toLocaleDateString(undefined, { dateStyle: 'medium' });
}
function privateLinkUrl() {
  if (!token || sharedAccess || !expectedTrip) return '';
  const base = new URL(location.pathname + location.search, location.origin || 'http://localhost');
  base.searchParams.set('trip', expectedTrip);
  base.hash = token;
  return base.toString();
}
function setPrivateLinkFromUrl(url) {
  const parsed = new URL(url, location.origin || 'http://localhost');
  const replacement = parsed.hash.slice(1);
  if (!replacement || replacement.startsWith('share:') || replacement.startsWith('invite:'))
    throw new Error('The server returned an invalid private link.');
  token = replacement;
  sessionStorage.setItem(storageKey, token);
  history.replaceState(null, '', parsed.pathname + parsed.search);
  return parsed.toString();
}
async function copyInput(inputId, messageId, successText) {
  const input = $(inputId);
  const message = $(messageId);
  if (!input?.value || !message) return;
  try {
    if (typeof navigator === 'undefined' || !navigator.clipboard?.writeText)
      throw new Error('clipboard unavailable');
    await navigator.clipboard.writeText(input.value);
    message.textContent = successText;
  } catch (_error) {
    input.focus();
    input.select();
    message.textContent = 'Select the link above and copy it.';
  }
}
function renderShareList(result) {
  const container = $('share-list-items');
  if (!container) return;
  const shares = Array.isArray(result?.shares) ? result.shares : [];
  container.replaceChildren();
  if (!shares.length) {
    container.append(element('p', 'No active shares yet.', 'empty'));
    return;
  }
  shares.forEach((share) => {
    const row = element('article', null, 'share-row');
    const heading = element(
      'h4',
      shareAudienceLabel(share.audience) + ' · ' + shareAccessLabel(share.access_mode),
    );
    const details = [shareExpiryLabel(share)];
    if (share.recipient_name) details.push('For ' + share.recipient_name);
    if (share.can_save) details.push('Can save');
    if (share.can_copy) details.push('Can make a private copy');
    if (share.created_at) {
      const created = new Date(share.created_at);
      if (!Number.isNaN(created.valueOf()))
        details.push('Created ' + created.toLocaleDateString(undefined, { dateStyle: 'medium' }));
    }
    if (share.audience !== 'link' && share.max_claims != null)
      details.push((share.claims_count || 0) + ' of ' + share.max_claims + ' claimed');
    row.append(heading, element('p', details.join(' · '), 'hint'));
    const revoke = element('button', share.revoked_at ? 'Revoked' : 'Revoke', 'quiet');
    revoke.type = 'button';
    revoke.disabled = Boolean(share.revoked_at);
    if (!share.revoked_at)
      revoke.addEventListener('click', () => revokeShare(share.grant_id, revoke));
    row.append(revoke);
    container.append(row);
  });
}
async function loadShares() {
  const message = $('share-list-message');
  if (message) message.textContent = 'Loading shares…';
  try {
    const result = await api('/shares');
    renderShareList(result);
    if (message) message.textContent = '';
  } catch (error) {
    if (message) message.textContent = error.message;
  }
}
async function revokeShare(grantId, button) {
  if (!grantId || shareBusy) return;
  shareBusy = true;
  if (button) button.disabled = true;
  const message = $('share-list-message');
  if (message) message.textContent = 'Revoking this share…';
  try {
    await api('/shares/' + encodeURIComponent(grantId), { method: 'DELETE' });
    await loadShares();
  } catch (error) {
    if (message) message.textContent = error.message;
    if (button) button.disabled = false;
  } finally {
    shareBusy = false;
  }
}
async function createShare() {
  if (shareBusy) return;
  shareBusy = true;
  const button = $('create-share-link');
  const message = $('share-message');
  if (button) button.disabled = true;
  if (message) message.textContent = 'Creating your share…';
  const audience = shareAudience();
  const accessMode = audience === 'link' ? 'view' : shareAccessMode();
  const recipientUserId = audience === 'person' ? $('share-recipient')?.value || '' : '';
  const lifetime = $('share-lifetime')?.value || '';
  if (audience === 'person' && !recipientUserId) {
    if (message) message.textContent = 'Choose a verified WhatsApp recipient first.';
    shareBusy = false;
    if (button) button.disabled = false;
    return;
  }
  try {
    const result = await api('/share', {
      method: 'POST',
      body: JSON.stringify({
        audience,
        recipient_user_id: recipientUserId || null,
        access_mode: accessMode,
        allow_save: audience !== 'link' && Boolean($('share-allow-save')?.checked),
        allow_copy: audience !== 'link' && Boolean($('share-allow-copy')?.checked),
        expires_in_seconds: lifetime ? Number(lifetime) : null,
      }),
    });
    if (!result.share_url) throw new Error('The server did not return a share link.');
    $('share-url').value = result.share_url || '';
    $('share-result').hidden = false;
    const granted = [
      $('share-allow-save')?.checked ? 'save' : '',
      $('share-allow-copy')?.checked ? 'make a private copy' : '',
    ]
      .filter(Boolean)
      .join(' and ');
    if (message)
      message.textContent =
        shareAccessLabel(accessMode) +
        (audience === 'person'
          ? ' for ' + $('share-recipient')?.selectedOptions?.[0]?.textContent
          : '') +
        (granted ? ' · can ' + granted : '') +
        ' ready · ' +
        shareExpiryLabel(result) +
        '. Access can be revoked from this dialog.';
    await loadShares();
  } catch (error) {
    $('share-result').hidden = false;
    if (message) message.textContent = error.message;
  } finally {
    shareBusy = false;
    if (button) button.disabled = false;
  }
}
async function preservePrivateLink(rotate = false) {
  if (shareBusy) return;
  shareBusy = true;
  const button = rotate ? $('reset-private-links') : $('preserve-private-link');
  const message = $('preserve-message');
  if (button) button.disabled = true;
  if (message)
    message.textContent = rotate ? 'Resetting private links…' : 'Preserving your private link…';
  try {
    const result = await api('/preserve', {
      method: 'POST',
      body: JSON.stringify({ rotate }),
    });
    const link = setPrivateLinkFromUrl(result.url || '');
    $('private-url').value = link;
    if (message)
      message.textContent = rotate
        ? 'Private links reset. Previous owner links were revoked.'
        : 'Private link preserved until you reset it.';
    await load();
    await loadShares();
  } catch (error) {
    if (message) message.textContent = error.message;
  } finally {
    shareBusy = false;
    if (button) button.disabled = false;
  }
}
async function openShareDialog() {
  const dialog = $('share-dialog');
  if (!dialog || sharedAccess) return;
  $('share-url').value = '';
  $('share-result').hidden = true;
  $('share-message').textContent = '';
  $('private-url').value = privateLinkUrl();
  $('preserve-message').textContent = '';
  syncShareOptions();
  if (dialog.showModal && !dialog.open) dialog.showModal();
  await loadShares();
}
$('share-trip')?.addEventListener('click', openShareDialog);
['share-audience-link', 'share-audience-person', 'share-audience-group'].forEach((id) =>
  $(id)?.addEventListener('change', () => {
    syncShareOptions();
    if (shareAudience() === 'person') void loadShareRecipients();
  }),
);
$('create-share-link')?.addEventListener('click', createShare);
$('copy-share-link')?.addEventListener('click', () =>
  copyInput('share-url', 'share-message', 'Copied. Access can be revoked from this dialog.'),
);
$('preserve-private-link')?.addEventListener('click', () => preservePrivateLink(false));
$('reset-private-links')?.addEventListener('click', () => preservePrivateLink(true));
$('copy-private-link')?.addEventListener('click', () =>
  copyInput('private-url', 'preserve-message', 'Private link copied.'),
);
function invitationDateText(value) {
  if (!value) return '';
  const text = String(value);
  const day = text.slice(0, 10);
  const date = /^\d{4}-\d{2}-\d{2}$/.test(day) ? new Date(day + 'T12:00:00Z') : new Date(text);
  return Number.isNaN(date.valueOf())
    ? ''
    : new Intl.DateTimeFormat('en-US', {
        month: 'short',
        day: 'numeric',
        year: 'numeric',
        timeZone: 'UTC',
      }).format(date);
}
async function loadInvitation() {
  const panel = $('invitation-panel');
  const message = $('invitation-message');
  if (!panel || !initialInviteToken) return;
  $('trip-hero').hidden = true;
  $('workspace').hidden = true;
  $('share-trip').hidden = true;
  $('masthead-private').textContent = 'Trip invitation';
  panel.hidden = false;
  if (message) message.textContent = 'Checking this invitation…';
  try {
    const response = await fetch('/itinerary/api/invitation', {
      cache: 'no-store',
      headers: {
        Authorization: 'Bearer invite:' + initialInviteToken,
        'Content-Type': 'application/json',
      },
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || 'This invitation is unavailable.');
    const preview = data.preview && typeof data.preview === 'object' ? data.preview : data;
    const trip = preview.trip && typeof preview.trip === 'object' ? preview.trip : preview;
    const name =
      preview.trip_name || trip.name || trip.destination || preview.title || 'Shared itinerary';
    const starts = trip.starts_on || preview.starts_on;
    const ends = trip.ends_on || preview.ends_on;
    const dates = [invitationDateText(starts), invitationDateText(ends)]
      .filter(Boolean)
      .filter((date, index, values) => index === 0 || date !== values[0])
      .join(' – ');
    const days = Array.isArray(preview.days)
      ? preview.days.length + ' day' + (preview.days.length === 1 ? '' : 's')
      : Number.isFinite(preview.days)
        ? preview.days + ' day' + (preview.days === 1 ? '' : 's')
        : '';
    const inviter = preview.inviter_name ? 'Shared by ' + preview.inviter_name : '';
    $('invitation-trip').textContent = name;
    $('invitation-details').textContent =
      [trip.destination && trip.destination !== name ? trip.destination : '', dates, days, inviter]
        .filter(Boolean)
        .join(' · ') || 'A VAYCA itinerary is ready for your review.';
    const accessMode = data.access_mode || preview.access_mode || 'view';
    const permissions = data.permission_set || preview.permission_set || {};
    $('invitation-access').textContent = [
      accessMode === 'edit' ? 'Edit plans' : 'View plans',
      permissions.save ? 'can save' : '',
      permissions.copy ? 'can make a private copy' : '',
    ]
      .filter(Boolean)
      .join(' · ');
    const maxClaims = data.max_claims ?? preview.max_claims;
    $('invitation-claims').textContent =
      maxClaims == null
        ? 'Verified VAYCA recipients'
        : 'Up to ' + maxClaims + ' verified recipient' + (maxClaims === 1 ? '' : 's');
    $('invitation-expires').textContent =
      invitationDateText(data.expires_at || preview.expires_at) || 'Until revoked';
    $('invitation-command').textContent = 'accept trip ' + initialInviteToken;
    $('invitation-preview').hidden = false;
    if (message) message.textContent = 'Here is a private preview of the shared trip.';
  } catch (error) {
    $('invitation-preview').hidden = true;
    if (message) message.textContent = error.message;
  }
}
$('copy-invitation-command')?.addEventListener('click', async () => {
  const command = $('invitation-command')?.textContent || '';
  const message = $('invitation-message');
  if (!command || !message) return;
  try {
    if (typeof navigator === 'undefined' || !navigator.clipboard?.writeText)
      throw new Error('clipboard unavailable');
    await navigator.clipboard.writeText(command);
    message.textContent = 'Copied. Send that instruction in your own VAYCA conversation.';
  } catch (_error) {
    message.textContent = 'Copy this instruction into your VAYCA conversation: ' + command;
  }
});
let duplicateBusy = false;
function openDuplicateDialog() {
  const dialog = $('duplicate-dialog');
  if (!dialog || duplicateBusy) return;
  renderDuplicateReview();
  if (dialog.showModal && !dialog.open) dialog.showModal();
  $('duplicate-groups')?.querySelector('input')?.focus();
}
$('review-duplicates')?.addEventListener('click', openDuplicateDialog);
$('duplicate-cancel')?.addEventListener('click', () => $('duplicate-dialog')?.close());
$('duplicate-keep')?.addEventListener('click', () => $('duplicate-dialog')?.close());
$('duplicate-form')?.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (duplicateBusy) return;
  const itemIds = [
    ...$('duplicate-groups').querySelectorAll('input[data-duplicate-id]:checked'),
  ].map((input) => input.dataset.duplicateId);
  const message = $('duplicate-message');
  if (!itemIds.length) {
    message.textContent = 'Select at least one duplicate to hide.';
    return;
  }
  duplicateBusy = true;
  $('duplicate-submit').disabled = true;
  message.textContent = 'Cleaning up the saved view…';
  try {
    await api('/duplicates/cleanup', {
      method: 'POST',
      body: JSON.stringify({
        item_ids: itemIds,
        expected_revision: view.trip.revision,
        request_id: crypto.randomUUID(),
      }),
    });
    $('duplicate-dialog').close();
    await load();
    $('message').textContent =
      'Hidden ' +
      itemIds.length +
      ' exact duplicate' +
      (itemIds.length === 1 ? '' : 's') +
      '. No reservations were changed.';
  } catch (error) {
    message.textContent = error.message;
  } finally {
    duplicateBusy = false;
    $('duplicate-submit').disabled = false;
  }
});
let flushing = false;
let activeSection = 'plan';
let mapFilter = 'plan';
let tripActionBusy = false;
let tripMemorySaveBusy = false;
let memoryDismissed = false;
let memoryPhotoObjectURL = null;
let memoryPhotoTripId = null;
async function updateMutation(row) {
  const db = await offlineDb();
  if (!db) return;
  await offlineRequest(db.transaction('mutations', 'readwrite').objectStore('mutations'), (store) =>
    store.put(row),
  );
}
function conflictChoice(row) {
  $('message').textContent = 'This offline change conflicts with a newer itinerary version. ';
  const retry = element('button', 'Keep my change', 'quiet');
  retry.addEventListener('click', async () => {
    row.status = 'queued';
    await updateMutation(row);
    $('message').textContent = '';
    await flushMutations();
  });
  const discard = element('button', 'Use server version', 'quiet');
  discard.addEventListener('click', async () => {
    await removeMutation(row.requestId);
    $('message').textContent = '';
    await load();
  });
  $('message').append(retry, discard);
}
async function flushMutations() {
  if (flushing || (typeof navigator !== 'undefined' && navigator.onLine === false) || !token)
    return;
  flushing = true;
  let changed = false;
  try {
    for (const row of await queuedMutations()) {
      if (row.status === 'conflict') {
        conflictChoice(row);
        break;
      }
      try {
        const response = await fetch('/itinerary/api' + row.path, {
          method: row.method,
          cache: 'no-store',
          headers: {
            Authorization: 'Bearer ' + authorizationToken(),
            'Content-Type': 'application/json',
          },
          body: JSON.stringify(row.body),
        });
        if (response.status === 409) {
          row.status = 'conflict';
          row.conflictAt = new Date().toISOString();
          await updateMutation(row);
          conflictChoice(row);
          break;
        }
        if (response.status === 401 || response.status === 403) {
          row.status = 'quarantined';
          row.quarantineReason = 'access_rejected';
          row.quarantinedAt = new Date().toISOString();
          await updateMutation(row);
          break;
        }
        if (!response.ok) break;
        await removeMutation(row.requestId);
        if (row.path === '/reorder') pendingReorder = false;
        changed = true;
      } catch (_error) {
        break;
      }
    }
    if (changed) await load();
  } finally {
    flushing = false;
  }
}
function renderCachedView(cached) {
  view = cached.view;
  $('workspace').hidden = false;
  $('trip-name').textContent = view.trip.destination || view.trip.name;
  $('dates').textContent =
    dayText(view.trip.starts_on, { month: 'short', day: 'numeric' }) +
    (view.trip.ends_on !== view.trip.starts_on
      ? ' - ' + dayText(view.trip.ends_on, { month: 'short', day: 'numeric' })
      : '') +
    ', ' +
    view.trip.starts_on.slice(0, 4);
  $('subtitle').textContent = 'Offline copy · changes sync when you reconnect.';
  $('add').hidden =
    sharedAccess || (!view.items.some((item) => item.editable) && view.trip.access_mode === 'view');
  $('day').replaceChildren(new Option('Full trip', 'all'));
  const days = tripDates(view.trip.starts_on, view.trip.ends_on)
    .concat(view.items.map((item) => item.starts_local?.slice(0, 10)).filter(Boolean))
    .filter((day, index, days) => days.indexOf(day) === index)
    .sort();
  days.forEach((day) =>
    $('day').add(new Option(day === tripToday() ? 'Today' : dayText(day), day)),
  );
  $('day').add(new Option('Unscheduled', 'unscheduled'));
  $('day').value = days.includes(tripToday()) ? tripToday() : days[0] || 'all';
  renderDayTabs();
  $('warnings').replaceChildren(...(view.warnings || []).map((warning) => element('p', warning)));
  renderRecommendations(null);
  renderReplan();
  renderQuestionOptions(null);
  renderMap();
  render();
  renderShareControl();
  syncText('Offline · last synced ' + new Date(cached.savedAt).toLocaleString());
}

function setSection(section = 'plan') {
  activeSection = ['plan', 'map', 'saved', 'details'].includes(section) ? section : 'plan';
  const sections = {
    plan: 'day-plan-view',
    map: 'map-view',
    saved: 'saved-view',
    details: 'details-view',
  };
  $('workspace').dataset.activeSection = activeSection;
  if (document.body?.dataset) document.body.dataset.activeSection = activeSection;
  Object.entries(sections).forEach(([key, id]) => {
    const node = $(id);
    if (node) node.hidden = key !== activeSection;
  });
  const tabs = $('trip-tabs');
  if (tabs?.querySelectorAll) {
    tabs.querySelectorAll('[data-section]').forEach((tab) => {
      const selected = tab.dataset.section === activeSection;
      tab.setAttribute('aria-selected', String(selected));
      tab.tabIndex = selected ? 0 : -1;
    });
  }
  $('mobile-dock')
    ?.querySelectorAll('[data-section-link]')
    .forEach((link) => {
      if (link.dataset.sectionLink === activeSection) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    });
  if (activeSection === 'map') renderMap();
}

function syncMapDays() {
  const select = $('map-day');
  if (!select || !view?.trip) return;
  const dates = [
    ...new Set([
      ...tripDates(view.trip.starts_on, view.trip.ends_on),
      ...view.items.map((item) => item.starts_local?.slice(0, 10)).filter(Boolean),
      ...(view.recommendations?.itinerary?.days.map((day) => day.date) || []),
    ]),
  ].sort();
  const previous = select.value;
  const currentDay = tripToday();
  select.replaceChildren(...dates.map((date) => new Option(dayText(date), date)));
  select.value = dates.includes(previous)
    ? previous
    : dates.includes(currentDay)
      ? currentDay
      : dates.includes($('day').value)
        ? $('day').value
        : dates[0] || '';
  select.disabled = mapFilter === 'saved' || !dates.length;
}

function friendVisitLabel(count) {
  const visits = Number(count);
  if (!Number.isFinite(visits) || visits <= 0) return '';
  return visits === 1 ? '♥ Shared by a friend' : `♥ ${visits} friends went here`;
}

function renderMap() {
  const content = $('map-content');
  if (!content || !view?.trip) return;
  const friendsButton = $('map-filters')?.querySelector('[data-map-filter="friends"]');
  const visitedButton = $('map-filters')?.querySelector('[data-map-filter="visited"]');
  if (friendsButton) friendsButton.hidden = !view.trip.actor_user_id;
  if (visitedButton) visitedButton.hidden = !view.trip.memory_captured;
  if (!view.trip.actor_user_id && mapFilter === 'friends') mapFilter = 'plan';
  if (!view.trip.memory_captured && mapFilter === 'visited') mapFilter = 'plan';
  $('map-filters')
    ?.querySelectorAll('[data-map-filter]')
    .forEach((button) => {
      button.setAttribute('aria-pressed', String(button.dataset.mapFilter === mapFilter));
    });
  syncMapDays();
  const date = $('map-day').value;
  const visitedItemIds = new Set(
    mapFilter === 'visited'
      ? (view.trip.memory_summary || [])
          .filter((memory) => memory.action === 'visited')
          .map((memory) => memory.item_id)
      : [],
  );
  const items = view.items
    .filter((item) => {
      if (mapFilter === 'saved') return item.status === 'idea';
      if (mapFilter === 'visited')
        return (
          item.status !== 'idea' &&
          item.status !== 'cancelled' &&
          item.kind !== 'flight' &&
          visitedItemIds.has(item.id) &&
          item.starts_local?.slice(0, 10) === date
        );
      if (mapFilter === 'friends')
        return (
          item.status === 'planned' &&
          Number.isFinite(Number(item.friend_visit_count)) &&
          Number(item.friend_visit_count) > 0 &&
          item.starts_local?.slice(0, 10) === date
        );
      return (
        item.status !== 'idea' &&
        item.status !== 'cancelled' &&
        item.kind !== 'flight' &&
        item.starts_local?.slice(0, 10) === date
      );
    })
    .sort(
      (a, b) =>
        (a.starts_local || '').localeCompare(b.starts_local || '') ||
        (a.plan_order ?? 0) - (b.plan_order ?? 0),
    );
  const stops = items.filter((item) => stopLocation(item, view.trip.destination));
  const locations = mapLocations(stops, view.trip.destination);
  const heading = mapFilter === 'saved' ? 'Saved ideas' : date ? dayText(date) : 'Trip days';
  $('map-title').textContent =
    mapFilter === 'saved'
      ? 'Saved places'
      : mapFilter === 'visited'
        ? 'Visited stops'
        : mapFilter === 'friends'
          ? 'Friends’ places'
          : date === tripToday()
            ? 'Today’s route'
            : `Route for ${heading}`;
  $('map-summary').textContent =
    mapFilter === 'saved'
      ? `${locations.length} saved ${locations.length === 1 ? 'place' : 'places'} across this trip.`
      : mapFilter === 'friends'
        ? `${stops.length} planned ${stops.length === 1 ? 'stop' : 'stops'} visited by friends on this day.`
        : mapFilter === 'visited'
          ? `${stops.length} ${stops.length === 1 ? 'stop' : 'stops'} you marked visited on this day.`
          : `${heading} · ${locations.length} mapped ${locations.length === 1 ? 'stop' : 'stops'}.`;
  $('map-message').textContent = stops.length
    ? ''
    : mapFilter === 'saved'
      ? 'Save an idea with a location to see it here.'
      : mapFilter === 'friends'
        ? 'No planned stops on this day have friend visits yet.'
        : mapFilter === 'visited'
          ? 'No stops were marked visited on this day.'
          : 'No mapped stops are planned for this day.';
  content.replaceChildren();
  const map = dayMap(stops, view.recommendations?.itinerary?.transport_mode || 'walking');
  if (map) {
    map.classList.add('map-overview');
    const frame = map.querySelector('iframe');
    if (frame)
      frame.title =
        mapFilter === 'saved'
          ? 'Map of saved trip ideas'
          : mapFilter === 'visited'
            ? 'Map of stops marked visited'
            : 'Map of itinerary stops';
    content.append(map);
  }
  if (!stops.length) return;
  const showSavedEstimates = mapFilter === 'plan' && stops.length === items.length;
  const transferEstimates = showSavedEstimates
    ? stops
        .slice(1)
        .map((item) => ({ minutes: Number(item.travel_minutes), mode: item.travel_mode }))
        .filter((item) => Number.isFinite(item.minutes) && item.minutes > 0)
    : [];
  const transferMinutes = transferEstimates.reduce((total, item) => total + item.minutes, 0);
  const transferModes = [...new Set(transferEstimates.map((item) => item.mode).filter(Boolean))];
  const sheet = element('section', null, 'map-route-sheet');
  sheet.setAttribute('aria-label', 'Route stop summary');
  sheet.append(
    element(
      'p',
      transferEstimates.length
        ? `${stops.length} stops · about ${transferMinutes} min between-stop travel${transferModes.length ? ' · ' + transferModes.join(' + ') : ''} (estimate)`
        : mapFilter === 'visited' || mapFilter === 'friends'
          ? `${stops.length} stops · saved travel estimates are hidden for filtered routes`
          : mapFilter === 'plan' && stops.length !== items.length
            ? `${stops.length} stops · estimates are hidden because some planned stops are unmapped`
            : `${stops.length} stops · travel-time estimates are not saved for this route`,
      'map-route-summary',
    ),
  );
  const route = element('ol', null, 'map-route');
  stops.forEach((item, index) => {
    const row = element('li');
    const stopButton = element('button', String(index + 1), 'map-stop-number');
    stopButton.type = 'button';
    stopButton.setAttribute('aria-label', `Open ${item.title} in itinerary`);
    stopButton.addEventListener('click', () => openMapStop(item));
    row.append(stopButton);
    row.append(
      item.starts_local ? element('time', clockText(item.starts_local)) : element('span', 'Saved'),
    );
    const detail = element('div');
    detail.append(element('strong', item.title));
    if (item.location) detail.append(element('span', item.location));
    const minutes = Number(item.travel_minutes);
    if (showSavedEstimates && index > 0 && Number.isFinite(minutes) && minutes > 0)
      detail.append(
        element(
          'span',
          `${minutes} min ${item.travel_mode || 'travel'} estimate`,
          'map-travel-estimate',
        ),
      );
    const friendLabel = friendVisitLabel(item.friend_visit_count);
    if (friendLabel) {
      const shared = element('span', friendLabel, 'friend-visit-label');
      shared.setAttribute('aria-label', friendLabel);
      detail.append(shared);
    }
    row.append(detail);
    route.append(row);
  });
  sheet.append(route);
  content.append(sheet);
}

function openMapStop(item) {
  if (item.status === 'idea') {
    setSection('saved');
    const card = [...$('saved-ideas').children].find((entry) => entry.dataset.itemId === item.id);
    card?.focus?.();
    card?.scrollIntoView?.({ block: 'center' });
    return;
  }
  const date = item.starts_local?.slice(0, 10);
  if (date) $('day').value = date;
  renderDayTabs();
  render();
  setSection('plan');
  const row = [...$('timeline').querySelectorAll('details[data-item-id]')].find(
    (entry) => entry.dataset.itemId === item.id,
  );
  if (row) {
    row.open = true;
    row.querySelector('summary')?.focus?.();
    row.scrollIntoView?.({ block: 'center' });
  }
}

function renderSavedIdeas() {
  const container = $('saved-ideas');
  if (!container || !view) return;
  const ideas = view.items.filter((item) => item.status === 'idea');
  container.replaceChildren();
  if (!ideas.length) {
    container.append(
      element('p', 'No saved ideas yet. Add a plan when you know what belongs here.', 'empty'),
    );
    return;
  }
  ideas.forEach((item) => {
    const card = element('article', null, 'idea-card');
    card.dataset.itemId = item.id;
    card.tabIndex = -1;
    card.append(element('h3', item.title));
    card.append(element('p', [item.location, item.note].filter(Boolean).join(' · ')));
    if (item.editable) {
      const edit = element('button', 'Edit', 'quiet');
      edit.type = 'button';
      edit.addEventListener('click', () => openEditor(item));
      card.append(edit);
    }
    container.append(card);
  });
}

function renderTripDetails() {
  const container = $('trip-details');
  if (!container || !view?.trip) return;
  const trip = view.trip;
  const dates = trip.starts_on
    ? [
        dayText(trip.starts_on, { month: 'short', day: 'numeric', year: 'numeric' }),
        trip.ends_on && trip.ends_on !== trip.starts_on
          ? dayText(trip.ends_on, { month: 'short', day: 'numeric', year: 'numeric' })
          : null,
      ]
        .filter(Boolean)
        .join(' – ')
    : 'Not set';
  const values = [
    ['Trip', trip.name || trip.destination || 'Your itinerary'],
    ['Destination', trip.destination || 'Not set'],
    ['Dates', dates],
    ['Timezone', trip.timezone || 'Not set'],
    ['Access', trip.access_mode === 'view' ? 'View only' : 'Can edit plans'],
  ];
  const card = element('article', null, 'detail-card');
  const list = element('dl', null, 'detail-list');
  values.forEach(([label, value]) => {
    const row = element('div');
    row.append(element('dt', label), element('dd', value));
    list.append(row);
  });
  card.append(list);
  const protectedItems = view.items.filter((item) => ['booked', 'imported'].includes(item.status));
  if (protectedItems.length) {
    card.append(
      element(
        'p',
        protectedItems.length +
          ' saved commitment' +
          (protectedItems.length === 1 ? '' : 's') +
          ' stay visible here. VAYCA does not make or cancel reservations.',
      ),
    );
  }
  if (
    trip.status === 'completed' &&
    !trip.memory_captured &&
    !(trip.memory_candidates || []).length
  )
    card.append(
      element(
        'p',
        trip.memory_unmatched_count > 0
          ? `${trip.memory_unmatched_count} past, dated ${trip.memory_unmatched_count === 1 ? 'stop has' : 'stops have'} no exact saved place match, so VAYCA will leave ${trip.memory_unmatched_count === 1 ? 'it' : 'them'} out of place memories.`
          : 'No past, dated place stops are ready for a memory. Future plans and unscheduled ideas stay out of travel feedback.',
        'hint',
      ),
    );
  if (trip.status === 'completed') {
    card.append(element('p', 'Trip marked complete.', 'detail-status'));
  } else if (trip.can_complete) {
    const complete = element('button', 'Mark trip complete', 'quiet');
    complete.type = 'button';
    complete.addEventListener('click', () => completeTrip(complete));
    card.append(complete);
  }
  container.replaceChildren(card);
}

function postTripStoryStops(items, summary, captured) {
  const memories = new Map((summary || []).map((memory) => [String(memory.item_id), memory]));
  return (items || [])
    .filter((item) => item.starts_local && item.status !== 'idea' && item.status !== 'cancelled')
    .slice()
    .sort(
      (a, b) =>
        a.starts_local.localeCompare(b.starts_local) || (a.plan_order ?? 0) - (b.plan_order ?? 0),
    )
    .map((item) => {
      const memory = memories.get(String(item.id));
      return {
        item_id: item.id,
        title: item.title,
        location: item.location,
        action:
          memory?.action || (item.kind === 'flight' ? 'flight' : captured ? 'unmarked' : 'planned'),
        shared: Boolean(memory?.shared),
      };
    });
}

function renderPostTripMemory() {
  const panel = $('post-trip-memory');
  const candidates = view?.trip?.memory_candidates || [];
  const summary = view?.trip?.memory_summary || [];
  const captured = Boolean(view?.trip?.memory_captured);
  const visible = Boolean(
    view?.trip?.access_mode === 'owner' &&
      view.trip.status === 'completed' &&
      (captured || !memoryDismissed),
  );
  panel.hidden = !visible;
  if (!visible) return;
  const trip = view.trip;
  const image = $('memory-photo-image');
  if (memoryPhotoTripId !== trip.id) {
    if (memoryPhotoObjectURL) URL.revokeObjectURL(memoryPhotoObjectURL);
    memoryPhotoObjectURL = null;
    memoryPhotoTripId = trip.id;
    image.removeAttribute('src');
    image.hidden = true;
    $('show-memory-photo').hidden = false;
    $('show-memory-photo').disabled = false;
    $('memory-photo-status').textContent = '';
  }
  $('post-trip-memory-photo').hidden = !view.trip.memory_photo_available;
  const title = [trip.name, trip.destination]
    .filter((value, index, values) => value && values.indexOf(value) === index)
    .join(' · ');
  $('post-trip-memory-story-title').textContent = title || 'Your trip';
  $('post-trip-memory-story-dates').textContent = [trip.starts_on, trip.ends_on]
    .filter(Boolean)
    .join(' – ');
  $('post-trip-memory-intro').hidden = captured;
  $('post-trip-memory-form').hidden = captured;
  const recap = $('post-trip-memory-recap');
  recap.hidden = !captured;
  recap.replaceChildren();
  const storyRoute = $('post-trip-memory-route');
  storyRoute.replaceChildren();
  const itemsById = new Map(view.items.map((item) => [item.id, item]));
  const storyStops = postTripStoryStops(view.items, summary, captured);
  $('post-trip-memory-route-title').textContent = 'Trip timeline';
  storyStops.forEach((memory, index) => {
    const row = element('li', null, 'memory-story-stop');
    row.append(element('span', String(index + 1), 'memory-story-number'));
    const item = itemsById.get(memory.item_id);
    row.append(element('time', item?.starts_local ? clockText(item.starts_local) : ''));
    const detail = element('div');
    detail.append(element('strong', memory.title || item?.title || 'Trip stop'));
    if (memory.location || item?.location)
      detail.append(element('span', memory.location || item.location));
    const friendCount = Number(item?.friend_visit_count || 0);
    const context = captured
      ? {
          visited: 'Visited',
          loved: friendCount ? `Loved · ${friendCount} friends went here` : 'Loved',
          skipped: 'Skipped',
          unmarked: 'Not marked',
          planned: 'Planned stop',
          flight: 'Flight',
        }[memory.action]
      : 'Planned stop';
    if (context) detail.append(element('span', context, 'memory-story-context'));
    row.append(detail);
    storyRoute.append(row);
  });
  if (!storyStops.length)
    storyRoute.append(
      element(
        'li',
        captured
          ? 'A trip review is saved; no places were marked.'
          : 'No dated place stops to show yet.',
        'hint',
      ),
    );
  const visited = captured && summary.some((memory) => memory.action === 'visited');
  $('post-trip-memory-map').hidden = !visited;
  if (captured) {
    const counts = summary.reduce(
      (total, item) => ({ ...total, [item.action]: total[item.action] + 1 }),
      { visited: 0, loved: 0, skipped: 0 },
    );
    if (summary.length) {
      recap.append(
        element(
          'p',
          `${counts.visited} visited · ${counts.loved} loved · ${counts.skipped} skipped`,
          'hint',
        ),
      );
    }
    const list = document.createElement('ul');
    list.className = 'memory-recap-list';
    summary.forEach((item) => {
      const row = document.createElement('li');
      const label = { visited: 'Visited', loved: 'Loved', skipped: 'Skipped' }[item.action];
      row.append(element('strong', item.title || item.location || 'Saved place'));
      row.append(
        element(
          'span',
          [label, item.location, item.shared ? 'Shared with friends' : 'Private']
            .filter(Boolean)
            .join(' · '),
        ),
      );
      list.append(row);
    });
    recap.append(list);
    if (!summary.length) {
      recap.append(element('p', 'Your trip review has been saved.', 'hint'));
    }
    if (['relaxed', 'balanced', 'packed'].includes(view.trip.memory_pace_decision))
      recap.append(
        element(
          'p',
          `Saved a ${view.trip.memory_pace_decision} pace preference for future trips.`,
          'hint',
        ),
      );
    else if (view.trip.memory_pace_decision === 'skip')
      recap.append(element('p', 'Your existing pace preference was left unchanged.', 'hint'));
    return;
  }
  const list = $('post-trip-memory-items');
  const coverage = $('post-trip-memory-coverage');
  const unmatched = Number(view.trip.memory_unmatched_count || 0);
  coverage.hidden = !unmatched && candidates.length > 0;
  coverage.textContent = unmatched
    ? `${unmatched} planned ${unmatched === 1 ? 'stop has' : 'stops have'} no exact saved place match and won't be used for place memories.`
    : candidates.length
      ? ''
      : 'No past stop has an exact saved place match. You can still save the pace that worked.';
  list.replaceChildren();
  candidates.forEach((candidate) => {
    const row = element('label', null, 'memory-row');
    const name = [candidate.title, candidate.location].filter(Boolean).join(' · ');
    row.append(element('span', name));
    const choice = document.createElement('select');
    choice.dataset.memoryItemId = candidate.item_id;
    choice.setAttribute(
      'aria-label',
      'What happened at ' + (candidate.title || candidate.location),
    );
    choice.add(new Option('No answer', ''));
    choice.add(new Option('Visited', 'visited'));
    choice.add(new Option('Loved', 'loved'));
    choice.add(new Option('Skipped', 'skipped'));
    row.append(choice);
    list.append(row);
  });
}

async function completeTrip(button) {
  button.disabled = true;
  try {
    await api('/trip/complete', { method: 'POST' });
    await load();
    $('message').textContent =
      'Trip marked complete. Share only the place memories you want VAYCA to remember.';
  } catch (error) {
    $('message').textContent = error.message;
    button.disabled = false;
  }
}

async function revealTripMemoryPhoto() {
  const button = $('show-memory-photo');
  const status = $('memory-photo-status');
  const image = $('memory-photo-image');
  const requestedTripId = view?.trip?.id;
  button.disabled = true;
  status.textContent = 'Loading your selected photo…';
  try {
    const response = await fetch('/itinerary/api/trip/memory-photo', {
      cache: 'no-store',
      headers: { Authorization: 'Bearer ' + authorizationToken() },
    });
    if (!response.ok) throw new Error('Photo is no longer available.');
    const blob = await response.blob();
    if (!blob.type.startsWith('image/')) throw new Error('Photo is no longer available.');
    if (view?.trip?.id !== requestedTripId) return;
    if (memoryPhotoObjectURL) URL.revokeObjectURL(memoryPhotoObjectURL);
    memoryPhotoObjectURL = URL.createObjectURL(blob);
    image.src = memoryPhotoObjectURL;
    image.hidden = false;
    button.hidden = true;
    status.textContent = '';
  } catch (error) {
    if (view?.trip?.id === requestedTripId)
      status.textContent = error.message || 'Photo is no longer available.';
  } finally {
    if (view?.trip?.id === requestedTripId) button.disabled = false;
  }
}

$('post-trip-memory-map').addEventListener('click', () => {
  mapFilter = 'visited';
  setSection('map');
  renderMap();
});

function duplicateItemSummary(item) {
  return [
    item.title,
    item.location,
    item.starts_local ? clockText(item.starts_local) : 'Unscheduled',
    item.status,
  ]
    .filter(Boolean)
    .join(' · ');
}

function renderDuplicateReview() {
  const button = $('review-duplicates');
  const groups = $('duplicate-groups');
  if (!button || !groups) return;
  const review = Array.isArray(view?.duplicate_review) ? view.duplicate_review : [];
  const owner = view?.trip?.access_mode === 'owner';
  button.hidden = !owner || !review.length;
  groups.replaceChildren();
  review.forEach((group, index) => {
    const card = element('section', null, 'duplicate-group');
    card.append(element('h3', 'Keep one copy', 'duplicate-group-title'));
    card.append(element('p', duplicateItemSummary(group.keep), 'duplicate-keep'));
    (group.duplicates || []).forEach((item) => {
      const label = element('label', null, 'duplicate-choice');
      const checkbox = document.createElement('input');
      checkbox.type = 'checkbox';
      checkbox.checked = true;
      checkbox.dataset.duplicateId = item.id;
      checkbox.id = 'duplicate-' + index + '-' + item.id;
      label.append(checkbox, element('span', 'Hide duplicate · ' + duplicateItemSummary(item)));
      card.append(label);
    });
    (group.protected || []).forEach((item) => {
      card.append(element('p', 'Protected copy kept · ' + duplicateItemSummary(item), 'hint'));
    });
    groups.append(card);
  });
}

function renderShareControl() {
  const button = $('share-trip');
  if (!button) return;
  const canShare = Boolean(view?.trip?.can_share) && !sharedAccess;
  button.hidden = !canShare;
  if (canShare) button.textContent = 'Share & preserve';
  const label = $('masthead-private');
  if (label) {
    label.textContent = sharedAccess
      ? 'Shared itinerary · view only'
      : view?.trip?.access_mode === 'owner'
        ? 'Private itinerary'
        : `Shared itinerary · ${view?.trip?.access_mode === 'edit' ? 'can edit' : 'view only'}`;
  }
}

function renderSharedTripActions() {
  const section = $('shared-trip-actions');
  if (!section) return;
  const canSave = Boolean(view?.trip?.can_save) && !sharedAccess;
  const canCopy = Boolean(view?.trip?.can_copy) && !sharedAccess;
  section.hidden = !(canSave || canCopy);
  $('save-shared-trip').hidden = !canSave;
  $('make-trip-mine').hidden = !canCopy;
}

async function saveSharedTrip() {
  if (tripActionBusy) return;
  tripActionBusy = true;
  const button = $('save-shared-trip');
  const message = $('shared-trip-action-message');
  button.disabled = true;
  message.textContent = 'Saving this trip…';
  try {
    const result = await api('/trip/save', { method: 'POST' });
    button.textContent = 'Saved';
    message.textContent = result.already_saved
      ? 'This trip is already in your saved trips.'
      : 'Saved to your trips.';
  } catch (error) {
    message.textContent = error.message;
    button.disabled = false;
  } finally {
    tripActionBusy = false;
  }
}

function openMakeMineDialog() {
  if (!view?.trip?.can_copy || sharedAccess) return;
  $('make-mine-start').value = view.trip.starts_on;
  $('make-mine-end').value = view.trip.ends_on;
  $('make-mine-message').textContent = '';
  $('make-mine-dialog').showModal();
}

async function makeSharedTripMine(event) {
  event.preventDefault();
  if (tripActionBusy) return;
  const starts_on = $('make-mine-start').value;
  const ends_on = $('make-mine-end').value;
  const base_area = $('make-mine-base').value.trim();
  const pace = $('make-mine-pace').value;
  if (!base_area) {
    $('make-mine-message').textContent = 'Enter the area where you will stay.';
    $('make-mine-base').focus();
    return;
  }
  const selectedDuration =
    Date.parse(ends_on + 'T00:00:00Z') - Date.parse(starts_on + 'T00:00:00Z');
  const sourceDuration =
    Date.parse(view.trip.ends_on + 'T00:00:00Z') - Date.parse(view.trip.starts_on + 'T00:00:00Z');
  if (!Number.isFinite(selectedDuration) || selectedDuration !== sourceDuration) {
    $('make-mine-message').textContent = 'Choose dates with the same trip length.';
    return;
  }
  tripActionBusy = true;
  const button = $('make-trip-mine');
  const submit = $('make-mine-submit');
  const message = $('make-mine-message');
  const requestKey = 'vayca.make-mine:' + view.trip.id;
  const fingerprint = JSON.stringify({ starts_on, ends_on, base_area, pace });
  let savedRequest = null;
  try {
    savedRequest = JSON.parse(sessionStorage.getItem(requestKey) || 'null');
  } catch {
    savedRequest = null;
  }
  button.disabled = true;
  submit.disabled = true;
  message.textContent = 'Making your private, personalized copy…';
  try {
    const requestId =
      savedRequest?.fingerprint === fingerprint ? savedRequest.request_id : crypto.randomUUID();
    sessionStorage.setItem(requestKey, JSON.stringify({ fingerprint, request_id: requestId }));
    const result = await api('/trip/copy', {
      method: 'POST',
      body: JSON.stringify({ request_id: requestId, starts_on, ends_on, base_area, pace }),
    });
    if (!result.access_url) throw new Error('The copied trip link is unavailable.');
    location.assign(result.access_url);
  } catch (error) {
    message.textContent = error.message;
    button.disabled = false;
    submit.disabled = false;
  } finally {
    tripActionBusy = false;
  }
}

function renderSecondaryViews() {
  renderSavedIdeas();
  renderTripDetails();
  renderDuplicateReview();
  renderShareControl();
  renderSharedTripActions();
  renderPostTripMemory();
  setSection(activeSection);
}

async function quietLoadIsStale(mutationVersion, interactionAtLoad) {
  const queued = await queuedMutations();
  const active = document.activeElement;
  return (
    mutationVersion !== localMutationVersion ||
    interactionAtLoad !== lastLiveInteractionAt ||
    savingDay ||
    savingReorder ||
    pendingReorder ||
    flushing ||
    tripActionBusy ||
    replanBusy ||
    checkingWeather ||
    shareBusy ||
    document.visibilityState !== 'visible' ||
    document.querySelector?.('dialog[open]') ||
    (active && active !== document.body && active !== document.documentElement) ||
    queued.length > 0
  );
}

async function load({ quiet = false } = {}) {
  if (loading) {
    if (!quiet) refreshAfterLoad = true;
    return;
  }
  if (savingDay) return;
  loading = true;
  const mutationVersion = localMutationVersion;
  const interactionAtLoad = lastLiveInteractionAt;
  const previousView = view;
  try {
    if (!quiet) {
      $('workspace').hidden = true;
      $('trip-name').textContent = 'Loading your itinerary…';
      $('dates').textContent = '';
    }
    if (quiet && (await quietLoadIsStale(mutationVersion, interactionAtLoad))) return null;
    const loadedView = await api();
    if (quiet && (await quietLoadIsStale(mutationVersion, interactionAtLoad))) return null;
    view = loadedView;
    if (expectedTrip && view.trip.id !== expectedTrip) {
      throw new Error(
        'This link does not match the loaded trip. Request a fresh link in WhatsApp.',
      );
    }
    await writeSnapshot(view);
    if (quiet && (await quietLoadIsStale(mutationVersion, interactionAtLoad))) {
      if (mutationVersion === localMutationVersion) view = previousView;
      else if (previousView?.trip?.revision !== view.trip.revision) {
        liveWeather = null;
        weatherOptInRevision = null;
        renderLiveWeather();
      }
      return null;
    }
    if (previousView?.trip?.revision !== view.trip.revision) {
      liveWeather = null;
      weatherOptInRevision = null;
      renderLiveWeather();
    }
    $('message').textContent = '';
    $('workspace').hidden = false;
    $('trip-name').textContent = view.trip.destination || view.trip.name;
    $('dates').textContent =
      dayText(view.trip.starts_on, { month: 'short', day: 'numeric' }) +
      (view.trip.ends_on !== view.trip.starts_on
        ? ' - ' + dayText(view.trip.ends_on, { month: 'short', day: 'numeric' })
        : '') +
      ', ' +
      view.trip.starts_on.slice(0, 4);
    const flights = view.items.filter((item) => item.kind === 'flight').length;
    const plans = view.items.length - flights;
    $('subtitle').textContent = sharedAccess
      ? 'View-only share · anyone with this link can see the saved itinerary until it expires.'
      : [
          flights ? `${flights} flight${flights === 1 ? '' : 's'}` : '',
          view.trip.name !== view.trip.destination ? view.trip.name : '',
          plans
            ? `${plans} plan${plans === 1 ? '' : 's'}`
            : view.recommendations?.itinerary
              ? 'Draft for your review'
              : 'Plan this trip in WhatsApp',
        ]
          .filter(Boolean)
          .join(' · ');
    $('add').hidden = sharedAccess || view.trip.access_mode === 'view';
    syncText('Synced just now · live itinerary');
    const current = previousView ? $('day').value : '';
    $('day').replaceChildren(new Option('Full trip', 'all'));
    const days = [
      ...new Set([
        ...tripDates(view.trip.starts_on, view.trip.ends_on),
        ...view.items.map((item) => item.starts_local?.slice(0, 10)).filter(Boolean),
        ...(view.recommendations?.itinerary?.days.map((day) => day.date) || []),
      ]),
    ].sort();
    days.forEach((day) =>
      $('day').add(new Option(day === tripToday() ? 'Today' : dayText(day), day)),
    );
    $('day').add(new Option('Unscheduled', 'unscheduled'));
    $('day').value =
      current && [...$('day').options].some((o) => o.value === current)
        ? current
        : days.includes(tripToday())
          ? tripToday()
          : days[0] || 'all';
    renderDayTabs();
    $('warnings').replaceChildren(...view.warnings.map((warning) => element('p', warning)));
    renderRecommendations(view.recommendations);
    renderReplan();
    renderQuestionOptions(view.question_options);
    renderMap();
    render();
    if (!quiet) await flushMutations();
    return view;
  } catch (error) {
    if (quiet) {
      view = previousView;
      syncText('Offline · showing the last loaded itinerary');
      return previousView;
    }
    const cached = await readSnapshot();
    if (cached && (!expectedTrip || cached.view?.trip?.id === expectedTrip)) {
      renderCachedView(cached);
      return cached.view;
    } else {
      $('message').textContent = error.message;
    }
  } finally {
    loading = false;
    if (refreshAfterLoad) {
      refreshAfterLoad = false;
      Promise.resolve().then(refreshLiveWhenIdle);
    }
  }
}
function renderReplan() {
  const toggle = $('change-plan-toggle');
  const panel = $('change-plan-panel');
  const mobileDock = $('mobile-dock');
  const editable = Boolean(view && !sharedAccess && view.trip.access_mode !== 'view');
  const proposal = view?.replan_proposal;
  toggle.hidden = !editable;
  if (mobileDock) mobileDock.hidden = !view;
  if (panel) panel.hidden = !editable;
  const toggleLabel = proposal ? 'Review change' : 'Ask VAYCA';
  if (
    toggle.replaceChildren &&
    typeof document !== 'undefined' &&
    typeof document.createElement === 'function'
  ) {
    const icon = element('span', '↝');
    icon.setAttribute('aria-hidden', 'true');
    toggle.replaceChildren(icon, element('span', toggleLabel));
  } else toggle.textContent = toggleLabel;
  if (proposal?.options?.length && assistantMode === 'ask') setAssistantMode('change');
  $('change-plan-title').textContent =
    assistantMode === 'ask'
      ? 'Ask VAYCA'
      : proposal?.options?.length
        ? 'Review your options'
        : 'A little change of plans?';
  if (!editable && $('change-plan-dialog').open) $('change-plan-dialog').close();
  $('replan-options').replaceChildren();
  $('replan-message').textContent = proposal?.reason || '';
  if (proposal?.options?.length) {
    $('replan-message').textContent =
      'Choose one option. Your current itinerary is unchanged for now.';
    proposal.options.forEach((option, index) => {
      const card = element('article', null, 'replan-option');
      card.append(element('span', 'OPTION ' + (index + 1), 'draft-time'));
      card.append(element('h3', option.title || 'Alternative'));
      card.append(element('p', option.summary || '', 'place-description'));
      (option.plans || []).forEach((plan) => {
        if (plan.starts_local)
          card.append(
            element(
              'p',
              `Proposed timing · ${dayText(plan.starts_local)} at ${clockText(plan.starts_local)} ${plan.timezone || ''}`.trim(),
              'hint',
            ),
          );
      });
      const changes = option.changes || {};
      if (changes.removed?.length)
        card.append(element('p', 'Replaces: ' + changes.removed.join(', ')));
      if (changes.added?.length) card.append(element('p', 'Adds: ' + changes.added.join(', ')));
      if (changes.preserved?.length)
        card.append(element('p', 'Keeps: ' + changes.preserved.join(', ')));
      (option.uncertainties || []).forEach((warning) =>
        card.append(element('p', warning, 'optional')),
      );
      const sources = element('p', null, 'hint');
      (option.source_urls || []).forEach((url, sourceIndex) => {
        const link = element('a', sourceIndex ? ' · source' : 'Source');
        link.href = url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        sources.append(link);
      });
      if (option.source_urls?.length) card.append(sources);
      const choose = element(
        'button',
        proposal.kind === 'recommendation_addition'
          ? 'Add to itinerary'
          : proposal.kind === 'recommendation_replacement'
            ? 'Accept replacement'
            : 'Use this option',
        'primary',
      );
      choose.type = 'button';
      choose.addEventListener('click', async () => {
        if (replanBusy) return;
        replanBusy = true;
        $('replan-options')
          .querySelectorAll('button')
          .forEach((button) => (button.disabled = true));
        $('replan-message').textContent = 'Saving the selected change…';
        try {
          const acceptKey = `vayca.replan-accept:${proposal.proposal_id}:${option.id}`;
          let acceptRequestId = null;
          try {
            acceptRequestId = sessionStorage.getItem(acceptKey);
            if (!acceptRequestId) {
              acceptRequestId = crypto.randomUUID();
              sessionStorage.setItem(acceptKey, acceptRequestId);
            }
          } catch (_error) {
            acceptRequestId = crypto.randomUUID();
          }
          const result = await api('/replan/accept', {
            method: 'POST',
            body: JSON.stringify({
              proposal_id: proposal.proposal_id,
              option_id: option.id,
              expected_revision: proposal.input_revision,
              request_id: acceptRequestId,
            }),
          });
          await load();
          $('message').textContent =
            'Updated ' + (result.replan?.day || 'your plan') + '. Reservations were not changed.';
          $('change-plan-dialog').close();
        } catch (error) {
          $('replan-message').textContent = error.queued
            ? 'This change is queued and will apply when you reconnect.'
            : error.message;
        } finally {
          replanBusy = false;
          renderReplan();
        }
      });
      card.append(choose);
      const keepOriginal = element('button', 'Keep original', 'quiet');
      keepOriginal.type = 'button';
      keepOriginal.addEventListener('click', () => {
        $('change-plan-dialog').close();
        $('message').textContent =
          'Kept the original itinerary. You can review this proposal later.';
      });
      card.append(keepOriginal);
      $('replan-options').append(card);
    });
  }
  const undo = $('replan-undo');
  undo.replaceChildren();
  const change = view?.last_replan_change;
  if (editable && change?.snapshot_id && change?.revision) {
    const button = element('button', 'Undo last replan', 'quiet');
    button.type = 'button';
    button.addEventListener('click', async () => {
      button.disabled = true;
      try {
        await api('/undo', {
          method: 'POST',
          body: JSON.stringify({
            snapshot_id: change.snapshot_id,
            expected_revision: view.trip.revision,
            request_id: crypto.randomUUID(),
          }),
        });
        await load();
        $('change-plan-dialog').close();
        $('message').textContent = 'Undid the last replan. Reservations were not changed.';
      } catch (error) {
        $('replan-message').textContent = error.message;
        button.disabled = false;
      }
    });
    undo.append(button);
  }
}

function setAssistantMode(mode) {
  assistantMode = mode === 'change' ? 'change' : 'ask';
  $('assistant-ask-mode').setAttribute('aria-pressed', String(assistantMode === 'ask'));
  $('assistant-change-mode').setAttribute('aria-pressed', String(assistantMode === 'change'));
  $('assistant-ask-panel').hidden = assistantMode !== 'ask';
  $('assistant-change-panel').hidden = assistantMode !== 'change';
  $('change-plan-title').textContent =
    assistantMode === 'ask'
      ? 'Ask VAYCA'
      : view?.replan_proposal?.options?.length
        ? 'Review your options'
        : 'A little change of plans?';
}

function renderQuestionOptions(question) {
  const results = $('ask-results');
  if (!results) return;
  results.replaceChildren();
  replacementTargetId = question?.target_item_id || null;
  if (!question) {
    $('ask-message').textContent = '';
    return;
  }
  const options = question.options || [];
  const replacementTarget = replacementTargetId
    ? view?.items?.find((item) => item.id === replacementTargetId)
    : null;
  const summary = options.length
    ? `${options.length} source-linked ideas. Your itinerary is unchanged.`
    : 'No source-linked options matched that question.';
  $('ask-message').textContent = [
    question.notice,
    replacementTarget
      ? `Choose Replace for a proposal against ${replacementTarget.title}; your plan stays unchanged until you accept.`
      : null,
    summary,
  ]
    .filter(Boolean)
    .join(' ');
  for (const option of options) {
    const card = element('article', null, 'question-option');
    card.append(element('p', option.kind === 'dining' ? 'FOOD & DRINK' : 'PLACE', 'eyebrow'));
    card.append(element('h3', option.title || 'Suggested place'));
    if (option.location) card.append(element('p', option.location, 'hint'));
    if (option.reason) card.append(element('p', option.reason, 'place-description'));
    if (option.description) card.append(element('p', option.description));
    const placePlan = recommendationPlan(option, null, null, view.trip.timezone);
    mapsLinks(placePlan, null).forEach(({ label, url }) => {
      const link = element('a', label, 'quiet');
      link.href = url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      card.append(link);
    });
    if (option.source_url) {
      const source = element('a', option.source_title || 'Check source', 'hint');
      source.href = option.source_url;
      source.target = '_blank';
      source.rel = 'noopener noreferrer';
      card.append(source);
    }
    const fit = element('button', 'Fit this in', 'quiet');
    fit.type = 'button';
    fit.addEventListener('click', async () => {
      if (askBusy) return;
      askBusy = true;
      $('ask-message').textContent = 'Checking a time around your saved plans…';
      results.querySelectorAll('button').forEach((button) => (button.disabled = true));
      const selectedDay = $('day').value;
      try {
        const proposal = await api('/replan', {
          method: 'POST',
          body: JSON.stringify({
            text: 'Fit this in',
            day: selectedDay !== 'all' && selectedDay !== 'unscheduled' ? selectedDay : null,
            selected_option_id: option.option_id,
            request_id: crypto.randomUUID(),
          }),
        });
        view.replan_proposal = proposal;
        setAssistantMode('change');
        renderReplan();
      } catch (error) {
        $('ask-message').textContent = error.message;
      } finally {
        askBusy = false;
        results.querySelectorAll('button').forEach((button) => (button.disabled = false));
      }
    });
    const save = element('button', 'Save as idea', 'quiet');
    save.type = 'button';
    const saveId = crypto.randomUUID();
    save.addEventListener('click', async () => {
      if (askBusy) return;
      askBusy = true;
      save.disabled = true;
      $('ask-message').textContent = 'Saving this as an idea…';
      try {
        await api('/items', {
          method: 'POST',
          body: JSON.stringify({ ...placePlan, request_id: saveId }),
        });
        await load();
        $('message').textContent = option.title + ' saved as an idea.';
      } catch (error) {
        $('ask-message').textContent = error.message;
        save.disabled = false;
      } finally {
        askBusy = false;
      }
    });
    card.append(fit, save);
    if (replacementTarget) {
      const replace = element('button', 'Replace ' + replacementTarget.title, 'quiet');
      replace.type = 'button';
      replace.addEventListener('click', async () => {
        if (replanBusy) return;
        replanBusy = true;
        replace.disabled = true;
        $('ask-message').textContent = 'Preparing a replacement proposal…';
        try {
          const proposal = await api('/replan', {
            method: 'POST',
            body: JSON.stringify({
              text: 'Replace this planned stop with the selected sourced place.',
              day: replacementTarget.starts_local.slice(0, 10),
              selected_option_id: option.option_id,
              target_item_id: replacementTarget.id,
              request_id: crypto.randomUUID(),
            }),
          });
          replacementTargetId = null;
          view.replan_proposal = proposal;
          setAssistantMode('change');
          renderReplan();
        } catch (error) {
          $('ask-message').textContent = error.message;
          replace.disabled = false;
        } finally {
          replanBusy = false;
        }
      });
      card.append(replace);
    }
    results.append(card);
  }
}

function startReplacement(item) {
  if (!item?.id || !item.starts_local) return;
  replacementTargetId = item.id;
  const day = item.starts_local.slice(0, 10);
  if ($('day').value !== day) {
    $('day').value = day;
    renderDayTabs();
    render();
    renderRecommendations(view.recommendations);
  }
  setAssistantMode('ask');
  placeReplanComposer();
  const dialog = $('change-plan-dialog');
  if (!dialog.open) dialog.showModal();
  $('ask-question').value =
    `Find a sourced alternative to replace ${item.title} on ${dayText(day)}.`;
  $('ask-question').focus();
}

const compactLayout =
  typeof matchMedia === 'function'
    ? matchMedia('(max-width: 959px)')
    : { matches: false, addEventListener() {}, addListener() {} };

function placeReplanComposer() {
  const panel = $('change-plan-panel');
  const desktopSlot = $('desktop-replan-slot');
  const mobileSlot = $('mobile-replan-slot');
  const dialog = $('change-plan-dialog');
  if (!panel || !desktopSlot?.append || !mobileSlot?.append) return;
  const input = $('replan-text');
  const focused = typeof document !== 'undefined' && document.activeElement === input;
  const selection = focused ? [input.selectionStart, input.selectionEnd] : null;
  const wasOpen = Boolean(dialog?.open);
  const shouldOpen = wasOpen || focused;
  if (compactLayout.matches) {
    if (wasOpen) dialog.close();
    mobileSlot.append(panel);
    if (shouldOpen && dialog?.showModal && !dialog.open) dialog.showModal();
  } else {
    if (wasOpen) dialog.close();
    desktopSlot.append(panel);
  }
  if (focused && input?.focus) {
    input.focus();
    if (selection && typeof input.setSelectionRange === 'function')
      input.setSelectionRange(...selection);
  }
}

function syncViewportHeight() {
  const viewport = typeof window !== 'undefined' ? window.visualViewport : null;
  const root = typeof document !== 'undefined' ? document.documentElement : null;
  if (!viewport || !root?.style?.setProperty) return;
  root.style.setProperty('--visible-height', Math.round(viewport.height) + 'px');
}

function selectSectionFromEvent(event) {
  const target = event.target?.closest?.('[data-section], [data-section-link]');
  const section = target?.dataset.section || target?.dataset.sectionLink;
  if (!section) return;
  event.preventDefault();
  setSection(section);
  if (section === 'plan') $('day-plan-view')?.scrollIntoView?.({ block: 'start' });
  if (section === 'map') $('map-view')?.scrollIntoView?.({ block: 'start' });
}

$('trip-tabs').addEventListener('click', selectSectionFromEvent);
$('mobile-dock').addEventListener('click', selectSectionFromEvent);
$('trip-tools').addEventListener('click', selectSectionFromEvent);
$('save-shared-trip').addEventListener('click', saveSharedTrip);
$('make-trip-mine').addEventListener('click', openMakeMineDialog);
$('make-mine-form').addEventListener('submit', makeSharedTripMine);
$('make-mine-close').addEventListener('click', () => $('make-mine-dialog').close());
$('make-mine-cancel').addEventListener('click', () => $('make-mine-dialog').close());
$('post-trip-memory-later').addEventListener('click', () => {
  memoryDismissed = true;
  renderPostTripMemory();
});
$('show-memory-photo').addEventListener('click', revealTripMemoryPhoto);
async function saveTripMemories(button, items, paceDecision, shared) {
  if (tripMemorySaveBusy) return;
  tripMemorySaveBusy = true;
  const message = $('post-trip-memory-message');
  const saveButtons = [$('save-trip-memories'), $('preserve-trip-memory')].filter(Boolean);
  saveButtons.forEach((saveButton) => {
    saveButton.disabled = true;
  });
  message.textContent = 'Saving your trip memories…';
  try {
    const result = await api('/trip/memories', {
      method: 'POST',
      body: JSON.stringify({
        expected_revision: view.trip.revision,
        items,
        pace_decision: paceDecision,
        share_with_friends: shared,
      }),
    });
    await load();
    const sharedPositive = result.shared_items > 0;
    const privatePreserve = button.id === 'preserve-trip-memory';
    if (result.already_captured) {
      const summary = privatePreserve
        ? 'This completed trip was already preserved privately.'
        : 'Trip memories were already saved.';
      message.textContent = summary;
      $('message').textContent = summary;
    } else if (privatePreserve) {
      message.textContent = 'Completed trip preserved privately. No place feedback was added.';
      $('message').textContent = message.textContent;
    } else {
      const saved = [];
      if (items.length)
        saved.push(`Saved feedback for ${items.length} ${items.length === 1 ? 'place' : 'places'}`);
      if (paceDecision === 'skip') saved.push('left your pace preference unchanged');
      else if (paceDecision) saved.push(`saved a ${paceDecision} pace preference for future trips`);
      $('message').textContent =
        saved.join(' and ') +
        (sharedPositive ? ' · visits shared with friends.' : ' · place feedback stays private.');
    }
  } catch (error) {
    message.textContent = error.message;
    saveButtons.forEach((saveButton) => {
      saveButton.disabled = false;
    });
  } finally {
    tripMemorySaveBusy = false;
  }
}
$('preserve-trip-memory').addEventListener('click', (event) =>
  saveTripMemories(event.currentTarget, [], 'skip', false),
);
$('post-trip-memory-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const button = $('save-trip-memories');
  const message = $('post-trip-memory-message');
  const items = [...$('post-trip-memory-items').querySelectorAll('[data-memory-item-id]')]
    .map((choice) => ({ item_id: choice.dataset.memoryItemId, action: choice.value || null }))
    .filter((item) => item.action);
  const paceDecision = $('post-trip-memory-pace').value;
  if (!items.length && !paceDecision) {
    message.textContent = 'Choose a place memory or a pace option to save.';
    return;
  }
  await saveTripMemories(button, items, paceDecision, $('share-post-trip-memory').checked);
});
$('trip-tabs').addEventListener('keydown', (event) => {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
  const tabs = $('trip-tabs').querySelectorAll?.('[data-section]');
  if (!tabs?.length) return;
  event.preventDefault();
  const currentIndex = [...tabs].findIndex((tab) => tab.dataset.section === activeSection);
  const nextIndex =
    event.key === 'Home'
      ? 0
      : event.key === 'End'
        ? tabs.length - 1
        : Math.max(
            0,
            Math.min(tabs.length - 1, currentIndex + (event.key === 'ArrowRight' ? 1 : -1)),
          );
  tabs[nextIndex]?.focus();
  setSection(tabs[nextIndex]?.dataset.section);
});

if (compactLayout.addEventListener) compactLayout.addEventListener('change', placeReplanComposer);
else if (compactLayout.addListener) compactLayout.addListener(placeReplanComposer);
if (typeof window !== 'undefined' && window.visualViewport) {
  window.visualViewport.addEventListener('resize', syncViewportHeight);
  window.visualViewport.addEventListener('scroll', syncViewportHeight);
}

function canReorder(item) {
  return Boolean(
    item.editable &&
      item.kind !== 'flight' &&
      item.status !== 'booked' &&
      item.status !== 'cancelled',
  );
}
function dayItems(day) {
  return view.items.filter((item) => item.starts_local?.slice(0, 10) === day);
}
function reorderItems(items, sourceId, targetId, before = true) {
  const sourceIndex = items.findIndex((item) => item.id === sourceId);
  if (sourceIndex < 0 || sourceId === targetId) return items.slice();
  const source = items[sourceIndex];
  const remaining = items.filter((_, index) => index !== sourceIndex);
  const targetIndex = remaining.findIndex((item) => item.id === targetId);
  if (targetIndex < 0) return items.slice();
  remaining.splice(targetIndex + (before ? 0 : 1), 0, source);
  return remaining;
}
function applyLocalOrder(day, orderedIds) {
  const current = dayItems(day);
  const byId = new Map(current.map((item) => [item.id, item]));
  const ordered = orderedIds.map((id, index) => ({ ...byId.get(id), plan_order: index }));
  let position = 0;
  view.items = view.items.map((item) =>
    item.starts_local?.slice(0, 10) === day ? ordered[position++] : item,
  );
}
function moveItem(day, sourceId, targetId, before = true) {
  if (savingReorder) return;
  const items = dayItems(day);
  if (
    !items.some((item) => item.id === sourceId && canReorder(item)) ||
    !items.some((item) => item.id === targetId && canReorder(item))
  )
    return;
  const ordered = reorderItems(items, sourceId, targetId, before);
  if (ordered.map((item) => item.id).join() === items.map((item) => item.id).join()) return;
  applyLocalOrder(
    day,
    ordered.map((item) => item.id),
  );
  render();
  void persistOrder(day);
}
function moveItemByOffset(day, sourceId, offset) {
  const items = dayItems(day);
  const sourceIndex = items.findIndex((item) => item.id === sourceId);
  const targetIndex = sourceIndex + offset;
  if (sourceIndex < 0 || targetIndex < 0 || targetIndex >= items.length) return;
  moveItem(day, sourceId, items[targetIndex].id, offset < 0);
}
async function persistOrder(day) {
  if (savingReorder) return;
  const items = dayItems(day);
  savingReorder = true;
  render();
  try {
    await api('/reorder', {
      method: 'POST',
      body: JSON.stringify({
        day,
        item_ids: items.map((item) => item.id),
        expected_revision: view.trip.revision,
        request_id: crypto.randomUUID(),
      }),
    });
    recalculationDay = day;
    await load();
    $('message').textContent = 'Order saved. Recalculate timing if you want VAYCA to fit the day.';
  } catch (error) {
    if (error.queued) {
      pendingReorder = true;
      recalculationDay = day;
      await writeSnapshot(view);
      render();
      syncText('Offline · itinerary order queued to sync.');
      $('message').textContent =
        'Order saved on this device. Timing can recalculate after reconnecting.';
    } else {
      $('message').textContent = error.message;
      await load();
    }
  } finally {
    savingReorder = false;
    render();
  }
}
async function recalculateDay() {
  const day = recalculationDay;
  if (!day || pendingReorder || savingReorder) return;
  const items = dayItems(day);
  savingReorder = true;
  render();
  try {
    await api('/reorder', {
      method: 'POST',
      body: JSON.stringify({
        day,
        item_ids: items.map((item) => item.id),
        expected_revision: view.trip.revision,
        request_id: crypto.randomUUID(),
        recalculate: true,
      }),
    });
    recalculationDay = null;
    reorderMode = false;
    await load();
    $('message').textContent = 'Timing recalculated from saved durations and travel estimates.';
  } catch (error) {
    if (error.queued) {
      pendingReorder = true;
      syncText('Offline · timing recalculation queued to sync.');
      $('message').textContent = 'Timing recalculation will run when you reconnect.';
    } else {
      $('message').textContent = error.message;
      await load();
    }
  } finally {
    savingReorder = false;
    render();
  }
}
function syncReorderControls() {
  const selected = $('day').value;
  const items = selected !== 'all' && selected !== 'unscheduled' ? dayItems(selected) : [];
  const allowed =
    view &&
    !sharedAccess &&
    view.trip.access_mode !== 'view' &&
    items.length > 1 &&
    items.some(canReorder);
  $('reorder').hidden = !allowed;
  $('reorder').disabled = savingReorder;
  $('reorder').textContent = reorderMode ? 'Done' : 'Reorder';
  $('reorder').setAttribute('aria-pressed', String(reorderMode));
  $('recalculate').hidden = !(recalculationDay === selected && !pendingReorder && !reorderMode);
  $('recalculate').disabled = savingReorder;
  $('reorder-hint').hidden = !reorderMode;
  $('reorder-hint').textContent = reorderMode
    ? 'Drag the handle or use Move earlier/later. Imported and booked plans stay fixed.'
    : '';
  $('workspace').dataset.reorderMode = String(reorderMode);
}
function displayPlaceKey(item) {
  if (!item?.starts_local || item.kind === 'flight' || item.status === 'cancelled') return null;
  const location = typeof item.location === 'string' ? item.location.trim().toLowerCase() : '';
  if (location && location !== 'see google maps')
    return 'location:' + location.replace(/\s+/g, ' ');
  const placeId = typeof item.place_id === 'string' ? item.place_id.trim().toLowerCase() : '';
  return placeId ? 'place:' + placeId : null;
}
function displayPlaceLabel(item) {
  const location = typeof item?.location === 'string' ? item.location.trim() : '';
  return location && location.toLowerCase() !== 'see google maps'
    ? location
    : item?.title || 'This place';
}
function displayPlaceGroups(items) {
  const counts = new Map();
  items.forEach((item) => {
    const key = displayPlaceKey(item);
    if (key) counts.set(key, (counts.get(key) || 0) + 1);
  });
  return items.map((item) => {
    const key = displayPlaceKey(item);
    return {
      key,
      label: key ? displayPlaceLabel(item) : null,
      count: key ? counts.get(key) : 0,
    };
  });
}
function render() {
  const timeline = $('timeline');
  const expanded = new Set(
    [...timeline.querySelectorAll('details[open]')].map((row) => row.dataset.itemId),
  );
  timeline.replaceChildren();
  const selected = $('day').value,
    groups = new Map();
  syncReorderControls();
  view.items.forEach((item) => {
    const day = item.starts_local?.slice(0, 10) || 'unscheduled';
    if (selected !== 'all' && selected !== day) return;
    if (!groups.has(day)) groups.set(day, []);
    groups.get(day).push(item);
  });
  for (const [day, items] of [...groups].sort(([a], [b]) => a.localeCompare(b))) {
    const placeGroups = displayPlaceGroups(items);
    const section = element('section', null, 'day-section');
    section.dataset.day = day;
    const placeCount = new Set(placeGroups.map((group) => group.key).filter(Boolean)).size;
    section.append(
      dayHeader(
        day,
        items.length +
          ' plan' +
          (items.length === 1 ? '' : 's') +
          (placeCount ? ' · ' + placeCount + ' place' + (placeCount === 1 ? '' : 's') : ''),
      ),
    );
    if (day !== 'unscheduled') {
      const map = dayMap(items, view.recommendations?.itinerary?.transport_mode || 'walking');
      if (map) section.append(map);
    }
    items.forEach((item, index) => {
      const flight = item.kind === 'flight';
      const row = element(
        'details',
        null,
        `plan saved-plan ${flight ? 'flight' : 'outing'} ${
          item.status === 'cancelled' ? 'cancelled' : ''
        } ${canReorder(item) ? 'reorderable' : ''}`,
      );
      row.dataset.itemId = item.id;
      row.dataset.startsLocal = item.starts_local || '';
      row.dataset.eventStatus = 'saved';
      row.dataset.reorderable = String(canReorder(item));
      const placeGroup = placeGroups[index];
      if (placeGroup?.key && placeGroup.count > 1) {
        row.dataset.placeGroupKey = placeGroup.key;
        row.dataset.placeGroupLabel = placeGroup.label;
        row.dataset.placeGroupCount = String(placeGroup.count);
      }
      if (Number.isFinite(Number(item.travel_minutes)) && Number(item.travel_minutes) > 0) {
        row.dataset.travelMinutes = String(item.travel_minutes);
        row.dataset.travelMode = item.travel_mode || 'walking';
      }
      row.open = expanded.has(item.id);
      const summary = element('summary');
      const icon = element(
        'span',
        flight ? '✈' : item.kind === 'dining' ? '🍴' : item.kind === 'hotel' ? '⌂' : '◇',
        'item-icon',
      );
      icon.setAttribute('aria-hidden', 'true');
      if (canReorder(item)) {
        const handle = element('span', '↕', 'reorder-handle');
        handle.setAttribute('role', 'button');
        handle.setAttribute('tabindex', '0');
        handle.setAttribute('aria-label', 'Drag to reorder ' + item.title);
        handle.setAttribute('data-reorder-handle', 'true');
        handle.title = 'Drag to reorder';
        handle.addEventListener('click', (event) => event.preventDefault());
        summary.append(handle);
      }
      const copy = element('div', null, 'summary-copy');
      copy.append(element('h3', flight && item.location ? item.location : item.title));
      copy.append(
        element(
          'p',
          [
            [clockText(item.starts_local), item.timezone_label].filter(Boolean).join(' '),
            flight || placeGroup?.count <= 1 ? (flight ? item.title : item.location) : '',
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
      if (canReorder(item)) {
        const actions = element('div', null, 'reorder-actions');
        const earlier = element('button', 'Move earlier', 'quiet');
        earlier.type = 'button';
        earlier.addEventListener('click', () => moveItemByOffset(day, item.id, -1));
        const later = element('button', 'Move later', 'quiet');
        later.type = 'button';
        later.addEventListener('click', () => moveItemByOffset(day, item.id, 1));
        actions.append(earlier, later);
        detail.append(actions);
      }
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
      if (
        view.trip.access_mode === 'owner' &&
        !sharedAccess &&
        item.editable &&
        item.status === 'planned' &&
        item.kind !== 'flight' &&
        item.starts_local
      ) {
        const replace = element('button', 'Replace', 'quiet');
        replace.type = 'button';
        replace.setAttribute('aria-label', 'Find a replacement for ' + item.title);
        replace.addEventListener('click', () => startReplacement(item));
        detail.append(replace);
      }
      row.append(summary, detail);
      section.append(row);
    });
    connectEvents(section);
    timeline.append(section);
  }
  if (!groups.size && !view.recommendations?.itinerary)
    timeline.append(
      element('p', 'Nothing planned here yet. Add a plan, or leave room to explore.', 'empty'),
    );
  renderSecondaryViews();
  updateNowStatus();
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
    'place_id',
    'latitude',
    'longitude',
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
  data.place_id ||= null;
  data.latitude = data.latitude ? Number(data.latitude) : null;
  data.longitude = data.longitude ? Number(data.longitude) : null;
  if (editing?.id) data.expected_revision = editing.revision;
  data.request_id = requestId;
  try {
    await api(editing?.id ? '/items/' + editing.id : '/items', {
      method: editing?.id ? 'PUT' : 'POST',
      body: JSON.stringify(data),
    });
    $('editor').close();
    await load();
    $('message').textContent = 'Plan saved.';
  } catch (error) {
    if (error.queued) {
      applyLocalPlan(data);
      $('editor').close();
      await writeSnapshot(view);
      render();
      syncText('Offline · local plan change queued to sync.');
      $('message').textContent = 'Saved on this device. It will sync when you reconnect.';
    } else {
      $('form-error').textContent = error.message;
    }
  } finally {
    $('save').disabled = false;
  }
});
$('close').addEventListener('click', () => $('editor').close());
$('cancel').addEventListener('click', () => $('editor').close());
function renderDayTabs() {
  $('day-tabs').replaceChildren();
  $('day-tabs').setAttribute('role', 'tablist');
  [...$('day').options].forEach((option) => {
    if (option.value === 'unscheduled' && !view.items.some((item) => !item.starts_local)) return;
    const button = element(
      'button',
      option.value === 'all'
        ? 'Full trip'
        : option.value === 'unscheduled'
          ? 'Ideas'
          : option.value === tripToday()
            ? 'Today'
            : dayText(option.value, { weekday: 'short' }) + ' ' + Number(option.value.slice(8, 10)),
    );
    button.setAttribute('role', 'tab');
    button.setAttribute('aria-selected', String(option.value === $('day').value));
    button.tabIndex = option.value === $('day').value ? 0 : -1;
    if (option.value === $('day').value) button.setAttribute('aria-current', 'date');
    button.addEventListener('click', () => {
      $('day').value = option.value;
      renderDayTabs();
      render();
      renderRecommendations(view.recommendations);
    });
    button.addEventListener('keydown', (event) => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault();
      const tabs = [...$('day-tabs').querySelectorAll('[role="tab"]')];
      const currentIndex = tabs.indexOf(button);
      const nextIndex =
        event.key === 'Home'
          ? 0
          : event.key === 'End'
            ? tabs.length - 1
            : Math.max(
                0,
                Math.min(tabs.length - 1, currentIndex + (event.key === 'ArrowRight' ? 1 : -1)),
              );
      tabs[nextIndex]?.focus();
      tabs[nextIndex]?.click();
    });
    $('day-tabs').append(button);
  });
  const active = $('day-tabs').querySelector('[aria-selected="true"]');
  if (active && typeof active.scrollIntoView === 'function')
    active.scrollIntoView({ block: 'nearest', inline: 'center' });
}
$('day').addEventListener('change', () => {
  reorderMode = false;
  renderDayTabs();
  render();
  renderRecommendations(view.recommendations);
  renderReplan();
});
$('map-day').addEventListener('change', renderMap);
$('map-filters').addEventListener('click', (event) => {
  const button = event.target?.closest?.('[data-map-filter]');
  if (!button) return;
  mapFilter = ['saved', 'friends', 'visited'].includes(button.dataset.mapFilter)
    ? button.dataset.mapFilter
    : 'plan';
  $('map-filters')
    .querySelectorAll('[data-map-filter]')
    .forEach((filter) => {
      filter.setAttribute('aria-pressed', String(filter === button));
    });
  renderMap();
});
$('add').addEventListener('click', () => openEditor());
$('refresh').addEventListener('click', load);
$('now-weather-check').addEventListener('click', () => checkLiveWeather());
$('assistant-ask-mode').addEventListener('click', () => {
  setAssistantMode('ask');
  $('ask-question').focus();
});
$('assistant-change-mode').addEventListener('click', () => {
  setAssistantMode('change');
  $('replan-text').focus();
});
$('change-plan-toggle').addEventListener('click', () => {
  const dialog = $('change-plan-dialog');
  if (dialog.open) {
    dialog.close();
  } else {
    setAssistantMode(view?.replan_proposal?.options?.length ? 'change' : 'ask');
    placeReplanComposer();
    renderReplan();
    dialog.showModal();
    (assistantMode === 'ask' ? $('ask-question') : $('replan-text')).focus();
  }
});
$('now-actions').addEventListener('click', (event) => {
  const action = event.target?.closest?.('[data-now-action]')?.dataset.nowAction;
  if (!action || !nowStopForActions) return;
  const place = nowStopForActions.title || 'the next saved stop';
  const stopDay = nowStopForActions.starts_local?.slice(0, 10);
  if (stopDay && $('day').value !== stopDay) {
    $('day').value = stopDay;
    renderDayTabs();
    render();
    renderRecommendations(view.recommendations);
  }
  const foodLocation = nowStopIsCurrent
    ? `our current scheduled stop, ${place}`
    : `the next place on my saved itinerary, ${place}`;
  const requests = {
    late: {
      mode: 'change',
      text: "We're running late. Rework the rest of today around the time we have, preserving booked plans.",
    },
    tired: {
      mode: 'change',
      text: "We're tired. Make the rest of today easier with less walking, keeping booked plans.",
    },
    rain: {
      mode: 'change',
      text: "It's raining. Rework the rest of today for indoor plans and preserve booked plans.",
    },
    food: { mode: 'ask', text: `Find well-sourced food near ${foodLocation}.` },
    walking: {
      mode: 'change',
      text: 'Plan less walking for the rest of today while keeping booked plans.',
    },
    nearby: { mode: 'ask', text: `Find something fun near ${foodLocation}, with little detour.` },
  };
  const request = requests[action];
  if (!request) return;
  const { mode, text } = request;
  setAssistantMode(mode);
  placeReplanComposer();
  const dialog = $('change-plan-dialog');
  if (!dialog.open) dialog.showModal();
  const input = mode === 'ask' ? $('ask-question') : $('replan-text');
  input.value = text;
  if (mode === 'change') syncReplanWhatsAppLink();
  input.focus();
});
$('replan-cancel').addEventListener('click', () => {
  $('change-plan-dialog').close();
});
const replanWhatsApp = $('replan-whatsapp');
function syncReplanWhatsAppLink() {
  const text = replanForm?.elements?.text?.value?.trim() || 'I need help changing my itinerary.';
  if (replanWhatsApp) replanWhatsApp.href = 'https://wa.me/?text=' + encodeURIComponent(text);
}
replanForm?.elements?.text?.addEventListener('input', syncReplanWhatsAppLink);
syncReplanWhatsAppLink();
$('change-plan-dialog').addEventListener('click', (event) => {
  if (event.target === $('change-plan-dialog')) $('change-plan-dialog').close();
});
$('ask-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (askBusy) return;
  askBusy = true;
  $('ask-submit').disabled = true;
  $('ask-message').textContent = 'Checking current sources…';
  try {
    const question = await api('/ask', {
      method: 'POST',
      body: JSON.stringify({
        question: $('ask-question').value,
        request_id: crypto.randomUUID(),
        target_item_id: replacementTargetId,
      }),
    });
    view.question_options = question;
    renderQuestionOptions(question);
  } catch (error) {
    $('ask-message').textContent = error.message;
  } finally {
    askBusy = false;
    $('ask-submit').disabled = false;
  }
});
replanForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (replanBusy) return;
  replanBusy = true;
  $('replan-submit').disabled = true;
  $('replan-message').textContent = 'Finding sourced alternatives…';
  const day = $('day').value;
  try {
    const proposal = await api('/replan', {
      method: 'POST',
      body: JSON.stringify({
        text: replanForm.elements.text.value,
        day: day !== 'all' && day !== 'unscheduled' ? day : null,
        request_id: crypto.randomUUID(),
      }),
    });
    view.replan_proposal = proposal;
    setAssistantMode('change');
    renderReplan();
    if (proposal.options?.length) $('replan-options').querySelector('button')?.focus();
  } catch (error) {
    $('replan-message').textContent = error.message;
  } finally {
    replanBusy = false;
    $('replan-submit').disabled = false;
  }
});
$('reorder').addEventListener('click', () => {
  if (savingReorder) return;
  reorderMode = !reorderMode;
  render();
});
$('recalculate').addEventListener('click', recalculateDay);
function dropTarget(event) {
  const target = document.elementFromPoint?.(event.clientX, event.clientY);
  const row = target?.closest?.('.saved-plan');
  return row?.dataset.eventStatus === 'saved' ? row : null;
}
function clearDropTarget() {
  document
    .querySelectorAll?.('.drop-before, .drop-after')
    ?.forEach((row) => row.classList.remove('drop-before', 'drop-after'));
}
$('timeline').addEventListener('pointerdown', (event) => {
  if (!reorderMode || savingReorder) return;
  const handle = event.target.closest?.('[data-reorder-handle="true"]');
  const row = handle?.closest?.('.saved-plan');
  const item = row && view.items.find((candidate) => candidate.id === row.dataset.itemId);
  if (!handle || !row || !item || !canReorder(item)) return;
  event.preventDefault();
  pointerDrag = {
    day: row.closest('.day-section')?.dataset.day,
    sourceId: item.id,
    targetId: null,
    before: true,
    startX: event.clientX,
    startY: event.clientY,
    active: false,
  };
  handle.setPointerCapture?.(event.pointerId);
});
$('timeline').addEventListener('pointermove', (event) => {
  if (!pointerDrag) return;
  if (
    !pointerDrag.active &&
    Math.hypot(event.clientX - pointerDrag.startX, event.clientY - pointerDrag.startY) < 8
  )
    return;
  pointerDrag.active = true;
  clearDropTarget();
  const target = dropTarget(event);
  if (!target || target.dataset.itemId === pointerDrag.sourceId) {
    pointerDrag.targetId = null;
    return;
  }
  const bounds = target.getBoundingClientRect();
  pointerDrag.targetId = target.dataset.itemId;
  pointerDrag.before = event.clientY < bounds.top + bounds.height / 2;
  target.classList.add(pointerDrag.before ? 'drop-before' : 'drop-after');
});
function finishPointerDrag(event) {
  if (!pointerDrag) return;
  const drag = pointerDrag;
  pointerDrag = null;
  clearDropTarget();
  if (!drag.active || !drag.targetId) return;
  event.preventDefault();
  moveItem(drag.day, drag.sourceId, drag.targetId, drag.before);
}
$('timeline').addEventListener('pointerup', finishPointerDrag);
$('timeline').addEventListener('pointercancel', finishPointerDrag);
function refreshOnReturn() {
  if (token && document.visibilityState === 'visible' && !$('editor').open) load();
}
async function refreshLiveWhenIdle() {
  const active = document.activeElement;
  if (
    !token ||
    !view ||
    document.visibilityState !== 'visible' ||
    loading ||
    savingDay ||
    savingReorder ||
    pendingReorder ||
    flushing ||
    tripActionBusy ||
    replanBusy ||
    checkingWeather ||
    shareBusy ||
    document.querySelector?.('dialog[open]') ||
    (active && active !== document.body && active !== document.documentElement) ||
    Date.now() - lastLiveInteractionAt < 60_000
  )
    return;
  const refreshed = await load({ quiet: true });
  if (weatherOptInRevision && refreshed?.trip?.revision === weatherOptInRevision)
    await checkLiveWeather({ background: true });
}
for (const eventName of ['pointerdown', 'keydown', 'scroll'])
  document.addEventListener(eventName, () => (lastLiveInteractionAt = Date.now()), {
    capture: true,
    passive: eventName === 'scroll',
  });
addEventListener('focus', refreshOnReturn);
document.addEventListener('visibilitychange', refreshOnReturn);
addEventListener('online', flushMutations);
function recommendationLocation(option) {
  const location = typeof option.location === 'string' ? option.location.trim() : '';
  return location && location.toLowerCase() !== 'see google maps'
    ? location
    : coordinateLocation(option) || location;
}
function recommendationPlan(option, suggestedDate, scheduled, timezone) {
  const sourceProvenance =
    option.provenance && typeof option.provenance === 'object' ? option.provenance : {};
  const placeProvenance =
    option.canonical_place_id &&
    sourceProvenance.recommendation_request_id &&
    sourceProvenance.provider &&
    sourceProvenance.provider_id
      ? {
          schema: 'itinerary-draft-provenance.v1',
          source: 'itinerary_draft',
          recommendation_request_id: sourceProvenance.recommendation_request_id,
          canonical_place_id: option.canonical_place_id,
          provider: sourceProvenance.provider,
          provider_id: sourceProvenance.provider_id,
          source_url: option.source_url,
        }
      : {};
  return {
    title: option.title,
    status: scheduled ? 'planned' : 'idea',
    kind: option.kind,
    location: recommendationLocation(option),
    place_id: option.place_id || option.google_place_id || null,
    latitude: option.latitude ?? null,
    longitude: option.longitude ?? null,
    starts_local: scheduled?.starts_local || null,
    duration_minutes: scheduled?.visit_minutes || null,
    travel_minutes: scheduled?.travel_minutes ?? null,
    travel_mode: scheduled?.travel_mode || null,
    travel_source: scheduled?.travel_source || null,
    timezone: scheduled?.timezone || timezone,
    provenance: placeProvenance,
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
function dayHeader(day, summary, cluster) {
  if (day === 'unscheduled') return element('h2', 'Ideas without a date', 'day-heading');
  const header = element('header', null, 'calendar-heading');
  const destination = cluster?.destination;
  if (view.trip.starts_on) {
    const number = Math.round((Date.parse(day) - Date.parse(view.trip.starts_on)) / 86400000) + 1;
    header.append(element('span', 'DAY ' + String(number).padStart(2, '0'), 'day-number'));
  }
  const date = element('time', dayText(day, { month: 'long', day: 'numeric' }));
  date.dateTime = day;
  date.setAttribute(
    'aria-label',
    dayText(day, { weekday: 'long', month: 'long', day: 'numeric', year: 'numeric' }),
  );
  const metadata = element('p', null, 'summary-meta');
  metadata.append(date, ' · ' + summary);
  const heading = element('h2', null, 'day-heading');
  heading.append(element('span', dayText(day, { weekday: 'long' })));
  if (destination) heading.append(element('span', ' · ' + destination, 'day-destination'));
  header.append(heading, metadata);
  if (cluster?.cluster_label) {
    const reason =
      {
        walkability: 'walkable cluster',
        nearby_stops: 'nearby stops',
        must_see_constraint: 'must-see preserved',
      }[cluster.cluster_reason] || 'clustered for the day';
    header.append(element('p', cluster.cluster_label + ' · ' + reason, 'cluster-meta'));
  }
  return header;
}
function connectEvents(section) {
  const events = [...section.querySelectorAll('.plan')];
  if (section.classList?.contains('draft-day'))
    events.sort((a, b) => a.dataset.startsLocal.localeCompare(b.dataset.startsLocal));
  const sequence = element('div', null, 'day-events');
  let previousPlaceGroup = null;
  events.forEach((row, index) => {
    const previous = events[index - 1];
    const minutes = Number(row.dataset.travelMinutes);
    if (
      row.dataset.placeGroupKey &&
      Number(row.dataset.placeGroupCount) > 1 &&
      row.dataset.placeGroupKey !== previousPlaceGroup
    ) {
      sequence.append(
        element(
          'p',
          row.dataset.placeGroupLabel + ' · ' + row.dataset.placeGroupCount + ' plans here',
          'place-group-label',
        ),
      );
    }
    if (
      index &&
      row.dataset.eventStatus === 'saved' &&
      previous.dataset.eventStatus === 'saved' &&
      Number.isFinite(minutes) &&
      minutes > 0
    ) {
      const mode = {
        walking: 'walk',
        transit: 'public transit',
        metro: 'metro',
        bus: 'bus',
        driving: 'taxi/rideshare',
      }[row.dataset.travelMode || 'walking'];
      sequence.append(
        element(
          'p',
          '↓ ' +
            (row.dataset.travelVerified === 'true' ? 'Route ' : 'Est. ') +
            durationText(minutes) +
            ' ' +
            mode +
            ' from previous stop',
          'saved-transfer',
        ),
      );
    }
    sequence.append(row);
    previousPlaceGroup = row.dataset.placeGroupKey || null;
  });
  section.append(sequence);
}
function googlePlaceId(stop) {
  const explicit = [stop.google_place_id, stop.googlePlaceId]
    .map((value) => (typeof value === 'string' ? value.trim() : ''))
    .find(Boolean);
  if (explicit) {
    const id = explicit.replace(/^places\//, '').trim();
    if (id) return id;
  }
  const placeId =
    typeof stop.place_id === 'string' ? stop.place_id.trim().replace(/^places\//, '') : '';
  return /^ChIJ[A-Za-z0-9_-]+$/.test(placeId) ? placeId : null;
}
function coordinateLocation(stop) {
  const hasValue = (value) =>
    (typeof value === 'number' && Number.isFinite(value)) ||
    (typeof value === 'string' && value.trim() !== '');
  if (!hasValue(stop.latitude) || !hasValue(stop.longitude)) return null;
  const latitude = Number(stop.latitude);
  const longitude = Number(stop.longitude);
  return Number.isFinite(latitude) &&
    Number.isFinite(longitude) &&
    latitude >= -90 &&
    latitude <= 90 &&
    longitude >= -180 &&
    longitude <= 180
    ? `${latitude},${longitude}`
    : null;
}
function stopLocation(stop, destination) {
  const placeId = googlePlaceId(stop);
  if (placeId) return 'place_id:' + placeId;
  const address = typeof stop.location === 'string' ? stop.location.trim() : '';
  if (address && address.toLowerCase() !== 'see google maps')
    return [address, destination].filter(Boolean).join(', ');
  return coordinateLocation(stop);
}
function mapLocations(stops, destination) {
  const seen = new Set();
  return stops
    .filter((stop) => stop.kind !== 'flight' && stop.status !== 'cancelled')
    .map((stop) => stopLocation(stop, destination))
    .filter((location) => {
      if (!location) return false;
      const key = location.toLowerCase();
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
}
function embedUrl(stops, destination, key, mode = 'walking') {
  const locations = mapLocations(stops, destination);
  if (!key || !locations.length) return null;
  // Google transit embeds do not support intermediate waypoints. Use a walking overview so
  // every stop remains visible, while each stop still links out for transit directions.
  const route = locations.length > 1 && locations.length <= 22;
  const routeMode = mode === 'transit' && locations.length > 2 ? 'walking' : mode;
  const params = new URLSearchParams({ key, maptype: 'roadmap' });
  if (route) {
    params.set('origin', locations[0]);
    params.set('destination', locations[locations.length - 1]);
    if (locations.length > 2) params.set('waypoints', locations.slice(1, -1).join('|'));
    params.set('mode', routeMode);
    params.set('units', 'metric');
  } else params.set('q', locations.length === 1 ? locations[0] : destination);
  return 'https://www.google.com/maps/embed/v1/' + (route ? 'directions' : 'place') + '?' + params;
}
function dayMap(stops, transport = 'walking', destination = view.trip.destination) {
  const locations = mapLocations(stops, destination);
  if (!locations.length) return null;
  const mode = ['transit', 'metro', 'bus'].includes(transport)
    ? 'transit'
    : transport === 'driving'
      ? 'driving'
      : 'walking';
  const figure = element('figure', null, 'day-map');
  const url = embedUrl(stops, destination, view.maps_embed_key, mode);
  const transitOverview = mode === 'transit' && locations.length > 2 && locations.length <= 22;
  if (url) {
    const frame = element('div', null, 'map-frame');
    const iframe = element('iframe');
    iframe.src = url;
    iframe.title = 'Google map of this day';
    iframe.loading = 'lazy';
    iframe.referrerPolicy = 'strict-origin-when-cross-origin';
    iframe.allowFullscreen = true;
    const badge = element('span', locations.length + ' mapped places', 'map-badge');
    badge.setAttribute('aria-hidden', 'true');
    frame.append(badge, iframe);
    figure.append(frame);
  }
  const caption = element('figcaption');
  caption.append(
    element(
      'p',
      url
        ? transitOverview
          ? locations.length +
            ' places mapped · walking overview; open individual stops for transit directions.'
          : locations.length > 22
            ? locations.length + ' places mapped · open individual stops for directions.'
            : locations.length + ' places mapped · route times are estimates.'
        : locations.length + ' places saved · open Google Maps for the map view.',
      'hint',
    ),
  );
  const stopList = element('ol', null, 'map-stops');
  const listedLocations = new Set();
  stops
    .filter((stop) => stop.kind !== 'flight' && stop.status !== 'cancelled')
    .map((stop) => {
      const address = typeof stop.location === 'string' ? stop.location.trim() : '';
      return (
        (address && address.toLowerCase() !== 'see google maps' ? address : '') ||
        coordinateLocation(stop) ||
        (googlePlaceId(stop) ? 'Google place' : null)
      );
    })
    .filter(Boolean)
    .forEach((location) => {
      const key = location.toLowerCase();
      if (listedLocations.has(key)) return;
      listedLocations.add(key);
      stopList.append(element('li', location));
    });
  if (stopList.children.length) caption.append(stopList);
  const params = new URLSearchParams({
    api: '1',
    query: locations[0] || view.trip.destination,
  });
  const link = element('a', 'Open Google Maps ↗');
  link.href = 'https://www.google.com/maps/search/?' + params;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  caption.append(link);
  figure.append(caption);
  return figure;
}
async function saveDay(draft, day, approvalRequestId) {
  const draftId = draft?.draft_id || draft?.id;
  if (!draftId || !draft.version) throw new Error('This draft is missing its durable version.');
  return api(
    '/drafts/' + encodeURIComponent(draftId) + '/days/' + encodeURIComponent(day) + '/approve',
    {
      method: 'POST',
      body: JSON.stringify({ draft_version: draft.version, request_id: approvalRequestId }),
    },
  );
}
function applyLocalPlan(data) {
  const local = {
    ...(editing || {}),
    id: editing?.id || 'offline-' + requestId,
    title: data.title,
    kind: data.kind,
    status: data.status,
    location: data.location,
    place_id: data.place_id,
    latitude: data.latitude,
    longitude: data.longitude,
    starts_local: data.starts_local,
    starts_at: null,
    ends_at: null,
    ends_local: null,
    timezone: data.timezone,
    timezone_label: null,
    arrival_timezone: data.timezone,
    arrival_timezone_label: null,
    duration_minutes: data.duration_minutes,
    travel_minutes: data.travel_minutes || null,
    travel_mode: data.travel_mode || null,
    travel_source: data.travel_source || null,
    note: data.note,
    revision: data.expected_revision || view.trip.revision,
    editable: true,
  };
  if (editing?.id) view.items = view.items.map((item) => (item.id === editing.id ? local : item));
  else view.items = [...view.items, local];
  view.items.sort((a, b) => {
    const aDay = (a.starts_local || '9999').slice(0, 10);
    const bDay = (b.starts_local || '9999').slice(0, 10);
    if (aDay !== bDay) return aDay.localeCompare(bDay);
    const aOrder = Number.isInteger(a.plan_order) ? a.plan_order : null;
    const bOrder = Number.isInteger(b.plan_order) ? b.plan_order : null;
    if (aOrder !== null && bOrder !== null) return aOrder - bOrder || a.id.localeCompare(b.id);
    return (a.starts_local || '').localeCompare(b.starts_local || '') || a.id.localeCompare(b.id);
  });
}
function comparableStopValue(value) {
  return typeof value === 'string' ? value.trim().toLowerCase().replace(/\s+/g, ' ') : '';
}
function isSavedProposalDuplicate(option, scheduled, savedItems) {
  const title = comparableStopValue(option?.title);
  const start = comparableStopValue(scheduled?.starts_local).slice(0, 16);
  const end = comparableStopValue(scheduled?.ends_local).slice(0, 16);
  if (!title || !start) return false;
  const optionPlace = comparableStopValue(option?.place_id || option?.google_place_id);
  const optionLocation = comparableStopValue(option?.location);
  return savedItems.some((item) => {
    if (item.status === 'cancelled') return false;
    if (comparableStopValue(item.title) !== title) return false;
    if (option?.kind && item.kind && item.kind !== option.kind) return false;
    const itemPlace = comparableStopValue(item.place_id);
    const itemLocation = comparableStopValue(item.location);
    const samePlace = Boolean(
      (optionPlace && itemPlace && optionPlace === itemPlace) ||
        (optionLocation && itemLocation && optionLocation === itemLocation),
    );
    if (!samePlace) return false;
    const itemStart = comparableStopValue(item.starts_local).slice(0, 16);
    const itemEnd = comparableStopValue(item.ends_local).slice(0, 16);
    return end && itemEnd ? itemStart < end && start < itemEnd : itemStart === start;
  });
}
function renderRecommendations(result) {
  view.recommendations = result;
  render();
  $('options').replaceChildren();
  $('research-message').textContent = result?.notice || '';
  document.querySelector('.research').hidden = result?.itinerary?.target_count === 0;
  if (!result?.options?.length) return;
  document.querySelector('.research').open = true;
  const used = new Set(result.itinerary?.days.flatMap((day) => day.option_indices) || []);
  const renderOption = (option, container, suggestedDate, scheduled, position) => {
    const row = element('article', null, 'plan outing draft-card');
    row.dataset.startsLocal = scheduled?.starts_local || '';
    row.dataset.eventStatus = 'proposed';
    row.dataset.travelVerified = scheduled?.travel_verified ? 'true' : 'false';
    const heading = element('div', null, 'draft-heading');
    const copy = element('div', null, 'summary-copy');
    const clock = element('div', null, 'draft-clock');
    const dayTrip = option.day_trip === true;
    clock.append(element('strong', scheduled ? scheduled.starts_local.slice(11, 16) : 'Anytime'));
    if (scheduled) clock.append(element('small', 'to ' + scheduled.ends_local.slice(11, 16)));
    copy.append(
      element(
        'span',
        (scheduled?.meal ? 'LUNCH' : dayTrip ? 'DAY TRIP' : 'STOP ' + (position || '·')) +
          ' · PROPOSED',
        'draft-time',
      ),
      element('h3', option.title),
    );
    heading.append(clock, copy);
    row.append(
      heading,
      element(
        'p',
        option.description ||
          (option.categories?.[0]?.replaceAll('_', ' ') || 'Place to explore') +
            ' · ' +
            option.location,
        'place-description',
      ),
    );
    if (scheduled?.travel_minutes)
      row.prepend(
        element(
          'p',
          '↓ ' +
            (scheduled.travel_verified ? 'Route ' : 'Est. ') +
            scheduled.travel_minutes +
            ' min ' +
            {
              walking: 'walk',
              transit: 'public transit',
              metro: 'metro',
              bus: 'bus',
              driving: 'taxi/rideshare',
            }[scheduled.travel_mode || 'walking'] +
            ' from previous stop, including buffer',
          'transfer',
        ),
      );
    const detail = element('details', null, 'draft-evidence');
    detail.append(
      element('summary', 'Details & source'),
      element('p', option.location),
      element('p', option.reason),
    );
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
    if (option.verification_level === 'discovery') {
      row.append(source, element('p', 'Discovery suggestion · hours need checking.', 'optional'));
    } else detail.append(source);
    row.append(detail);
    const actions = element('div', null, 'option-actions');
    const plan = recommendationPlan(option, suggestedDate, scheduled, view.trip.timezone);
    const saveId = crypto.randomUUID();
    const accept = element('button', scheduled ? 'Keep' : 'Keep as idea', 'quiet');
    accept.setAttribute('aria-label', 'Keep ' + option.title);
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
    const changePanel = element('div', null, 'change-options');
    changePanel.hidden = true;
    const changeToggle = element('button', 'Change', 'quiet');
    changeToggle.setAttribute('aria-expanded', 'false');
    changeToggle.setAttribute('aria-label', 'Change ' + option.title);
    changeToggle.addEventListener('click', () => {
      changePanel.hidden = !changePanel.hidden;
      changeToggle.setAttribute('aria-expanded', String(!changePanel.hidden));
    });
    actions.append(accept, changeToggle);
    changePanel.append(edit);
    if (suggestedDate) {
      const reject = element('button', 'Reject this stop', 'quiet');
      reject.addEventListener('click', async () => {
        reject.disabled = true;
        feedback.textContent = 'Removing this suggestion…';
        try {
          renderRecommendations(
            await api('/substitute', {
              method: 'POST',
              body: JSON.stringify({ source_url: option.source_url }),
            }),
          );
        } catch (error) {
          feedback.textContent = error.message;
          reject.disabled = false;
        }
      });
      changePanel.append(reject);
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
            'No unused sourced alternatives remain. Tell me what you would like instead in WhatsApp.',
            'hint',
          ),
        );
      changePanel.append(change, choices);
    }
    row.append(actions, changePanel);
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
      'Suggested times · ' +
      view.trip.timezone;
    if (draft.unfulfilled_must_see?.length)
      $('options').append(
        element('p', 'Could not fit or verify: ' + draft.unfulfilled_must_see.join(', '), 'hint'),
      );
    const assumptions = element('details', null, 'draft-evidence draft-settings');
    assumptions.append(element('summary', 'Preferences & timing notes'));
    if (draft.interest_summary)
      assumptions.append(element('p', 'Your focus: ' + draft.interest_summary));
    if (draft.food_summary)
      assumptions.append(
        element(
          'p',
          'Food: ' +
            draft.food_summary +
            ' · Getting around: ' +
            (draft.transport_mode || 'walking') +
            ' · Walking: up to ' +
            (draft.preferences?.max_walk_minutes || 20) +
            ' min',
        ),
      );
    if (draft.preferences) {
      assumptions.append(
        element(
          'p',
          'Neighborhoods: ' +
            {
              one_area: 'one area at a time',
              few_areas: 'a couple of nearby areas',
              whole_city: 'across the city',
            }[draft.preferences.neighborhood_strategy || 'few_areas'] +
            ' · Transit: ' +
            {
              longer_gaps: 'longer gaps',
              hot_tired: 'when hot, tiring, or the walk is long',
              time_saver: 'when it saves time',
              rarely: 'only when necessary',
            }[draft.preferences.metro_preference || 'longer_gaps'],
        ),
      );
    }
    if (draft.shopping_summary)
      assumptions.append(element('p', 'Shopping: ' + draft.shopping_summary));
    if (draft.preferences?.day_trip_preference)
      assumptions.append(
        element(
          'p',
          'Day trips: ' +
            (draft.preferences.day_trip_preference === 'include_day_trips'
              ? 'nearby options included when sourced'
              : 'kept within the destination'),
        ),
      );
    assumptions.append(element('p', draft.notice));
    $('options').append(assumptions);
    draft.days
      .filter((day) => $('day').value === 'all' || $('day').value === day.date)
      .forEach((day) => {
        const savedGroup = [...$('timeline').children].find(
          (section) => section.dataset.day === day.date,
        );
        const savedRows = savedGroup ? [...savedGroup.querySelectorAll('.plan')] : [];
        const savedItems = view.items.filter(
          (item) => item.starts_local?.slice(0, 10) === day.date,
        );
        const visibleOptionIndices = day.option_indices.filter((index) => {
          const scheduled = day.schedule?.find((stop) => stop.option_index === index);
          return !isSavedProposalDuplicate(result.options[index], scheduled, savedItems);
        });
        const group = savedGroup || element('section');
        group.className = 'day-section draft-day';
        group.dataset.day = day.date;
        group.replaceChildren(
          dayHeader(
            day.date,
            savedRows.length + ' saved · ' + visibleOptionIndices.length + ' proposed',
            day,
          ),
        );
        const proposedItems = visibleOptionIndices.map((index) => ({
          ...result.options[index],
          starts_local: day.schedule?.find((stop) => stop.option_index === index)?.starts_local,
        }));
        const map = dayMap(
          [...savedItems, ...proposedItems].sort((a, b) =>
            (a.starts_local || '').localeCompare(b.starts_local || ''),
          ),
          draft.transport_mode,
          day.destination || view.trip.destination,
        );
        if (map) group.append(map);
        group.append(...savedRows);
        visibleOptionIndices.forEach((index, position) =>
          renderOption(
            result.options[index],
            group,
            day.date,
            day.schedule?.find((stop) => stop.option_index === index),
            position + 1,
          ),
        );
        connectEvents(group);
        if (day.unfilled_stops)
          group.append(
            element(
              'p',
              day.unfilled_stops +
                ' open slots — no more nearby places fit the checked time windows.',
              'hint',
            ),
          );
        if ((day.schedule || []).length && visibleOptionIndices.length) {
          const approvalRequestId = crypto.randomUUID();
          const approval = element('div', null, 'day-approval');
          const approve = element('button', 'Approve this day', 'primary');
          const status = element('p', '', 'hint');
          status.setAttribute('role', 'status');
          approve.addEventListener('click', async () => {
            savingDay = true;
            $('workspace')
              .querySelectorAll('button')
              .forEach((button) => (button.disabled = true));
            status.textContent = 'Saving your day…';
            try {
              await saveDay(result, day.date, approvalRequestId);
              savingDay = false;
              await load();
              $('message').textContent = 'Day approved. Your stops are saved.';
            } catch (error) {
              if (error.queued) {
                status.textContent =
                  'Saved on this device. The day approval will sync when you reconnect.';
                $('message').textContent = 'Day approval queued to sync when you reconnect.';
              } else status.textContent = error.message + ' Retry to finish.';
            } finally {
              savingDay = false;
              $('workspace')
                .querySelectorAll('button')
                .forEach((button) => (button.disabled = false));
            }
          });
          approval.append(approve, status);
          group.append(approval);
        }
        (day.warnings || []).forEach((warning) => group.append(element('p', warning, 'optional')));
        $('timeline').append(group);
      });
    [...$('timeline').children]
      .sort((a, b) => (a.dataset.day || '').localeCompare(b.dataset.day || ''))
      .forEach((section) => $('timeline').append(section));
    $('options').append(
      element(
        'p',
        'Want a different plan? Return to WhatsApp and send “Plan my trip” or tell me what you would like instead.',
        'hint',
      ),
    );
  } else result.options.forEach((option) => renderOption(option, $('options')));
}
if (typeof navigator !== 'undefined' && 'serviceWorker' in navigator)
  navigator.serviceWorker.register('/itinerary/sw.js', { scope: '/itinerary/' }).catch(() => {});
placeReplanComposer();
syncViewportHeight();
setSection('plan');
setInterval(updateNowStatus, 60_000);
setInterval(refreshLiveWhenIdle, 300_000);
if (initialInviteToken) loadInvitation();
else if (token) load();
else $('message').textContent = 'Send “open itinerary” in WhatsApp for a private link.';
