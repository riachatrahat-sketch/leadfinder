FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY backend/requirements.txt backend/requirements.txt
RUN pip install -r backend/requirements.txt

COPY backend/leadfinder backend/leadfinder
COPY web/dist web/dist

RUN useradd --create-home --uid 10001 app && chown -R app /app
USER app
WORKDIR /app/backend

# Railway sets $PORT. One process serves the dashboard + API and runs the background worker.
CMD ["sh", "-c", "uvicorn leadfinder.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
