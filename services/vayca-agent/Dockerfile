FROM python:3.12.13-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

RUN pip install --no-cache-dir uv==0.12.10 \
    && addgroup --system vayca \
    && adduser --system --ingroup vayca vayca

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY migrations ./migrations
COPY scripts ./scripts
COPY alembic.ini ./alembic.ini
COPY docker ./docker
RUN uv sync --frozen --no-dev

FROM python:3.12.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

COPY --from=builder /etc/passwd /etc/passwd
COPY --from=builder /etc/group /etc/group
COPY --from=builder --chown=vayca:vayca /app/.venv /app/.venv
COPY --from=builder --chown=vayca:vayca /app/src /app/src
COPY --from=builder --chown=vayca:vayca /app/migrations /app/migrations
COPY --from=builder --chown=vayca:vayca /app/scripts /app/scripts
COPY --from=builder --chown=vayca:vayca /app/alembic.ini /app/alembic.ini
COPY --from=builder --chown=vayca:vayca /app/docker /app/docker
RUN mkdir -p /app/var/storage && chown -R vayca:vayca /app/var

EXPOSE 8000
USER vayca
ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["uvicorn", "vayca_agent.main:app", "--host", "0.0.0.0", "--port", "8000"]
