import pytest
import otp_delivery

def test_production_sms_requires_provider_key(monkeypatch):
    monkeypatch.setenv("APP_ENV","production")
    monkeypatch.delenv("KAVENEGAR_API_KEY",raising=False)
    with pytest.raises(otp_delivery.DeliveryConfigurationError):
        otp_delivery.deliver_otp(kind="phone",destination="09120000000",code="123456",purpose="signup")

def test_kavenegar_sms_uses_server_side_key(monkeypatch):
    monkeypatch.setenv("APP_ENV","production")
    monkeypatch.setenv("KAVENEGAR_API_KEY","private-key")
    monkeypatch.delenv("KAVENEGAR_OTP_TEMPLATE",raising=False)
    captured={}
    class Response:
        def raise_for_status(self): pass
        def json(self): return {"return":{"status":200}}
    def post(url,data,timeout):
        captured.update(url=url,data=data,timeout=timeout)
        return Response()
    monkeypatch.setattr(otp_delivery.httpx,"post",post)
    otp_delivery.deliver_otp(kind="phone",destination="09120000000",code="123456",purpose="signup")
    assert "private-key" in captured["url"]
    assert captured["data"]["receptor"]=="09120000000"
    assert captured["data"]["message"].find("123456")>=0

def test_sms_provider_rejection_is_not_silenced(monkeypatch):
    monkeypatch.setenv("APP_ENV","production")
    monkeypatch.setenv("KAVENEGAR_API_KEY","private-key")
    monkeypatch.delenv("KAVENEGAR_OTP_TEMPLATE",raising=False)
    class Response:
        def raise_for_status(self): pass
        def json(self): return {"return":{"status":400}}
    monkeypatch.setattr(otp_delivery.httpx,"post",lambda *a,**k:Response())
    with pytest.raises(RuntimeError):
        otp_delivery.deliver_otp(kind="phone",destination="09120000000",code="123456",purpose="signup")
