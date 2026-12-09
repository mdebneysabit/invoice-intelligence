# syntax=docker/dockerfile:1
# Hugging Face Space: builds the app straight from the GitHub repository, so the Space holds only
# this file and README.md. Each build fetches the current main branch.
FROM scratch AS src
ADD https://github.com/mdebneysabit/invoice-intelligence.git#main /

FROM node:22-slim AS web
WORKDIR /web
COPY --from=src /frontend/package.json /frontend/package-lock.json ./
RUN npm ci
COPY --from=src /frontend/ ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-osd \
 && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --uid 1000 user
WORKDIR /home/user/app
COPY --from=src /backend/requirements.txt backend/requirements.txt
RUN pip install -r backend/requirements.txt \
 && python -c "import cv2, pypdfium2, pgserver, pytesseract; print('tesseract', pytesseract.get_tesseract_version())"
USER user
ENV HOME=/home/user DATA_DIR=/home/user/data MODELS_DIR=/home/user/models
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5', cache_dir='/home/user/models')"
COPY --chown=user --from=src /backend backend
COPY --chown=user --from=src /deploy/samples deploy/samples
COPY --chown=user --from=web /web/dist frontend/dist
WORKDIR /home/user/app/backend
# DEMO_MODE=1 (a build argument; Render passes service environment variables as build arguments):
# process the sample files now, so a small or sleeping server shows them at once instead of redoing OCR.
ARG DEMO_MODE=1
RUN if [ "$DEMO_MODE" = "1" ]; then EXTRACTOR=rules python -m app.prepare_demo; fi

# Public demo settings: sample files loaded at start, uploads deleted after 24 h, rules-only extraction
# (no API key on the Space), and the Space page on huggingface.co may show the app in a frame.
ENV DEMO_MODE=1 RETENTION_HOURS=24 MAX_DOCUMENTS=300 MAX_FILE_MB=20 MAX_PAGES=200 MAX_FILES_PER_UPLOAD=20 \
    EXTRACTOR=rules WORKERS=2 OCR_THREADS=2 FRAME_ANCESTORS=https://huggingface.co PORT=7860
EXPOSE 7860
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
