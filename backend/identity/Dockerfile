FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py otp_delivery.py security_routes.py database.py migrate_sqlite_to_postgres.py ./
RUN useradd --create-home --uid 10001 appuser && mkdir -p /data && chown -R appuser:appuser /app /data
USER appuser
EXPOSE 8001
CMD ["sh","-c","uvicorn app:app --host 0.0.0.0 --port ${PORT:-8001}"]
