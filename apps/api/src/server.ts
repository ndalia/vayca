import { randomUUID } from 'node:crypto';
import Fastify, { type FastifyReply, type FastifyRequest } from 'fastify';
import cors from '@fastify/cors';
import helmet from '@fastify/helmet';
import rateLimit from '@fastify/rate-limit';
import { loadServerEnv } from '@vayca/config';
import {
  createAccountSchema,
  createTripSchema,
  loginAccountSchema,
  publicationPayloadSchema,
  reconstructionInputSchema,
  updateStopSchema,
} from '@vayca/contracts';
import {
  normalizeUsername,
  publicProfile,
  publicTrip,
  slugify,
  type ReconstructionJob,
} from '@vayca/domain';
import { consoleLogger } from '@vayca/observability';
import { demoStore, type DemoUser } from './store.js';

const env = loadServerEnv();
const logger = consoleLogger();

type RequestContext = {
  user?: DemoUser;
  headers: Record<string, string | string[] | undefined>;
  params: unknown;
  query: unknown;
  body: unknown;
  id?: string;
};

function requestId(request: Pick<FastifyRequest, 'headers'>): string {
  return (request.headers['x-request-id'] as string | undefined) ?? randomUUID();
}

function error(
  reply: {
    code: (statusCode: number) => { send: (body: unknown) => unknown };
    send: (body: unknown) => unknown;
  },
  request: Pick<FastifyRequest, 'headers'>,
  statusCode: number,
  code: string,
  message: string,
  fields?: Record<string, string[]>,
): void {
  reply.code(statusCode).send({
    error: { code, message, requestId: requestId(request), ...(fields ? { fields } : {}) },
  });
}

function requireUser(request: RequestContext, reply: FastifyReply): DemoUser | null {
  if (request.user) return request.user;
  error(reply, request, 401, 'AUTH_REQUIRED', 'Sign in to continue.');
  return null;
}

function ownsTrip(
  trip: { ownerUserId: string; tenantId: string } | undefined,
  user: DemoUser,
): boolean {
  return Boolean(trip && trip.ownerUserId === user.id && trip.tenantId === user.tenantId);
}

function issueSession(user: DemoUser): { token: string; user: DemoUser } {
  const token = `session-${randomUUID()}`;
  demoStore.sessions.set(token, {
    userId: user.id,
    expiresAt: new Date(Date.now() + 86_400_000).toISOString(),
  });
  return { token, user };
}

function publicTripsFor(user: DemoUser) {
  return demoStore
    .listPublicTrips()
    .filter((trip) => demoStore.getTrip(trip.id)?.ownerUserId === user.id);
}

function visibleProfile(username: string) {
  const user = demoStore.findUserByUsername(username);
  return user && publicTripsFor(user).length ? user : undefined;
}

export function buildApp() {
  if (env.APP_ENV === 'staging' || env.APP_ENV === 'production')
    throw new Error(
      'The in-memory Fastify repository is local-only; configure durable auth and persistence before staging or production.',
    );
  const app = Fastify({
    logger: false,
    genReqId: (raw) =>
      typeof raw.headers['x-request-id'] === 'string' ? raw.headers['x-request-id'] : randomUUID(),
    bodyLimit: 2_000_000,
  });

  app.register(cors, {
    origin: [
      env.PUBLIC_WEB_URL,
      'http://localhost:8081',
      'http://127.0.0.1:8081',
      'http://localhost:8082',
      'http://127.0.0.1:8082',
    ],
    credentials: true,
    methods: ['GET', 'HEAD', 'POST', 'PATCH', 'PUT', 'DELETE', 'OPTIONS'],
  });
  app.register(helmet, { contentSecurityPolicy: false });
  app.register(rateLimit, { max: 120, timeWindow: '1 minute' });

  app.addHook('preHandler', async (request) => {
    const demoUserId = request.headers['x-demo-user'] as string | undefined;
    const bearer = request.headers.authorization?.replace(/^Bearer\s+/i, '');
    const session = demoStore.sessions.get(demoUserId ?? bearer ?? '');
    if (session && new Date(session.expiresAt).getTime() > Date.now())
      (request as unknown as RequestContext).user = demoStore.users.get(session.userId);
  });

  app.get('/health/live', async () => ({ status: 'ok', service: 'vayca-api' }));
  app.get('/health/ready', async () => ({
    status: 'ready',
    demoMode: env.DEMO_MODE,
    database: 'configured-boundary',
  }));

  app.post('/v1/auth/demo', async (request, reply) => {
    if (!env.DEMO_MODE) return error(reply, request, 404, 'NOT_FOUND', 'Demo login is disabled.');
    const user = demoStore.users.get('user-neha');
    if (!user) return error(reply, request, 500, 'DEMO_UNAVAILABLE', 'Demo user is not available.');
    return reply.send(issueSession(user));
  });

  app.post('/v1/auth/account', async (request, reply) => {
    const parsed = createAccountSchema.safeParse(request.body);
    if (!parsed.success)
      return error(
        reply,
        request,
        400,
        'VALIDATION_ERROR',
        'Add a name, username, email, and password of at least 8 characters.',
      );
    const username = normalizeUsername(parsed.data.username);
    if (!username)
      return error(reply, request, 400, 'VALIDATION_ERROR', 'Username needs a letter or number.');
    if (demoStore.findUserByUsername(username))
      return error(reply, request, 409, 'USERNAME_TAKEN', 'That username is already in use.');
    if (demoStore.findUserByEmail(parsed.data.email))
      return error(reply, request, 409, 'EMAIL_TAKEN', 'That email is already registered.');
    return reply.code(201).send(issueSession(demoStore.createUser({ ...parsed.data, username })));
  });

  app.post('/v1/auth/login', async (request, reply) => {
    const parsed = loginAccountSchema.safeParse(request.body);
    if (!parsed.success)
      return error(reply, request, 400, 'VALIDATION_ERROR', 'Enter a valid email and password.');
    const user = demoStore.authenticateUser(parsed.data.email, parsed.data.password);
    if (!user)
      return error(reply, request, 401, 'INVALID_CREDENTIALS', 'Email or password is incorrect.');
    return reply.send(issueSession(user));
  });

  app.post('/v1/auth/logout', async (request, reply) => {
    const token =
      request.headers.authorization?.replace(/^Bearer\s+/i, '') ??
      (request.headers['x-demo-user'] as string | undefined);
    if (token) demoStore.sessions.delete(token);
    return reply.send({ ok: true });
  });

  app.get('/v1/me', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    return reply.send({ user, profile: user });
  });

  app.patch('/v1/me/profile', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    const body = (request.body ?? {}) as { displayName?: string; username?: string; bio?: string };
    const username = body.username ? normalizeUsername(body.username) : user.username;
    if (!username) return error(reply, request, 400, 'VALIDATION_ERROR', 'Username is required.');
    user.username = username;
    user.displayName = body.displayName?.trim() || user.displayName;
    user.bio = body.bio?.trim() ?? user.bio;
    return reply.send({ profile: user });
  });

  app.get('/v1/users/:username', async (request, reply) => {
    const username = (request.params as { username: string }).username;
    const user = visibleProfile(username);
    if (!user) return error(reply, request, 404, 'NOT_FOUND', 'Profile not found.');
    return reply.send({ profile: publicProfile(user), trips: publicTripsFor(user) });
  });

  app.get('/v1/users/:username/trips', async (request, reply) => {
    const username = (request.params as { username: string }).username;
    const user = visibleProfile(username);
    if (!user) return error(reply, request, 404, 'NOT_FOUND', 'Profile not found.');
    return reply.send({
      trips: publicTripsFor(user),
    });
  });

  app.post('/v1/users/:username/follow', async (request, reply) => {
    const actor = requireUser(request as unknown as RequestContext, reply);
    if (!actor) return;
    const username = (request.params as { username: string }).username;
    const target = demoStore.findUserByUsername(username);
    if (!target) return error(reply, request, 404, 'NOT_FOUND', 'Profile not found.');
    if (actor.id === target.id)
      return error(reply, request, 400, 'SELF_FOLLOW', 'You cannot follow yourself.');
    demoStore.follows.add(`${actor.tenantId}:${actor.id}:${target.id}`);
    return reply.send({ following: true });
  });

  app.delete('/v1/users/:username/follow', async (request, reply) => {
    const actor = requireUser(request as unknown as RequestContext, reply);
    if (!actor) return;
    const target = demoStore.findUserByUsername((request.params as { username: string }).username);
    if (target) demoStore.follows.delete(`${actor.tenantId}:${actor.id}:${target.id}`);
    return reply.send({ following: false });
  });

  app.get('/v1/feed/following', async (request, reply) => {
    const actor = requireUser(request as unknown as RequestContext, reply);
    if (!actor) return;
    const following = [...demoStore.follows]
      .filter((pair) => pair.startsWith(`${actor.tenantId}:${actor.id}:`))
      .map((pair) => pair.split(':')[2]);
    const trips = demoStore
      .listPublicTrips()
      .filter(
        (trip) =>
          following.includes(demoStore.getTrip(trip.id)!.ownerUserId) &&
          trip.status === 'published' &&
          trip.visibility === 'public',
      )
      .sort((a, b) => (b.publishedAt ?? '').localeCompare(a.publishedAt ?? ''));
    return reply.send({ items: trips, nextCursor: null });
  });

  app.get('/v1/discover/trips', async (request, reply) => {
    const q = String((request.query as { q?: string }).q ?? '').toLowerCase();
    const trips = demoStore
      .listPublicTrips()
      .filter(
        (trip) =>
          trip.status === 'published' &&
          trip.visibility === 'public' &&
          (!q || `${trip.title} ${trip.city} ${trip.country}`.toLowerCase().includes(q)),
      );
    return reply.send({ items: trips, nextCursor: null });
  });

  app.get('/v1/discover/users', async (request, reply) => {
    const q = String((request.query as { q?: string }).q ?? '').toLowerCase();
    return reply.send({
      items: [...demoStore.users.values()]
        .filter(
          (user) =>
            publicTripsFor(user).length > 0 &&
            (!q || `${user.username} ${user.displayName}`.toLowerCase().includes(q)),
        )
        .map(publicProfile),
      nextCursor: null,
    });
  });

  app.post('/v1/import-sessions', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    const body = (request.body ?? {}) as { clientSessionId?: string; expectedAssetCount?: number };
    const id = `import-${randomUUID()}`;
    const session = {
      id,
      ownerUserId: user.id,
      tenantId: user.tenantId,
      clientSessionId: body.clientSessionId ?? id,
      status: 'created',
      expectedAssetCount: Math.min(body.expectedAssetCount ?? 0, env.MAX_IMPORT_PHOTOS),
      uploadedAssetCount: 0,
      assetIds: [],
      createdAt: new Date().toISOString(),
    };
    demoStore.imports.set(id, session);
    return reply.code(201).send({ session });
  });

  app.post('/v1/import-sessions/:id/assets*', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    const session = demoStore.imports.get((request.params as { id: string }).id);
    if (!session || session.ownerUserId !== user.id || session.tenantId !== user.tenantId)
      return error(reply, request, 404, 'NOT_FOUND', 'Import session not found.');
    if (request.url.includes(':prepare')) {
      const assets =
        ((request.body ?? {}) as { assets?: Array<{ clientAssetId: string; mimeType?: string }> })
          .assets ?? [];
      if (assets.length > env.MAX_IMPORT_PHOTOS)
        return error(
          reply,
          request,
          413,
          'IMPORT_LIMIT',
          `Select up to ${env.MAX_IMPORT_PHOTOS} photos.`,
        );
      session.expectedAssetCount = assets.length;
      session.status = 'upload_urls_issued';
      return reply.send({
        assets: assets.map((asset) => ({
          assetId: `asset-${asset.clientAssetId}`,
          clientAssetId: asset.clientAssetId,
          uploadUrl: `memory://private/${user.id}/${asset.clientAssetId}`,
          expiresAt: new Date(Date.now() + 900_000).toISOString(),
        })),
      });
    }
    if (!request.url.includes(':finalize'))
      return error(reply, request, 404, 'NOT_FOUND', 'Import action not found.');
    const assetIds = ((request.body ?? {}) as { assetIds?: string[] }).assetIds ?? [];
    session.assetIds = [...new Set(assetIds)];
    session.uploadedAssetCount = session.assetIds.length;
    session.status = 'uploaded';
    return reply.send({ session });
  });

  app.get('/v1/import-sessions/:id', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    const session = demoStore.imports.get((request.params as { id: string }).id);
    if (!session || session.ownerUserId !== user.id || session.tenantId !== user.tenantId)
      return error(reply, request, 404, 'NOT_FOUND', 'Import session not found.');
    return reply.send({ session });
  });

  app.delete('/v1/import-sessions/:id', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    const session = demoStore.imports.get((request.params as { id: string }).id);
    if (session?.ownerUserId === user.id && session.tenantId === user.tenantId)
      demoStore.imports.delete(session.id);
    return reply.send({ ok: true });
  });

  app.post('/v1/trips', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    const parsed = createTripSchema.safeParse(request.body);
    if (!parsed.success)
      return error(reply, request, 400, 'VALIDATION_ERROR', 'Trip details need another look.');
    return reply
      .code(201)
      .send({ trip: demoStore.createTrip(user.id, user.tenantId, parsed.data) });
  });

  app.get('/v1/trips', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    return reply.send({
      items: [...demoStore.trips.values()].filter(
        (trip) =>
          trip.ownerUserId === user.id &&
          trip.tenantId === user.tenantId &&
          trip.status !== 'deleted',
      ),
      nextCursor: null,
    });
  });

  app.get('/v1/trips/:id', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    const trip = demoStore.getTrip((request.params as { id: string }).id);
    if (!trip || !ownsTrip(trip, user) || trip.status === 'deleted')
      return error(reply, request, 404, 'NOT_FOUND', 'Trip not found.');
    return reply.send({ trip });
  });

  app.patch('/v1/trips/:id', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    const trip = demoStore.getTrip((request.params as { id: string }).id);
    if (!trip || !ownsTrip(trip, user))
      return error(reply, request, 404, 'NOT_FOUND', 'Trip not found.');
    const body = (request.body ?? {}) as Partial<Pick<typeof trip, 'title' | 'summary' | 'tags'>>;
    if (body.title !== undefined) trip.title = body.title.trim().slice(0, 120);
    if (body.summary !== undefined) trip.summary = body.summary.trim().slice(0, 500);
    if (body.tags !== undefined)
      trip.tags = body.tags
        .slice(0, 5)
        .map((tag) => tag.trim())
        .filter(Boolean);
    trip.version += 1;
    return reply.send({ trip });
  });

  app.delete('/v1/trips/:id', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    const trip = demoStore.getTrip((request.params as { id: string }).id);
    if (!trip || !ownsTrip(trip, user))
      return error(reply, request, 404, 'NOT_FOUND', 'Trip not found.');
    trip.status = 'deleted';
    trip.visibility = 'private';
    trip.slug = null;
    return reply.send({ ok: true });
  });

  app.post('/v1/trips/:id/reconstruct', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    const trip = demoStore.getTrip((request.params as { id: string }).id);
    if (!trip || !ownsTrip(trip, user))
      return error(reply, request, 404, 'NOT_FOUND', 'Trip not found.');
    const parsed = reconstructionInputSchema.safeParse(request.body ?? {});
    if (!parsed.success)
      return error(reply, request, 400, 'VALIDATION_ERROR', 'Photo metadata needs another look.');
    const photos = parsed.data.photos.map((photo) => ({
      ...photo,
      tenantId: user.tenantId,
      ownerUserId: user.id,
    }));
    const idempotencyKey = String(request.headers['idempotency-key'] ?? `reconstruct:${trip.id}`);
    const cacheKey = `reconstruct:${user.tenantId}:${user.id}:${idempotencyKey}`;
    const cached = demoStore.idempotency.get(cacheKey) as { job: ReconstructionJob } | undefined;
    if (cached) return reply.send(cached);
    const response = {
      job: demoStore.startJob(
        trip.id,
        user.id,
        user.tenantId,
        Math.min(parsed.data.inputPhotoCount ?? photos.length, 10000),
        photos,
      ),
    };
    demoStore.idempotency.set(cacheKey, response);
    return reply.code(202).send(response);
  });

  app.get('/v1/trips/:id/reconstruction', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    const trip = demoStore.getTrip((request.params as { id: string }).id);
    if (!trip || !ownsTrip(trip, user))
      return error(reply, request, 404, 'NOT_FOUND', 'Trip not found.');
    const job = [...demoStore.jobs.values()].find(
      (item) => item.tripId === trip.id && item.tenantId === user.tenantId,
    );
    if (!job)
      return error(reply, request, 404, 'NO_RECONSTRUCTION', 'No reconstruction is running.');
    return reply.send({ job: demoStore.advanceJob(job), trip });
  });

  app.patch('/v1/trips/:id/days/:dayId/stops/:stopId', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    const trip = demoStore.getTrip((request.params as { id: string }).id);
    if (!trip || !ownsTrip(trip, user))
      return error(reply, request, 404, 'NOT_FOUND', 'Trip not found.');
    const parsed = updateStopSchema.safeParse(request.body);
    if (!parsed.success)
      return error(reply, request, 400, 'VALIDATION_ERROR', 'That edit could not be saved.');
    const params = request.params as { dayId: string; stopId: string };
    const stop = trip.days
      .find((day) => day.id === params.dayId)
      ?.stops.find((item) => item.id === params.stopId || item.clientKey === params.stopId);
    if (!stop) return error(reply, request, 404, 'NOT_FOUND', 'Stop not found.');
    Object.assign(stop, parsed.data);
    if (parsed.data.needsConfirmation === false) stop.confidenceLevel = 'likely';
    trip.version += 1;
    return reply.send({ trip });
  });

  app.post('/v1/trips/:id/publish-preview', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    const trip = demoStore.getTrip((request.params as { id: string }).id);
    if (!trip || !ownsTrip(trip, user))
      return error(reply, request, 404, 'NOT_FOUND', 'Trip not found.');
    const payload = publicationPayloadSchema.safeParse(
      request.body ?? {
        title: trip.title,
        summary: trip.summary,
        visibility: 'public',
        selectedMediaAssetIds: [],
        coverMediaAssetId: null,
        tags: trip.tags,
      },
    );
    if (!payload.success)
      return error(
        reply,
        request,
        400,
        'VALIDATION_ERROR',
        'Publication details need another look.',
      );
    return reply.send({
      trip: publicTrip({ ...trip, ...payload.data }),
      publication: payload.data,
      warnings: trip.days.flatMap((day) =>
        day.stops
          .filter((stop) => stop.sources.includes('booking_screenshot'))
          .map((stop) => `Review ${stop.placeName ?? 'this stop'} before publishing.`),
      ),
    });
  });

  app.post('/v1/trips/:id/publish', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    const trip = demoStore.getTrip((request.params as { id: string }).id);
    if (!trip || !ownsTrip(trip, user))
      return error(reply, request, 404, 'NOT_FOUND', 'Trip not found.');
    const parsed = publicationPayloadSchema.safeParse(request.body ?? {});
    if (!parsed.success)
      return error(
        reply,
        request,
        400,
        'VALIDATION_ERROR',
        'Publication details need another look.',
      );
    if (
      parsed.data.visibility !== 'private' &&
      (parsed.data.selectedMediaAssetIds.length || parsed.data.coverMediaAssetId)
    )
      return error(
        reply,
        request,
        409,
        'PUBLIC_MEDIA_UNAVAILABLE',
        'Public sharing is text-only for now. Deselect photos; originals remain private.',
      );
    const knownAssetIds = new Set(
      demoStore.getJobPhotos(trip.id, user.tenantId).map((photo) => photo.mediaAssetId),
    );
    if (
      knownAssetIds.size &&
      (parsed.data.selectedMediaAssetIds.some((assetId) => !knownAssetIds.has(assetId)) ||
        (parsed.data.coverMediaAssetId !== null &&
          !knownAssetIds.has(parsed.data.coverMediaAssetId)))
    )
      return error(reply, request, 400, 'UNKNOWN_MEDIA_ASSET', 'Choose photos from this trip.');
    if (
      parsed.data.coverMediaAssetId &&
      !parsed.data.selectedMediaAssetIds.includes(parsed.data.coverMediaAssetId)
    )
      return error(reply, request, 400, 'INVALID_COVER', 'The cover photo must be selected.');
    if (
      parsed.data.visibility !== 'private' &&
      trip.days.some((day) => day.stops.some((stop) => stop.needsConfirmation))
    )
      return error(
        reply,
        request,
        409,
        'UNRESOLVED_EVIDENCE',
        'Answer the open questions before sharing this trip.',
      );
    const idempotencyKey = String(
      request.headers['idempotency-key'] ?? `publish:${trip.id}:${trip.version}`,
    );
    const cacheKey = `publish:${user.tenantId}:${user.id}:${idempotencyKey}`;
    const cached = demoStore.idempotency.get(cacheKey) as { trip: typeof trip } | undefined;
    if (cached) return reply.send(cached);
    trip.title = parsed.data.title;
    trip.summary = parsed.data.summary;
    trip.tags = parsed.data.tags;
    trip.visibility = parsed.data.visibility;
    if (parsed.data.visibility === 'private') {
      trip.selectedMediaAssetIds = parsed.data.selectedMediaAssetIds;
      trip.coverMediaAssetId = parsed.data.coverMediaAssetId;
    }
    trip.slug = `${slugify(trip.title)}-${trip.id.slice(-6)}`;
    trip.status = 'published';
    trip.publishedAt = new Date().toISOString();
    trip.version += 1;
    if (trip.visibility !== 'private') demoStore.publications.set(trip.id, publicTrip(trip));
    else demoStore.publications.delete(trip.id);
    const response = { trip };
    demoStore.idempotency.set(cacheKey, response);
    return reply.send(response);
  });

  app.post('/v1/trips/:id/unpublish', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    const trip = demoStore.getTrip((request.params as { id: string }).id);
    if (!trip || !ownsTrip(trip, user))
      return error(reply, request, 404, 'NOT_FOUND', 'Trip not found.');
    trip.status = 'draft';
    trip.visibility = 'private';
    trip.slug = null;
    trip.publishedAt = null;
    return reply.send({ trip });
  });

  app.post('/v1/trips/:id/clone', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    const source = demoStore.getPublicTrip((request.params as { id: string }).id);
    if (!source || source.status !== 'published' || source.visibility === 'private')
      return error(reply, request, 404, 'NOT_FOUND', 'That trip is not available.');
    return reply.code(201).send({ trip: demoStore.cloneTrip(source, user.id, user.tenantId) });
  });

  app.post('/v1/trips/:id/save', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    const trip = demoStore.getTrip((request.params as { id: string }).id);
    if (!trip || trip.status !== 'published' || trip.visibility === 'private')
      return error(reply, request, 404, 'NOT_FOUND', 'That trip is not available.');
    demoStore.saves.add(`${user.tenantId}:${user.id}:${trip.id}`);
    return reply.send({ saved: true });
  });

  app.delete('/v1/trips/:id/save', async (request, reply) => {
    const user = requireUser(request as unknown as RequestContext, reply);
    if (!user) return;
    demoStore.saves.delete(`${user.tenantId}:${user.id}:${(request.params as { id: string }).id}`);
    return reply.send({ saved: false });
  });

  app.get('/v1/public/trips/:slug', async (request, reply) => {
    const slug = (request.params as { slug: string }).slug;
    const trip = demoStore.getPublicTrip(slug);
    if (!trip)
      return error(reply, request, 404, 'NOT_FOUND', 'This trip is private or unavailable.');
    const source = demoStore.getTrip(trip.id);
    const author = source && demoStore.users.get(source.ownerUserId);
    return reply.send({ trip, author: author ? publicProfile(author) : null });
  });

  app.get('/v1/public/users/:username', async (request, reply) => {
    const user = visibleProfile((request.params as { username: string }).username);
    if (!user) return error(reply, request, 404, 'NOT_FOUND', 'Profile not found.');
    return reply.send({
      profile: publicProfile(user),
      trips: publicTripsFor(user),
    });
  });

  app.setErrorHandler((caught, request, reply) => {
    logger.error('request_failed', { requestId: request.id, message: caught.message });
    error(reply, request, 500, 'INTERNAL_ERROR', 'Something went wrong. Try again.');
  });

  return app;
}

if (process.argv[1]?.endsWith('server.ts') || process.argv[1]?.endsWith('server.js')) {
  const app = buildApp();
  app
    .listen({ port: Number(process.env.PORT ?? 4000), host: '0.0.0.0' })
    .then(() => logger.info('api_started', { port: process.env.PORT ?? 4000 }))
    .catch((caught) => {
      logger.error('api_failed_to_start', {
        message: caught instanceof Error ? caught.message : String(caught),
      });
      process.exit(1);
    });
}
