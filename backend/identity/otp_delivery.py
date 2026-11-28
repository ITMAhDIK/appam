"""Server-side OTP delivery adapters. Secrets are read only from environment variables."""
from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage

import httpx


class DeliveryConfigurationError(RuntimeError):
    pass


def deliver_otp(*, kind: str, destination: str, code: str, purpose: str) -> None:
    body = f"Your Appam {purpose} code is {code}. It expires soon. Do not share it."
    if kind == "phone":
        api_key = os.getenv("KAVENEGAR_API_KEY", "").strip()
        if not api_key:
            if os.getenv("APP_ENV", "development").lower() == "production":
                raise DeliveryConfigurationError("SMS provider is not configured.")
            return
        template = os.getenv("KAVENEGAR_OTP_TEMPLATE", "").strip()
        if template:
            url = f"https://api.kavenegar.com/v1/{api_key}/verify/lookup.json"
            response = httpx.get(url, params={"receptor": destination, "token": code,
                "template": template, "type": "sms"}, timeout=10.0)
        else:
            url = f"https://api.kavenegar.com/v1/{api_key}/sms/send.json"
            response = httpx.post(url, data={"receptor": destination, "message": body}, timeout=10.0)
        response.raise_for_status()
        payload = response.json()
        if payload.get("return", {}).get("status") not in (200, 201):
            raise RuntimeError("SMS provider rejected the delivery request.")
        return
    if kind == "email":
        host = os.getenv("SMTP_HOST", "").strip()
        sender = os.getenv("SMTP_FROM", "").strip()
        if not host or not sender:
            if os.getenv("APP_ENV", "development").lower() == "production":
                raise DeliveryConfigurationError("Email provider is not configured.")
            return
        message = EmailMessage()
        message["Subject"] = "Appam verification code"
        message["From"] = sender
        message["To"] = destination
        message.set_content(body)
        port = int(os.getenv("SMTP_PORT", "587"))
        use_tls = os.getenv("SMTP_USE_TLS", "true").strip().lower() in ("1", "true", "yes")
        if APP_ENV := os.getenv("APP_ENV", "development").lower():
            if APP_ENV == "production" and not use_tls:
                raise DeliveryConfigurationError("SMTP TLS must remain enabled in production.")
        username = os.getenv("SMTP_USERNAME", "")
        if username and not use_tls:
            raise DeliveryConfigurationError("SMTP authentication requires TLS.")
        with smtplib.SMTP(host, port, timeout=10) as server:
            server.ehlo()
            if use_tls:
                server.starttls()
                server.ehlo()
            if username:
                server.login(username, os.getenv("SMTP_PASSWORD", ""))
            server.send_message(message)
        return
    raise DeliveryConfigurationError("Unsupported OTP destination type.")
