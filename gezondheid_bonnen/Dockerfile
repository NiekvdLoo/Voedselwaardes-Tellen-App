ARG BUILD_FROM=ghcr.io/home-assistant/amd64-base-python:3.12-alpine3.20
FROM ${BUILD_FROM}

RUN apk add --no-cache \
    tesseract-ocr \
    tesseract-ocr-data-nld \
    poppler-utils \
    zbar \
    && pip install --no-cache-dir \
    fastapi \
    uvicorn \
    python-multipart \
    pillow \
    rapidfuzz \
    pyzbar

WORKDIR /app
COPY app /app/app
COPY run.sh /run.sh
RUN chmod a+x /run.sh

CMD ["/run.sh"]
