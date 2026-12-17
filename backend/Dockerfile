# Construir desde la RAÍZ del repo (necesita backend/ y frontend/):
#   docker build -f backend/Dockerfile -t evbro .
# o con `docker compose` desde deploy/ (ya apunta aquí).
# The base is pinned by digest: the same commit gives the same image wherever it is built (release audit M2; the tag alone gave
# Python 3.11.17 or 3.11.18 depending on the machine's cache). To move to a newer base: `docker buildx imagetools inspect python:3.11-slim`
# gives the current digest; build, run the tests and replace it here.
FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34

WORKDIR /app

LABEL org.opencontainers.image.title="EVbro" \
      org.opencontainers.image.source="https://github.com/jcortizronda/EVbro" \
      org.opencontainers.image.licenses="Elastic-2.0"

# Minimal system packages (`gosu` starts as root only for what needs it and drops to the `app` user, see entrypoint.sh). No compiler:
# every Python dependency ships a wheel for amd64 and arm64 (per PyPI, release audit of 27-11-2026); the image went from 785 to 507 MB
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    gosu \
    && rm -rf /var/lib/apt/lists/*

# Dependencias Python, versiones exactas (capa cacheada mientras no cambie requirements.lock). `requirements-extensions.lock`, if
# there is one, pins what this installation's own extensions need on top (app/extensions; the public repository has neither)
COPY backend/requirements*.lock ./
RUN pip install --no-cache-dir -r requirements.lock \
    && if [ -f requirements-extensions.lock ]; then pip install --no-cache-dir -r requirements-extensions.lock; fi

# Código: backend y frontend por separado; FastAPI sirve el frontend (mismo origen)
COPY backend/src/ src/
# Bytecode compiled once here: the container's file system is read-only, so Python would otherwise compile every module on each start
RUN python -m compileall -q src
COPY frontend/ frontend/
COPY backend/entrypoint.sh /entrypoint.sh

# Usuario sin privilegios. Persistencia (tokens, facturas, claves) en /app/data, montado como volumen; el entrypoint lo hace suyo.
# The live Ebro sessions go to /run/evbro/sessions, a tmpfs of the compose file (memory only; services/ebro_sessions.py): the folder
# exists in the image too, so a container started without that mount still has its place (the app then falls back to /dev/shm).
RUN groupadd --system app && useradd --system --gid app --home-dir /app --shell /usr/sbin/nologin app \
    && mkdir -p /app/data /run/evbro/sessions && chown -R app:app /app /run/evbro && chmod 700 /run/evbro/sessions && chmod +x /entrypoint.sh

# Commit del que sale la imagen (se ve en Ajustes → Sistema): --build-arg EVBRO_COMMIT=$(git rev-parse --short HEAD)
ARG EVBRO_COMMIT=""
# Version (git describe of the vAAAA.MM.N tags): 2026.12.1, or 2026.12.1-4-gabc1234 for a build after that release
ARG EVBRO_VERSION=""

ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    SESSIONS_DIR=/run/evbro/sessions \
    EVBRO_COMMIT=${EVBRO_COMMIT} \
    EVBRO_VERSION=${EVBRO_VERSION}

EXPOSE 8080 8082

# start-period: a start applies the pending migrations before it answers; one that fills in past data from the stored readings
# (as 0029 or 0045 did) can take far more than the 5 s this used to give, and the container showed «unhealthy» meanwhile
# (operations audit B2). Failures inside this period do not count; the first success ends it.
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
  CMD curl -f http://localhost:8080/health || exit 1

ENTRYPOINT ["/entrypoint.sh"]
# On stop, up to 25 s for the requests in flight (an order the car may already have received, its audit row) before closing; the
# compose file gives the container 40 s (operations audit of 27-11-2026, A7)
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--timeout-graceful-shutdown", "25"]
