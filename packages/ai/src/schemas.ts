import { tripDraftSchema } from '@vayca/contracts';

export const reconstructionResultSchema = tripDraftSchema;
export type ReconstructionResult = typeof reconstructionResultSchema._output;
