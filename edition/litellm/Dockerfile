# MIT-only LiteLLM Proxy for the edition gateway.
# Built from the PyPI `litellm` package (MIT) with the proprietary `litellm-enterprise`
# distribution removed. The official ghcr.io/berriai/litellm image ships that package and
# /app/enterprise (BerriAI Enterprise License), so it is not used.
FROM public.ecr.aws/docker/library/python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# nodejs is needed at runtime by the Prisma CLI (`prisma migrate deploy` on startup).
RUN apt-get update \
 && apt-get install -y --no-install-recommends nodejs npm \
 && rm -rf /var/lib/apt/lists/*

COPY constraints.txt /tmp/constraints.txt
RUN --mount=type=secret,id=build_ca,required=false \
    [ ! -f /run/secrets/build_ca ] || export PIP_CERT=/run/secrets/build_ca SSL_CERT_FILE=/run/secrets/build_ca REQUESTS_CA_BUNDLE=/run/secrets/build_ca NODE_EXTRA_CA_CERTS=/run/secrets/build_ca npm_config_cafile=/run/secrets/build_ca \
 && python -m venv /opt/venv \
 && /opt/venv/bin/pip install -c /tmp/constraints.txt "litellm[proxy]==1.108.3" "prisma==0.11.0" \
 && /opt/venv/bin/pip uninstall -y litellm-enterprise \
 && rm -rf /app/enterprise

ENV PATH="/opt/venv/bin:${PATH}"

# (Optional build secret `build_ca`: an extra CA bundle for builds behind a TLS-intercepting proxy.)
# Generate the Prisma client and fetch its engines at build time, so runtime needs no internet.
WORKDIR /app
RUN --mount=type=secret,id=build_ca,required=false \
    [ ! -f /run/secrets/build_ca ] || export PIP_CERT=/run/secrets/build_ca SSL_CERT_FILE=/run/secrets/build_ca REQUESTS_CA_BUNDLE=/run/secrets/build_ca NODE_EXTRA_CA_CERTS=/run/secrets/build_ca npm_config_cafile=/run/secrets/build_ca \
 && cp /opt/venv/lib/python3.13/site-packages/litellm/proxy/schema.prisma /app/schema.prisma \
 && HOME=/opt/prisma XDG_CACHE_HOME=/opt/prisma/.cache PRISMA_BINARY_CACHE_DIR=/opt/prisma/binaries \
    prisma generate --schema=/app/schema.prisma \
 && chmod -R a+rX /opt/prisma \
 && python -c "import sys; from prisma.client import BINARY_PATHS; bad = sorted(p for g in BINARY_PATHS.model_dump().values() for p in g.values() if not p.startswith('/opt/prisma/')); sys.exit('prisma engines outside /opt/prisma: %r' % bad) if bad else None"

# No admin UI: delete the packaged static UI so /ui does not exist (DISABLE_ADMIN_UI alone still serves a shell).
RUN rm -rf /opt/venv/lib/python3.13/site-packages/litellm/proxy/_experimental/out

COPY config.yaml /app/config.yaml

RUN useradd --system --uid 10001 --home-dir /home/litellm --create-home litellm
USER 10001

ENV HOME=/home/litellm \
    PRISMA_BINARY_CACHE_DIR=/opt/prisma/binaries \
    PRISMA_OFFLINE_MODE=true \
    STORE_MODEL_IN_DB=True \
    DISABLE_ADMIN_UI=True \
    LITELLM_LOCAL_MODEL_COST_MAP=True \
    LITELLM_TELEMETRY_DISABLED=true \
    LITELLM_LOCAL_BLOG_POSTS=true \
    LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS=true \
    LITELLM_LOCAL_POLICY_TEMPLATES=true \
    LITELLM_LOCAL_AUTOROUTER_PRESETS=true

EXPOSE 4000
ENTRYPOINT ["litellm"]
CMD ["--config", "/app/config.yaml", "--port", "4000"]
