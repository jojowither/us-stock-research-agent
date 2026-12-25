# Two images: `api` serves the agent, `ui` is the web page that calls it. Each builds its own
# environment from the one uv.lock, so the API image does not carry Streamlit.
FROM python:3.14-slim-trixie@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS base
RUN useradd --create-home --uid 1000 app
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1
WORKDIR /app

FROM base AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.9@sha256:d3b601f0c7b118bc1753febf7c41cc80981df678445e0254284eecf84db79a7d /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
COPY pyproject.toml uv.lock README.md ./

FROM build AS build-api
# Dependencies first: a change to the code alone reuses this layer.
RUN uv sync --frozen --no-default-groups --no-install-project --no-cache
COPY src ./src
RUN uv sync --frozen --no-default-groups --no-editable --no-cache

FROM build AS build-ui
RUN uv sync --frozen --only-group ui --no-cache

# The earnings signals page: only static files leave this stage, so the API image has no Node.
FROM node:24.18.0-trixie-slim@sha256:ae91dcc111a68c9d2d81ff2a17bda61be126426176fde6fe7d08ab13b7f50573 AS build-web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY web ./
RUN npm run build

FROM base AS ui
COPY --from=build-ui /app/.venv ./.venv
COPY ui ./
USER app
EXPOSE 8501
CMD ["streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.port=8501", "--server.headless=true"]

# Last, so a build that names no target builds the API.
FROM base AS api
LABEL org.opencontainers.image.source=https://github.com/jojowither/us-stock-research-agent
COPY --from=build-api /app/.venv ./.venv
COPY --from=build-web /web/dist ./web
ENV WEB_DIR=/app/web
# There is no git in the image, so a trace takes its commit from here.
ARG GIT_COMMIT=unknown
ENV STOCK_AGENT_GIT_COMMIT=$GIT_COMMIT
USER app
EXPOSE 8000
# Inside a container, localhost is the container alone; Compose publishes the port on the
# host's localhost only.
CMD ["stock-api", "--host", "0.0.0.0"]
