import { cloneFixture, mayaBarcelona } from '@vayca/fixtures';
import type { PhotoEvidence, TripDraft } from '@vayca/domain';
import { reconstructionResultSchema } from './schemas.js';
import {
  reconstructionPromptVersion,
  reconstructionSystemPrompt,
} from './reconstruction-prompt.js';

export interface TripReconstructorInput {
  tripId: string;
  tenantId: string;
  ownerUserId: string;
  photos: PhotoEvidence[];
  model?: string;
}

export interface TripReconstructor {
  readonly provider: 'mock' | 'openai';
  reconstruct(input: TripReconstructorInput): Promise<TripDraft>;
}

export class MockTripReconstructor implements TripReconstructor {
  readonly provider = 'mock' as const;

  async reconstruct(input: TripReconstructorInput): Promise<TripDraft> {
    const draft = cloneFixture(mayaBarcelona);
    draft.id = input.tripId;
    draft.tenantId = input.tenantId;
    draft.ownerUserId = input.ownerUserId;
    draft.status = 'draft';
    draft.visibility = 'private';
    draft.slug = null;
    draft.publishedAt = null;
    draft.summary = `A draft reconstructed from ${input.photos.length} selected photos. Review the three open questions before sharing.`;
    return reconstructionResultSchema.parse(draft);
  }
}

export class OpenAITripReconstructor implements TripReconstructor {
  readonly provider = 'openai' as const;

  constructor(
    private readonly apiKey: string,
    private readonly defaultModel = 'gpt-4.1-mini',
  ) {}

  async reconstruct(input: TripReconstructorInput): Promise<TripDraft> {
    const response = await fetch('https://api.openai.com/v1/responses', {
      method: 'POST',
      headers: { authorization: `Bearer ${this.apiKey}`, 'content-type': 'application/json' },
      body: JSON.stringify({
        model: input.model ?? this.defaultModel,
        input: [
          { role: 'system', content: [{ type: 'input_text', text: reconstructionSystemPrompt }] },
          {
            role: 'user',
            content: [
              {
                type: 'input_text',
                text: JSON.stringify({
                  tripId: input.tripId,
                  tenantId: input.tenantId,
                  ownerUserId: input.ownerUserId,
                  photos: input.photos,
                }),
              },
            ],
          },
        ],
        text: { format: { type: 'json_object' } },
        metadata: { prompt_version: reconstructionPromptVersion },
      }),
    });
    if (!response.ok)
      throw new Error(`OpenAI reconstruction failed with status ${response.status}`);
    const payload = (await response.json()) as { output_text?: string };
    if (!payload.output_text)
      throw new Error('OpenAI reconstruction returned no structured output');
    return reconstructionResultSchema.parse(JSON.parse(payload.output_text));
  }
}

export { reconstructionPromptVersion };
