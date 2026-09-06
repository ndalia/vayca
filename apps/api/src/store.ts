import { randomBytes, randomUUID, scryptSync, timingSafeEqual } from 'node:crypto';
import {
  buildTripDraftFromEvidence,
  clonePublicTrip,
  normalizeUsername,
  publicTrip,
  type PublicTrip,
  type PhotoEvidence,
  type ReconstructionJob,
  type TripDraft,
} from '@vayca/domain';
import { cloneFixture, demoPhotoEvidence, demoTrips, initialJobs, profiles } from '@vayca/fixtures';

export interface DemoUser {
  id: string;
  profileId: string;
  tenantId: string;
  username: string;
  displayName: string;
  email: string;
  bio: string;
  avatarUrl: string;
}

export interface ImportSession {
  id: string;
  ownerUserId: string;
  tenantId: string;
  clientSessionId: string;
  status: string;
  expectedAssetCount: number;
  uploadedAssetCount: number;
  assetIds: string[];
  createdAt: string;
}

const users: DemoUser[] = Object.values(profiles).map((profile) => ({
  id: profile.userId,
  profileId: profile.id,
  tenantId: profile.tenantId,
  username: profile.username,
  displayName: profile.displayName,
  email: `${profile.username}@example.com`,
  bio: profile.bio,
  avatarUrl: profile.avatarUrl,
}));

const stageSequence: ReconstructionJob['stage'][] = [
  'reading_metadata',
  'grouping_days',
  'selecting_evidence',
  'identifying_places',
  'building_timeline',
  'ready_to_review',
];

export class DemoStore {
  readonly users = new Map<string, DemoUser>();
  readonly trips = new Map<string, TripDraft>();
  readonly publications = new Map<string, PublicTrip>();
  readonly jobs = new Map<string, ReconstructionJob>();
  readonly sessions = new Map<string, { userId: string; expiresAt: string }>();
  readonly follows = new Set<string>();
  readonly saves = new Set<string>();
  readonly imports = new Map<string, ImportSession>();
  readonly idempotency = new Map<string, unknown>();
  readonly photoEvidence: PhotoEvidence[] = [];
  readonly jobInputs = new Map<string, PhotoEvidence[]>();
  readonly passwordHashes = new Map<string, string>();

  constructor(options: { seedDemo?: boolean } = {}) {
    if (!options.seedDemo) return;
    for (const user of users) this.users.set(user.id, user);
    for (const trip of demoTrips) {
      this.trips.set(trip.id, cloneFixture(trip));
      if (trip.status === 'published' && trip.visibility !== 'private')
        this.publications.set(trip.id, publicTrip(trip));
    }
    for (const job of initialJobs) this.jobs.set(job.id, { ...job });
    this.photoEvidence.push(...demoPhotoEvidence);
    this.follows.add('tenant-neha:user-neha:user-maya');
    this.follows.add('tenant-neha:user-neha:user-priya');
    this.saves.add('tenant-neha:user-neha:trip-alex-amalfi');
  }

  findUserByUsername(username: string): DemoUser | undefined {
    return [...this.users.values()].find((user) => user.username === normalizeUsername(username));
  }

  findUserByEmail(email: string): DemoUser | undefined {
    return [...this.users.values()].find((user) => user.email === email.trim().toLowerCase());
  }

  authenticateUser(email: string, password: string): DemoUser | undefined {
    const user = this.findUserByEmail(email);
    const encoded = user ? this.passwordHashes.get(user.id) : undefined;
    if (!user || !encoded || !verifyPassword(password, encoded)) return undefined;
    return user;
  }

  createUser(input: {
    email: string;
    username: string;
    displayName: string;
    password: string;
  }): DemoUser {
    const user: DemoUser = {
      id: `user-${randomUUID()}`,
      profileId: `profile-${randomUUID()}`,
      tenantId: `tenant-${randomUUID()}`,
      username: normalizeUsername(input.username),
      displayName: input.displayName.trim(),
      email: input.email.trim().toLowerCase(),
      bio: 'Collecting the days worth remembering.',
      avatarUrl: '',
    };
    this.users.set(user.id, user);
    this.passwordHashes.set(user.id, hashPassword(input.password));
    return user;
  }

  getTrip(id: string): TripDraft | undefined {
    return this.trips.get(id);
  }

  getPublicTrip(slugOrId: string): PublicTrip | undefined {
    const trip = [...this.trips.values()].find(
      (trip) =>
        (trip.slug === slugOrId || trip.id === slugOrId) &&
        trip.status === 'published' &&
        trip.visibility !== 'private',
    );
    return trip ? this.publications.get(trip.id) : undefined;
  }

  listPublicTrips(): PublicTrip[] {
    return [...this.trips.values()]
      .filter((trip) => trip.status === 'published' && trip.visibility === 'public')
      .flatMap((trip) => {
        const snapshot = this.publications.get(trip.id);
        return snapshot ? [snapshot] : [];
      });
  }

  createTrip(
    ownerUserId: string,
    tenantId: string,
    input: Pick<
      TripDraft,
      'title' | 'city' | 'startDate' | 'endDate' | 'summary' | 'country' | 'timezone'
    >,
  ): TripDraft {
    const id = `trip-${randomUUID()}`;
    const trip: TripDraft = {
      id,
      tenantId,
      ownerUserId,
      title: input.title,
      city: input.city,
      region: null,
      country: input.country,
      timezone: input.timezone,
      startDate: input.startDate,
      endDate: input.endDate,
      summary: input.summary,
      status: 'draft',
      visibility: 'private',
      slug: null,
      coverMediaUrl: null,
      days: [],
      tags: [],
      version: 1,
      clonedFromTripId: null,
      publishedAt: null,
    };
    this.trips.set(id, trip);
    return trip;
  }

  startJob(
    tripId: string,
    ownerUserId: string,
    tenantId: string,
    inputPhotoCount: number,
    photos: PhotoEvidence[] = [],
  ): ReconstructionJob {
    const existing = [...this.jobs.values()].find(
      (job) => job.tripId === tripId && job.tenantId === tenantId && job.status !== 'failed',
    );
    if (existing) {
      if (photos.length) this.jobInputs.set(existing.id, photos);
      return existing;
    }
    const job: ReconstructionJob = {
      id: `job-${randomUUID()}`,
      tenantId,
      tripId,
      status: 'running',
      stage: 'reading_metadata',
      completedUnits: 0,
      totalUnits: 5,
      inputPhotoCount,
      analyzedPhotoCount: Math.min(
        photos.filter((photo) => photo.selectedForAnalysis).length || photos.length,
        24,
      ),
      attemptCount: 1,
      correlationId: `corr-${randomUUID()}`,
      errorMessageSafe: null,
    };
    this.jobs.set(job.id, job);
    if (photos.length) this.jobInputs.set(job.id, photos);
    const trip = this.trips.get(tripId);
    if (trip && trip.ownerUserId === ownerUserId) trip.status = 'processing';
    return job;
  }

  advanceJob(job: ReconstructionJob): ReconstructionJob {
    if (job.status === 'review_ready' || job.status === 'failed') return job;
    const nextIndex = Math.min(stageSequence.indexOf(job.stage) + 1, stageSequence.length - 1);
    const nextStage = stageSequence[nextIndex] ?? 'ready_to_review';
    job.stage = nextStage;
    job.completedUnits = Math.min(5, Math.max(0, nextIndex));
    if (nextStage === 'ready_to_review') {
      job.status = 'review_ready';
      job.completedUnits = 5;
      const trip = this.trips.get(job.tripId);
      if (trip) {
        const photos = this.jobInputs.get(job.id) ?? [];
        const source = buildTripDraftFromEvidence(trip, photos);
        trip.title = source.title;
        trip.summary = source.summary;
        trip.region = source.region;
        trip.country = source.country;
        trip.timezone = source.timezone;
        trip.startDate = source.startDate;
        trip.endDate = source.endDate;
        trip.tags = source.tags;
        trip.status = 'draft';
        trip.days = source.days;
        trip.coverMediaUrl = source.coverMediaUrl;
        trip.selectedMediaAssetIds = source.selectedMediaAssetIds;
        trip.coverMediaAssetId = source.coverMediaAssetId;
      }
    }
    return job;
  }

  cloneTrip(source: PublicTrip, ownerUserId: string, tenantId: string): TripDraft {
    const clone = clonePublicTrip(source, `trip-${randomUUID()}`, ownerUserId, tenantId);
    this.trips.set(clone.id, clone);
    return clone;
  }

  getJobPhotos(tripId: string, tenantId: string): PhotoEvidence[] {
    const job = [...this.jobs.values()].find(
      (item) => item.tripId === tripId && item.tenantId === tenantId,
    );
    return job ? (this.jobInputs.get(job.id) ?? []) : [];
  }
}

export const demoStore = new DemoStore({ seedDemo: process.env.DEMO_MODE === 'true' });

function hashPassword(password: string): string {
  const salt = randomBytes(16).toString('hex');
  return `${salt}:${scryptSync(password, salt, 32).toString('hex')}`;
}

function verifyPassword(password: string, encoded: string): boolean {
  const [salt, digest] = encoded.split(':');
  if (!salt || !digest) return false;
  try {
    const expected = Buffer.from(digest, 'hex');
    const actual = scryptSync(password, salt, 32);
    return expected.length === actual.length && timingSafeEqual(actual, expected);
  } catch {
    return false;
  }
}
