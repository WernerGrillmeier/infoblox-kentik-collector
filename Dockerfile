FROM telegraf:1.40.4 AS telegraf
FROM python:3.13-slim-bookworm

LABEL org.opencontainers.image.title="Infoblox Kentik Collector" \
      org.opencontainers.image.description="Read-only Infoblox metrics bridge to Kentik NMS" \
      org.opencontainers.image.version="0.1.7" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 COLLECTOR_CONTAINER=1
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 collector \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin collector \
    && mkdir /config && chown 10001:10001 /config
COPY --from=telegraf /usr/bin/telegraf /usr/local/bin/telegraf
COPY collector/ ./collector/
USER 10001:10001
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 \
  CMD ["python", "-m", "collector", "healthcheck"]
ENTRYPOINT ["python", "-m", "collector"]
CMD ["run"]
