FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8004
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home --uid 10001 appam && mkdir -p /data && chown appam:appam /data
COPY --chown=appam:appam app.py providers.py ./
USER 10001
EXPOSE 8004
CMD ["sh","-c","uvicorn app:app --host 0.0.0.0 --port ${PORT:-8004}"]
