FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

# Pango/Cairo/GObject for WeasyPrint (PDF export) plus fonts for rendering.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libpango-1.0-0 libpangoft2-1.0-0 libcairo2 libgdk-pixbuf-2.0-0 libffi8 \
        libraqm0 shared-mime-info fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
COPY destinies ./destinies
RUN uv sync --locked --no-dev

# the bot never needs root; the data dir is pre-owned so named volumes inherit it
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin destinies \
    && mkdir -p /app/data \
    && chown -R destinies:destinies /app/data
ENV HOME=/home/destinies
USER destinies

ENTRYPOINT ["python", "-m", "destinies"]
