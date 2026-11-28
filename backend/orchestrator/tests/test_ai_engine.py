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

        json.dumps({
            "app_name": "بودجه‌یار",
            "summary": "مدیریت بودجه خانوار با ثبت هزینه‌ها و گزارش ماهانه.",
            "target_users": ["خانواده‌ها و افراد مسئول مدیریت هزینه‌های روزانه"],
            "problem": "هزینه‌های خانوار ثبت و تحلیل نمی‌شوند و کنترل بودجه دشوار است.",
            "solution": "ثبت درآمد و هزینه و مقایسه مخارج با بودجه ماهانه.",
            "mvp_features": [{"name": f"ویژگی {n}", "description": f"شرح کاربردی ویژگی {n}.", "priority": "must"} for n in range(1, 5)],
            "user_stories": [{"role": "کاربر", "action": f"هزینه {n} را ثبت کنم", "benefit": "بودجه خانوار را کنترل کنم"} for n in range(1, 4)],
            "acceptance_criteria": [f"معیار تست‌پذیر {n}" for n in range(1, 5)],
            "assumptions": ["کاربر تلفن همراه اندرویدی دارد."],
            "open_questions": ["آیا همگام‌سازی ابری لازم است؟"]
        }, ensure_ascii=False),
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
    assert "بودجه‌یار" in seen[1][1]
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


@pytest.mark.asyncio
async def test_product_agent_rejects_incomplete_plan_without_fallback(monkeypatch):
    async def incomplete(**kwargs):
        return json.dumps({"summary": "This is only a short generic summary."}), "test-model"
    monkeypatch.setattr(ai_engine, "call_model", incomplete)
    with pytest.raises(ai_engine.AgentOutputError, match="plan is incomplete"):
        await ai_engine.run_agent_pipeline(
            project_name="Demo", idea="A personal finance app for families",
            selected_agents=["product"], phase="planning",
        )


@pytest.mark.asyncio
async def test_product_agent_returns_validated_idea_specific_plan(monkeypatch):
    plan = {
        "app_name": "خرج‌یار",
        "summary": "مدیریت هزینه دانشجویان با بودجه هفتگی و گزارش مخارج.",
        "target_users": ["دانشجویان دارای بودجه ماهانه محدود"],
        "problem": "دانشجو نمی‌داند هزینه‌های روزانه چگونه بودجه‌اش را مصرف می‌کنند.",
        "solution": "ثبت سریع هزینه و نمایش مانده بودجه هفتگی.",
        "mvp_features": [{"name": f"امکان {n}", "description": f"شرح مشخص امکان {n}.", "priority": "must"} for n in range(1, 5)],
        "user_stories": [{"role": "دانشجو", "action": f"هزینه {n} را ثبت کنم", "benefit": "بودجه‌ام را مدیریت کنم"} for n in range(1, 4)],
        "acceptance_criteria": [f"معیار قابل آزمون {n}" for n in range(1, 5)],
        "assumptions": [], "open_questions": [],
    }
    prompts = []
    async def model(*, system_prompt, user_prompt, model_hint, agent_role=None):
        prompts.append((agent_role, user_prompt))
        if agent_role == "product":
            return json.dumps(plan, ensure_ascii=False), "test-model"
        return "معماری اختصاصی", "test-model"
    monkeypatch.setattr(ai_engine, "call_model", model)
    result = await ai_engine.run_agent_pipeline(
        project_name="خرج‌یار",
        idea="یک اپلیکیشن برای کنترل هزینه‌های دانشجویی و بودجه هفتگی",
        selected_agents=["product"], phase="planning",
    )
    assert result["agent_results"]["product"]["app_name"] == "خرج‌یار"
    assert len(result["agent_results"]["product"]["mvp_features"]) == 4
    assert "هزینه‌های دانشجویی" in prompts[0][1]


def test_product_plan_validator_rejects_bad_feature_and_empty_sections():
    valid = {
        "app_name": "A meaningful application name",
        "summary": "A meaningful summary for a specific application idea.",
        "target_users": ["People with a concrete use case"],
        "problem": "A sufficiently detailed problem statement.",
        "solution": "A sufficiently detailed solution statement.",
        "mvp_features": [{"name": f"Feature {n}", "description": f"Description for feature {n}.", "priority": "must"} for n in range(4)],
        "user_stories": [{"role": "user", "action": f"action {n}", "benefit": "benefit"} for n in range(3)],
        "acceptance_criteria": [f"Testable criterion {n}" for n in range(4)],
        "assumptions": [], "open_questions": [],
    }
    assert ai_engine._validate_product_plan(valid) == valid

    # App names are concise labels; do not apply prose-length validation to them.
    short_name = {**valid, "app_name": "خرج‌یار"}
    assert ai_engine._validate_product_plan(short_name)["app_name"] == "خرج‌یار"
    for invalid_name in ("", " ", "x" * 81):
        with pytest.raises(ai_engine.AgentOutputError, match="app_name"):
            ai_engine._validate_product_plan({**valid, "app_name": invalid_name})

    invalid = {**valid, "mvp_features": []}
    with pytest.raises(ai_engine.AgentOutputError, match="mvp_features"):
        ai_engine._validate_product_plan(invalid)


@pytest.mark.asyncio
async def test_conversation_agent_returns_normal_answer_without_code_manifest(monkeypatch):
    captured = {}

    async def fake_call_model(*, system_prompt, user_prompt, model_hint, agent_role=None):
        captured.update(system=system_prompt, prompt=user_prompt, role=agent_role)
        return "برای افزودن صفحه ورود، از Identity Service استفاده کن.", "conversation-test-model"

    monkeypatch.setattr(ai_engine, "call_model", fake_call_model)
    result = await ai_engine.run_conversation_agent(
        project_name="Demo",
        message="چطور کاربر را وارد اپلیکیشن کنم؟",
        history=[{"role": "user", "content": "سلام"},
                 {"role": "assistant", "content": "سلام، چطور کمک کنم؟"}],
    )
    assert result["message"].startswith("برای افزودن صفحه ورود")
    assert result["provider_model"] == "conversation-test-model"
    assert captured["role"] == "architect"
    assert "چطور کاربر را وارد اپلیکیشن کنم؟" in captured["prompt"]
    assert "سلام، چطور کمک کنم؟" in captured["prompt"]
    assert "Do not claim that source files were changed" in captured["system"]
