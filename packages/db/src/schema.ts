import { sql } from 'drizzle-orm';
import {
  boolean,
  check,
  integer,
  jsonb,
  pgTable,
  primaryKey,
  text,
  timestamp,
  uniqueIndex,
  uuid,
} from 'drizzle-orm/pg-core';

const timestamps = {
  createdAt: timestamp('created_at', { withTimezone: true }).defaultNow().notNull(),
  updatedAt: timestamp('updated_at', { withTimezone: true }).defaultNow().notNull(),
};

export const tenants = pgTable('tenants', {
  id: uuid('id').defaultRandom().primaryKey(),
  slug: text('slug').notNull().unique(),
  name: text('name').notNull(),
  ...timestamps,
});

export const users = pgTable(
  'users',
  {
    id: uuid('id').defaultRandom().primaryKey(),
    tenantId: uuid('tenant_id').notNull(),
    email: text('email').notNull(),
    ...timestamps,
  },
  (table) => [uniqueIndex('users_email_lower_idx').on(sql`lower(${table.email})`)],
);

export const profiles = pgTable(
  'profiles',
  {
    id: uuid('id').defaultRandom().primaryKey(),
    tenantId: uuid('tenant_id').notNull(),
    userId: uuid('user_id').notNull().unique(),
    username: text('username').notNull(),
    displayName: text('display_name').notNull(),
    avatarMediaId: uuid('avatar_media_id'),
    bio: text('bio').notNull().default(''),
    ...timestamps,
  },
  (table) => [uniqueIndex('profiles_username_lower_idx').on(sql`lower(${table.username})`)],
);

export const follows = pgTable(
  'follows',
  {
    tenantId: uuid('tenant_id').notNull(),
    followerUserId: uuid('follower_user_id').notNull(),
    followingUserId: uuid('following_user_id').notNull(),
    createdAt: timestamps.createdAt,
  },
  (table) => [
    primaryKey({ columns: [table.tenantId, table.followerUserId, table.followingUserId] }),
    check('follows_no_self', sql`${table.followerUserId} <> ${table.followingUserId}`),
  ],
);

export const trips = pgTable(
  'trips',
  {
    id: uuid('id').defaultRandom().primaryKey(),
    tenantId: uuid('tenant_id').notNull(),
    ownerUserId: uuid('owner_user_id').notNull(),
    title: text('title').notNull(),
    slug: text('slug'),
    city: text('city').notNull(),
    region: text('region'),
    country: text('country').notNull(),
    timezone: text('timezone').notNull(),
    startDate: text('start_date').notNull(),
    endDate: text('end_date').notNull(),
    summary: text('summary').notNull().default(''),
    status: text('status').notNull().default('draft'),
    visibility: text('visibility').notNull().default('private'),
    coverMediaAssetId: uuid('cover_media_asset_id'),
    clonedFromTripId: uuid('cloned_from_trip_id'),
    clonedFromOwnerUserId: uuid('cloned_from_owner_user_id'),
    version: integer('version').notNull().default(1),
    publishedAt: timestamp('published_at', { withTimezone: true }),
    deletedAt: timestamp('deleted_at', { withTimezone: true }),
    ...timestamps,
  },
  (table) => [uniqueIndex('trips_published_slug_idx').on(table.slug)],
);

export const tripTags = pgTable(
  'trip_tags',
  {
    tenantId: uuid('tenant_id').notNull(),
    tripId: uuid('trip_id').notNull(),
    normalizedTag: text('normalized_tag').notNull(),
    displayTag: text('display_tag').notNull(),
    orderIndex: integer('order_index').notNull().default(0),
  },
  (table) => [primaryKey({ columns: [table.tenantId, table.tripId, table.normalizedTag] })],
);

export const tripDays = pgTable('trip_days', {
  id: uuid('id').defaultRandom().primaryKey(),
  tenantId: uuid('tenant_id').notNull(),
  tripId: uuid('trip_id').notNull(),
  dayNumber: integer('day_number').notNull(),
  localDate: text('local_date').notNull(),
  title: text('title').notNull(),
  summary: text('summary').notNull().default(''),
  orderIndex: integer('order_index').notNull().default(0),
  ...timestamps,
});

export const tripStops = pgTable('trip_stops', {
  id: uuid('id').defaultRandom().primaryKey(),
  tenantId: uuid('tenant_id').notNull(),
  tripDayId: uuid('trip_day_id').notNull(),
  clientKey: text('client_key').notNull(),
  orderIndex: integer('order_index').notNull().default(0),
  placeName: text('place_name'),
  placeType: text('place_type').notNull(),
  approximateStartTime: text('approximate_start_time'),
  approximateEndTime: text('approximate_end_time'),
  latitude: text('latitude'),
  longitude: text('longitude'),
  locality: text('locality'),
  address: text('address'),
  notes: text('notes'),
  sentiment: text('sentiment'),
  confidence: text('confidence').notNull().default('0'),
  confidenceLevel: text('confidence_level').notNull().default('uncertain'),
  needsConfirmation: boolean('needs_confirmation').notNull().default(true),
  uncertaintyReason: text('uncertainty_reason'),
  evidenceSummary: text('evidence_summary').notNull().default(''),
  ...timestamps,
});

export const mediaAssets = pgTable('media_assets', {
  id: uuid('id').defaultRandom().primaryKey(),
  tenantId: uuid('tenant_id').notNull(),
  ownerUserId: uuid('owner_user_id').notNull(),
  tripId: uuid('trip_id'),
  clientAssetId: text('client_asset_id').notNull(),
  mediaKind: text('media_kind').notNull().default('photo'),
  originalFilename: text('original_filename'),
  mimeType: text('mime_type').notNull(),
  privateObjectKey: text('private_object_key'),
  thumbnailObjectKey: text('thumbnail_object_key'),
  analysisObjectKey: text('analysis_object_key'),
  publicObjectKey: text('public_object_key'),
  takenAt: timestamp('taken_at', { withTimezone: true }),
  latitude: text('latitude'),
  longitude: text('longitude'),
  width: integer('width'),
  height: integer('height'),
  orientation: integer('orientation'),
  isScreenshot: boolean('is_screenshot').notNull().default(false),
  contentHash: text('content_hash'),
  uploadStatus: text('upload_status').notNull().default('created'),
  selectedForPublication: boolean('selected_for_publication').notNull().default(false),
  sensitiveReviewStatus: text('sensitive_review_status').notNull().default('unreviewed'),
  ...timestamps,
});

export const tripStopMedia = pgTable(
  'trip_stop_media',
  {
    tenantId: uuid('tenant_id').notNull(),
    tripStopId: uuid('trip_stop_id').notNull(),
    mediaAssetId: uuid('media_asset_id').notNull(),
    orderIndex: integer('order_index').notNull().default(0),
    isPrimary: boolean('is_primary').notNull().default(false),
    evidenceSource: text('evidence_source').notNull(),
  },
  (table) => [primaryKey({ columns: [table.tenantId, table.tripStopId, table.mediaAssetId] })],
);

export const reconstructionJobs = pgTable('reconstruction_jobs', {
  id: uuid('id').defaultRandom().primaryKey(),
  tenantId: uuid('tenant_id').notNull(),
  tripId: uuid('trip_id').notNull(),
  ownerUserId: uuid('owner_user_id').notNull(),
  idempotencyKey: text('idempotency_key').notNull(),
  status: text('status').notNull().default('queued'),
  stage: text('stage').notNull().default('reading_metadata'),
  completedUnits: integer('completed_units').notNull().default(0),
  totalUnits: integer('total_units').notNull().default(5),
  inputPhotoCount: integer('input_photo_count').notNull().default(0),
  analyzedPhotoCount: integer('analyzed_photo_count').notNull().default(0),
  provider: text('provider').notNull().default('mock'),
  model: text('model'),
  promptVersion: text('prompt_version'),
  attemptCount: integer('attempt_count').notNull().default(0),
  errorCode: text('error_code'),
  errorMessageSafe: text('error_message_safe'),
  correlationId: text('correlation_id').notNull(),
  startedAt: timestamp('started_at', { withTimezone: true }),
  completedAt: timestamp('completed_at', { withTimezone: true }),
  ...timestamps,
});

export const reconstructionBatches = pgTable('reconstruction_batches', {
  id: uuid('id').defaultRandom().primaryKey(),
  tenantId: uuid('tenant_id').notNull(),
  reconstructionJobId: uuid('reconstruction_job_id').notNull(),
  batchIndex: integer('batch_index').notNull(),
  inputHash: text('input_hash').notNull(),
  status: text('status').notNull().default('queued'),
  providerResponseHash: text('provider_response_hash'),
  attemptCount: integer('attempt_count').notNull().default(0),
  completedAt: timestamp('completed_at', { withTimezone: true }),
  ...timestamps,
});

export const savedTrips = pgTable(
  'saved_trips',
  {
    tenantId: uuid('tenant_id').notNull(),
    userId: uuid('user_id').notNull(),
    tripId: uuid('trip_id').notNull(),
    createdAt: timestamps.createdAt,
  },
  (table) => [primaryKey({ columns: [table.tenantId, table.userId, table.tripId] })],
);

export const importSessions = pgTable('import_sessions', {
  id: uuid('id').defaultRandom().primaryKey(),
  tenantId: uuid('tenant_id').notNull(),
  ownerUserId: uuid('owner_user_id').notNull(),
  clientSessionId: text('client_session_id').notNull(),
  status: text('status').notNull().default('created'),
  expectedAssetCount: integer('expected_asset_count').notNull().default(0),
  uploadedAssetCount: integer('uploaded_asset_count').notNull().default(0),
  metadata: jsonb('metadata').notNull().default({}),
  expiresAt: timestamp('expires_at', { withTimezone: true }).notNull(),
  ...timestamps,
});

export const idempotencyRecords = pgTable(
  'idempotency_records',
  {
    tenantId: uuid('tenant_id').notNull(),
    scope: text('scope').notNull(),
    ownerUserId: uuid('owner_user_id').notNull(),
    key: text('key').notNull(),
    requestHash: text('request_hash').notNull(),
    responseStatus: integer('response_status').notNull(),
    responseBody: jsonb('response_body').notNull(),
    expiresAt: timestamp('expires_at', { withTimezone: true }).notNull(),
    createdAt: timestamps.createdAt,
  },
  (table) => [primaryKey({ columns: [table.tenantId, table.scope, table.ownerUserId, table.key] })],
);

export const productEvents = pgTable('product_events', {
  id: uuid('id').defaultRandom().primaryKey(),
  tenantId: uuid('tenant_id').notNull(),
  userId: uuid('user_id'),
  anonymousId: text('anonymous_id'),
  eventName: text('event_name').notNull(),
  properties: jsonb('properties').notNull().default({}),
  occurredAt: timestamp('occurred_at', { withTimezone: true }).notNull(),
  createdAt: timestamps.createdAt,
});
