"""End-to-end email OTP smoke test against the actual Identity ASGI app.

Mailpit is a disposable local SMTP/API server. No message leaves the CI runner.
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
import tempfile
import time
import uuid
from pathlib import Path

import httpx
from httpx import ASGITransport, AsyncClient

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend" / "identity"))

# This test intentionally runs in integration mode: OTPs must not be exposed
# in signup responses, and the local Mailpit SMTP endpoint may use plain SMTP.
os.environ["APP_ENV"] = "integration"
os.environ["SMTP_USE_TLS"] = "false"
os.environ.setdefault("SMTP_HOST", "127.0.0.1")
os.environ.setdefault("SMTP_PORT", "1025")
os.environ.setdefault("SMTP_FROM", "Appam CI <noreply@appam.invalid>")
os.environ.setdefault("MAILPIT_API_URL", "http://127.0.0.1:8025")
os.environ["IDENTITY_JWT_SECRET"] = "appam-ci-identity-secret-key-32-bytes-minimum"
os.environ["IDENTITY_OTP_PEPPER"] = "appam-ci-otp-pepper-for-integration-tests"


async def read_delivered_code(recipient: str) -> str:
    base_url = os.getenv("MAILPIT_API_URL", "http://127.0.0.1:8025").rstrip("/")
    async with httpx.AsyncClient(timeout=5.0) as mailpit:
        for _ in range(30):
            response = await mailpit.get(f"{base_url}/view/latest.txt")
            if response.status_code == 200 and recipient.lower() in response.text.lower():
                match = re.search(r"code is\s+(\d{6})", response.text, flags=re.IGNORECASE)
                if match:
                    return match.group(1)
            await asyncio.sleep(1)
    raise RuntimeError("Mailpit did not capture the OTP email or the message body was invalid.")


async def main() -> None:
    with tempfile.TemporaryDirectory(prefix="appam-otp-smoke-") as temp_dir:
        os.environ["IDENTITY_DATABASE_PATH"] = str(Path(temp_dir) / "identity.sqlite3")

        import app as identity_service  # noqa: PLC0415

        await identity_service.app.router.startup()
        try:
            async with AsyncClient(
                transport=ASGITransport(app=identity_service.app),
                base_url="http://identity.test",
                timeout=15.0,
            ) as client:
                recipient = f"otp-ci-{uuid.uuid4().hex[:10]}@appam.invalid"
                password = "StrongTestPassword2026"

                signup = await client.post(
                    "/v1/auth/signup",
                    json={"phone_or_email": recipient, "password": password},
                )
                if signup.status_code != 201:
                    raise RuntimeError(f"Identity signup failed with HTTP {signup.status_code}.")
                signup_data = signup.json()
                challenge_id = signup_data.get("challenge_id")
                if not challenge_id:
                    raise RuntimeError("Signup did not return an OTP challenge ID.")
                if "development_verification_code" in signup_data:
                    raise RuntimeError("Integration mode exposed the development OTP in the API response.")

                # Read the one-time code only from the SMTP sink, not from app internals.
                code = await read_delivered_code(recipient)

                wrong_code = "000000" if code != "000000" else "999999"
                rejected = await client.post(
                    "/v1/auth/verify",
                    json={"challenge_id": challenge_id, "code": wrong_code},
                )
                if rejected.status_code != 400:
                    raise RuntimeError("Incorrect OTP was not rejected.")

                verified = await client.post(
                    "/v1/auth/verify",
                    json={"challenge_id": challenge_id, "code": code},
                )
                if verified.status_code != 200 or not verified.json().get("verified"):
                    raise RuntimeError("Correct OTP was not accepted.")
                access_token = verified.json().get("access_token")
                if not access_token:
                    raise RuntimeError("OTP verification did not issue an access token.")

                login = await client.post(
                    "/v1/auth/login",
                    json={"phone_or_email": recipient, "password": password},
                )
                if login.status_code != 200 or not login.json().get("access_token"):
                    raise RuntimeError("Verified account could not log in.")

                me = await client.get(
                    "/v1/auth/me",
                    headers={"Authorization": f"Bearer {access_token}"},
                )
                if me.status_code != 200 or me.json().get("user", {}).get("contact") != recipient:
                    raise RuntimeError("Issued access token failed the authenticated identity check.")
        finally:
            await identity_service.app.router.shutdown()

    print("OTP_MAILPIT_SMOKE=passed")
    print("OTP_SIGNUP_DELIVERY_VERIFY_LOGIN=passed")
    print("OTP_INTEGRATION_RESPONSE_DOES_NOT_EXPOSE_CODE=passed")
    print("OTP_EXTERNAL_DELIVERY=not_used")


if __name__ == "__main__":
    asyncio.run(main())
