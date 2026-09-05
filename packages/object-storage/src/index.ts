export interface PresignedUpload {
  objectKey: string;
  uploadUrl: string;
  expiresAt: string;
}

export interface ObjectStore {
  prepareUpload(input: {
    tenantId: string;
    ownerUserId: string;
    tripId: string;
    assetId: string;
    mimeType: string;
  }): Promise<PresignedUpload>;
  exists(objectKey: string): Promise<boolean>;
  delete(objectKey: string): Promise<void>;
}

export function privateObjectKey(
  tenantId: string,
  ownerUserId: string,
  tripId: string,
  assetId: string,
  kind: 'analysis' | 'raw',
): string {
  return `private/${tenantId}/${ownerUserId}/${tripId}/${assetId}/${kind}`;
}

export function publicObjectKey(tenantId: string, tripId: string, assetId: string): string {
  return `published/${tenantId}/${tripId}/${assetId}`;
}

export class InMemoryObjectStore implements ObjectStore {
  private readonly objects = new Set<string>();

  async prepareUpload(input: {
    tenantId: string;
    ownerUserId: string;
    tripId: string;
    assetId: string;
    mimeType: string;
  }): Promise<PresignedUpload> {
    const objectKey = `private/${input.tenantId}/${input.ownerUserId}/${input.tripId}/${input.assetId}`;
    return {
      objectKey,
      uploadUrl: `memory://${objectKey}`,
      expiresAt: new Date(Date.now() + 900_000).toISOString(),
    };
  }

  async exists(objectKey: string): Promise<boolean> {
    return this.objects.has(objectKey);
  }

  async delete(objectKey: string): Promise<void> {
    this.objects.delete(objectKey);
  }

  markUploaded(objectKey: string): void {
    this.objects.add(objectKey);
  }
}

export class S3CompatibleObjectStore implements ObjectStore {
  async prepareUpload(): Promise<PresignedUpload> {
    throw new Error(
      'S3-compatible signing is intentionally an infrastructure adapter; configure it before production use.',
    );
  }

  async exists(): Promise<boolean> {
    throw new Error('S3-compatible object store is not configured.');
  }

  async delete(): Promise<void> {
    throw new Error('S3-compatible object store is not configured.');
  }
}
