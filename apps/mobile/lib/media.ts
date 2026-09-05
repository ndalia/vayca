import * as ImagePicker from 'expo-image-picker';
import * as Location from 'expo-location';
import * as MediaLibrary from 'expo-media-library';
import { Platform } from 'react-native';
import {
  buildCameraRollCandidates,
  isScreenshot,
  localDateFor,
  type CandidateTrip,
  type PhotoEvidence,
} from '@vayca/domain';

const PAGE_SIZE = 100;
const INFO_BATCH_SIZE = 12;

export interface MediaScanResult {
  photos: PhotoEvidence[];
  candidates: CandidateTrip[];
  timeZone: string;
  stats: {
    gpsPhotoCount: number;
    screenshotsSkipped: number;
    metadataFailures: number;
  };
}

export interface MediaScanOptions {
  startDate?: string;
  endDate?: string;
}

function timeZone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
}

function mediaDateBounds(options: MediaScanOptions) {
  return {
    createdAfter: options.startDate ? new Date(`${options.startDate}T00:00:00`) : undefined,
    createdBefore: options.endDate ? new Date(`${options.endDate}T23:59:59.999`) : undefined,
  };
}

function isWithinDateRange(photo: PhotoEvidence, options: MediaScanOptions, zone: string): boolean {
  if (!options.startDate && !options.endDate) return true;
  if (!photo.takenAt) return false;
  const date = localDateFor(photo.takenAt, zone);
  return (
    (!options.startDate || date >= options.startDate) &&
    (!options.endDate || date <= options.endDate)
  );
}

function isoFromMilliseconds(value: number | undefined): string | null {
  return value && value > 0 ? new Date(value).toISOString() : null;
}

function exifRecord(value: object | null | undefined): Record<string, unknown> {
  return value && typeof value === 'object' ? (value as Record<string, unknown>) : {};
}

function coordinate(value: unknown): number | null {
  const parsed = typeof value === 'number' ? value : Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function nativeLocation(value: unknown): { latitude: number; longitude: number } | null {
  if (!value || typeof value !== 'object') return null;
  const record = value as Record<string, unknown>;
  const latitude = coordinate(record.latitude);
  const longitude = coordinate(record.longitude);
  if (
    latitude === null ||
    longitude === null ||
    latitude < -90 ||
    latitude > 90 ||
    longitude < -180 ||
    longitude > 180
  )
    return null;
  return { latitude, longitude };
}

function numberFromExif(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (Array.isArray(value)) {
    const numbers = value.map(numberFromExif).filter((item): item is number => item !== null);
    if (!numbers.length) return null;
    return numbers[0]! + (numbers[1] ?? 0) / 60 + (numbers[2] ?? 0) / 3600;
  }
  if (typeof value === 'object' && value !== null) {
    const fraction = value as { numerator?: unknown; denominator?: unknown };
    const numerator = numberFromExif(fraction.numerator);
    const denominator = numberFromExif(fraction.denominator);
    if (numerator !== null && denominator) return numerator / denominator;
  }
  if (typeof value === 'string') {
    const numbers = value.match(/-?[0-9]+(?:\.[0-9]+)?/g)?.map(Number) ?? [];
    if (numbers.length >= 3) return numbers[0]! + numbers[1]! / 60 + numbers[2]! / 3600;
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return parsed;
  }
  return null;
}

function exifDate(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const match = value.match(/^(\d{4})[:/-](\d{2})[:/-](\d{2})[ T](\d{2}):(\d{2}):(\d{2})/);
  const date = match
    ? new Date(`${match[1]}-${match[2]}-${match[3]}T${match[4]}:${match[5]}:${match[6]}Z`)
    : new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}

function locationFromExif(
  exif: Record<string, unknown>,
): { latitude: number; longitude: number } | null {
  const records = [exif, exif.GPS, exif['{GPS}']].filter(
    (value): value is Record<string, unknown> => Boolean(value && typeof value === 'object'),
  );
  for (const record of records) {
    const latitude = numberFromExif(record.GPSLatitude ?? record.Latitude);
    const longitude = numberFromExif(record.GPSLongitude ?? record.Longitude);
    if (latitude === null || longitude === null) continue;
    const latitudeRef = String(record.GPSLatitudeRef ?? record.LatitudeRef ?? '').toUpperCase();
    const longitudeRef = String(record.GPSLongitudeRef ?? record.LongitudeRef ?? '').toUpperCase();
    return {
      latitude: latitudeRef === 'S' ? -Math.abs(latitude) : latitude,
      longitude: longitudeRef === 'W' ? -Math.abs(longitude) : longitude,
    };
  }
  return null;
}

function fromLibraryAsset(
  asset: MediaLibrary.Asset,
  info: MediaLibrary.AssetInfo | null,
  tenantId: string,
  ownerUserId: string,
): PhotoEvidence {
  const exif = exifRecord(info?.exif);
  const exifLocation = locationFromExif(exif);
  const location = nativeLocation(info?.location) ?? exifLocation;
  return {
    id: `evidence-${asset.id}`,
    mediaAssetId: `media-${asset.id}`,
    clientAssetId: asset.id,
    tenantId,
    ownerUserId,
    takenAt: isoFromMilliseconds(asset.creationTime),
    latitude: location?.latitude ?? null,
    longitude: location?.longitude ?? null,
    isScreenshot:
      asset.mediaSubtypes?.includes('screenshot') ||
      isScreenshot(asset.filename, asset.width, asset.height),
    selectedForAnalysis: false,
    uri: info?.localUri ?? info?.uri ?? asset.uri,
    filename: asset.filename,
    width: asset.width,
    height: asset.height,
    modificationTime: isoFromMilliseconds(asset.modificationTime),
  };
}

async function assetInfo(
  asset: MediaLibrary.Asset | string,
): Promise<MediaLibrary.AssetInfo | null> {
  try {
    return await MediaLibrary.getAssetInfoAsync(asset, { shouldDownloadFromNetwork: false });
  } catch {
    return null;
  }
}

async function labelCandidatesByArea(
  photos: PhotoEvidence[],
  candidates: CandidateTrip[],
): Promise<{ photos: PhotoEvidence[]; candidates: CandidateTrip[] }> {
  const labelsByPoint = new Map<string, { city: string; country: string } | null>();
  const labelsByAsset = new Map<string, { city: string; country: string }>();
  const labeledCandidates: CandidateTrip[] = [];

  for (const candidate of candidates) {
    const points = candidate.mapPoints ?? [];
    const point = points.length
      ? {
          latitude: points.reduce((sum, item) => sum + item.latitude, 0) / points.length,
          longitude: points.reduce((sum, item) => sum + item.longitude, 0) / points.length,
        }
      : undefined;
    let label: { city: string; country: string } | null = null;
    if (point && Platform.OS !== 'web') {
      const key = `${point.latitude.toFixed(2)},${point.longitude.toFixed(2)}`;
      if (labelsByPoint.has(key)) {
        label = labelsByPoint.get(key) ?? null;
      } else {
        try {
          const address = (await Location.reverseGeocodeAsync(point))[0];
          const city = address?.city ?? address?.district ?? address?.subregion ?? address?.region;
          label = city ? { city, country: address?.country ?? candidate.country } : null;
        } catch {
          label = null;
        }
        labelsByPoint.set(key, label);
      }
    }
    const resolved = label
      ? {
          ...candidate,
          city: label.city,
          country: label.country,
          mapPoints: candidate.mapPoints?.map((mapPoint) => ({
            ...mapPoint,
            label: label.city,
          })),
        }
      : candidate;
    labeledCandidates.push(resolved);
    if (label) {
      for (const assetId of candidate.assetIds ?? []) labelsByAsset.set(assetId, label);
    }
  }

  return {
    candidates: labeledCandidates,
    photos: photos.map((photo) => {
      const label = labelsByAsset.get(photo.mediaAssetId);
      return label ? { ...photo, locationLabel: label.city, countryLabel: label.country } : photo;
    }),
  };
}

export async function scanCameraRoll(
  tenantId: string,
  ownerUserId: string,
  onProgress?: (scanned: number, total?: number) => void,
  options: MediaScanOptions = {},
): Promise<MediaScanResult> {
  const permission = await MediaLibrary.requestPermissionsAsync(false, ['photo']);
  if (!permission.granted) throw new Error('Photo access was not granted.');
  if (permission.accessPrivileges === 'limited')
    throw new Error(
      'VAYCA can only see a selected subset of your photos. Open Settings → Photos and choose Full Access for Expo Go or VAYCA, then scan again.',
    );
  const zone = timeZone();
  const bounds = mediaDateBounds(options);
  const photos: PhotoEvidence[] = [];
  const seen = new Set<string>();
  let processedCount = 0;
  let screenshotsSkipped = 0;
  let metadataFailures = 0;
  let after: string | undefined;
  let hasNextPage = true;
  while (hasNextPage) {
    const page = await MediaLibrary.getAssetsAsync({
      first: PAGE_SIZE,
      after,
      mediaType: 'photo',
      sortBy: [['creationTime', false]],
      createdAfter: bounds.createdAfter,
      createdBefore: bounds.createdBefore,
    });
    for (let index = 0; index < page.assets.length; index += INFO_BATCH_SIZE) {
      const batch = page.assets.slice(index, index + INFO_BATCH_SIZE);
      const batchPhotos = await Promise.all(
        batch.map(async (asset) => {
          const info = await assetInfo(asset);
          if (!info) metadataFailures += 1;
          return fromLibraryAsset(asset, info, tenantId, ownerUserId);
        }),
      );
      processedCount += batch.length;
      for (const photo of batchPhotos) {
        if (!isWithinDateRange(photo, options, zone)) continue;
        if (seen.has(photo.clientAssetId ?? photo.mediaAssetId)) continue;
        seen.add(photo.clientAssetId ?? photo.mediaAssetId);
        if (photo.isScreenshot) {
          screenshotsSkipped += 1;
          continue;
        }
        photos.push(photo);
      }
      onProgress?.(processedCount, page.totalCount);
    }
    hasNextPage = page.hasNextPage && Boolean(page.endCursor);
    after = page.endCursor;
  }
  const labeled = await labelCandidatesByArea(
    photos,
    buildCameraRollCandidates(photos, { tenantId, ownerUserId, timeZone: zone }),
  );
  return {
    photos: labeled.photos,
    candidates: labeled.candidates,
    timeZone: zone,
    stats: {
      gpsPhotoCount: labeled.photos.filter((photo) => photo.latitude !== null).length,
      screenshotsSkipped,
      metadataFailures,
    },
  };
}

function fromPickerAsset(
  asset: ImagePicker.ImagePickerAsset,
  info: MediaLibrary.AssetInfo | null,
  index: number,
  tenantId: string,
  ownerUserId: string,
): PhotoEvidence {
  const exif = exifRecord(asset.exif ?? info?.exif);
  const exifLocation = locationFromExif(exif);
  const location = nativeLocation(info?.location) ?? exifLocation;
  const id = asset.assetId ?? `picker-${index}-${asset.uri}`;
  return {
    id: `evidence-${id}`,
    mediaAssetId: `media-${id}`,
    clientAssetId: id,
    tenantId,
    ownerUserId,
    takenAt:
      isoFromMilliseconds(info?.creationTime) ?? exifDate(exif.DateTimeOriginal ?? exif.CreateDate),
    latitude: location?.latitude ?? null,
    longitude: location?.longitude ?? null,
    isScreenshot:
      info?.mediaSubtypes?.includes('screenshot') ||
      isScreenshot(asset.fileName, asset.width, asset.height),
    selectedForAnalysis: false,
    uri: asset.uri,
    filename: asset.fileName ?? undefined,
    width: asset.width,
    height: asset.height,
    modificationTime: isoFromMilliseconds(info?.modificationTime),
  };
}

export async function pickPhotoEvidence(
  tenantId: string,
  ownerUserId: string,
  options: MediaScanOptions = {},
): Promise<MediaScanResult> {
  const permission = await ImagePicker.requestMediaLibraryPermissionsAsync();
  if (!permission.granted) throw new Error('Photo access was not granted.');
  const result = await ImagePicker.launchImageLibraryAsync({
    mediaTypes: ['images'],
    allowsMultipleSelection: true,
    selectionLimit: 120,
    orderedSelection: true,
    quality: 0.9,
    exif: true,
  });
  if (result.canceled)
    return {
      photos: [],
      candidates: [],
      timeZone: timeZone(),
      stats: { gpsPhotoCount: 0, screenshotsSkipped: 0, metadataFailures: 0 },
    };
  const zone = timeZone();
  let metadataFailures = 0;
  const photos = (
    await Promise.all(
      result.assets.map(async (asset, index) => {
        const info = asset.assetId ? await assetInfo(asset.assetId) : null;
        if (asset.assetId && !info) metadataFailures += 1;
        return fromPickerAsset(asset, info, index, tenantId, ownerUserId);
      }),
    )
  ).filter((photo) => isWithinDateRange(photo, options, zone));
  const candidates = buildCameraRollCandidates(photos, {
    tenantId,
    ownerUserId,
    timeZone: zone,
    minPhotos: 1,
    includeScreenshots: true,
  }).map((candidate) => ({ ...candidate, source: 'manual' as const }));
  const labeled = await labelCandidatesByArea(photos, candidates);
  return {
    photos: labeled.photos,
    candidates: labeled.candidates,
    timeZone: zone,
    stats: {
      gpsPhotoCount: labeled.photos.filter((photo) => photo.latitude !== null).length,
      screenshotsSkipped: 0,
      metadataFailures,
    },
  };
}
