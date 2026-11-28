FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 appam \
    && useradd --uid 10001 --gid 10001 --create-home --home-dir /home/appam appam \
    && mkdir -p /data \
    && chown -R 10001:10001 /app /data /home/appam
COPY --chown=10001:10001 app.py kube_executor.py ./
USER 10001:10001
EXPOSE 8005
CMD ["sh","-c","uvicorn app:app --host 0.0.0.0 --port ${PORT:-8005}"]
