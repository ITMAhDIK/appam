import os
import sys
import time
import uuid
from pathlib import Path

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient

import app as orchestrator
spec_path = Path(__file__).resolve().parents[2] / "projects" / "app.py"
import importlib.util
import re
spec = importlib.util.spec_from_file_location("projects_app", spec_path)
projects_app = importlib.util.module_from_spec(spec)
sys.modules["projects_app"] = projects_app
spec.loader.exec_module(projects_app)


def mock_generated_files(project_name, idea, feedback=""):
    package = "com.appam." + (re.sub(r"[^a-z0-9]+", "", project_name.lower()) or "demo")
    kotlin = f"package {package}\nclass MainActivity"
    return [
        {"path": "settings.gradle.kts", "content": 'rootProject.name = "Demo"', "content_type": "text/x-gradle"},
        {"path": "build.gradle.kts", "content": "plugins {}", "content_type": "text/x-gradle"},
        {"path": "app/build.gradle.kts", "content": "plugins {}", "content_type": "text/x-gradle"},
        {"path": "app/src/main/AndroidManifest.xml", "content": "<manifest />", "content_type": "application/xml"},
        {"path": "app/src/main/java/" + package.replace(".", "/") + "/MainActivity.kt", "content": kotlin, "content_type": "text/x-kotlin"},
        {"path": "README.md", "content": idea + ("\\n" + feedback if feedback else ""), "content_type": "text/markdown"},
    ]


def auth(user_id=None):
    now=int(time.time())
    raw=jwt.encode({"sub":user_id or str(uuid.uuid4()),"roles":["user"],
      "iss":"appam-identity","iat":now,"exp":now+600,"type":"access"},
      orchestrator.JWT_SECRET,algorithm="HS256")
    return {"Authorization":f"Bearer {raw}"}


@pytest.fixture()
def clients(tmp_path,monkeypatch):
    monkeypatch.setattr(orchestrator,"DATABASE_PATH",str(tmp_path/"orchestrator.sqlite3"))
    monkeypatch.setattr(projects_app,"DATABASE_PATH",str(tmp_path/"projects.sqlite3"))
    pipeline_calls=[]
    async def fake_pipeline(*,project_name,idea,selected_agents,feedback="",model_hint="appam-managed",
                            phase="full",prior_outputs=None):
        pipeline_calls.append(phase)
        if phase=="planning":
            files=[]
            results={"product":{
                "app_name":"خرج‌یار",
                "summary":"مدیریت هزینه دانشجویان با بودجه هفتگی و گزارش مخارج.",
                "target_users":["دانشجویان دارای بودجه محدود"],
                "problem":"پیگیری هزینه‌های دانشجویی دشوار است.",
                "solution":"ثبت سریع هزینه و نمایش مانده بودجه هفتگی.",
                "mvp_features":[{"name":f"امکان {n}","description":f"شرح کاربرد {n}.","priority":"must"} for n in range(1,5)],
                "user_stories":[{"role":"دانشجو","action":f"هزینه {n} را ثبت کنم","benefit":"بودجه‌ام را مدیریت کنم"} for n in range(1,4)],
                "acceptance_criteria":[f"معیار تست {n}" for n in range(1,5)],
                "assumptions":[],"open_questions":[]
            },"architect":"Mock architecture","uiux":"Mock UX","_models":{"product":"test-model"}}
        else:
            files=mock_generated_files(project_name,idea,feedback)
            results={"developer":{"file_count":len(files)},"qa":{"approved":True,"findings":[]},"_models":{"developer":"test-model","qa":"test-model"}}
        return {"files":files,"agent_results":results,"provider_model":"test-model",
          "execution_engine":"managed-openai-compatible","external_ai_provider_configured":True}
    orchestrator._test_pipeline_calls=pipeline_calls
    monkeypatch.setattr(orchestrator,"run_agent_pipeline",fake_pipeline)
    projects_app.init_db(); orchestrator.init_db()
    async def override_client():
        transport=httpx.ASGITransport(app=projects_app.app)
        async with httpx.AsyncClient(transport=transport,base_url="http://projects") as client:
            yield client
    orchestrator.app.dependency_overrides[orchestrator.get_projects_client]=override_client
    with TestClient(projects_app.app) as pc, TestClient(orchestrator.app) as oc:
        yield pc,oc
    orchestrator.app.dependency_overrides.clear()


def make_project(client,headers):
    result=client.post("/v1/projects",headers=headers,json={"name":"Demo App"})
    assert result.status_code==201
    return result.json()["project"]["id"]


def test_studio_chat_runs_developer_and_qa_and_persists_real_files(clients, monkeypatch):
    pc, oc = clients
    headers = auth()
    pid = make_project(pc, headers)
    seed = mock_generated_files("Demo App", "A project for testing Studio AI edits")
    applied = pc.put(f"/v1/projects/{pid}/workspace/batch", headers=headers, json={
        "batch_id": "seed-studio-chat", "message": "seed", "files": seed})
    assert applied.status_code == 200
    calls = []
    async def fake_pipeline(*, project_name, idea, selected_agents, feedback="", model_hint="appam-managed",
                            phase="full", prior_outputs=None):
        calls.append((phase, selected_agents, idea, prior_outputs))
        assert phase == "execution"
        assert "User change request: Add a settings screen" in idea
        assert any(item["path"].endswith("MainActivity.kt")
                   for item in prior_outputs["studio_context"]["existing_files"])
        files = [*seed, {"path": "app/src/main/java/com/appam/demoapp/Settings.kt",
                         "content": "package com.appam.demoapp\\nclass Settings",
                         "content_type": "text/x-kotlin"}]
        return {"files": files, "agent_results": {"qa": {"approved": True}},
                "provider_model": "test-model", "usage_records": []}
    conversation = oc.post(f"/v1/projects/{pid}/conversations", headers=headers,
                            json={"title": "Add settings screen"})
    assert conversation.status_code == 201
    conversation_id = conversation.json()["conversation"]["id"]
    monkeypatch.setattr(orchestrator, "run_agent_pipeline", fake_pipeline)
    response = oc.post(f"/v1/projects/{pid}/chat", headers=headers,
                       json={"message": "Add a settings screen",
                             "conversation_id": conversation_id})
    assert response.status_code == 200, response.text
    assert calls and calls[0][1] == ["developer", "qa"]
    assert response.json()["files"] == len(seed) + 1
    assert response.json()["conversation_id"] == conversation_id
    assert response.json()["assistant_message"]
    history = oc.get(f"/v1/projects/{pid}/conversations/{conversation_id}/messages",
                     headers=headers)
    assert history.status_code == 200
    assert [item["role"] for item in history.json()["items"]] == ["user", "assistant"]
    assert all(item["status"] == "completed" for item in history.json()["items"])
    files = pc.get(f"/v1/projects/{pid}/files", headers=headers).json()
    assert files["total"] == len(seed) + 1
    assert any(item["path"].endswith("Settings.kt") for item in files["items"])


def test_studio_chat_fails_closed_when_qa_does_not_approve(clients, monkeypatch):
    pc, oc = clients
    headers = auth()
    pid = make_project(pc, headers)
    seed = mock_generated_files("Demo App", "A project for testing Studio QA")
    pc.put(f"/v1/projects/{pid}/workspace/batch", headers=headers, json={
        "batch_id": "seed-studio-qa", "message": "seed", "files": seed})
    async def rejected(**kwargs):
        return {"files": seed, "agent_results": {"qa": {"approved": False}},
                "provider_model": "test-model", "usage_records": []}
    monkeypatch.setattr(orchestrator, "run_agent_pipeline", rejected)
    response = oc.post(f"/v1/projects/{pid}/chat", headers=headers,
                       json={"message": "Add a settings screen"})
    assert response.status_code == 502
    assert pc.get(f"/v1/projects/{pid}/files", headers=headers).json()["total"] == len(seed)
    conversations = oc.get(f"/v1/projects/{pid}/conversations", headers=headers)
    assert conversations.status_code == 200
    conversation_id = conversations.json()["items"][0]["id"]
    history = oc.get(f"/v1/projects/{pid}/conversations/{conversation_id}/messages",
                     headers=headers)
    assert [item["role"] for item in history.json()["items"]] == ["user", "assistant"]
    assert all(item["status"] == "failed" for item in history.json()["items"])


def test_studio_chat_rejects_unauthorized_and_non_owned_projects(clients):
    pc, oc = clients
    owner = auth()
    project_id = make_project(pc, owner)
    assert oc.post(f"/v1/projects/{project_id}/chat",
                   json={"message": "Add a settings screen"}).status_code == 401
    assert oc.post(f"/v1/projects/{project_id}/chat", headers=auth(),
                   json={"message": "Add a settings screen"}).status_code == 404


def test_studio_chat_does_not_overwrite_a_concurrent_workspace_update(clients, monkeypatch):
    pc, oc = clients
    headers = auth()
    project_id = make_project(pc, headers)
    seed = mock_generated_files("Demo App", "A project for testing concurrent Studio edits")
    seeded = pc.put(f"/v1/projects/{project_id}/workspace/batch", headers=headers, json={
        "batch_id": "seed-studio-concurrency", "message": "seed", "files": seed})
    assert seeded.status_code == 200

    async def concurrent_edit(**kwargs):
        changed = pc.put(
            f"/v1/projects/{project_id}/files/concurrent.txt",
            headers=headers, json={"content": "human edit must survive"},
        )
        assert changed.status_code == 200
        return {"files": [*seed, {"path": "Settings.kt", "content": "class Settings",
                                  "content_type": "text/x-kotlin"}],
                "agent_results": {"qa": {"approved": True}},
                "provider_model": "test-model", "usage_records": []}

    monkeypatch.setattr(orchestrator, "run_agent_pipeline", concurrent_edit)
    response = oc.post(f"/v1/projects/{project_id}/chat", headers=headers,
                       json={"message": "Add a settings screen"})
    assert response.status_code == 409
    assert pc.get(f"/v1/projects/{project_id}/files/concurrent.txt",
                  headers=headers).json()["file"]["content"] == "human edit must survive"
    assert pc.get(f"/v1/projects/{project_id}/files/Settings.kt",
                  headers=headers).status_code == 404


def test_studio_chat_rejects_oversized_context_before_calling_ai(clients, monkeypatch):
    pc, oc = clients
    headers = auth()
    project_id = make_project(pc, headers)
    seed = mock_generated_files("Demo App", "A project for testing context limits")
    pc.put(f"/v1/projects/{project_id}/workspace/batch", headers=headers, json={
        "batch_id": "seed-studio-limit", "message": "seed", "files": seed})
    monkeypatch.setattr(orchestrator, "STUDIO_MAX_CONTEXT_BYTES", 64)
    calls = []
    async def should_not_run(**kwargs):
        calls.append(True)
        raise AssertionError("AI must not receive oversized workspace context")
    monkeypatch.setattr(orchestrator, "run_agent_pipeline", should_not_run)
    response = oc.post(f"/v1/projects/{project_id}/chat", headers=headers,
                       json={"message": "Add a settings screen"})
    assert response.status_code == 413
    assert calls == []


def test_studio_chat_blocks_workspace_secrets_from_external_ai(clients, monkeypatch):
    pc, oc = clients
    headers = auth()
    project_id = make_project(pc, headers)
    seeded = pc.put(f"/v1/projects/{project_id}/files/config.json", headers=headers,
                    json={"content": '{"apiKey":"this-is-a-real-private-api-token-value"}'})
    assert seeded.status_code == 200
    calls = []
    async def should_not_run(**kwargs):
        calls.append(True)
        raise AssertionError("AI must not receive a workspace containing credentials")
    monkeypatch.setattr(orchestrator, "run_agent_pipeline", should_not_run)
    response = oc.post(f"/v1/projects/{project_id}/chat", headers=headers,
                       json={"message": "Add a settings screen"})
    assert response.status_code == 422
    assert calls == []


def test_studio_chat_rejects_secret_bearing_model_output_even_when_qa_approves(clients, monkeypatch):
    pc, oc = clients
    headers = auth()
    project_id = make_project(pc, headers)
    seed = mock_generated_files("Demo App", "A project for testing model output safety")
    pc.put(f"/v1/projects/{project_id}/workspace/batch", headers=headers, json={
        "batch_id": "seed-studio-output-secret", "message": "seed", "files": seed})
    unsafe_files = [*seed, {
        "path": "app/src/main/assets/config.json",
        "content": '{"apiKey":"this-is-a-real-private-api-token-value"}',
        "content_type": "application/json",
    }]
    async def unsafe_pipeline(**kwargs):
        return {"files": unsafe_files, "agent_results": {"qa": {"approved": True}},
                "provider_model": "test-model", "usage_records": []}
    monkeypatch.setattr(orchestrator, "run_agent_pipeline", unsafe_pipeline)
    response = oc.post(f"/v1/projects/{project_id}/chat", headers=headers,
                       json={"message": "Add a settings screen"})
    assert response.status_code == 502
    assert pc.get(f"/v1/projects/{project_id}/files", headers=headers).json()["total"] == len(seed)


def test_plan_requires_auth_and_owned_project(clients):
    pc,oc=clients; owner=auth(); pid=make_project(pc,owner)
    body={"project_id":pid,"idea":"A useful app idea with enough detail to proceed"}
    assert oc.post("/v1/plans",json=body).status_code==401
    assert oc.post("/v1/plans",headers=auth(),json=body).status_code==404
    body["project_id"]=str(uuid.uuid4())
    assert oc.post("/v1/plans",headers=owner,json=body).status_code==404


def test_approval_gate_applies_files_only_after_user_approval(clients):
    pc,oc=clients; headers=auth(); pid=make_project(pc,headers)
    response=oc.post("/v1/plans",headers=headers,json={"project_id":pid,
      "idea":"A Persian family expense tracker with monthly reports"})
    assert response.status_code==201
    plan=response.json()["plan"]
    assert plan["state"]=="awaiting_approval" and len(plan["files"])==0
    assert response.json()["proposal"]["approval_required"] is True
    assert response.json()["proposal"]["summary"] == response.json()["plan"]["agent_results"]["product"]["summary"]
    assert response.json()["proposal"]["external_ai_provider_configured"] is True
    assert response.json()["plan"]["provider_model"] == "test-model"
    assert response.json()["plan"]["agent_results"]["product"]["app_name"] == "خرج‌یار"
    assert orchestrator._test_pipeline_calls == ["planning"]
    assert pc.get(f"/v1/projects/{pid}/files",headers=headers).json()["total"]==0
    applied=oc.post(f"/v1/plans/{plan['id']}/approve",headers=headers)
    assert applied.status_code==200 and applied.json()["plan"]["state"]=="applied"
    assert orchestrator._test_pipeline_calls == ["planning","execution"]
    assert applied.json()["plan"]["agent_results"]["qa"]["approved"] is True
    files=pc.get(f"/v1/projects/{pid}/files",headers=headers).json()
    assert files["total"]==6
    main=next(x["path"] for x in applied.json()["plan"]["files"] if x["path"].endswith("MainActivity.kt"))
    source=pc.get(f"/v1/projects/{pid}/files/{main}",headers=headers).json()["file"]["content"]
    assert "class MainActivity" in source and "com.appam.demoapp" in source


def test_approval_is_idempotent_and_creates_one_snapshot(clients):
    pc,oc=clients; headers=auth(); pid=make_project(pc,headers)
    plan=oc.post("/v1/plans",headers=headers,json={"project_id":pid,
      "idea":"A daily habit tracker with reminders and streaks"}).json()["plan"]
    one=oc.post(f"/v1/plans/{plan['id']}/approve",headers=headers)
    two=oc.post(f"/v1/plans/{plan['id']}/approve",headers=headers)
    assert one.status_code==two.status_code==200
    assert one.json()["plan"]["result"]==two.json()["plan"]["result"]
    assert pc.get(f"/v1/projects/{pid}/versions",headers=headers).json()["total"]==2


def test_revision_requires_a_fresh_approval(clients):
    pc,oc=clients; headers=auth(); pid=make_project(pc,headers)
    plan=oc.post("/v1/plans",headers=headers,json={"project_id":pid,
      "idea":"A recipe collection application for home cooks"}).json()["plan"]
    revised=oc.post(f"/v1/plans/{plan['id']}/changes",headers=headers,
      json={"feedback":"Make the interface compact and easy to read"})
    assert revised.status_code==200
    assert revised.json()["plan"]["revision"]==2
    assert revised.json()["plan"]["state"]=="awaiting_approval"
    assert pc.get(f"/v1/projects/{pid}/files",headers=headers).json()["total"]==0
    assert oc.post(f"/v1/plans/{plan['id']}/approve",headers=headers).status_code==200


def test_plan_owner_isolation_and_agent_validation(clients):
    pc,oc=clients; owner,stranger=auth(),auth(); pid=make_project(pc,owner)
    invalid=oc.post("/v1/plans",headers=owner,json={"project_id":pid,
      "idea":"A validated app idea long enough to pass request validation",
      "selected_agents":["untrusted-agent"]})
    assert invalid.status_code==422
    plan=oc.post("/v1/plans",headers=owner,json={"project_id":pid,
      "idea":"A validated app idea long enough to pass request validation"}).json()["plan"]
    assert oc.get(f"/v1/plans/{plan['id']}",headers=stranger).status_code==404
    assert oc.post(f"/v1/plans/{plan['id']}/approve",headers=stranger).status_code==404


def test_changes_are_rejected_after_execution(clients):
    pc,oc=clients; headers=auth(); pid=make_project(pc,headers)
    plan=oc.post("/v1/plans",headers=headers,json={"project_id":pid,
      "idea":"A personal reading list application with categories"}).json()["plan"]
    assert oc.post(f"/v1/plans/{plan['id']}/approve",headers=headers).status_code==200
    assert oc.post(f"/v1/plans/{plan['id']}/changes",headers=headers,
      json={"feedback":"Please change the layout"}).status_code==409



def test_missing_managed_provider_fails_closed_without_persisting_plan(clients,monkeypatch):
    pc,oc=clients; headers=auth(); pid=make_project(pc,headers)
    async def unavailable(**kwargs):
        raise orchestrator.AIConfigurationError("Managed AI is not configured.")
    monkeypatch.setattr(orchestrator,"run_agent_pipeline",unavailable)
    response=oc.post("/v1/plans",headers=headers,json={"project_id":pid,
      "idea":"A secure personal finance app with budgeting and reports"})
    assert response.status_code==503
    assert oc.get("/v1/plans",headers=headers).json()["total"]==0
    assert pc.get(f"/v1/projects/{pid}/files",headers=headers).json()["total"]==0



def test_incomplete_ai_plan_returns_502_and_is_never_persisted(clients, monkeypatch):
    pc, oc = clients
    headers = auth()
    pid = make_project(pc, headers)

    async def invalid_plan(**kwargs):
        raise orchestrator.AgentOutputError("Product Agent plan is incomplete; missing: mvp_features")

    monkeypatch.setattr(orchestrator, "run_agent_pipeline", invalid_plan)
    response = oc.post("/v1/plans", headers=headers, json={
        "project_id": pid,
        "idea": "A family budgeting application with expense tracking and reports",
    })
    assert response.status_code == 502
    assert "plan is incomplete" in response.json()["detail"]
    assert oc.get("/v1/plans", headers=headers).json()["total"] == 0
    assert pc.get(f"/v1/projects/{pid}/files", headers=headers).json()["total"] == 0

def test_failed_revision_generation_restores_previous_approval_state(clients,monkeypatch):
    pc,oc=clients; headers=auth(); pid=make_project(pc,headers)
    plan=oc.post("/v1/plans",headers=headers,json={"project_id":pid,
      "idea":"A secure personal finance app with budgeting and reports"}).json()["plan"]
    async def unavailable(**kwargs):
        raise orchestrator.AIProviderError("provider temporarily unavailable")
    monkeypatch.setattr(orchestrator,"run_agent_pipeline",unavailable)
    response=oc.post(f"/v1/plans/{plan['id']}/changes",headers=headers,
      json={"feedback":"Add a category budget screen"})
    assert response.status_code==503
    current=oc.get(f"/v1/plans/{plan['id']}",headers=headers).json()["plan"]
    assert current["state"]=="awaiting_approval"
    assert current["revision"]==1
    assert pc.get(f"/v1/projects/{pid}/files",headers=headers).json()["total"]==0



@pytest.mark.asyncio
async def test_usage_metering_posts_user_project_and_plan_context(monkeypatch):
    monkeypatch.setattr(orchestrator, "ADMIN_URL", "http://admin:8007")
    monkeypatch.setattr(orchestrator, "ADMIN_INTERNAL_TOKEN", "internal-token-for-admin-service")
    sent = []

    class FakeClient:
        def __init__(self, base_url, timeout):
            assert base_url == "http://admin:8007"
            assert timeout == 3.0
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return None
        async def post(self, path, headers, json):
            sent.append((path, headers, json))
            return type("Response", (), {"status_code": 202})()

    monkeypatch.setattr(orchestrator.httpx, "AsyncClient", FakeClient)
    await orchestrator.publish_usage_records({
        "usage_records": [{
            "event_id": "meter-event-00000001", "role": "developer",
            "model_name": "managed-model", "prompt_tokens": 100,
            "completion_tokens": 25, "total_tokens": 125,
            "usage_source": "provider",
        }]
    }, user_id="user-1", project_id="project-1", plan_id="plan-1")
    assert len(sent) == 1
    path, headers, payload = sent[0]
    assert path == "/internal/usage"
    assert headers["X-Appam-Internal-Token"] == "internal-token-for-admin-service"
    assert payload["user_id"] == "user-1"
    assert payload["project_id"] == "project-1"
    assert payload["plan_id"] == "plan-1"
    assert payload["total_tokens"] == 125


def test_studio_conversation_history_is_private_to_project_owner(clients):
    pc, oc = clients
    owner = auth()
    project_id = make_project(pc, owner)
    created = oc.post(f"/v1/projects/{project_id}/conversations", headers=owner,
                      json={"title": "Private conversation"})
    assert created.status_code == 201
    conversation_id = created.json()["conversation"]["id"]
    assert oc.get(f"/v1/projects/{project_id}/conversations",
                  headers=auth()).status_code == 404
    assert oc.get(f"/v1/projects/{project_id}/conversations/{conversation_id}/messages",
                  headers=auth()).status_code == 404


def test_studio_chat_mode_answers_and_persists_without_changing_workspace(clients, monkeypatch):
    pc, oc = clients
    headers = auth()
    project_id = make_project(pc, headers)
    seed = mock_generated_files("Demo App", "A project for testing conversational Studio mode")
    seeded = pc.put(f"/v1/projects/{project_id}/workspace/batch", headers=headers, json={
        "batch_id": "seed-studio-conversation-mode", "message": "seed", "files": seed})
    assert seeded.status_code == 200

    async def answer(*, project_name, message, history=None):
        assert project_name == "Demo App"
        assert message == "How do I add a login screen?"
        return {"message": "Use the Identity Service for authentication.",
                "provider_model": "test-chat-model", "usage_records": []}

    monkeypatch.setattr(orchestrator, "run_conversation_agent", answer)
    response = oc.post(f"/v1/projects/{project_id}/chat", headers=headers, json={
        "message": "How do I add a login screen?", "mode": "chat"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "chat"
    assert body["applied"] is False
    assert body["assistant_message"] == "Use the Identity Service for authentication."
    assert body["conversation_id"]
    assert pc.get(f"/v1/projects/{project_id}/files", headers=headers).json()["total"] == len(seed)
    history = oc.get(
        f"/v1/projects/{project_id}/conversations/{body['conversation_id']}/messages",
        headers=headers,
    )
    assert [item["role"] for item in history.json()["items"]] == ["user", "assistant"]
    assert all(item["status"] == "completed" for item in history.json()["items"])


def test_identity_signup_login_authenticates_projects_and_persistent_studio(clients, monkeypatch, tmp_path):
    """A real Identity-issued JWT must work across Projects and Studio services."""
    pc, oc = clients
    identity_root = Path(__file__).resolve().parents[2] / "identity"
    monkeypatch.syspath_prepend(str(identity_root))
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("IDENTITY_DATABASE_URL", "")
    monkeypatch.setenv("IDENTITY_JWT_SECRET", orchestrator.JWT_SECRET)

    assert orchestrator.JWT_SECRET == projects_app.JWT_SECRET == os.environ["IDENTITY_JWT_SECRET"]
    identity_spec = importlib.util.spec_from_file_location(
        "identity_app_studio_e2e", identity_root / "app.py"
    )
    identity_app = importlib.util.module_from_spec(identity_spec)
    sys.modules["identity_app_studio_e2e"] = identity_app
    identity_spec.loader.exec_module(identity_app)

    monkeypatch.setattr(identity_app, "DATABASE_PATH", str(tmp_path / "identity-studio-e2e.sqlite3"))
    monkeypatch.setattr(identity_app, "IDENTITY_DATABASE_URL", "")
    import otp_delivery
    monkeypatch.setattr(otp_delivery, "deliver_otp", lambda **_kwargs: None)

    with TestClient(identity_app.app) as identity_client:
        contact = f"studio-e2e-{uuid.uuid4().hex}@example.com"
        signup = identity_client.post("/v1/auth/signup", json={
            "phone_or_email": contact,
            "password": "StrongStudioPass123",
        })
        assert signup.status_code == 201, signup.text
        signup_data = signup.json()
        assert signup_data["verification_required"] is True
        assert signup_data["development_verification_code"]

        verified = identity_client.post("/v1/auth/verify", json={
            "challenge_id": signup_data["challenge_id"],
            "code": signup_data["development_verification_code"],
        })
        assert verified.status_code == 200, verified.text
        assert verified.json()["verified"] is True

        login = identity_client.post("/v1/auth/login", json={
            "phone_or_email": contact,
            "password": "StrongStudioPass123",
        })
        assert login.status_code == 200, login.text
        access_token = login.json()["access_token"]
        headers = {"Authorization": "Bearer " + access_token}
        profile = identity_client.get("/v1/auth/me", headers=headers)
        assert profile.status_code == 200
        assert profile.json()["user"]["contact"] == contact

        project = pc.post("/v1/projects", headers=headers, json={"name": "Studio E2E"})
        assert project.status_code == 201, project.text
        project_id = project.json()["project"]["id"]
        seed = mock_generated_files("Studio E2E", "Persistent Studio integration test")
        seeded = pc.put(
            f"/v1/projects/{project_id}/workspace/batch",
            headers=headers,
            json={"batch_id": "identity-studio-e2e-seed", "message": "seed", "files": seed},
        )
        assert seeded.status_code == 200, seeded.text

        created = oc.post(
            f"/v1/projects/{project_id}/conversations",
            headers=headers,
            json={"title": "Identity to Studio"},
        )
        assert created.status_code == 201, created.text
        conversation_id = created.json()["conversation"]["id"]

        async def fake_conversation(*, project_name, message, history=None):
            assert project_name == "Studio E2E"
            assert message == "How does login work?"
            return {
                "message": "Identity validates the account and Studio stores this conversation.",
                "provider_model": "studio-e2e-model",
                "usage_records": [],
            }

        monkeypatch.setattr(orchestrator, "run_conversation_agent", fake_conversation)
        chatted = oc.post(
            f"/v1/projects/{project_id}/chat",
            headers=headers,
            json={
                "message": "How does login work?",
                "mode": "chat",
                "conversation_id": conversation_id,
            },
        )
        assert chatted.status_code == 200, chatted.text
        assert chatted.json()["conversation_id"] == conversation_id
        assert chatted.json()["applied"] is False
        assert pc.get(f"/v1/projects/{project_id}/files", headers=headers).json()["total"] == len(seed)

        async def fake_edit_pipeline(**kwargs):
            assert kwargs["phase"] == "execution"
            assert kwargs["selected_agents"] == ["developer", "qa"]
            studio_context = kwargs["prior_outputs"]["studio_context"]
            assert studio_context["conversation_history"]
            updated_files = [
                *seed,
                {
                    "path": "app/src/main/java/com/appam/studio/Settings.kt",
                    "content": "package com.appam.studio\\nclass Settings",
                    "content_type": "text/x-kotlin",
                },
            ]
            return {
                "files": updated_files,
                "agent_results": {"qa": {"approved": True, "findings": []}},
                "provider_model": "studio-e2e-model",
                "usage_records": [],
            }

        monkeypatch.setattr(orchestrator, "run_agent_pipeline", fake_edit_pipeline)
        edited = oc.post(
            f"/v1/projects/{project_id}/chat",
            headers=headers,
            json={
                "message": "Add a settings screen",
                "mode": "edit",
                "conversation_id": conversation_id,
            },
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["applied"] is True
        assert edited.json()["conversation_id"] == conversation_id

        history = oc.get(
            f"/v1/projects/{project_id}/conversations/{conversation_id}/messages",
            headers=headers,
        )
        assert history.status_code == 200
        assert [item["role"] for item in history.json()["items"]] == [
            "user", "assistant", "user", "assistant"
        ]
        assert all(item["status"] == "completed" for item in history.json()["items"])

        saved_file = pc.get(
            f"/v1/projects/{project_id}/files/app/src/main/java/com/appam/studio/Settings.kt",
            headers=headers,
        )
        assert saved_file.status_code == 200, saved_file.text
        assert "class Settings" in saved_file.json()["file"]["content"]

        listed = oc.get(f"/v1/projects/{project_id}/conversations", headers=headers)
        assert listed.status_code == 200
        assert any(item["id"] == conversation_id and item["message_count"] == 4
                   for item in listed.json()["items"])
