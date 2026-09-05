import { z } from 'zod';
import type { ReconstructionStage, TripDraft, TripVisibility } from '@vayca/domain';

export const visibilitySchema = z.enum(['private', 'unlisted', 'public']);
export const sentimentSchema = z.enum(['loved', 'liked', 'skip']).nullable();

export const tripMapPointSchema = z.object({
  id: z.string().min(1),
  latitude: z.number().min(-90).max(90),
  longitude: z.number().min(-180).max(180),
  mediaAssetId: z.string().optional(),
  label: z.string().nullable().optional(),
});

export const tripStopSchema = z.object({
  id: z.string().min(1),
  clientKey: z.string().min(1),
  evidenceMediaAssetIds: z.array(z.string()),
  evidenceImageUrl: z.string().nullable(),
  placeName: z.string().nullable(),
  placeType: z.string().min(1),
  approximateStartTime: z.string().nullable(),
  approximateEndTime: z.string().nullable(),
  latitude: z.number().nullable(),
  longitude: z.number().nullable(),
  locality: z.string().nullable(),
  noteSuggestion: z.string().nullable(),
  sources: z.array(
    z.enum([
      'user',
      'timestamp',
      'gps',
      'visual',
      'screenshot_text',
      'booking_screenshot',
      'inferred',
    ]),
  ),
  confidence: z.number().min(0).max(1),
  confidenceLevel: z.enum(['confirmed', 'likely', 'uncertain']),
  needsConfirmation: z.boolean(),
  uncertaintyReason: z.string().nullable(),
  evidenceSummary: z.string(),
  sentiment: sentimentSchema,
});

export const tripDaySchema = z.object({
  id: z.string(),
  dayNumber: z.number().int().positive(),
  localDate: z.string(),
  title: z.string(),
  summary: z.string(),
  stops: z.array(tripStopSchema),
  mapPoints: z.array(tripMapPointSchema).optional(),
});

export const tripDraftSchema = z.object({
  id: z.string(),
  tenantId: z.string(),
  ownerUserId: z.string(),
  title: z.string(),
  city: z.string(),
  region: z.string().nullable(),
  country: z.string(),
  timezone: z.string(),
  startDate: z.string(),
  endDate: z.string(),
  summary: z.string(),
  status: z.enum(['draft', 'processing', 'published', 'deleted']),
  visibility: visibilitySchema,
  slug: z.string().nullable(),
  coverMediaUrl: z.string().nullable(),
  days: z.array(tripDaySchema),
  tags: z.array(z.string()).max(5),
  version: z.number().int().positive(),
  clonedFromTripId: z.string().nullable(),
  publishedAt: z.string().nullable(),
  selectedMediaAssetIds: z.array(z.string()).optional(),
  coverMediaAssetId: z.string().nullable().optional(),
});

export const reconstructionJobSchema = z.object({
  id: z.string(),
  tenantId: z.string(),
  tripId: z.string(),
  status: z.enum(['queued', 'running', 'review_ready', 'failed']),
  stage: z.enum([
    'reading_metadata',
    'grouping_days',
    'selecting_evidence',
    'identifying_places',
    'building_timeline',
    'ready_to_review',
    'failed',
  ]),
  completedUnits: z.number().int().nonnegative(),
  totalUnits: z.number().int().positive(),
  inputPhotoCount: z.number().int().nonnegative(),
  analyzedPhotoCount: z.number().int().nonnegative(),
  attemptCount: z.number().int().positive(),
  correlationId: z.string(),
  errorMessageSafe: z.string().nullable(),
});

export const publicationPayloadSchema = z.object({
  title: z.string().trim().min(1).max(120),
  summary: z.string().trim().max(500),
  visibility: visibilitySchema,
  selectedMediaAssetIds: z.array(z.string()).max(120),
  coverMediaAssetId: z.string().nullable(),
  tags: z.array(z.string().trim().min(1).max(30)).max(5),
});

export const updateStopSchema = z.object({
  placeName: z.string().trim().max(120).nullable().optional(),
  approximateStartTime: z.string().max(10).nullable().optional(),
  noteSuggestion: z.string().trim().max(280).nullable().optional(),
  sentiment: sentimentSchema.optional(),
  needsConfirmation: z.boolean().optional(),
});

export const createTripSchema = z.object({
  title: z.string().trim().min(1).max(120),
  city: z.string().trim().min(1).max(80),
  startDate: z.string(),
  endDate: z.string(),
  summary: z.string().trim().max(500).default(''),
  country: z.string().trim().max(80).default('Unknown'),
  timezone: z.string().trim().max(80).default('UTC'),
});

export const createAccountSchema = z.object({
  email: z.string().trim().email().max(254),
  username: z.string().trim().min(1).max(40),
  displayName: z.string().trim().min(1).max(80),
  password: z.string().min(8).max(128),
});

export const loginAccountSchema = z.object({
  email: z.string().trim().email().max(254),
  password: z.string().min(8).max(128),
});

export const reconstructionPhotoSchema = z.object({
  id: z.string().min(1).max(200),
  mediaAssetId: z.string().min(1).max(200),
  takenAt: z.string().nullable(),
  latitude: z.number().min(-90).max(90).nullable(),
  longitude: z.number().min(-180).max(180).nullable(),
  isScreenshot: z.boolean(),
  selectedForAnalysis: z.boolean(),
});

export const reconstructionInputSchema = z.object({
  inputPhotoCount: z.number().int().nonnegative().max(10000).optional(),
  photos: z.array(reconstructionPhotoSchema).max(2000).default([]),
});

export const errorEnvelopeSchema = z.object({
  error: z.object({
    code: z.string(),
    message: z.string(),
    requestId: z.string(),
    fields: z.record(z.string(), z.array(z.string())).optional(),
  }),
});

export type TripDraftResponse = z.infer<typeof tripDraftSchema> & TripDraft;
export type Visibility = TripVisibility;
export type ReconstructionStageResponse = ReconstructionStage;
