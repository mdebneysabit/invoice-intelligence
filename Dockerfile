# syntax=docker/dockerfile:1
# One container: API + web app + embedded PostgreSQL 16 with pgvector + Tesseract.
#   docker build -t invoice-intelligence . && docker run -p 8000:8000 invoice-intelligence
FROM node:22-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-osd \
 && rm -rf /var/lib/apt/lists/*
# PostgreSQL refuses to run as root.
RUN useradd --create-home --uid 1000 user
WORKDIR /home/user/app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install -r backend/requirements.txt \
 && python -c "import cv2, pypdfium2, pgserver, pytesseract; print('tesseract', pytesseract.get_tesseract_version())"
USER user
ENV HOME=/home/user DATA_DIR=/home/user/data MODELS_DIR=/home/user/models
# Bake the embedding model into the image so a cold start doesn't download it.
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5', cache_dir='/home/user/models')"
COPY --chown=user backend backend
COPY --chown=user deploy/samples deploy/samples
COPY --chown=user --from=web /web/dist frontend/dist
WORKDIR /home/user/app/backend
# DEMO_MODE=1 (a build argument; Render passes service environment variables as build arguments):
# process the sample files now, so a small or sleeping server shows them at once instead of redoing OCR.
ARG DEMO_MODE=0
RUN if [ "$DEMO_MODE" = "1" ]; then EXTRACTOR=rules python -m app.prepare_demo; fi
ENV PORT=8000
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
