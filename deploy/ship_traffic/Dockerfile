# syntax=docker/dockerfile:1.7
#
# FlowDash's ship traffic example with the full March 2024 month of AIS positions. Build from
# the repository root, after copying the month into examples/ship_traffic/_data/full (see
# README.md):
#
#     docker build -f deploy/ship_traffic/Dockerfile -t ships .
#
# The context is only deploy/ship_traffic/ and the month's Parquet files
# (Dockerfile.dockerignore). panel-flowdash and the example's code come from FLOWDASH_SHA in
# sources.env, the datashader-js deck.gl bundle from DATASHADER_SHA.

# Trixie rather than bookworm: the wasm-bindgen that wasm-pack downloads needs glibc 2.38.
ARG PYTHON_IMAGE=python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

FROM ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 AS uv
FROM node:22-trixie-slim@sha256:8aab0e10f343ab58893adc2250a47ec2bd1d3bf0d255e2d971a3045abbaea4e1 AS node
FROM litestream/litestream:0.5.20@sha256:476fc859510fdf28362ba41919ac43e74d3a60ece4adba7db188d0e1f534587e AS litestream

FROM ${PYTHON_IMAGE} AS tools
ARG ESBUILD_VERSION=0.28.1
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential ca-certificates curl git pkg-config \
    && rm -rf /var/lib/apt/lists/*
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && npm install -g esbuild@${ESBUILD_VERSION}
COPY deploy/ship_traffic/sources.env deploy/ship_traffic/fetch-sources.sh /deploy/


# The browser module of the map's DatashaderLayer: datashader-js with datashader-wasm inlined.
FROM tools AS bundle
ARG RUST_VERSION=1.94.0
ARG WASM_PACK_VERSION=0.15.0
ENV PATH=/root/.cargo/bin:$PATH
RUN curl -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal \
        --default-toolchain ${RUST_VERSION} --target wasm32-unknown-unknown \
    && curl -sSfL https://github.com/rustwasm/wasm-pack/releases/download/v${WASM_PACK_VERSION}/wasm-pack-v${WASM_PACK_VERSION}-$(uname -m)-unknown-linux-musl.tar.gz \
        | tar xz --strip-components=1 -C /usr/local/bin wasm-pack-v${WASM_PACK_VERSION}-$(uname -m)-unknown-linux-musl/wasm-pack
RUN /deploy/fetch-sources.sh /src datashader-rs
WORKDIR /src/datashader-rs
RUN --mount=type=cache,target=/root/.cargo/registry \
    --mount=type=cache,target=/root/.npm \
    npm ci \
    && npm run build -w crates/datashader-wasm \
    && npm run build -w js/datashader-js \
    && test -s js/datashader-js/dist/datashader-deckgl-wasm.min.mjs


FROM tools AS builder
ENV VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1
COPY --from=uv /uv /usr/local/bin/uv
COPY deploy/ship_traffic/requirements.lock deploy/ship_traffic/build-requirements.lock /deploy/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv venv /opt/venv \
    && uv pip sync --require-hashes /deploy/requirements.lock \
    && uv pip install --require-hashes -r /deploy/build-requirements.lock
RUN /deploy/fetch-sources.sh /src panel-flowdash
# Without build isolation, so the component bundles are compiled against the locked Panel and
# panel-material-ui. The sync then drops the build backend again.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=cache,target=/root/.npm \
    uv build --wheel --no-build-isolation --out-dir /wheels /src/panel-flowdash \
    && uv pip sync --require-hashes /deploy/requirements.lock \
    && uv pip install --no-deps /wheels/*.whl \
    && uv pip check


FROM ${PYTHON_IMAGE} AS runtime
RUN useradd --create-home --uid 1000 ships \
    && install -d -o ships -g ships /app /app/ship_traffic /state
COPY --from=builder /opt/venv /opt/venv
# A static binary; entrypoint.sh runs the app under it when a replica is configured.
COPY --from=litestream /usr/local/bin/litestream /usr/local/bin/litestream
COPY deploy/ship_traffic/litestream.yml /etc/litestream.yml
COPY deploy/ship_traffic/entrypoint.sh /usr/local/bin/ships-entrypoint
WORKDIR /app
# The code, data and bundle stay owned by root; the app writes its databases, the project file
# and .flowdash/ only (see entrypoint.sh).
COPY --from=bundle /src/datashader-rs/js/datashader-js/dist/datashader-deckgl-wasm.min.mjs /app/
COPY --from=builder /src/panel-flowdash/examples/ship_traffic/ /app/ship_traffic/
# Home opens on Ask, with Browse a click away, so everyone who signs in can ask in chats of
# their own; Ask on a dashboard is for its owner only. `home` is an __init__.py option only.
RUN printf '\n# Added by deploy/ship_traffic/Dockerfile.\nhome = "explore"\n' >> /app/ship_traffic/__init__.py
# The 30 days of positions, as examples/ship_traffic/_data/fetch_data.py writes them (1.3 GB).
COPY deploy/ship_traffic/data.sha256 /app/ship_traffic/_data/full/
COPY examples/ship_traffic/_data/full/positions-*.parquet /app/ship_traffic/_data/full/
RUN cd /app/ship_traffic/_data/full && sha256sum --quiet -c data.sha256
COPY deploy/ship_traffic/init_state.py deploy/ship_traffic/replica.py /app/
COPY --chown=ships:ships deploy/ship_traffic/flowdash.yaml /app/
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    SHIP_TRAFFIC_DATA=/app/ship_traffic/_data/full \
    FLOWDASH_DATASHADER_BUNDLE=/app/datashader-deckgl-wasm.min.mjs \
    FLOWDASH_DATASHADER_MAX_BYTES=10e9
USER ships
RUN python -c "import panel_flowdash, panel_deckgl, datashader_rs, duckdb, pydantic_ai.providers.openrouter"
EXPOSE 8080
ENTRYPOINT ["ships-entrypoint"]
