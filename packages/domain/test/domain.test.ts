import assert from 'node:assert/strict';
import test from 'node:test';
import type { TripDraft } from '../src/index.js';
import {
  classifyConfidence,
  buildCameraRollCandidates,
  buildTripDraftFromEvidence,
  clonePublicTrip,
  clusterPhotos,
  haversineKm,
  normalizeUsername,
  publicTrip,
  selectRepresentativeEvidence,
  slugify,
} from '../src/index.js';

test('normalizes usernames and slugs deterministically', () => {
  assert.equal(normalizeUsername('  Maya.Solé! '), 'mayasole');
  assert.equal(slugify('Maya’s Four Days in Barcelona'), 'maya-s-four-days-in-barcelona');
});

test('classifies honest confidence states', () => {
  assert.equal(classifyConfidence(0.98, false), 'confirmed');
  assert.equal(classifyConfidence(0.72, false), 'likely');
  assert.equal(classifyConfidence(0.99, true), 'uncertain');
});

test('clusters photos by local day, time gap, and distance', () => {
  const photos = [
    {
      id: 'media-a',
      mediaAssetId: 'a',
      tenantId: 'tenant-a',
      ownerUserId: 'user-a',
      takenAt: '2024-09-10T08:00:00Z',
      latitude: 41.4036,
      longitude: 2.1744,
      isScreenshot: false,
      selectedForAnalysis: false,
    },
    {
      id: 'media-b',
      mediaAssetId: 'b',
      tenantId: 'tenant-a',
      ownerUserId: 'user-a',
      takenAt: '2024-09-10T10:00:00Z',
      latitude: 41.404,
      longitude: 2.174,
      isScreenshot: false,
      selectedForAnalysis: false,
    },
    {
      id: 'media-c',
      mediaAssetId: 'c',
      tenantId: 'tenant-a',
      ownerUserId: 'user-a',
      takenAt: '2024-09-11T10:00:00Z',
      latitude: 41.38,
      longitude: 2.17,
      isScreenshot: false,
      selectedForAnalysis: false,
    },
  ];
  assert.equal(clusterPhotos(photos, { timeZone: 'Europe/Madrid' }).length, 2);
  assert.ok((haversineKm(photos[0]!, photos[1]!) ?? 100) < 1);
});

test('caps representative evidence per trip and cluster', () => {
  const photos = Array.from({ length: 8 }, (_, index) => ({
    id: `media-${index}`,
    mediaAssetId: String(index),
    tenantId: 'tenant-a',
    ownerUserId: 'user-a',
    takenAt: `2024-09-10T${String(index).padStart(2, '0')}:00:00Z`,
    latitude: 41.4,
    longitude: 2.17,
    isScreenshot: index === 0,
    selectedForAnalysis: false,
  }));
  const selected = selectRepresentativeEvidence(photos, 4, 2);
  assert.ok(selected.length <= 4);
  assert.ok(selected.every((photo) => !photo.isScreenshot));
});

test('automatic discovery ignores screenshots and attaches nearby non-GPS photos', () => {
  const photos = [
    ...Array.from({ length: 3 }, (_, index) => ({
      id: `located-${index}`,
      mediaAssetId: `located-media-${index}`,
      tenantId: 'tenant-a',
      ownerUserId: 'user-a',
      takenAt: `2024-09-10T${String(8 + index).padStart(2, '0')}:00:00Z`,
      latitude: 52.37 + index * 0.001,
      longitude: 4.9 + index * 0.001,
      isScreenshot: false,
      selectedForAnalysis: false,
    })),
    {
      id: 'nearby-no-gps',
      mediaAssetId: 'nearby-no-gps-media',
      tenantId: 'tenant-a',
      ownerUserId: 'user-a',
      takenAt: '2024-09-10T11:00:00Z',
      latitude: null,
      longitude: null,
      isScreenshot: false,
      selectedForAnalysis: false,
    },
    ...Array.from({ length: 4 }, (_, index) => ({
      id: `screenshot-${index}`,
      mediaAssetId: `screenshot-media-${index}`,
      tenantId: 'tenant-a',
      ownerUserId: 'user-a',
      takenAt: `2024-09-10T${String(12 + index).padStart(2, '0')}:00:00Z`,
      latitude: null,
      longitude: null,
      isScreenshot: true,
      selectedForAnalysis: false,
    })),
  ];

  const candidates = buildCameraRollCandidates(photos, {
    tenantId: 'tenant-a',
    ownerUserId: 'user-a',
    timeZone: 'Europe/Amsterdam',
  });

  assert.equal(candidates.length, 1);
  assert.equal(candidates[0]?.photoCount, 4);
  assert.equal(candidates[0]?.gpsPhotoCount, 3);
  assert.ok(candidates[0]?.assetIds.includes('nearby-no-gps-media'));
  assert.ok(candidates[0]?.assetIds.every((id) => !id.startsWith('screenshot-')));
});

test('groups camera-roll metadata into a trip and day maps', () => {
  const photos = Array.from({ length: 6 }, (_, index) => ({
    id: `evidence-${index}`,
    mediaAssetId: `media-${index}`,
    tenantId: 'tenant-a',
    ownerUserId: 'user-a',
    takenAt: new Date(
      Date.UTC(2024, 8, 10 + Math.floor(index / 3), 8 + (index % 3), 0),
    ).toISOString(),
    latitude: 41.4 + index * 0.001,
    longitude: 2.17 + index * 0.001,
    isScreenshot: false,
    selectedForAnalysis: false,
  }));
  const candidates = buildCameraRollCandidates(photos, {
    tenantId: 'tenant-a',
    ownerUserId: 'user-a',
    timeZone: 'Europe/Madrid',
  });
  assert.equal(candidates.length, 1);
  assert.equal(candidates[0]?.tripId, null);
  assert.equal(candidates[0]?.photoCount, 6);
  assert.ok((candidates[0]?.mapPoints?.length ?? 0) > 0);

  const draft = buildTripDraftFromEvidence(
    {
      id: 'trip-a',
      tenantId: 'tenant-a',
      ownerUserId: 'user-a',
      title: 'Camera roll trip',
      city: 'Barcelona',
      region: null,
      country: 'GPS metadata',
      timezone: 'Europe/Madrid',
      startDate: '2024-09-10',
      endDate: '2024-09-11',
      summary: '',
      status: 'draft',
      visibility: 'private',
      slug: null,
      coverMediaUrl: null,
      days: [],
      tags: [],
      version: 1,
      clonedFromTripId: null,
      publishedAt: null,
    },
    photos,
  );
  assert.equal(draft.days.length, 2);
  assert.ok((draft.days[0]?.mapPoints?.length ?? 0) > 0);
  assert.equal(draft.days[0]?.stops[0]?.placeName, 'Barcelona');
  assert.ok(draft.selectedMediaAssetIds?.length);
});

test('splits distant areas in one time window into separate trip candidates', () => {
  const photos = [
    ...Array.from({ length: 3 }, (_, index) => ({
      id: `amsterdam-${index}`,
      mediaAssetId: `amsterdam-media-${index}`,
      tenantId: 'tenant-a',
      ownerUserId: 'user-a',
      takenAt: `2024-09-10T${String(8 + index).padStart(2, '0')}:00:00Z`,
      latitude: 52.37 + index * 0.002,
      longitude: 4.9 + index * 0.002,
      isScreenshot: false,
      selectedForAnalysis: false,
    })),
    ...Array.from({ length: 3 }, (_, index) => ({
      id: `paris-${index}`,
      mediaAssetId: `paris-media-${index}`,
      tenantId: 'tenant-a',
      ownerUserId: 'user-a',
      takenAt: `2024-09-10T${String(14 + index).padStart(2, '0')}:00:00Z`,
      latitude: 48.85 + index * 0.002,
      longitude: 2.35 + index * 0.002,
      isScreenshot: false,
      selectedForAnalysis: false,
    })),
  ];
  const candidates = buildCameraRollCandidates(photos, {
    tenantId: 'tenant-a',
    ownerUserId: 'user-a',
    timeZone: 'Europe/Amsterdam',
  });

  assert.equal(candidates.length, 2);
  assert.deepEqual(candidates.map((candidate) => candidate.photoCount).sort(), [3, 3]);
  assert.ok(candidates.every((candidate) => !candidate.city.includes('°')));
  assert.deepEqual(
    candidates.flatMap((candidate) => candidate.assetIds).sort(),
    photos.map((photo) => photo.mediaAssetId).sort(),
  );
});

test('clones only public itinerary fields', () => {
  const source: TripDraft = {
    id: 'trip-1',
    tenantId: 'tenant-maya',
    ownerUserId: 'maya',
    title: 'Barcelona',
    city: 'Barcelona',
    region: null,
    country: 'Spain',
    timezone: 'Europe/Madrid',
    startDate: '2024-09-10',
    endDate: '2024-09-13',
    summary: 'A good trip',
    status: 'published' as const,
    visibility: 'public' as const,
    slug: 'barcelona',
    coverMediaUrl: 'private://raw',
    publicCoverMediaUrl: 'https://cdn.example/cover.jpg',
    tags: ['architecture'],
    version: 2,
    clonedFromTripId: null,
    publishedAt: '2024-09-20T00:00:00.000Z',
    days: [
      {
        id: 'day-1',
        dayNumber: 1,
        localDate: '2024-09-10',
        title: 'Stone and light',
        summary: 'Morning',
        stops: [
          {
            id: 'stop-1-id',
            clientKey: 'stop-1',
            evidenceMediaAssetIds: ['private-media'],
            evidenceImageUrl: null,
            publicEvidenceImageUrl: 'https://cdn.example/stop.jpg',
            placeName: 'Sagrada Família',
            placeType: 'landmark',
            approximateStartTime: '09:30',
            approximateEndTime: null,
            latitude: 41.4036,
            longitude: 2.1744,
            locality: 'Eixample',
            noteSuggestion: 'Go early',
            sources: ['visual'],
            confidence: 0.9,
            confidenceLevel: 'confirmed' as const,
            needsConfirmation: false,
            uncertaintyReason: null,
            evidenceSummary: 'Landmark detail',
            sentiment: null,
          },
        ],
      },
    ],
  };
  const clone = clonePublicTrip(source, 'trip-2', 'neha');
  assert.equal(clone.coverMediaUrl, null);
  assert.equal(clone.publicCoverMediaUrl, null);
  assert.deepEqual(clone.days[0]?.stops[0]?.evidenceMediaAssetIds, []);
  assert.equal(clone.days[0]?.stops[0]?.publicEvidenceImageUrl, null);
  assert.equal(clone.visibility, 'private');

  const published = publicTrip(source);
  assert.equal(published.coverMediaUrl, 'https://cdn.example/cover.jpg');
  assert.equal(published.days[0]?.stops[0]?.evidenceImageUrl, 'https://cdn.example/stop.jpg');

  const privateProjection = publicTrip({ ...source, visibility: 'private' });
  assert.equal(privateProjection.coverMediaUrl, null);
  assert.equal(privateProjection.days[0]?.stops[0]?.evidenceImageUrl, null);
});
