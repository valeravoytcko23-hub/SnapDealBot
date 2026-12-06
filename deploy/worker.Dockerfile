FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /srv/snapdeal

# Install dependencies separately to keep rebuilds cache-friendly.
COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --system --create-home --uid 10001 snapdeal

COPY app ./app
USER snapdeal

# This is a long-running background process; it intentionally exposes no HTTP port.
CMD ["python", "-m", "app.worker_main"]
