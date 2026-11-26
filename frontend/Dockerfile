FROM node:22-alpine AS build

WORKDIR /app

COPY package.json package-lock.json ./
# Lockfile is committed: reproducible builds, no silent dependency drift.
RUN npm ci --legacy-peer-deps --no-audit

COPY . .

RUN npm run build

FROM nginxinc/nginx-unprivileged:1.27-alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --chmod=755 texture-origin.sh /docker-entrypoint.d/25-astroverse-textures.sh
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 8080
