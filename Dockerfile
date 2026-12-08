# syntax=docker/dockerfile:1

# ---- Stage 1: build (stamp version, precompile Python). Only /app ships ----
FROM python:3.13-alpine AS build
ARG VERSION=dev
WORKDIR /app
COPY server.py index.html ./
RUN sed -i "s/__VERSION__/${VERSION}/g" index.html \
 && python -m compileall -q -b server.py \
 && rm server.py

# ---- Stage 2: runtime (non-root, no .py source, no bytecode writes) ----
FROM python:3.13-alpine AS runtime
ARG VERSION=dev
LABEL org.opencontainers.image.title="kubelab" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.authors="raictl"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8080 LAB_LOAD=on
# patch Alpine packages and drop pip (not needed at runtime) to keep scanners quiet
RUN apk upgrade --no-cache && pip uninstall -y pip
COPY --from=build --chown=10001:10001 /app /app
USER 10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s --retries=3 \
  CMD python -c "import urllib.request as u;u.urlopen('http://127.0.0.1:8080/healthz',timeout=2)"
CMD ["python", "/app/server.pyc"]
