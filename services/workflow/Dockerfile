# syntax=docker/dockerfile:1.7
FROM python:3.12-slim-bookworm AS cpu-base
ENV PYTHONUNBUFFERED=1
ENV PATH=/opt/venv/bin:$PATH
RUN apt-get update \
    && apt-get install --yes --no-install-recommends ffmpeg fonts-dejavu-core libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && ffmpeg -hide_banner -filters | grep -Eq '^[[:space:]]*[A-Z.]{3}[[:space:]]+ass[[:space:]]' \
    && ffmpeg -hide_banner -filters | grep -Eq '^[[:space:]]*[A-Z.]{3}[[:space:]]+rubberband[[:space:]]' \
    && python -m venv /opt/venv
WORKDIR /app
COPY services/workflow/pyproject.toml services/workflow/pyproject.toml
COPY services/workflow/src services/workflow/src
RUN pip install --no-cache-dir ./services/workflow \
    && python -c "import mediapipe as mp; assert mp.tasks.vision.FaceDetectorOptions" \
    && python -m greenlight_workflow.transcription_smoke
RUN groupadd --system --gid 1001 greenlight \
    && useradd --system --uid 1001 --gid greenlight greenlight \
    && mkdir -p /data/work /data/output /models \
    && chown -R greenlight:greenlight /data/work /data/output /models

FROM cpu-base AS cpu
USER greenlight
EXPOSE 8000
CMD ["uvicorn", "greenlight_workflow.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"]

FROM cpu AS dev
USER root
RUN pip install --no-cache-dir -e './services/workflow[dev]' \
    && python -m greenlight_workflow.transcription_smoke
USER greenlight
CMD ["python", "-m", "greenlight_workflow.dev"]

FROM nvidia/cuda:12.8.0-cudnn-runtime-ubuntu24.04 AS gpu-base
ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONUNBUFFERED=1
ENV PATH=/opt/venv/bin:$PATH
RUN apt-get update \
    && apt-get install --yes --no-install-recommends python3.12 python3.12-venv ffmpeg fonts-dejavu-core libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && ffmpeg -hide_banner -filters | grep -Eq '^[[:space:]]*[A-Z.]{3}[[:space:]]+ass[[:space:]]' \
    && ffmpeg -hide_banner -filters | grep -Eq '^[[:space:]]*[A-Z.]{3}[[:space:]]+rubberband[[:space:]]' \
    && python3.12 -m venv /opt/venv
WORKDIR /app
COPY services/workflow/pyproject.toml services/workflow/pyproject.toml
COPY services/workflow/src services/workflow/src
RUN pip install --no-cache-dir ./services/workflow \
    && python -c "import mediapipe as mp; assert mp.tasks.vision.FaceDetectorOptions" \
    && python -m greenlight_workflow.transcription_smoke
RUN groupadd --system --gid 1001 greenlight \
    && useradd --system --uid 1001 --gid greenlight greenlight \
    && mkdir -p /data/work /data/output /models \
    && chown -R greenlight:greenlight /data/work /data/output /models

FROM gpu-base AS gpu
USER greenlight
EXPOSE 8000
CMD ["uvicorn", "greenlight_workflow.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"]
