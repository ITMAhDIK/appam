"""End-to-end connectivity smoke tests for PostgreSQL, Redis and S3-compatible object storage.

This verifies real service instances. It deliberately does not imply that Appam's
SQLite-backed services have been migrated to these infrastructure providers.
"""
from __future__ import annotations
import os
import sys
import time
import uuid

import boto3
import psycopg
import redis
from botocore.config import Config
from botocore.exceptions import ClientError

def wait_for(label, callback, attempts=30, delay=2):
    last = None
    for _ in range(attempts):
        try:
            return callback()
        except Exception as exc:
            last = exc
            time.sleep(delay)
    raise RuntimeError(f"{label} did not become ready after {attempts * delay}s") from last

def postgres_smoke():
    dsn = os.environ["DATABASE_URL"]
    def check():
        with psycopg.connect(dsn, connect_timeout=5) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT current_database(), version()")
                row = cur.fetchone()
                assert row and row[0]
                cur.execute("CREATE TEMP TABLE appam_probe (id TEXT PRIMARY KEY, value TEXT NOT NULL)")
                marker = uuid.uuid4().hex
                cur.execute("INSERT INTO appam_probe VALUES (%s, %s)", (marker, "postgres-ok"))
                cur.execute("SELECT value FROM appam_probe WHERE id=%s", (marker,))
                assert cur.fetchone()[0] == "postgres-ok"
        return True
    wait_for("PostgreSQL", check)
    print("POSTGRESQL_SMOKE=passed")

def redis_smoke():
    client = redis.Redis.from_url(os.environ["REDIS_URL"], socket_connect_timeout=5,
                                  socket_timeout=5, decode_responses=True)
    key = "appam:integration:" + uuid.uuid4().hex
    def check():
        assert client.ping() is True
        assert client.set(key, "redis-ok", ex=60)
        assert client.get(key) == "redis-ok"
        ttl = client.ttl(key)
        assert 0 < ttl <= 60
        client.delete(key)
        return True
    wait_for("Redis", check)
    print("REDIS_SMOKE=passed")

def s3_smoke():
    endpoint = os.environ["S3_ENDPOINT_URL"]
    bucket = os.environ["S3_BUCKET_NAME"]
    s3 = boto3.client(
        "s3", endpoint_url=endpoint,
        aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
        region_name=os.getenv("AWS_DEFAULT_REGION", "us-east-1"),
        config=Config(s3={"addressing_style": "path"}, signature_version="s3v4"),
    )
    def ready():
        try:
            s3.head_bucket(Bucket=bucket)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code not in ("404", "NoSuchBucket", "NotFound"):
                raise
            s3.create_bucket(Bucket=bucket)
        return True
    wait_for("S3-compatible storage", ready)
    key = "integration-probes/" + uuid.uuid4().hex + ".txt"
    body = ("appam-object-storage-smoke:" + uuid.uuid4().hex).encode()
    try:
        s3.put_object(Bucket=bucket, Key=key, Body=body, ContentType="text/plain")
        head = s3.head_object(Bucket=bucket, Key=key)
        assert head["ContentLength"] == len(body)
        received = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        assert received == body
    finally:
        s3.delete_object(Bucket=bucket, Key=key)
    print("S3_OBJECT_STORAGE_SMOKE=passed")

def main():
    postgres_smoke()
    redis_smoke()
    s3_smoke()
    print("INFRASTRUCTURE_SMOKE=all_passed")

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Do not print DSNs, credentials or opaque connection URLs.
        print(f"INFRASTRUCTURE_SMOKE=failed ({type(exc).__name__})", file=sys.stderr)
        raise SystemExit(1)
