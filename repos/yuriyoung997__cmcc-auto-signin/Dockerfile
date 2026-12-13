# Multi-arch image (linux/amd64, linux/arm64). Build with:
#   docker buildx build --platform linux/amd64,linux/arm64 -t cmcc-auto-signin .
# pywebview / GUI libraries are intentionally NOT installed: this image only
# runs the headless web console and the scheduling loop.
FROM python:3.12-slim

ARG TARGETARCH
LABEL org.opencontainers.image.title="cmcc-auto-signin" \
      org.opencontainers.image.description="CMCC auto sign-in headless console" \
      org.opencontainers.image.architecture="${TARGETARCH}"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    CMCC_DATA_DIR=/data \
    CMCC_DASH_HOST=0.0.0.0 \
    CMCC_DASH_PORT=8765 \
    TZ=Asia/Shanghai

RUN apt-get update \
    && apt-get install -y --no-install-recommends tini ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt constraints-release.txt ./
RUN pip install --no-cache-dir -r requirements.txt -c constraints-release.txt

COPY . .

RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --home-dir /app --no-create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data /app/logs \
    && chown -R app:app /app /data

USER app

VOLUME ["/data"]
EXPOSE 8765

# The console refuses to start on a non-loopback host without a token, so a
# healthy container always has one (env var or file-backed secret).
HEALTHCHECK --interval=30s --timeout=6s --start-period=20s --retries=3 \
    CMD python -c "import os,urllib.request as u; p=os.environ.get('CMCC_DASH_TOKEN_FILE'); t=(open(p,encoding='utf-8').read().strip() if p else '') or os.environ.get('CMCC_DASH_TOKEN','').strip(); r=u.Request('http://127.0.0.1:%s/api/state' % os.environ.get('CMCC_DASH_PORT','8765'), headers={'Authorization':'Bearer '+t} if t else {}); u.urlopen(r, timeout=4).read()"

# tini reaps children and forwards SIGTERM; dashboard installs a graceful handler.
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "dashboard.py"]
