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
