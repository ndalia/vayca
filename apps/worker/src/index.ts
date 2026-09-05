import { MockTripReconstructor } from '@vayca/ai';
import type { PhotoEvidence } from '@vayca/domain';
import { consoleLogger } from '@vayca/observability';

const logger = consoleLogger();
const reconstructor = new MockTripReconstructor();

export async function runReconstructionJob(input: {
  jobId: string;
  tripId: string;
  tenantId: string;
  ownerUserId: string;
  photos: PhotoEvidence[];
}) {
  logger.info('reconstruction_job_started', { jobId: input.jobId, tripId: input.tripId });
  const result = await reconstructor.reconstruct({
    tripId: input.tripId,
    tenantId: input.tenantId,
    ownerUserId: input.ownerUserId,
    photos: input.photos,
  });
  logger.info('reconstruction_job_completed', {
    jobId: input.jobId,
    tripId: input.tripId,
    stage: 'ready_to_review',
  });
  return result;
}

if (process.argv[1]?.endsWith('index.ts') || process.argv[1]?.endsWith('index.js')) {
  logger.info('worker_started', { queue: process.env.CLOUD_TASKS_QUEUE ?? 'local' });
}
