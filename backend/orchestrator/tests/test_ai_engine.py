import json

import pytest

import ai_engine


@pytest.mark.asyncio
async def test_openai_compatible_adapter_sends_server_managed_credentials(monkeypatch):
    monkeypatch.setenv("AI_API_KEY", "server-secret")
    monkeypatch.setenv("AI_MODEL", "test-model")
    monkeypatch.setenv("AI_BASE_URL", "https://llm.example/v1")
    captured = {}

    class Response:
        status_code = 200
        def json(self):
            return {"choices": [{"message": {"content": "hello from model"}}]}

    class Client:
        def __init__(self, **kwargs):
            captured["timeout"] = kwargs["timeout"]
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return None
        async def post(self, url, headers, json):
            captured.update(url=url, headers=headers, payload=json)
            return Response()

    monkeypatch.setattr(ai_engine.httpx, "AsyncClient", Client)
    result, model = await ai_engine.call_model(system_prompt="system", user_prompt="user")
    assert result == "hello from model"
    assert model == "test-model"
    assert captured["url"] == "https://llm.example/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer server-secret"
    assert captured["payload"]["model"] == "test-model"
    monkeypatch.setenv("AI_MODEL_PRODUCT", "fast-model")
    _, routed = await ai_engine.call_model(system_prompt="system", user_prompt="user", agent_role="product")
    assert routed == "fast-model"


@pytest.mark.asyncio
async def test_agent_pipeline_runs_roles_in_order_and_passes_context(monkeypatch):
    outputs = iter([
        "product brief",
        "architecture",
        "screen designs",
        json.dumps({"files": [
            {"path": "settings.gradle.kts", "content": "rootProject.name = \"Demo\"", "content_type": "text/x-gradle"},
            {"path": "app/src/main/MainActivity.kt", "content": "class MainActivity", "content_type": "text/x-kotlin"},
        ]}),
        json.dumps({"approved": True, "findings": []}),
    ])
    seen = []

    async def fake_call_model(*, system_prompt, user_prompt, model_hint, agent_role=None):
        seen.append((system_prompt, user_prompt))
        return next(outputs), "integration-test-model"

    monkeypatch.setattr(ai_engine, "call_model", fake_call_model)
    result = await ai_engine.run_agent_pipeline(
        project_name="Demo", idea="A Persian budgeting app with reports",
        selected_agents=["product", "architect", "uiux", "developer", "qa"],
    )
    assert len(seen) == 5
    assert "Product Agent" in seen[0][0]
    assert "product brief" in seen[1][1]
    assert "architecture" in seen[2][1]
    assert "generated_files" in seen[4][1]
    assert result["provider_model"] == "integration-test-model"
    assert result["agent_results"]["qa"]["approved"] is True
    assert len(result["files"]) == 2
    assert len(result["usage_records"]) == 5
    assert all(item["usage_source"] == "estimated" for item in result["usage_records"])


@pytest.mark.asyncio
async def test_agent_pipeline_rejects_unsafe_paths_and_missing_developer(monkeypatch):
    async def unsafe_call(**kwargs):
        return json.dumps({"files": [{"path": "../secrets.txt", "content": "x"}]}), "test"
    monkeypatch.setattr(ai_engine, "call_model", unsafe_call)
    with pytest.raises(ai_engine.AgentOutputError, match="unsafe file path"):
        await ai_engine.run_agent_pipeline(
            project_name="Demo", idea="A valid idea for a mobile application",
            selected_agents=["developer"],
        )
    with pytest.raises(ai_engine.AgentOutputError, match="required"):
        await ai_engine.run_agent_pipeline(
            project_name="Demo", idea="A valid idea for a mobile application",
            selected_agents=["product"],
        )


@pytest.mark.asyncio
async def test_qa_rejection_stops_pipeline(monkeypatch):
    outputs = iter([
        json.dumps({"files": [{"path": "app/Main.kt", "content": "class Main"}]}),
        json.dumps({"approved": False, "findings": ["Missing manifest"], "required_fixes": ["Add manifest"]}),
    ])
    async def fake_call(**kwargs):
        return next(outputs), "test-model"
    monkeypatch.setattr(ai_engine, "call_model", fake_call)
    with pytest.raises(ai_engine.AgentOutputError, match="QA Agent rejected"):
        await ai_engine.run_agent_pipeline(
            project_name="Demo", idea="A valid idea for a mobile application",
            selected_agents=["developer", "qa"],
        )


def test_provider_configuration_fails_closed(monkeypatch):
    monkeypatch.delenv("AI_API_KEY", raising=False)
    monkeypatch.delenv("AI_MODEL", raising=False)
    with pytest.raises(ai_engine.AIConfigurationError, match="AI_API_KEY"):
        ai_engine._settings()



@pytest.mark.asyncio
async def test_admin_model_override_and_provider_usage_are_used(monkeypatch):
    monkeypatch.setenv("AI_API_KEY", "private-provider-key")
    monkeypatch.delenv("AI_MODEL", raising=False)
    monkeypatch.setenv("AI_BASE_URL", "https://provider.example/v1")
    monkeypatch.setenv("ADMIN_URL", "http://admin:8007")
    monkeypatch.setenv("ADMIN_INTERNAL_TOKEN", "private-admin-internal-token")
    captured = {}

    class AdminResponse:
        status_code = 200
        def json(self):
            return {"configured": True, "provider": "openai-compatible",
                    "model_name": "managed-product-model"}

    class ProviderResponse:
        status_code = 200
        def json(self):
            return {"choices": [{"message": {"content": "managed answer"}}],
                    "usage": {"prompt_tokens": 17, "completion_tokens": 9, "total_tokens": 26}}

    class Client:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return None
        async def get(self, url, headers):
            captured["admin_url"] = url
            captured["internal_token"] = headers["X-Appam-Internal-Token"]
            return AdminResponse()
        async def post(self, url, headers, json):
            captured["provider_url"] = url
            captured["payload"] = json
            return ProviderResponse()

    monkeypatch.setattr(ai_engine.httpx, "AsyncClient", Client)
    result = await ai_engine.call_model(
        system_prompt="system", user_prompt="some input", agent_role="product"
    )
    text, model = result
    assert text == "managed answer"
    assert model == "managed-product-model"
    assert captured["payload"]["model"] == "managed-product-model"
    assert captured["internal_token"] == "private-admin-internal-token"
    assert result.usage == {"prompt_tokens": 17, "completion_tokens": 9, "total_tokens": 26}
