FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir fastapi==0.115.6 uvicorn[standard]==0.34.0 pydantic==2.10.4
COPY app.py .
CMD ["sh","-c","uvicorn app:app --host 0.0.0.0 --port ${PORT:-8004}"]
