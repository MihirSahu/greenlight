# syntax=docker/dockerfile:1.7
FROM node:24-bookworm-slim AS dependencies
ENV PNPM_HOME=/pnpm
ENV PATH=$PNPM_HOME:$PATH
WORKDIR /app
RUN corepack enable && corepack prepare pnpm@11.19.0 --activate
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml tsconfig.base.json ./
COPY apps/web/package.json apps/web/package.json
COPY packages/contracts/package.json packages/contracts/package.json
COPY packages/database/package.json packages/database/package.json
COPY tooling/workflow-bridge/package.json tooling/workflow-bridge/package.json
RUN pnpm install --frozen-lockfile

FROM dependencies AS builder
COPY apps/web apps/web
COPY packages/contracts packages/contracts
COPY packages/database packages/database
RUN pnpm --filter @greenlight/web build

FROM dependencies AS migrator
COPY packages/database packages/database
CMD ["pnpm", "--filter", "@greenlight/database", "db:migrate"]

FROM dependencies AS dev
COPY apps/web apps/web
COPY packages/contracts packages/contracts
COPY packages/database packages/database
WORKDIR /app/apps/web
ENV NEXT_TELEMETRY_DISABLED=1
CMD ["node", "node_modules/next/dist/bin/next", "dev", "--hostname", "0.0.0.0"]

FROM node:24-bookworm-slim AS runtime
ENV NODE_ENV=production
ENV HOSTNAME=0.0.0.0
ENV PORT=3000
WORKDIR /app
RUN groupadd --system --gid 1001 greenlight \
    && useradd --system --uid 1001 --gid greenlight greenlight
COPY --from=builder --chown=greenlight:greenlight /app/apps/web/.next/standalone ./
COPY --from=builder --chown=greenlight:greenlight /app/apps/web/.next/static ./apps/web/.next/static
USER greenlight
EXPOSE 3000
CMD ["node", "apps/web/server.js"]
