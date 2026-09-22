import assert from 'node:assert/strict';
import test from 'node:test';
import { buildApp } from './server.js';
import { demoStore } from './store.js';
import { publicTrip } from '@vayca/domain';

test('every public surface uses the safe snapshot and omits unlisted collections', async () => {
  const app = buildApp();
  const source = structuredClone(demoStore.getTrip('trip-maya-barcelona')!);
  source.id = 'trip-public-boundary';
  source.slug = 'public-boundary';
  source.days[0]!.stops[0]!.evidenceSummary = 'PRIVATE_SENTINEL';
  source.days[0]!.stops[0]!.evidenceImageUrl = 'file:///PRIVATE_SENTINEL';
  source.coverMediaUrl = 'https://private.example/PRIVATE_SENTINEL';
  for (const day of source.days) for (const stop of day.stops) stop.needsConfirmation = false;
  demoStore.trips.set(source.id, source);
  demoStore.publications.set(source.id, publicTrip(source));
  const unlisted = {
    ...structuredClone(source),
    id: 'trip-unlisted-boundary',
    slug: 'unlisted-boundary',
    visibility: 'unlisted' as const,
  };
  demoStore.trips.set(unlisted.id, unlisted);
  demoStore.publications.set(unlisted.id, publicTrip(unlisted));
  const login = await app.inject({ method: 'POST', url: '/v1/auth/demo' });
  const headers = { authorization: `Bearer ${login.json().token}` };
  const forbidden =
    /"(?:email|tenantId|ownerUserId|profileId|evidenceMediaAssetIds|evidenceSummary|latitude|longitude|mapPoints|clientKey|noteSuggestion|sources|selectedMediaAssetIds|coverMediaAssetId)"|PRIVATE_SENTINEL/;
  try {
    for (const url of [
      '/v1/users/maya',
      '/v1/users/maya/trips',
      '/v1/public/users/maya',
      '/v1/feed/following',
      '/v1/discover/trips',
      '/v1/discover/users',
      `/v1/public/trips/${source.slug}`,
    ]) {
      const response = await app.inject({ method: 'GET', url, headers });
      assert.equal(response.statusCode, 200, url);
      assert.doesNotMatch(response.body, forbidden, url);
      assert.doesNotMatch(response.body, /trip-unlisted-boundary/, url);
    }
    const publicTripResponse = await app.inject({
      method: 'GET',
      url: `/v1/public/trips/${source.slug}`,
    });
    assert.match(publicTripResponse.json().trip.coverMediaUrl, /images\.unsplash\.com/);
    assert.match(
      publicTripResponse.json().trip.days[0].stops[0].evidenceImageUrl,
      /images\.unsplash\.com/,
    );
    const direct = await app.inject({ method: 'GET', url: '/v1/public/trips/unlisted-boundary' });
    assert.equal(direct.statusCode, 200);
    assert.doesNotMatch(direct.body, forbidden);
    source.title = 'PRIVATE_SENTINEL';
    source.days[0]!.stops[0]!.placeName = 'PRIVATE_SENTINEL';
    const frozen = await app.inject({ method: 'GET', url: `/v1/public/trips/${source.slug}` });
    assert.doesNotMatch(frozen.body, /PRIVATE_SENTINEL/);
    const clone = await app.inject({
      method: 'POST',
      url: `/v1/trips/${source.id}/clone`,
      headers,
    });
    assert.equal(clone.statusCode, 201);
    assert.doesNotMatch(clone.body, /PRIVATE_SENTINEL/);
    assert.equal(clone.json().trip.tenantId, 'tenant-neha');
    assert.equal(clone.json().trip.days[0].stops[0].latitude, null);
    assert.deepEqual(clone.json().trip.days[0].stops[0].evidenceMediaAssetIds, []);
    demoStore.trips.delete(clone.json().trip.id);
    source.visibility = 'private';
    const revoked = await app.inject({ method: 'GET', url: `/v1/public/trips/${source.slug}` });
    assert.equal(revoked.statusCode, 404);
  } finally {
    for (const id of [source.id, unlisted.id]) {
      demoStore.trips.delete(id);
      demoStore.publications.delete(id);
    }
    await app.close();
  }
});

test('public sharing rejects photos without mutating the owner record', async () => {
  const app = buildApp();
  const login = await app.inject({ method: 'POST', url: '/v1/auth/demo' });
  const source = demoStore.getTrip('trip-neha-lisbon')!;
  const before = structuredClone(source);
  const response = await app.inject({
    method: 'POST',
    url: `/v1/trips/${source.id}/publish`,
    headers: { authorization: `Bearer ${login.json().token}` },
    payload: {
      title: source.title,
      summary: source.summary,
      visibility: 'public',
      selectedMediaAssetIds: ['raw-photo'],
      coverMediaAssetId: 'raw-photo',
      tags: [],
    },
  });
  assert.equal(response.statusCode, 409);
  assert.equal(response.json().error.code, 'PUBLIC_MEDIA_UNAVAILABLE');
  assert.deepEqual(source, before);
  await app.close();
});

test('public trips are readable without a session', async () => {
  const app = buildApp();
  const response = await app.inject({
    method: 'GET',
    url: '/v1/public/trips/mayas-four-days-in-barcelona-a1b2',
  });
  assert.equal(response.statusCode, 200);
  assert.equal(response.json().trip.city, 'Barcelona');
  await app.close();
});

test('mobile review writes are allowed by the CORS preflight', async () => {
  const app = buildApp();
  const response = await app.inject({
    method: 'OPTIONS',
    url: '/v1/trips/trip-neha-barcelona-progress/days/maya-day-1/stops/casa-batllo-id',
    headers: {
      origin: 'http://127.0.0.1:8081',
      'access-control-request-method': 'PATCH',
      'access-control-request-headers': 'authorization,content-type',
    },
  });
  assert.equal(response.statusCode, 204);
  assert.match(response.headers['access-control-allow-methods'] ?? '', /PATCH/);
  await app.close();
});

test('private trips require the demo session', async () => {
  const app = buildApp();
  const response = await app.inject({ method: 'GET', url: '/v1/trips/trip-neha-lisbon' });
  assert.equal(response.statusCode, 401);
  await app.close();
});

test('session and trip payloads keep user, profile, tenant, and trip IDs explicit', async () => {
  const app = buildApp();
  const login = await app.inject({ method: 'POST', url: '/v1/auth/demo' });
  const session = login.json();
  assert.equal(session.user.id, 'user-neha');
  assert.equal(session.user.profileId, 'profile-neha');
  assert.equal(session.user.tenantId, 'tenant-neha');
  const response = await app.inject({
    method: 'GET',
    url: '/v1/trips/trip-neha-lisbon',
    headers: { authorization: `Bearer ${session.token}` },
  });
  const trip = response.json().trip;
  assert.equal(trip.id, 'trip-neha-lisbon');
  assert.equal(trip.ownerUserId, 'user-neha');
  assert.equal(trip.tenantId, 'tenant-neha');
  assert.match(trip.days[0].stops[0].id, /-id$/);
  assert.ok(trip.days[0].stops[0].evidenceMediaAssetIds[0]);
  await app.close();
});

test('created accounts own camera-roll reconstruction metadata', async () => {
  const app = buildApp();
  const username = `camera_roll_${Date.now()}`;
  const login = await app.inject({
    method: 'POST',
    url: '/v1/auth/account',
    payload: {
      displayName: 'Camera Roll Tester',
      username,
      email: `${username}@example.com`,
      password: 'camera-roll-password',
    },
  });
  assert.equal(login.statusCode, 201);
  const session = login.json();
  assert.match(session.user.id, /^user-/);
  assert.match(session.user.profileId, /^profile-/);
  assert.match(session.user.tenantId, /^tenant-/);

  for (const path of [
    `/v1/users/${username}`,
    `/v1/users/${username}/trips`,
    `/v1/public/users/${username}`,
  ]) {
    const hidden = await app.inject({ method: 'GET', url: path });
    assert.equal(hidden.statusCode, 404);
  }
  const hiddenSearch = await app.inject({ method: 'GET', url: `/v1/discover/users?q=${username}` });
  assert.deepEqual(hiddenSearch.json().items, []);

  const emptyTrips = await app.inject({
    method: 'GET',
    url: '/v1/trips',
    headers: { authorization: `Bearer ${session.token}` },
  });
  assert.equal(emptyTrips.statusCode, 200);
  assert.deepEqual(emptyTrips.json().items, []);

  const relogin = await app.inject({
    method: 'POST',
    url: '/v1/auth/login',
    payload: { email: `${username}@example.com`, password: 'camera-roll-password' },
  });
  assert.equal(relogin.statusCode, 200);
  assert.equal(relogin.json().user.id, session.user.id);
  assert.equal(relogin.json().user.tenantId, session.user.tenantId);

  const invalidLogin = await app.inject({
    method: 'POST',
    url: '/v1/auth/login',
    payload: { email: `${username}@example.com`, password: 'wrong-password' },
  });
  assert.equal(invalidLogin.statusCode, 401);

  const tripResponse = await app.inject({
    method: 'POST',
    url: '/v1/trips',
    headers: { authorization: `Bearer ${session.token}` },
    payload: {
      title: 'Camera roll weekend',
      city: 'Around 41.40°, 2.17°',
      country: 'GPS metadata',
      timezone: 'Europe/Madrid',
      startDate: '2024-09-10',
      endDate: '2024-09-11',
      summary: '',
    },
  });
  const trip = tripResponse.json().trip;
  const photos = [
    ['media-a', '2024-09-10T08:00:00.000Z', 41.4, 2.17],
    ['media-b', '2024-09-10T10:00:00.000Z', 41.401, 2.171],
    ['media-c', '2024-09-11T09:00:00.000Z', 41.41, 2.18],
  ].map(([mediaAssetId, takenAt, latitude, longitude], index) => ({
    id: `evidence-${index}`,
    mediaAssetId,
    takenAt,
    latitude,
    longitude,
    isScreenshot: false,
    selectedForAnalysis: index === 0,
  }));
  const started = await app.inject({
    method: 'POST',
    url: `/v1/trips/${trip.id}/reconstruct`,
    headers: { authorization: `Bearer ${session.token}` },
    payload: { inputPhotoCount: photos.length, photos },
  });
  assert.equal(started.statusCode, 202);
  let reviewed;
  for (let index = 0; index < 5; index += 1) {
    reviewed = await app.inject({
      method: 'GET',
      url: `/v1/trips/${trip.id}/reconstruction`,
      headers: { authorization: `Bearer ${session.token}` },
    });
  }
  const result = reviewed!.json();
  assert.equal(result.job.status, 'review_ready');
  assert.equal(result.trip.ownerUserId, session.user.id);
  assert.equal(result.trip.tenantId, session.user.tenantId);
  assert.equal(result.trip.days.length, 2);
  assert.ok(result.trip.days[0].mapPoints.length > 0);
  assert.ok(result.trip.selectedMediaAssetIds.length > 0);
  await app.close();
});

test('demo login and reconstruction polling are idempotent', async () => {
  const app = buildApp();
  const login = await app.inject({ method: 'POST', url: '/v1/auth/demo' });
  const token = login.json().token as string;
  const queued = await app.inject({
    method: 'POST',
    url: '/v1/trips/trip-neha-lisbon/reconstruct',
    headers: { authorization: `Bearer ${token}`, 'idempotency-key': 'same' },
    payload: { inputPhotoCount: 86 },
  });
  const repeated = await app.inject({
    method: 'POST',
    url: '/v1/trips/trip-neha-lisbon/reconstruct',
    headers: { authorization: `Bearer ${token}`, 'idempotency-key': 'same' },
    payload: { inputPhotoCount: 86 },
  });
  assert.equal(queued.json().job.id, repeated.json().job.id);
  assert.equal(queued.statusCode, 202);
  await app.close();
});

test('tenant and owner boundaries are enforced together', async () => {
  const app = buildApp();
  const login = await app.inject({ method: 'POST', url: '/v1/auth/demo' });
  const nehaToken = login.json().token as string;
  const mayaToken = 'test-maya-session';
  demoStore.sessions.set(mayaToken, {
    userId: 'user-maya',
    expiresAt: new Date(Date.now() + 60_000).toISOString(),
  });
  const mayaResponse = await app.inject({
    method: 'GET',
    url: '/v1/trips/trip-maya-barcelona',
    headers: { authorization: `Bearer ${mayaToken}` },
  });
  const nehaResponse = await app.inject({
    method: 'GET',
    url: '/v1/trips/trip-maya-barcelona',
    headers: { authorization: `Bearer ${nehaToken}` },
  });
  demoStore.sessions.delete(mayaToken);
  assert.equal(mayaResponse.statusCode, 200);
  assert.equal(mayaResponse.json().trip.tenantId, 'tenant-maya');
  assert.equal(nehaResponse.statusCode, 404);
  await app.close();
});

test('public publishing rejects unresolved evidence', async () => {
  const app = buildApp();
  const login = await app.inject({ method: 'POST', url: '/v1/auth/demo' });
  const token = login.json().token as string;
  const response = await app.inject({
    method: 'POST',
    url: '/v1/trips/trip-neha-lisbon/publish',
    headers: { authorization: `Bearer ${token}`, 'idempotency-key': 'blocked-public' },
    payload: {
      title: 'Lisbon, still warm',
      summary: 'A draft.',
      visibility: 'public',
      selectedMediaAssetIds: [],
      coverMediaAssetId: null,
      tags: ['draft'],
    },
  });
  assert.equal(response.statusCode, 409);
  assert.equal(response.json().error.code, 'UNRESOLVED_EVIDENCE');
  await app.close();
});

test('published trips resolve back to the publishing tenant by slug', async () => {
  const app = buildApp();
  const login = await app.inject({ method: 'POST', url: '/v1/auth/demo' });
  const token = login.json().token as string;
  for (const [dayId, stopId] of [
    ['maya-day-1', 'casa-batllo-id'],
    ['maya-day-3', 'unknown-restaurant-id'],
    ['maya-day-4', 'timeline-gap-id'],
  ]) {
    const response = await app.inject({
      method: 'PATCH',
      url: `/v1/trips/trip-neha-barcelona-progress/days/${dayId}/stops/${stopId}`,
      headers: { authorization: `Bearer ${token}` },
      payload: { needsConfirmation: false },
    });
    assert.equal(response.statusCode, 200);
  }
  const published = await app.inject({
    method: 'POST',
    url: '/v1/trips/trip-neha-barcelona-progress/publish',
    headers: { authorization: `Bearer ${token}`, 'idempotency-key': 'publish-public-trip' },
    payload: {
      title: 'Four days in Barcelona',
      summary: 'A draft.',
      visibility: 'public',
      selectedMediaAssetIds: [],
      coverMediaAssetId: null,
      tags: ['architecture'],
    },
  });
  assert.equal(published.statusCode, 200);
  const trip = published.json().trip;
  const publicResponse = await app.inject({
    method: 'GET',
    url: `/v1/public/trips/${trip.slug}`,
  });
  assert.equal(publicResponse.statusCode, 200);
  assert.equal(publicResponse.json().trip.id, 'trip-neha-barcelona-progress');
  assert.equal(publicResponse.json().trip.ownerUserId, undefined);
  assert.equal(publicResponse.json().trip.tenantId, undefined);
  const edit = await app.inject({
    method: 'PATCH',
    url: `/v1/trips/${trip.id}`,
    headers: { authorization: `Bearer ${token}` },
    payload: { summary: 'Updated itinerary text' },
  });
  assert.equal(edit.statusCode, 200);
  const unchanged = await app.inject({ method: 'GET', url: `/v1/public/trips/${trip.slug}` });
  assert.equal(unchanged.json().trip.summary, 'A draft.');
  const republish = await app.inject({
    method: 'POST',
    url: `/v1/trips/${trip.id}/publish`,
    headers: {
      authorization: `Bearer ${token}`,
      'idempotency-key': `publish-${trip.id}-${edit.json().trip.version}`,
    },
    payload: {
      title: trip.title,
      summary: 'Updated itinerary text',
      visibility: 'public',
      selectedMediaAssetIds: [],
      coverMediaAssetId: null,
      tags: [],
    },
  });
  assert.equal(republish.statusCode, 200);
  const updated = await app.inject({ method: 'GET', url: `/v1/public/trips/${trip.slug}` });
  assert.equal(updated.json().trip.summary, 'Updated itinerary text');
  const unpublish = await app.inject({
    method: 'POST',
    url: `/v1/trips/${trip.id}/unpublish`,
    headers: { authorization: `Bearer ${token}` },
  });
  assert.equal(unpublish.statusCode, 200);
  const revoked = await app.inject({ method: 'GET', url: `/v1/public/trips/${trip.slug}` });
  assert.equal(revoked.statusCode, 404);
  await app.close();
});
