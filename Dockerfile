# syntax=docker/dockerfile:1
# One image, two roles: the "api" (Fastify server) and the "worker" (job runner)
# started with different commands from docker-compose.yml. Mirrors scripts/setup.sh:
# Python venv for bcn, pinned Marp toolchain, pinned Chrome for Testing, ffmpeg 7.1,
# and the built ui/server + ui/app.
#
# Build with:  docker build -t beacon-ui .
# Node images already ship Python? No — base on node:22, add Python 3.11+ ourselves.

FROM node:22-bookworm-slim AS base
RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 python3-venv python3-pip \
      ca-certificates curl xz-utils \
      # Chrome for Testing (headless) runtime libraries
      fonts-liberation libasound2 libatk-bridge2.0-0 libatk1.0-0 libatspi2.0-0 \
      libcups2 libdbus-1-3 libdrm2 libgbm1 libgtk-3-0 libnspr4 libnss3 \
      libxcomposite1 libxdamage1 libxfixes3 libxkbcommon0 libxrandr2 \
      xdg-utils \
    && rm -rf /var/lib/apt/lists/*

# -- ffmpeg 7.1, built from source ---------------------------------------------------
# No prebuilt static binary is reliably pinned to exactly 7.1 (johnvansickle.com's
# "release" build floats to the latest version, and its old-releases archive does not
# go back to 7.x), and bcn's tools.py strictly requires "7.1" or "7.1.x". Building from
# the official ffmpeg.org source tarball is slower but exactly reproducible.
# bcn's default audio codec name is plain "aac" (config.py's [delivery] default), which
# ffmpeg's own built-in native AAC encoder satisfies — no need for the non-free libfdk-aac,
# which also isn't in Debian's default apt sources (it's in non-free, not enabled here).
FROM base AS ffmpeg-build
ARG FFMPEG_VERSION=7.1
RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential yasm nasm pkg-config \
      libx264-dev libx265-dev libvpx-dev libmp3lame-dev libopus-dev zlib1g-dev \
      libass-dev libfreetype6-dev libfontconfig-dev libharfbuzz-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN curl -fsSL -o ffmpeg.tar.xz "https://ffmpeg.org/releases/ffmpeg-${FFMPEG_VERSION}.tar.xz" \
    && tar -xJf ffmpeg.tar.xz --strip-components=1 \
    && ./configure --prefix=/opt/ffmpeg --disable-debug --disable-doc \
         --enable-gpl \
         --enable-libx264 --enable-libx265 --enable-libvpx \
         --enable-libmp3lame --enable-libopus --enable-zlib \
         --enable-libass --enable-libfreetype --enable-libfontconfig --enable-libharfbuzz \
    && make -j"$(nproc)" \
    && make install \
    && /opt/ffmpeg/bin/ffmpeg -version | head -1 | grep -q "ffmpeg version ${FFMPEG_VERSION}"

# -- tooling: Python venv + pinned Marp toolchain + Chrome for Testing ------------------
FROM base AS tooling
WORKDIR /app
# Ordered so the slow, rarely-changing installs stay cached when only bcn's own code
# changes: Node packages and Chrome first, then Python dependencies. bcn's own code is
# copied straight into the final image, not through this stage.
COPY tooling/node/package.json tooling/node/package-lock.json tooling/node/
RUN cd tooling/node && npm ci --no-audit --no-fund

# CHROME_VERSION is pinned in tooling/bcn/tools.py; installed by the same
# @puppeteer/browsers tool scripts/setup.sh uses, to the same path tools.py expects. Only
# tools.py is copied in for this, so a change elsewhere in bcn does not re-download Chrome.
COPY tooling/bcn/tools.py /tmp/tools.py
RUN CHROME_VERSION=$(python3 -c "import re;print(re.search(r'CHROME_VERSION = \"([^\"]+)\"', open('/tmp/tools.py').read()).group(1))") \
    && cd tooling/node \
    && npx --no-install @puppeteer/browsers install "chrome@${CHROME_VERSION}" --path /app/tooling/vendor/chrome

# bcn's dependencies (pyproject's, plus the [s3] extra) only. bcn itself is not pip-installed: the final
# image copies the venv as its own layer, so the venv must not change when bcn's code
# does. Instead a .pth file puts /app/tooling on sys.path (bcn finds its files from
# __file__, so it runs from source exactly as an editable install did), and bin/bcn is
# the same launcher pip would write for pyproject's [project.scripts] entry.
RUN python3 -m venv tooling/.venv \
    && tooling/.venv/bin/pip install --no-cache-dir -q "markdown-it-py>=3,<5" "boto3>=1.34" \
    && echo /app/tooling > "$(tooling/.venv/bin/python -c 'import sysconfig;print(sysconfig.get_path("purelib"))')/bcn-source.pth" \
    && printf '#!/app/tooling/.venv/bin/python\nimport sys\nfrom bcn.cli import main\nsys.exit(main())\n' > tooling/.venv/bin/bcn \
    && chmod +x tooling/.venv/bin/bcn

# -- ui-deps: the server's runtime packages only ----------------------------------------
# Built from the lockfiles alone, so this layer changes only when dependencies do, not on
# every source change. Production dependencies of the server workspace only: the build
# toolchain (Quasar, Vite, TypeScript, vitest...) stays in ui-build. @beacon/shared is
# imported for types only, so nothing from it is needed at runtime.
FROM base AS ui-deps
WORKDIR /app/ui
COPY ui/package.json ui/package-lock.json ./
COPY ui/shared/package.json shared/
COPY ui/server/package.json server/
COPY ui/app/package.json app/
COPY ui/desktop-extension/package.json desktop-extension/
RUN npm ci --omit=dev --no-audit --no-fund --ignore-scripts --workspace=server --include-workspace-root

# -- ui: build the Fastify server and the Quasar SPA ------------------------------------
FROM base AS ui-build
WORKDIR /app/ui
COPY ui/package.json ui/package-lock.json ./
COPY ui/shared/package.json shared/
COPY ui/server/package.json server/
COPY ui/app/package.json app/
COPY ui/desktop-extension/package.json desktop-extension/
# --ignore-scripts: app's "postinstall" (quasar prepare) needs the app's source tree and
# quasar.config.ts, neither copied in yet at this point (only package.json, so this layer
# stays cached across source-only changes). Run the two deferred postinstalls explicitly,
# once source is in place: esbuild's (fetches its platform binary) and app's (quasar
# prepare, needs quasar.config.ts and src/).
RUN npm ci --no-audit --no-fund --ignore-scripts
COPY ui/shared shared
COPY ui/server server
COPY ui/app app
COPY ui/desktop-extension desktop-extension
RUN npm rebuild esbuild
RUN npm run postinstall --workspace=app
RUN npm run build

# -- final image -------------------------------------------------------------------------
FROM base AS final
WORKDIR /app

# The ffmpeg binaries link dynamically against these at runtime (the --enable-lib* flags
# in ffmpeg-build); installing them here, not in ffmpeg-build, is deliberate — packages
# installed in one build stage never carry over into another via COPY, only the specific
# files named, so the shared libraries have to be installed directly in this final stage.
RUN apt-get update && apt-get install -y --no-install-recommends \
      libx264-164 libx265-199 libvpx7 libmp3lame0 libopus0 zlib1g libass9 libfontconfig1 libharfbuzz0b \
    && rm -rf /var/lib/apt/lists/*
# Layer order matters for pulls, not just builds: a server updating to a new image only
# downloads the layers whose content changed. So the large, rarely-changing parts each get
# their own layer, first, and the project's own code comes last in small layers; a change
# to bcn or the UI then ships a few MB instead of Chrome, the venv and node_modules again.
# --link makes each COPY independent of the layers before it, so a changed layer does not
# force the ones after it to be rebuilt (and possibly re-pushed under a new digest).
COPY --link --from=ffmpeg-build /opt/ffmpeg/bin/ffmpeg /opt/ffmpeg/bin/ffprobe /usr/local/bin/
COPY --link --from=tooling /app/tooling/vendor /app/tooling/vendor
COPY --link --from=tooling /app/tooling/node/node_modules /app/tooling/node/node_modules
COPY --link --from=tooling /app/tooling/.venv /app/tooling/.venv
# npm workspaces hoist dependencies to the workspace root's node_modules, not into each
# workspace's own directory, so the root tree is copied (ui/server/node_modules does not
# exist as a separate tree).
COPY --link --from=ui-deps /app/ui/node_modules /app/ui/node_modules

# A bare programme root with no modules, baked in so a fresh deployment's empty
# /data/programme volume (Docker seeds a new named volume from the image's content at
# its mount point) boots straight to a working, empty UI instead of a startup error.
# Overwritten in place by deploy/import-programme.sh once there's real content to import.
COPY --link deploy/default-programme/ /data/programme/
# The Claude Project instructions and templates bcn project renders into each module's pack.
COPY --link authoring /app/authoring

# The project's own code: small layers, changed by most releases.
COPY --link tooling/themes /app/tooling/themes
COPY --link tooling/pyproject.toml /app/tooling/pyproject.toml
COPY --link tooling/node/package.json tooling/node/package-lock.json tooling/node/*.mjs /app/tooling/node/
COPY --link tooling/bcn /app/tooling/bcn
COPY --link --from=ui-build /app/ui/server/package.json /app/ui/server/package.json
COPY --link --from=ui-build /app/ui/server/bin /app/ui/server/bin
COPY --link --from=ui-build /app/ui/server/dist /app/ui/server/dist
COPY --link --from=ui-build /app/ui/app/dist/spa /app/ui/app/dist/spa
# The Claude Desktop extension, served to signed-in users at /api/mcp/extension.
COPY --link --from=ui-build /app/ui/desktop-extension/dist/nucs.mcpb /app/ui/desktop-extension/dist/nucs.mcpb

ENV BCN=/app/tooling/.venv/bin/bcn
ENV NODE_ENV=production
# Which build this is (CI passes the commit). A remote runner must be on the same build as the
# server before it is handed jobs (ui/server/src/runner-api.ts); "dev" turns that check off.
ARG BEACON_VERSION=dev
ENV BEACON_VERSION=$BEACON_VERSION

EXPOSE 8420
ENTRYPOINT ["node", "/app/ui/server/bin/beacon-ui"]
