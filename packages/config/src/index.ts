import { z } from 'zod';

const booleanFromEnv = z.preprocess((value) => value === 'true' || value === true, z.boolean());
const integerFromEnv = z.preprocess((value) => Number(value), z.number().int().positive());

export const serverEnvSchema = z.object({
  NODE_ENV: z.enum(['development', 'test', 'production']).default('development'),
  APP_ENV: z.enum(['local', 'development', 'staging', 'production']).default('local'),
  PUBLIC_WEB_URL: z.string().url().default('http://localhost:3000'),
  PUBLIC_API_URL: z.string().url().default('http://localhost:4000'),
  DATABASE_URL: z.string().default('postgresql://vayca:vayca@localhost:5432/vayca'),
  DATABASE_POOL_MAX: integerFromEnv.default(10),
  BETTER_AUTH_SECRET: z.string().min(16).default('local-vayca-demo-secret-change-me'),
  BETTER_AUTH_URL: z.string().url().default('http://localhost:4000'),
  OBJECT_STORAGE_DRIVER: z.enum(['s3', 'memory']).default('memory'),
  S3_ENDPOINT: z.string().url().optional(),
  S3_REGION: z.string().default('us-east-1'),
  S3_ACCESS_KEY_ID: z.string().optional(),
  S3_SECRET_ACCESS_KEY: z.string().optional(),
  S3_FORCE_PATH_STYLE: booleanFromEnv.default(true),
  PRIVATE_MEDIA_BUCKET: z.string().default('vayca-private'),
  PUBLIC_MEDIA_BUCKET: z.string().default('vayca-public'),
  QUEUE_DRIVER: z.enum(['local', 'cloud_tasks']).default('local'),
  GCP_PROJECT_ID: z.string().optional(),
  GCP_REGION: z.string().default('us-central1'),
  CLOUD_TASKS_QUEUE: z.string().default('vayca-reconstruction'),
  CLOUD_TASKS_WORKER_URL: z.string().url().optional(),
  CLOUD_TASKS_SERVICE_ACCOUNT: z.string().email().optional(),
  OPENAI_API_KEY: z.string().optional(),
  OPENAI_RECONSTRUCTION_MODEL: z.string().default('gpt-4.1-mini'),
  AI_PROVIDER: z.enum(['mock', 'openai']).default('mock'),
  MAX_IMPORT_PHOTOS: integerFromEnv.default(120),
  MAX_AI_IMAGES_PER_TRIP: integerFromEnv.default(24),
  MAX_AI_IMAGES_PER_CLUSTER: integerFromEnv.default(3),
  MAX_ANALYSIS_IMAGE_EDGE: integerFromEnv.default(1024),
  SENTRY_DSN: z.string().url().optional(),
  ANALYTICS_DRIVER: z.enum(['database', 'console']).default('console'),
  DEMO_MODE: booleanFromEnv.default(false),
});

export type ServerEnv = z.infer<typeof serverEnvSchema>;

export function loadServerEnv(values: NodeJS.ProcessEnv = process.env): ServerEnv {
  const parsed = serverEnvSchema.safeParse(values);
  if (!parsed.success) {
    const details = parsed.error.issues
      .map((issue) => `${issue.path.join('.')}: ${issue.message}`)
      .join('; ');
    throw new Error(`Invalid VAYCA environment: ${details}`);
  }
  if (
    parsed.data.APP_ENV === 'production' &&
    parsed.data.AI_PROVIDER === 'openai' &&
    !parsed.data.OPENAI_API_KEY
  ) {
    throw new Error('OPENAI_API_KEY is required when AI_PROVIDER=openai in production');
  }
  if (parsed.data.APP_ENV === 'production') {
    if (parsed.data.DEMO_MODE) throw new Error('DEMO_MODE must be disabled in production');
    if (parsed.data.AI_PROVIDER === 'mock')
      throw new Error('AI_PROVIDER=mock is forbidden in production');
    if (parsed.data.BETTER_AUTH_SECRET === 'local-vayca-demo-secret-change-me')
      throw new Error('BETTER_AUTH_SECRET must be replaced in production');
    if (parsed.data.OBJECT_STORAGE_DRIVER !== 's3')
      throw new Error('OBJECT_STORAGE_DRIVER=s3 is required in production');
    if (parsed.data.QUEUE_DRIVER !== 'cloud_tasks')
      throw new Error('QUEUE_DRIVER=cloud_tasks is required in production');
    if (
      !parsed.data.PUBLIC_WEB_URL.startsWith('https://') ||
      !parsed.data.PUBLIC_API_URL.startsWith('https://') ||
      !parsed.data.BETTER_AUTH_URL.startsWith('https://')
    ) {
      throw new Error('HTTPS public and authentication URLs are required in production');
    }
  }
  return parsed.data;
}
