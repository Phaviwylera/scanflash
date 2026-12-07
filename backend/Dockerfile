FROM python:3.12-slim
WORKDIR /app
COPY backend/requirements.lock /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=10001:10001 backend /app/backend
RUN mkdir -p /data && useradd -u 10001 agent && chown agent /data
USER agent
ENV DPI_DB_PATH=/data/dpi.sqlite3
EXPOSE 8000
# Exactly one process owns this SQLite database and collector.
CMD ["uvicorn", "backend.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
