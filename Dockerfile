FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data PORT=8080
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd -r -u 10001 app
COPY timebilling ./timebilling
COPY wsgi.py TERMS.md ./
EXPOSE 8080
# One process (the backup scheduler runs inside it), several threads for requests.
# Runs as root only long enough for the volume mount; drop to the app user via gunicorn.
CMD ["sh", "-c", "mkdir -p /data && chown -R app /data && exec gunicorn --user app --workers 1 --threads 8 --timeout 120 --bind 0.0.0.0:${PORT} wsgi:app"]
