# Build context is repo root (not apps/web-react-router)
# Uses workspace lockfile for single source of truth

FROM node:26.15.1-alpine AS base
COPY scripts/check-node-trust.cjs /opt/check-node-trust.cjs
RUN apk add --no-cache ca-certificates \
    && rm -f /usr/share/ca-certificates/mozilla/emSign_ECC_Root_CA_-_G3.crt \
    && update-ca-certificates \
    && node /opt/check-node-trust.cjs
WORKDIR /app
COPY package.json scripts/install-pnpm.cjs ./
RUN node --use-env-proxy install-pnpm.cjs

FROM base AS deps
COPY pnpm-lock.yaml pnpm-workspace.yaml package.json .npmrc ./
COPY patches ./patches
COPY apps/web-react-router/package.json ./apps/web-react-router/
RUN pnpm install --filter web-react-router --frozen-lockfile

FROM base AS build
COPY --from=deps /app/node_modules ./node_modules
COPY --from=deps /app/apps/web-react-router/node_modules ./apps/web-react-router/node_modules
COPY pnpm-workspace.yaml package.json ./
COPY apps/web-react-router ./apps/web-react-router
WORKDIR /app/apps/web-react-router
# The deps stage already installed from the lockfile. Without this setting pnpm
# re-checks the install before running a script: when the cached deps layer is
# older than the files copied above, it runs `pnpm install` here, where the
# lockfile and patches/ are absent, and the build fails.
RUN pnpm --config.verify-deps-before-run=false run build

FROM base
WORKDIR /app
# Copy root package.json for pnpm config, .npmrc for build settings, app package.json for deps
# pnpm-workspace.yaml needed for allowBuilds config
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml .npmrc ./
COPY patches ./patches
COPY apps/web-react-router/package.json ./apps/web-react-router/
WORKDIR /app/apps/web-react-router
RUN pnpm install --filter web-react-router --prod --frozen-lockfile --ignore-scripts
COPY --from=build /app/apps/web-react-router/build ./build
COPY apps/web-react-router/server.js ./server.js
# server.js imports this helper; Node strips its types when loading it.
COPY apps/web-react-router/app/sites/site.ts ./app/sites/site.ts
ENV NODE_ENV=production
ENV PORT=5173
EXPOSE 5173
CMD ["node", "server.js"]
