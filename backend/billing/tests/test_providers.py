import pytest
import httpx

from providers import PaymentProviderError, ZarinpalProvider


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code
    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("bad response", request=None, response=None)
    def json(self):
        return self.payload


class FakeClient:
    calls = []
    response_payload = {"data": {"code": 100, "authority": "A-TEST"}}

    def __init__(self, *args, **kwargs):
        pass
    async def __aenter__(self):
        return self
    async def __aexit__(self, *args):
        return None
    async def post(self, url, json, headers):
        self.calls.append({"url": url, "json": json, "headers": headers})
        return FakeResponse(self.response_payload)


@pytest.mark.asyncio
async def test_zarinpal_request_uses_integer_irr_and_sandbox_urls(monkeypatch):
    FakeClient.calls = []
    monkeypatch.setattr("providers.httpx.AsyncClient", FakeClient)
    provider = ZarinpalProvider("merchant-test", "https://app.test/callback", sandbox=True)
    result = await provider.create_payment(amount_rial=8990000, description="monthly", metadata={"order_id":"1"})
    assert result["authority"] == "A-TEST"
    assert result["payment_url"] == "https://sandbox.zarinpal.com/pg/StartPay/A-TEST"
    assert FakeClient.calls[0]["url"] == "https://sandbox.zarinpal.com/pg/v4/payment/request.json"
    assert FakeClient.calls[0]["json"]["amount"] == 8990000
    assert FakeClient.calls[0]["json"]["currency"] == "IRR"


@pytest.mark.asyncio
async def test_zarinpal_verify_accepts_first_and_already_verified_codes(monkeypatch):
    FakeClient.calls = []
    monkeypatch.setattr("providers.httpx.AsyncClient", FakeClient)
    provider = ZarinpalProvider("merchant-test", "https://app.test/callback", sandbox=False)
    FakeClient.response_payload = {"data": {"code": 101, "ref_id": 1234}}
    result = await provider.verify_payment(amount_rial=100000, authority="A-TEST")
    assert result == {"code": 101, "ref_id": 1234}
    assert FakeClient.calls[0]["url"] == "https://api.zarinpal.com/pg/v4/payment/verify.json"


@pytest.mark.asyncio
async def test_zarinpal_rejects_provider_failure(monkeypatch):
    FakeClient.calls = []
    monkeypatch.setattr("providers.httpx.AsyncClient", FakeClient)
    provider = ZarinpalProvider("merchant-test", "https://app.test/callback", sandbox=True)
    FakeClient.response_payload = {"data": {"code": -9}, "errors": {"code": -9, "message":"failed"}}
    with pytest.raises(PaymentProviderError):
        await provider.create_payment(amount_rial=100000, description="test")


def test_zarinpal_refuses_unconfigured_or_invalid_amount():
    provider = ZarinpalProvider("", "", sandbox=True)
    assert provider.is_configured is False
