FROM ghcr.io/astral-sh/uv:0.12.5 AS uv
FROM python:3.12-slim

COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH"

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project \
    && groupadd --system copilot \
    && useradd --system --gid copilot copilot \
    && install -d -o copilot -g copilot /app/data \
    && install -o copilot -g copilot /dev/null /app/data/.initialized

COPY *.py ./
COPY static/ static/
COPY knowledge/ knowledge/
COPY evaluation/ evaluation/

USER copilot
EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
