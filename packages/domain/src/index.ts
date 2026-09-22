export type EvidenceSource =
  | 'user'
  | 'timestamp'
  | 'gps'
  | 'visual'
  | 'screenshot_text'
  | 'booking_screenshot'
  | 'inferred';

export type ConfidenceLevel = 'confirmed' | 'likely' | 'uncertain';
export type TripVisibility = 'private' | 'unlisted' | 'public';
export type TripStatus = 'draft' | 'processing' | 'published' | 'deleted';
export type Sentiment = 'loved' | 'liked' | 'skip' | null;
export type CandidateSource = 'camera_roll' | 'manual' | 'demo';

export interface Tenant {
  id: string;
  slug: string;
  name: string;
}

export interface User {
  id: string;
  tenantId: string;
  email: string;
}

export interface Profile {
  id: string;
  tenantId: string;
  userId: string;
  username: string;
  displayName: string;
  bio: string;
  avatarUrl: string;
}

export interface PhotoEvidence {
  id: string;
  mediaAssetId: string;
  tenantId: string;
  ownerUserId: string;
  takenAt: string | null;
  latitude: number | null;
  longitude: number | null;
  isScreenshot: boolean;
  selectedForAnalysis: boolean;
  clientAssetId?: string;
  uri?: string;
  filename?: string;
  width?: number;
  height?: number;
  modificationTime?: string | null;
  contentHash?: string;
  locationLabel?: string;
  countryLabel?: string;
}

export interface TripMapPoint {
  id: string;
  latitude: number;
  longitude: number;
  mediaAssetId?: string;
  label?: string | null;
}

export interface TripStopCandidate {
  id: string;
  clientKey: string;
  evidenceMediaAssetIds: string[];
  evidenceImageUrl: string | null;
  /** Explicitly published derivative; raw evidenceImageUrl remains private. */
  publicEvidenceImageUrl?: string | null;
  placeName: string | null;
  placeType: string | null;
  approximateStartTime: string | null;
  approximateEndTime: string | null;
  latitude: number | null;
  longitude: number | null;
  locality: string | null;
  noteSuggestion: string | null;
  sources: EvidenceSource[];
  confidence: number;
  confidenceLevel: ConfidenceLevel;
  needsConfirmation: boolean;
  uncertaintyReason: string | null;
  evidenceSummary: string;
  sentiment: Sentiment;
}

export interface TripDayDraft {
  id: string;
  dayNumber: number;
  localDate: string;
  title: string;
  summary: string;
  stops: TripStopCandidate[];
  mapPoints?: TripMapPoint[];
}

export interface TripDraft {
  id: string;
  tenantId: string;
  ownerUserId: string;
  title: string;
  city: string;
  region: string | null;
  country: string;
  timezone: string;
  startDate: string;
  endDate: string;
  summary: string;
  status: TripStatus;
  visibility: TripVisibility;
  slug: string | null;
  coverMediaUrl: string | null;
  /** Explicitly published derivative; raw coverMediaUrl remains private. */
  publicCoverMediaUrl?: string | null;
  days: TripDayDraft[];
  tags: string[];
  version: number;
  clonedFromTripId: string | null;
  publishedAt: string | null;
  selectedMediaAssetIds?: string[];
  coverMediaAssetId?: string | null;
}

export type ReconstructionStage =
  | 'reading_metadata'
  | 'grouping_days'
  | 'selecting_evidence'
  | 'identifying_places'
  | 'building_timeline'
  | 'ready_to_review'
  | 'failed';

export interface ReconstructionJob {
  id: string;
  tenantId: string;
  tripId: string;
  status: 'queued' | 'running' | 'review_ready' | 'failed';
  stage: ReconstructionStage;
  completedUnits: number;
  totalUnits: number;
  inputPhotoCount: number;
  analyzedPhotoCount: number;
  attemptCount: number;
  correlationId: string;
  errorMessageSafe: string | null;
}

export interface CandidateTrip {
  id: string;
  tenantId: string;
  ownerUserId: string;
  tripId: string | null;
  city: string;
  country: string;
  startDate: string | null;
  endDate: string | null;
  photoCount: number;
  gpsPhotoCount?: number;
  assetIds: string[];
  timezone?: string;
  dayCount?: number;
  mapPoints?: TripMapPoint[];
  representativeAssetIds?: string[];
  previewUris?: string[];
  source?: CandidateSource;
}

export interface PublicationPayload {
  title: string;
  summary: string;
  visibility: TripVisibility;
  selectedMediaAssetIds: string[];
  coverMediaAssetId: string | null;
  tags: string[];
}

export const reconstructionStages: Array<{ id: ReconstructionStage; label: string }> = [
  { id: 'reading_metadata', label: 'Reading metadata' },
  { id: 'grouping_days', label: 'Grouping days' },
  { id: 'selecting_evidence', label: 'Selecting evidence' },
  { id: 'identifying_places', label: 'Identifying places' },
  { id: 'building_timeline', label: 'Building timeline' },
  { id: 'ready_to_review', label: 'Ready to review' },
];

export function normalizeUsername(value: string): string {
  return value
    .trim()
    .normalize('NFKD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9_]/g, '')
    .slice(0, 30);
}

export function slugify(value: string): string {
  return value
    .normalize('NFKD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 70);
}

export function classifyConfidence(
  confidence: number,
  needsConfirmation: boolean,
): ConfidenceLevel {
  if (needsConfirmation || confidence < 0.65) return 'uncertain';
  if (confidence < 0.88) return 'likely';
  return 'confirmed';
}

export function isScreenshot(
  filename: string | null | undefined,
  width?: number,
  height?: number,
): boolean {
  const normalized = filename?.toLowerCase() ?? '';
  if (normalized.includes('screenshot') || normalized.includes('screen shot')) return true;
  if (normalized.endsWith('.png') && width !== undefined && height !== undefined) {
    return width / height < 0.7 || width / height > 1.8;
  }
  return false;
}

export function haversineKm(
  first: Pick<PhotoEvidence, 'latitude' | 'longitude'>,
  second: Pick<PhotoEvidence, 'latitude' | 'longitude'>,
): number | null {
  if (
    first.latitude === null ||
    first.longitude === null ||
    second.latitude === null ||
    second.longitude === null
  ) {
    return null;
  }
  const radians = (degrees: number) => (degrees * Math.PI) / 180;
  const latitudeDelta = radians(second.latitude - first.latitude);
  const longitudeDelta = radians(second.longitude - first.longitude);
  const a =
    Math.sin(latitudeDelta / 2) ** 2 +
    Math.cos(radians(first.latitude)) *
      Math.cos(radians(second.latitude)) *
      Math.sin(longitudeDelta / 2) ** 2;
  return 6371 * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

export function localDateFor(isoTimestamp: string, timeZone: string): string {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).formatToParts(new Date(isoTimestamp));
  const values = Object.fromEntries(parts.map((part) => [part.type, part.value]));
  return `${values.year}-${values.month}-${values.day}`;
}

export function clusterPhotos(
  photos: PhotoEvidence[],
  options: { timeZone: string; gapHours?: number; distanceKm?: number } = { timeZone: 'UTC' },
): PhotoEvidence[][] {
  const gapHours = options.gapHours ?? 8;
  const distanceKm = options.distanceKm ?? 35;
  const sorted = [...photos].sort((a, b) => (a.takenAt ?? '').localeCompare(b.takenAt ?? ''));
  const clusters: PhotoEvidence[][] = [];
  for (const photo of sorted) {
    const current = clusters.at(-1);
    const previous = current?.at(-1);
    if (!current || !previous) {
      clusters.push([photo]);
      continue;
    }
    if (!photo.takenAt || !previous.takenAt) {
      if (!photo.takenAt && !previous.takenAt) current.push(photo);
      else clusters.push([photo]);
      continue;
    }
    const gap =
      (new Date(photo.takenAt).getTime() - new Date(previous.takenAt).getTime()) / 3_600_000;
    const distance = haversineKm(photo, previous);
    const sameDay =
      localDateFor(photo.takenAt, options.timeZone) ===
      localDateFor(previous.takenAt, options.timeZone);
    if (sameDay && gap <= gapHours && (distance === null || distance <= distanceKm))
      current.push(photo);
    else clusters.push([photo]);
  }
  return clusters;
}

export function selectRepresentativeEvidence(
  photos: PhotoEvidence[],
  maxTrip = 24,
  maxCluster = 3,
  timeZone = 'UTC',
): PhotoEvidence[] {
  const clusters = clusterPhotos(photos, { timeZone });
  const selected: PhotoEvidence[] = [];
  for (const cluster of clusters) {
    const ranked = [...cluster].sort((a, b) => {
      const screenshotDelta = Number(a.isScreenshot) - Number(b.isScreenshot);
      if (screenshotDelta) return screenshotDelta;
      const gpsDelta = Number(b.latitude !== null) - Number(a.latitude !== null);
      if (gpsDelta) return gpsDelta;
      return (a.takenAt ?? '').localeCompare(b.takenAt ?? '');
    });
    selected.push(...ranked.slice(0, maxCluster));
  }
  return selected.slice(0, maxTrip);
}

function dateDifference(first: string, second: string): number {
  return Math.round(
    (new Date(`${second}T12:00:00Z`).getTime() - new Date(`${first}T12:00:00Z`).getTime()) /
      86_400_000,
  );
}

function mapPointsForPhotos(photos: PhotoEvidence[], label?: string | null): TripMapPoint[] {
  const points: TripMapPoint[] = [];
  for (const photo of [...photos].sort((a, b) =>
    (a.takenAt ?? '').localeCompare(b.takenAt ?? ''),
  )) {
    if (photo.latitude === null || photo.longitude === null) continue;
    const previous = points.at(-1);
    if (
      previous &&
      Math.abs(previous.latitude - photo.latitude) < 0.0001 &&
      Math.abs(previous.longitude - photo.longitude) < 0.0001
    )
      continue;
    points.push({
      id: `map-point-${photo.mediaAssetId}`,
      latitude: photo.latitude,
      longitude: photo.longitude,
      mediaAssetId: photo.mediaAssetId,
      label: label ?? null,
    });
  }
  return points.slice(0, 36);
}

// ponytail: fixed-radius centroids keep onboarding predictable; use place boundaries if edge cases matter.
function splitPhotosByArea(photos: PhotoEvidence[], radiusKm = 35): PhotoEvidence[][] {
  const groups: Array<{
    photos: PhotoEvidence[];
    center: { latitude: number; longitude: number };
  }> = [];
  const withoutLocation: PhotoEvidence[] = [];
  const sorted = [...photos].sort((a, b) => (a.takenAt ?? '').localeCompare(b.takenAt ?? ''));

  for (const photo of sorted) {
    if (photo.latitude === null || photo.longitude === null) {
      withoutLocation.push(photo);
      continue;
    }
    let nearestIndex = -1;
    let nearestDistance = Number.POSITIVE_INFINITY;
    for (let index = 0; index < groups.length; index += 1) {
      const distance = haversineKm(photo, groups[index]!.center) ?? Number.POSITIVE_INFINITY;
      if (distance < nearestDistance) {
        nearestIndex = index;
        nearestDistance = distance;
      }
    }
    const group = nearestDistance <= radiusKm ? groups[nearestIndex]! : undefined;
    if (group) {
      group.photos.push(photo);
      const located = group.photos.filter(
        (item) => item.latitude !== null && item.longitude !== null,
      );
      group.center = {
        latitude: located.reduce((sum, item) => sum + (item.latitude ?? 0), 0) / located.length,
        longitude: located.reduce((sum, item) => sum + (item.longitude ?? 0), 0) / located.length,
      };
    } else {
      groups.push({
        photos: [photo],
        center: { latitude: photo.latitude, longitude: photo.longitude },
      });
    }
  }

  const unassigned: PhotoEvidence[] = [];
  for (const photo of withoutLocation) {
    if (!photo.takenAt) {
      unassigned.push(photo);
      continue;
    }
    let nearestGroup: (typeof groups)[number] | undefined;
    let nearestHours = Number.POSITIVE_INFINITY;
    for (const group of groups) {
      for (const located of group.photos) {
        if (!located.takenAt) continue;
        const hours =
          Math.abs(new Date(photo.takenAt).getTime() - new Date(located.takenAt).getTime()) /
          3_600_000;
        if (hours < nearestHours) {
          nearestHours = hours;
          nearestGroup = group;
        }
      }
    }
    if (nearestGroup && nearestHours <= 18) nearestGroup.photos.push(photo);
    else unassigned.push(photo);
  }

  return [...groups.map((group) => group.photos), ...(unassigned.length ? [unassigned] : [])];
}

function localTimeFor(isoTimestamp: string | null, timeZone: string): string | null {
  if (!isoTimestamp) return null;
  return new Intl.DateTimeFormat('en-GB', {
    timeZone,
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(new Date(isoTimestamp));
}

function groupPhotosByTripDate(
  photos: PhotoEvidence[],
  timeZone: string,
): Array<{ localDate: string | null; photos: PhotoEvidence[]; lastDate: string | null }> {
  const dated = new Map<string, PhotoEvidence[]>();
  const withoutDate: PhotoEvidence[] = [];
  for (const photo of photos) {
    if (!photo.takenAt) withoutDate.push(photo);
    else {
      const date = localDateFor(photo.takenAt, timeZone);
      dated.set(date, [...(dated.get(date) ?? []), photo]);
    }
  }
  const groups: Array<{
    localDate: string | null;
    photos: PhotoEvidence[];
    lastDate: string | null;
  }> = [];
  for (const [localDate, datePhotos] of [...dated.entries()].sort(([a], [b]) =>
    a.localeCompare(b),
  )) {
    const current = groups.at(-1);
    const firstDate = current?.localDate;
    const previousDate = current?.lastDate;
    if (
      !current ||
      !firstDate ||
      !previousDate ||
      dateDifference(previousDate, localDate) > 2 ||
      dateDifference(firstDate, localDate) > 7
    ) {
      groups.push({ localDate, photos: [...datePhotos], lastDate: localDate });
    } else {
      current.photos.push(...datePhotos);
      current.lastDate = localDate;
    }
  }
  if (withoutDate.length) groups.push({ localDate: null, photos: withoutDate, lastDate: null });
  return groups;
}

function groupPhotosByLocalDate(
  photos: PhotoEvidence[],
  timeZone: string,
): Array<{ localDate: string | null; photos: PhotoEvidence[] }> {
  const dated = new Map<string, PhotoEvidence[]>();
  const withoutDate: PhotoEvidence[] = [];
  for (const photo of photos) {
    if (!photo.takenAt) withoutDate.push(photo);
    else {
      const date = localDateFor(photo.takenAt, timeZone);
      dated.set(date, [...(dated.get(date) ?? []), photo]);
    }
  }
  const groups: Array<{ localDate: string | null; photos: PhotoEvidence[] }> = [...dated.entries()]
    .sort(([first], [second]) => first.localeCompare(second))
    .map(([localDate, datePhotos]) => ({ localDate, photos: datePhotos }));
  if (withoutDate.length) groups.push({ localDate: null, photos: withoutDate });
  return groups;
}

export function buildCameraRollCandidates(
  photos: PhotoEvidence[],
  options: {
    tenantId: string;
    ownerUserId: string;
    timeZone?: string;
    minPhotos?: number;
    includeScreenshots?: boolean;
  },
): CandidateTrip[] {
  const timeZone = options.timeZone ?? 'UTC';
  const minPhotos = options.minPhotos ?? 3;
  const discoveryPhotos = options.includeScreenshots
    ? photos
    : photos.filter((photo) => !photo.isScreenshot);
  return groupPhotosByTripDate(discoveryPhotos, timeZone).flatMap((group, groupIndex) =>
    splitPhotosByArea(group.photos)
      .filter((area) => area.length >= minPhotos)
      .map((area, areaIndex) => {
        const located = area.filter((photo) => photo.latitude !== null && photo.longitude !== null);
        const representatives = selectRepresentativeEvidence(area, 24, 3, timeZone);
        const dates = area
          .filter((photo) => photo.takenAt)
          .map((photo) => localDateFor(photo.takenAt as string, timeZone))
          .sort();
        const startDate = dates[0] ?? null;
        const endDate = dates.at(-1) ?? startDate;
        return {
          id: `candidate-${group.localDate ?? 'undated'}-${groupIndex + 1}-${areaIndex + 1}`,
          tenantId: options.tenantId,
          ownerUserId: options.ownerUserId,
          tripId: null,
          city: located.length ? 'Nearby location' : 'Location unknown',
          country: located.length ? 'Country to confirm' : 'No location metadata',
          startDate,
          endDate,
          photoCount: area.length,
          gpsPhotoCount: located.length,
          assetIds: area.map((photo) => photo.mediaAssetId),
          timezone: timeZone,
          dayCount: startDate && endDate ? dateDifference(startDate, endDate) + 1 : 1,
          mapPoints: mapPointsForPhotos(area),
          representativeAssetIds: representatives.map((photo) => photo.mediaAssetId),
          previewUris: representatives
            .flatMap((photo) => (photo.uri ? [photo.uri] : []))
            .slice(0, 4),
          source: 'camera_roll',
        };
      }),
  );
}

export function buildTripDraftFromEvidence(
  baseTrip: TripDraft,
  photos: PhotoEvidence[],
): TripDraft {
  const timeZone = baseTrip.timezone || 'UTC';
  const groups = groupPhotosByLocalDate(photos, timeZone);
  const days = groups.map((group, dayIndex) => {
    const clusters = clusterPhotos(group.photos, { timeZone, gapHours: 4, distanceKm: 8 });
    const stops = clusters.map((cluster, stopIndex) => {
      const located = cluster.find((photo) => photo.latitude !== null && photo.longitude !== null);
      const areaLabel = located?.locationLabel ?? (located ? baseTrip.city : null);
      const placeName = areaLabel;
      const confidence = located ? 0.76 : 0.35;
      const needsConfirmation = !located;
      return {
        id: `${baseTrip.id}-day-${dayIndex + 1}-stop-${stopIndex + 1}`,
        clientKey: `day-${dayIndex + 1}-stop-${stopIndex + 1}`,
        evidenceMediaAssetIds: cluster.map((photo) => photo.mediaAssetId),
        evidenceImageUrl: cluster.find((photo) => photo.uri)?.uri ?? null,
        placeName,
        placeType: 'photo cluster',
        approximateStartTime: localTimeFor(cluster[0]?.takenAt ?? null, timeZone),
        approximateEndTime: localTimeFor(cluster.at(-1)?.takenAt ?? null, timeZone),
        latitude: located?.latitude ?? null,
        longitude: located?.longitude ?? null,
        locality: areaLabel,
        noteSuggestion: located
          ? `${cluster.length} photos grouped by time and nearby area.`
          : `${cluster.length} photos grouped by time; location still needs your help.`,
        sources: (located ? ['timestamp', 'gps'] : ['timestamp']) as EvidenceSource[],
        confidence,
        confidenceLevel: classifyConfidence(confidence, needsConfirmation),
        needsConfirmation,
        uncertaintyReason: needsConfirmation
          ? 'No GPS location was available for this photo group.'
          : null,
        evidenceSummary: located
          ? `${cluster.length} camera-roll photos share a nearby area.`
          : `${cluster.length} camera-roll photos share a time cluster, but no GPS area was found.`,
        sentiment: null,
      };
    });
    const mapPoints = clusters.flatMap((cluster) =>
      mapPointsForPhotos(
        cluster,
        cluster.find((photo) => photo.locationLabel)?.locationLabel ?? baseTrip.city,
      ),
    );
    const localDate = group.localDate ?? (baseTrip.startDate || 'Date unknown');
    return {
      id: `${baseTrip.id}-day-${dayIndex + 1}`,
      dayNumber: dayIndex + 1,
      localDate,
      title: `Camera-roll trail · Day ${String(dayIndex + 1).padStart(2, '0')}`,
      summary: `${group.photos.length} photos · ${mapPoints.length} GPS points · ${stops.length} grouped moments.`,
      stops,
      mapPoints,
    };
  });
  const representatives = selectRepresentativeEvidence(photos, 24, 3, timeZone);
  const dates = days.map((day) => day.localDate).filter((date) => /^\d{4}-\d{2}-\d{2}$/.test(date));
  return {
    ...baseTrip,
    startDate: dates[0] ?? baseTrip.startDate,
    endDate: dates.at(-1) ?? baseTrip.endDate,
    summary:
      baseTrip.summary || `${photos.length} camera-roll photos grouped into ${days.length} days.`,
    days,
    selectedMediaAssetIds: representatives.map((photo) => photo.mediaAssetId),
    coverMediaAssetId: representatives[0]?.mediaAssetId ?? null,
  };
}

export type PublicProfile = Pick<Profile, 'username' | 'displayName' | 'bio'>;
export type PublicStop = Pick<
  TripStopCandidate,
  'id' | 'placeName' | 'placeType' | 'approximateStartTime' | 'approximateEndTime'
> & { evidenceImageUrl: string | null };
export type PublicDay = Pick<TripDayDraft, 'id' | 'dayNumber' | 'localDate' | 'title'> & {
  stops: PublicStop[];
};
export type PublicTrip = Pick<
  TripDraft,
  | 'id'
  | 'title'
  | 'city'
  | 'region'
  | 'country'
  | 'timezone'
  | 'startDate'
  | 'endDate'
  | 'summary'
  | 'status'
  | 'visibility'
  | 'slug'
  | 'tags'
  | 'version'
  | 'publishedAt'
> & { coverMediaUrl: string | null; days: PublicDay[] };

export function publicProfile(profile: PublicProfile): PublicProfile {
  return { username: profile.username, displayName: profile.displayName, bio: profile.bio };
}

/** Explicit allowlist. Raw media stays private; only published derivatives may be exposed. */
export function publicTrip(trip: TripDraft | PublicTrip): PublicTrip {
  const publicCoverMediaUrl =
    trip.visibility !== 'private' &&
    'publicCoverMediaUrl' in trip &&
    typeof trip.publicCoverMediaUrl === 'string'
      ? trip.publicCoverMediaUrl
      : null;
  return {
    id: trip.id,
    title: trip.title,
    city: trip.city,
    region: trip.region,
    country: trip.country,
    timezone: trip.timezone,
    startDate: trip.startDate,
    endDate: trip.endDate,
    summary: trip.summary,
    status: trip.status,
    visibility: trip.visibility,
    slug: trip.slug,
    tags: [...trip.tags],
    version: trip.version,
    publishedAt: trip.publishedAt,
    coverMediaUrl: publicCoverMediaUrl,
    days: trip.days.map((day, dayIndex) => ({
      id: `${trip.id}-day-${dayIndex + 1}`,
      dayNumber: day.dayNumber,
      localDate: day.localDate,
      title: day.title,
      stops: day.stops
        .filter((stop) => !('needsConfirmation' in stop) || !stop.needsConfirmation)
        .map((stop, stopIndex) => ({
          id: `${trip.id}-day-${dayIndex + 1}-stop-${stopIndex + 1}`,
          placeName: stop.placeName,
          placeType: stop.placeType,
          approximateStartTime: stop.approximateStartTime,
          approximateEndTime: stop.approximateEndTime,
          evidenceImageUrl:
            trip.visibility !== 'private' &&
            'publicEvidenceImageUrl' in stop &&
            typeof stop.publicEvidenceImageUrl === 'string'
              ? stop.publicEvidenceImageUrl
              : null,
        })),
    })),
  };
}

export function clonePublicTrip(
  source: TripDraft | PublicTrip,
  newId: string,
  ownerUserId: string,
  tenantId = `tenant-${ownerUserId}`,
): TripDraft {
  return {
    ...publicTrip(source),
    id: newId,
    tenantId,
    ownerUserId,
    title: `${source.title} · copy`,
    status: 'draft',
    visibility: 'private',
    slug: null,
    coverMediaUrl: null,
    publicCoverMediaUrl: null,
    publishedAt: null,
    clonedFromTripId: source.id,
    version: 1,
    days: publicTrip(source).days.map((day) => ({
      ...day,
      id: `${newId}-${day.dayNumber}`,
      summary: '',
      stops: day.stops.map((stop, index) => ({
        ...stop,
        id: `${newId}-${day.dayNumber}-${index + 1}-id`,
        clientKey: `${newId}-${day.dayNumber}-${index + 1}`,
        evidenceMediaAssetIds: [],
        evidenceImageUrl: null,
        publicEvidenceImageUrl: null,
        sources: ['user'],
        needsConfirmation: false,
        uncertaintyReason: null,
        latitude: null,
        longitude: null,
        locality: null,
        noteSuggestion: null,
        confidence: 0,
        confidenceLevel: 'uncertain',
        evidenceSummary: '',
        sentiment: null,
      })),
      mapPoints: [],
    })),
    selectedMediaAssetIds: [],
    coverMediaAssetId: null,
  };
}
