FROM python:3.12-slim

RUN pip install --no-cache-dir uv==0.13.6 \
    && useradd --create-home coach

WORKDIR /app
COPY pyproject.toml uv.lock README.md alembic.ini ./
COPY src ./src
COPY migrations ./migrations
COPY scripts ./scripts
RUN uv sync --frozen --no-dev && mkdir -p /app/data && chown -R coach /app

USER coach
ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8000
CMD ["uvicorn", "--factory", "coach.main:create_app", "--host", "0.0.0.0", "--port", "8000"]
