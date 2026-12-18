# One Dockerfile, two images, one Python environment built from uv.lock.
#
#   docker build -t knowledge-manager .                          # server, scheduler, webhook, CLI
#   docker build --target admin -t knowledge-manager-admin .     # the same, plus the admin console
#
# The first has no Node toolchain and no console code path to reach: a deployment
# that does not want the web console never ships one. The console's web app is
# built in its own stage and only the result is copied in. `npm ci` installs
# exactly what package-lock.json says; a build that cannot reproduce it fails
# instead of quietly using something else.

FROM node:22.22-alpine AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# uv, pinned. The environment below is exactly what uv.lock says (--frozen):
# it never resolves anything at build time.
FROM python:3.12-slim AS base
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /opt/kb
# Dependencies first, so editing source does not invalidate that layer.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src/ src/

FROM base AS server
RUN uv sync --frozen --no-dev
# The code extractor (specs/010-cross-repo-facts): pinned here, in the image
# that runs the sync. A uv tool, so it keeps its own environment and the
# frozen app venv never changes. Install it in /usr/local/bin because the
# server runs as `nobody` and cannot read a root home directory.
RUN UV_TOOL_DIR=/opt/uv-tools UV_TOOL_BIN_DIR=/usr/local/bin \
    uv tool install graphifyy==0.9.131
ENV PATH="/opt/kb/.venv/bin:$PATH" MCP_HOST=0.0.0.0 MCP_PORT=8322
USER nobody
EXPOSE 8322
CMD ["python", "-m", "kb.adapters.inbound.mcp_server"]

FROM base AS admin
RUN uv sync --frozen --no-dev --extra admin
COPY --from=web /web/dist /opt/kb/web
ENV PATH="/opt/kb/.venv/bin:$PATH" ADMIN_STATIC_DIR=/opt/kb/web ADMIN_HOST=0.0.0.0 ADMIN_PORT=8324
USER nobody
EXPOSE 8324
CMD ["python", "-m", "kb.adapters.inbound.admin"]
