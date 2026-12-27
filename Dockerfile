FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=5000

WORKDIR /app

RUN groupadd --system appuser && \
    useradd --system --gid appuser --create-home --shell /usr/sbin/nologin appuser

COPY requirements-web.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements-web.txt

COPY backend ./backend
COPY frontend ./frontend
COPY src/__init__.py src/geocoding.py src/mst_core.py ./src/
COPY data/processed ./data/processed
COPY results ./results

RUN mkdir -p /app/data/cache && \
    chown -R appuser:appuser /app/data

USER appuser

EXPOSE 5000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import os, urllib.request; port = os.getenv('PORT', '5000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=3).read()"

CMD ["sh", "-c", "exec gunicorn -w 1 --threads 4 --timeout 120 -b 0.0.0.0:${PORT:-5000} 'backend.flask_app:create_app()'"]
