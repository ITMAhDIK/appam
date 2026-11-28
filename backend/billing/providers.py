"""Iranian payment gateway adapters.

Zarinpal v4 expects an integer Rial amount. Merchant credentials remain server-side.
"""
from __future__ import annotations

import os
from typing import Any

import httpx


class PaymentProviderError(RuntimeError):
    def __init__(self, message: str, code: str | int | None = None):
        super().__init__(message)
        self.code = code


class ZarinpalProvider:
    name = "zarinpal"

    def __init__(
        self,
        merchant_id: str | None = None,
        callback_url: str | None = None,
        sandbox: bool | None = None,
        timeout_seconds: float = 15.0,
    ):
        self.merchant_id = (merchant_id if merchant_id is not None else os.getenv("BILLING_ZARINPAL_MERCHANT_ID", "")).strip()
        self.callback_url = (callback_url if callback_url is not None else os.getenv(
            "BILLING_CALLBACK_URL", "http://localhost:8080/api/billing/v1/payments/zarinpal/callback"
        )).strip()
        self.sandbox = (
            sandbox if sandbox is not None
            else os.getenv("BILLING_ZARINPAL_SANDBOX", "true").lower() in ("1", "true", "yes")
        )
        self.timeout_seconds = timeout_seconds
        self.api_base = (
            "https://sandbox.zarinpal.com/pg/v4/payment"
            if self.sandbox else "https://api.zarinpal.com/pg/v4/payment"
        )
        self.pay_base = (
            "https://sandbox.zarinpal.com/pg/StartPay"
            if self.sandbox else "https://www.zarinpal.com/pg/StartPay"
        )

    @property
    def is_configured(self) -> bool:
        return bool(self.merchant_id and self.callback_url)

    async def _post(self, endpoint: str, payload: dict[str, Any]) -> dict:
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.post(
                    f"{self.api_base}/{endpoint}.json",
                    json=payload,
                    headers={"Accept": "application/json", "Content-Type": "application/json"},
                )
                response.raise_for_status()
                result = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise PaymentProviderError("Payment gateway request failed.") from exc
        if not isinstance(result, dict):
            raise PaymentProviderError("Payment gateway returned an invalid response.")
        return result

    async def create_payment(
        self, *, amount_rial: int, description: str, metadata: dict[str, str] | None = None
    ) -> dict[str, str]:
        if not self.is_configured:
            raise PaymentProviderError("Zarinpal credentials are not configured.")
        if not isinstance(amount_rial, int) or isinstance(amount_rial, bool) or amount_rial <= 0:
            raise PaymentProviderError("Payment amount must be a positive integer Rial value.")
        result = await self._post("request", {
            "merchant_id": self.merchant_id,
            "amount": amount_rial,
            "currency": "IRR",
            "callback_url": self.callback_url,
            "description": description[:240],
            "metadata": metadata or {},
        })
        data = result.get("data") or {}
        code = data.get("code")
        authority = data.get("authority")
        if code != 100 or not isinstance(authority, str) or not authority:
            errors = result.get("errors") or {}
            error_code = errors.get("code") if isinstance(errors, dict) else code
            raise PaymentProviderError("Zarinpal did not issue a payment authority.", error_code)
        return {"authority": authority, "payment_url": f"{self.pay_base}/{authority}"}

    async def verify_payment(self, *, amount_rial: int, authority: str) -> dict[str, Any]:
        if not self.is_configured:
            raise PaymentProviderError("Zarinpal credentials are not configured.")
        result = await self._post("verify", {
            "merchant_id": self.merchant_id,
            "amount": amount_rial,
            "authority": authority,
        })
        data = result.get("data") or {}
        code = data.get("code")
        if code not in (100, 101):
            errors = result.get("errors") or {}
            error_code = errors.get("code") if isinstance(errors, dict) else code
            raise PaymentProviderError("Zarinpal payment verification failed.", error_code)
        return {"code": code, "ref_id": data.get("ref_id")}
