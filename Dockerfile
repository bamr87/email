# The Python version follows the fleet image registry (bamr87/bamr87
# _data/fleet.yml `images:`); `tools/dash docker` bumps it.
FROM python:3.14-slim AS build

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /src
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install .


FROM python:3.14-slim

LABEL org.opencontainers.image.title="email" \
      org.opencontainers.image.description="A basic local email server for people and AI agents: SMTP in, HTTP API, MCP tools and a web inbox. It never relays." \
      org.opencontainers.image.source="https://github.com/bamr87/email" \
      org.opencontainers.image.licenses="MIT"

# An unprivileged user that owns nothing but the mail store.
RUN useradd --system --uid 10001 --user-group --home-dir /data --shell /usr/sbin/nologin fleetmail \
    && mkdir -p /data \
    && chown fleetmail:fleetmail /data

COPY --from=build /opt/venv /opt/venv

# Inside the container the listeners bind every interface; which host
# interface reaches them is the publisher's choice (docker-compose.yml
# publishes on 127.0.0.1 only).
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    EMAIL_DATA_DIR=/data \
    EMAIL_SMTP_LISTEN=0.0.0.0:1025 \
    EMAIL_HTTP_LISTEN=0.0.0.0:8025

USER fleetmail
WORKDIR /data
VOLUME /data
EXPOSE 1025 8025

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD ["fleetmail", "healthcheck"]

CMD ["fleetmail"]
