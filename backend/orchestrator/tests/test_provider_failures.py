import pytest
import ai_engine

@pytest.mark.asyncio
@pytest.mark.parametrize("status,exception", [
    (401, ai_engine.AIConfigurationError),
    (403, ai_engine.AIConfigurationError),
    (429, ai_engine.AIProviderError),
    (500, ai_engine.AIProviderError),
    (503, ai_engine.AIProviderError),
])
async def test_provider_http_failures_are_classified(monkeypatch, status, exception):
    monkeypatch.setenv("AI_API_KEY","server-only-key")
    monkeypatch.setenv("AI_MODEL","smoke-test-model")
    monkeypatch.setenv("AI_BASE_URL","https://provider.example/v1")
    class Response:
        status_code=status
    class Client:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self,*args): return None
        async def post(self,*args,**kwargs): return Response()
    monkeypatch.setattr(ai_engine.httpx,"AsyncClient",Client)
    with pytest.raises(exception):
        await ai_engine.call_model(system_prompt="s",user_prompt="u")

@pytest.mark.asyncio
async def test_provider_timeout_is_reported_without_leaking_secret(monkeypatch):
    monkeypatch.setenv("AI_API_KEY","never-print-this")
    monkeypatch.setenv("AI_MODEL","test-model")
    monkeypatch.setenv("AI_BASE_URL","https://provider.example/v1")
    class Client:
        def __init__(self,**kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self,*args): return None
        async def post(self,*args,**kwargs):
            raise ai_engine.httpx.ReadTimeout("timeout")
    monkeypatch.setattr(ai_engine.httpx,"AsyncClient",Client)
    with pytest.raises(ai_engine.AIProviderError) as error:
        await ai_engine.call_model(system_prompt="s",user_prompt="u")
    assert "never-print-this" not in str(error.value)
