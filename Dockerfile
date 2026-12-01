FROM python:3.12-slim
LABEL org.opencontainers.image.title="flamoris-mcp-hub" \
    org.opencontainers.image.version="1.0.5"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN python -m pip install --no-cache-dir .

RUN useradd --create-home --uid 10001 flamoris \
    && install -d -m 0700 -o 10001 -g 10001 /app/catalog-state
USER flamoris

EXPOSE 8765

CMD ["flamoris-mcp-hub", "--host", "0.0.0.0", "--port", "8765", "--mcp-path", "/mcp"]
