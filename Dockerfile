# Template build: IT must pin approved base-image digests before a release.
ARG PYTHON_IMAGE=python:3.13-slim-bookworm
FROM ${PYTHON_IMAGE} AS app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.txt ./
RUN apt-get update \
    && apt-get install --no-install-recommends -y poppler-utils tesseract-ocr tesseract-ocr-dan tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 app \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin app
# Explicit allowlist: private runtime, evidence, samples, research and secrets never enter the image.
COPY manage.py ./
COPY demo/finance-inbox.pdf ./demo/finance-inbox.pdf
COPY config ./config
COPY contract_app ./contract_app
RUN DJANGO_SECRET_KEY=non-secret-build-placeholder python manage.py collectstatic --noinput \
    && chmod -R a-w /app
USER 10001:10001
EXPOSE 8000
CMD ["gunicorn", "config.wsgi:application", "--bind", "127.0.0.1:8000", "--workers", "2", "--timeout", "60", "--worker-tmp-dir", "/tmp", "--error-logfile", "-"]
