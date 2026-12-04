# syntax=docker/dockerfile:1.7
# A RecallSpring transcriber node (services/transcriber), CPU only for now. It calls the RecallSpring server over
# HTTPS with its node token; it opens no port. Build from the repository root:
#   docker build -f infra/docker/transcriber.Dockerfile -t recallspring-transcriber .
# Run it with the command Settings › Transcription shows after "Add a transcriber". The Whisper model is downloaded
# on the first start into /models (keep it in a volume).
# The base image is pinned by digest; Python packages are installed from the hashed lock file only.

ARG PYTHON_IMAGE=python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

FROM ${PYTHON_IMAGE}
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 PYTHONUNBUFFERED=1 \
    RS_MODEL_DIR=/models HF_HUB_DISABLE_TELEMETRY=1 HF_HUB_DISABLE_XET=1 PYTHONPATH=/opt/transcriber

COPY infra/docker/linux_lock.py /tmp/linux_lock.py
COPY services/transcriber/requirements.lock /tmp/requirements.lock
COPY services/transcriber/src/recallspring_transcriber /opt/transcriber/recallspring_transcriber
RUN set -eux; \
    python /tmp/linux_lock.py /tmp/requirements.lock /tmp/linux.lock; \
    python -m venv /opt/node; \
    /opt/node/bin/pip install --only-binary=:all: --require-hashes -r /tmp/linux.lock; \
    rm -rf /tmp/requirements.lock /tmp/linux.lock /tmp/linux_lock.py; \
    useradd --system --uid 10001 --home-dir /models --no-create-home transcriber; \
    mkdir -p /models && chown transcriber /models

USER transcriber
VOLUME ["/models"]
ENTRYPOINT ["/opt/node/bin/python", "-m", "recallspring_transcriber.node"]
