# Build the dashboard inside Docker, then serve it from nginx.
#
# The compose file used to bind-mount ./frontend/dist, which is gitignored — so a
# fresh clone started nginx over an empty directory and the dashboard was a 404
# under a stack that was otherwise running correctly. It also made Node a
# prerequisite for anyone who only wanted to *run* the system.
#
# Building here means `docker compose up` is the whole instruction, and the served
# bundle is always the one built from the checked-out source rather than whatever
# was last built on someone's laptop.

FROM node:22-alpine AS build
WORKDIR /src
# Dependencies first: this layer is cached until package-lock.json changes, which
# turns a source-only edit from a two-minute rebuild into a ten-second one.
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

FROM nginx:alpine
COPY --from=build /src/dist /usr/share/nginx/html
# The server block lives in ops/ and is still bind-mounted by compose, so an
# operator can adjust proxy timeouts or the upload body limit without a rebuild.
