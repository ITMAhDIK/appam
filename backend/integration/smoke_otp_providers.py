"""Credential and optional delivery smoke test for Appam OTP providers.

A destination must be explicitly configured to send a test OTP. Without a
destination, this performs a non-billable provider credential/connection check.
"""
from __future__ import annotations
import os
import secrets
import smtplib
import sys
from email.message import EmailMessage

import httpx

def check_kavenegar():
    key = os.getenv("KAVENEGAR_API_KEY", "").strip()
    if not key:
        print("KAVENEGAR=not_configured")
        return
    try:
        response = httpx.get(
            f"https://api.kavenegar.com/v1/{key}/account/info.json",
            timeout=15.0,
        )
        if response.status_code != 200:
            raise RuntimeError("provider_http_error")
        payload = response.json()
        if payload.get("return", {}).get("status") != 200:
            raise RuntimeError("provider_rejected_credentials")
    except Exception as exc:
        print(f"KAVENEGAR=failed ({type(exc).__name__})", file=sys.stderr)
        raise SystemExit(1)
    print("KAVENEGAR_CREDENTIALS=passed")
    destination = os.getenv("APPAM_OTP_TEST_PHONE", "").strip()
    if not destination:
        print("KAVENEGAR_SMS_DELIVERY=skipped_no_test_phone")
        return
    try:
        from otp_delivery import deliver_otp
        deliver_otp(kind="phone", destination=destination,
                    code=f"{secrets.randbelow(1_000_000):06d}", purpose="integration test")
    except Exception as exc:
        print(f"KAVENEGAR_SMS_DELIVERY=failed ({type(exc).__name__})", file=sys.stderr)
        raise SystemExit(1)
    print("KAVENEGAR_SMS_DELIVERY=provider_accepted")

def check_smtp():
    host = os.getenv("SMTP_HOST", "").strip()
    sender = os.getenv("SMTP_FROM", "").strip()
    if not host and not sender:
        print("SMTP=not_configured")
        return
    if not host or not sender:
        raise SystemExit("SMTP requires both SMTP_HOST and SMTP_FROM.")
    port = int(os.getenv("SMTP_PORT") or "587")
    username = os.getenv("SMTP_USERNAME", "")
    password = os.getenv("SMTP_PASSWORD", "")
    try:
        with smtplib.SMTP(host, port, timeout=15) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            if username:
                server.login(username, password)
            destination = os.getenv("APPAM_OTP_TEST_EMAIL", "").strip()
            if destination:
                message = EmailMessage()
                message["Subject"] = "Appam OTP delivery integration test"
                message["From"] = sender
                message["To"] = destination
                message.set_content(
                    f"Appam OTP delivery test code: {secrets.randbelow(1_000_000):06d}. "
                    "This is a test message; do not use this code."
                )
                server.send_message(message)
    except Exception as exc:
        print(f"SMTP=failed ({type(exc).__name__})", file=sys.stderr)
        raise SystemExit(1)
    print("SMTP_CREDENTIALS=passed")
    if os.getenv("APPAM_OTP_TEST_EMAIL", "").strip():
        print("SMTP_TEST_EMAIL=provider_accepted")
    else:
        print("SMTP_EMAIL_DELIVERY=skipped_no_test_email")

if __name__ == "__main__":
    check_kavenegar()
    check_smtp()
