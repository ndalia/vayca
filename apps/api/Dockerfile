FROM node:24.20.0-bookworm-slim AS build
WORKDIR /app
RUN corepack enable
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml turbo.json tsconfig.base.json ./
COPY apps ./apps
COPY packages ./packages
RUN pnpm install --frozen-lockfile
RUN pnpm --filter @vayca/api build

FROM node:24.20.0-bookworm-slim AS runtime
WORKDIR /app
COPY --from=build /app/package.json /app/pnpm-lock.yaml /app/pnpm-workspace.yaml /app/
COPY --from=build /app/node_modules /app/node_modules
COPY --from=build /app/apps /app/apps
COPY --from=build /app/packages /app/packages
ENV NODE_ENV=production
ENV PORT=4000
EXPOSE 4000
USER node
CMD ["node", "--import", "./apps/api/node_modules/tsx/dist/loader.mjs", "apps/api/src/server.ts"]
