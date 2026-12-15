# syntax=docker/dockerfile:1

# ---- build: static bundle (glibc image, so pnpm's pinned Node runtime also works) ----
FROM node:24-trixie-slim AS build
RUN npm install --global pnpm@10.18.3
WORKDIR /app
COPY package.json pnpm-lock.yaml ./
RUN --mount=type=cache,target=/root/.local/share/pnpm/store \
    pnpm install --frozen-lockfile
COPY . .
RUN pnpm build

# ---- runtime: unprivileged nginx serving the bundle and proxying /api ----
FROM nginxinc/nginx-unprivileged:1.31-alpine AS runtime
COPY nginx/default.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
  CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/healthz"]
