import * as SQLite from 'expo-sqlite';

export type ImportStatus =
  | 'created'
  | 'permission_granted'
  | 'assets_selected'
  | 'metadata_normalized'
  | 'candidate_confirmed'
  | 'uploading'
  | 'uploaded'
  | 'reconstruction_queued'
  | 'reconstructing'
  | 'review_ready';

export interface ImportManifest {
  id: string;
  tenantId: string;
  ownerUserId: string;
  tripId: string;
  status: ImportStatus;
  expectedAssetCount: number;
  uploadedAssetCount: number;
  updatedAt: string;
}

let database: Promise<SQLite.SQLiteDatabase> | null = null;

async function getDatabase(): Promise<SQLite.SQLiteDatabase> {
  database ??= SQLite.openDatabaseAsync('vayca-imports.db');
  const db = await database;
  await db.execAsync(
    'CREATE TABLE IF NOT EXISTS import_manifests (id TEXT PRIMARY KEY NOT NULL, tenant_id TEXT NOT NULL, owner_user_id TEXT NOT NULL, trip_id TEXT NOT NULL, status TEXT NOT NULL, expected_asset_count INTEGER NOT NULL, uploaded_asset_count INTEGER NOT NULL, updated_at TEXT NOT NULL)',
  );
  return db;
}

export async function saveImportManifest(manifest: ImportManifest): Promise<void> {
  const db = await getDatabase();
  await db.runAsync(
    'INSERT OR REPLACE INTO import_manifests (id, tenant_id, owner_user_id, trip_id, status, expected_asset_count, uploaded_asset_count, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
    manifest.id,
    manifest.tenantId,
    manifest.ownerUserId,
    manifest.tripId,
    manifest.status,
    manifest.expectedAssetCount,
    manifest.uploadedAssetCount,
    manifest.updatedAt,
  );
}

export async function latestImportManifest(
  ownerUserId: string,
  tenantId: string,
): Promise<ImportManifest | null> {
  const db = await getDatabase();
  const row = await db.getFirstAsync<ImportManifest>(
    'SELECT id, tenant_id as tenantId, owner_user_id as ownerUserId, trip_id as tripId, status, expected_asset_count as expectedAssetCount, uploaded_asset_count as uploadedAssetCount, updated_at as updatedAt FROM import_manifests WHERE owner_user_id = ? AND tenant_id = ? ORDER BY updated_at DESC LIMIT 1',
    ownerUserId,
    tenantId,
  );
  return row ?? null;
}
