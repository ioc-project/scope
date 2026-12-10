# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

FROM python:3.13-slim AS builder

ENV UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:0.12.10 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
COPY api/pyproject.toml api/README.md api/
COPY api/scope api/scope
COPY norm/pyproject.toml norm/README.md norm/
COPY norm/src norm/src
COPY workers/rt-norm-worker/pyproject.toml workers/rt-norm-worker/README.md workers/rt-norm-worker/
COPY workers/rt-norm-worker/src workers/rt-norm-worker/src
COPY --from=ontology . /ontology

RUN uv sync --package rt-norm-worker --frozen --no-editable --no-dev

FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1
COPY --from=builder /opt/venv /opt/venv
ENTRYPOINT ["/opt/venv/bin/rt-norm-worker-cli"]
CMD ["--serve", "--no-rules"]
