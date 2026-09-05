export interface ReconstructionQueuePayload {
  jobId: string;
  tenantId: string;
  ownerUserId: string;
  tripId: string;
  correlationId: string;
}

export interface JobQueue {
  enqueue(payload: ReconstructionQueuePayload): Promise<void>;
}

export class LocalJobQueue implements JobQueue {
  private readonly handlers = new Set<(payload: ReconstructionQueuePayload) => Promise<void>>();

  onJob(handler: (payload: ReconstructionQueuePayload) => Promise<void>): void {
    this.handlers.add(handler);
  }

  async enqueue(payload: ReconstructionQueuePayload): Promise<void> {
    queueMicrotask(() => {
      for (const handler of this.handlers) void handler(payload);
    });
  }
}

export class CloudTasksJobQueue implements JobQueue {
  constructor(private readonly queuePath: string) {}

  async enqueue(_payload: ReconstructionQueuePayload): Promise<void> {
    throw new Error(
      `Cloud Tasks adapter is configured at ${this.queuePath}; provision credentials before use.`,
    );
  }
}
