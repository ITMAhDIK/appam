import pytest
from fastapi.testclient import TestClient
import app as admin


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(admin, "DATABASE_PATH", str(tmp_path / "admin.sqlite3"))
    monkeypatch.setattr(admin, "ADMIN_INTERNAL_TOKEN", "test-internal-token-32-characters")

    async def fake_service(base_url, method, path, **kwargs):
        class Reply:
            def __init__(self, status, payload):
                self.status_code, self._payload = status, payload
            def json(self):
                return self._payload

        if base_url == admin.IDENTITY_URL and path == "/v1/auth/me":
            auth = (kwargs.get("headers") or {}).get("Authorization", "")
            if auth == "Bearer admin-token":
                return Reply(200, {"user": {"id": "admin-1", "roles": ["admin", "user"]}})
            if auth == "Bearer user-token":
                return Reply(200, {"user": {"id": "user-1", "roles": ["user"]}})
            return Reply(401, {"detail": "Invalid token"})
        if base_url == admin.IDENTITY_URL and path == "/v1/users":
            return Reply(200, {"items": [{"id": "user-1", "contact": "u@example.com"}], "total": 1})
        if base_url == admin.IDENTITY_URL and path.endswith("/status"):
            return Reply(200, {"is_active": kwargs["json_body"]["is_active"]})
        if base_url == admin.IDENTITY_URL and path.endswith("/role"):
            return Reply(200, {"assigned": True})
        if base_url == admin.IDENTITY_URL and "/role/" in path:
            return Reply(200, {"removed": True})
        if base_url == admin.PROJECTS_URL:
            return Reply(200, {"items": [], "total": 0})
        if base_url == admin.BILLING_URL and path == "/internal/plans":
            return Reply(200, {"plans": [{"id": "pro-monthly", "amount_rial": 8990000}]})
        if base_url == admin.BILLING_URL and path.startswith("/internal/plans/"):
            return Reply(200, {"plan": {"id": "pro-monthly", **(kwargs.get("json_body") or {})}})
        return Reply(404, {"detail": "not found"})

    monkeypatch.setattr(admin, "service_request", fake_service)
    with TestClient(admin.app) as test_client:
        yield test_client


def headers(token="Bearer admin-token"):
    return {"Authorization": token}


def test_health_and_admin_identity_are_required(client):
    assert client.get("/health").json()["service"] == "admin"
    assert client.get("/v1/users").status_code == 401
    assert client.get("/v1/users", headers=headers("Bearer user-token")).status_code == 403
    assert client.get("/v1/users", headers=headers()).status_code == 200


def test_users_and_project_admin_proxy(client):
    users = client.get("/v1/users", headers=headers())
    assert users.status_code == 200 and users.json()["total"] == 1
    projects = client.get("/v1/projects", headers=headers())
    assert projects.status_code == 200 and projects.json()["total"] == 0


def test_user_status_role_changes_and_audit(client):
    status_response = client.patch("/v1/users/user-1/status", headers=headers(),
                                   json={"enabled": False})
    assert status_response.status_code == 200
    assert status_response.json()["is_active"] is False
    assert client.put("/v1/users/user-1/role", headers=headers(),
                      json={"role": "admin"}).status_code == 200
    assert client.delete("/v1/users/user-1/role/admin", headers=headers()).status_code == 200
    audit = client.get("/v1/audit", headers=headers())
    assert {row["action"] for row in audit.json()["items"]} == {
        "user.status", "user.role.assign", "user.role.remove"
    }


def test_model_registry_and_internal_selection(client):
    saved = client.put("/v1/models/product", headers=headers(), json={
        "provider": "openai-compatible", "model_name": "gpt-4.1-mini",
        "input_cost_usd_per_million": 0.4, "output_cost_usd_per_million": 1.6,
        "enabled": True,
    })
    assert saved.status_code == 200
    assert saved.json()["model"]["model_name"] == "gpt-4.1-mini"
    selected = client.get("/internal/models/product",
        headers={"X-Appam-Internal-Token": "test-internal-token-32-characters"})
    assert selected.json()["model_name"] == "gpt-4.1-mini"
    assert client.get("/internal/models/product").status_code == 401
    assert client.put("/v1/models/not-a-role", headers=headers(),
        json={"model_name": "gpt", "enabled": True}).status_code == 404


def test_usage_is_idempotent_and_cost_is_calculated(client):
    client.put("/v1/models/product", headers=headers(), json={
        "model_name": "usage-model", "input_cost_usd_per_million": 2,
        "output_cost_usd_per_million": 8, "enabled": True,
    })
    event = {
        "event_id": "plan-phase-product-0001", "user_id": "user-1",
        "project_id": "project-1", "plan_id": "plan-1", "role": "product",
        "model_name": "usage-model", "prompt_tokens": 1000,
        "completion_tokens": 500, "total_tokens": 1500, "usage_source": "provider",
    }
    internal = {"X-Appam-Internal-Token": "test-internal-token-32-characters"}
    first = client.post("/internal/usage", headers=internal, json=event)
    duplicate = client.post("/internal/usage", headers=internal, json=event)
    assert first.status_code == duplicate.status_code == 202
    assert first.json()["duplicate"] is False and duplicate.json()["duplicate"] is True
    usage = client.get("/v1/usage", headers=headers())
    assert usage.json()["totals"]["calls"] == 1
    assert usage.json()["totals"]["total_tokens"] == 1500
    assert usage.json()["totals"]["cost_microusd"] == 6000
    event["total_tokens"] = 1400
    assert client.post("/internal/usage", headers=internal, json=event).status_code == 422


def test_pricing_is_forwarded_and_validated(client):
    assert client.get("/v1/pricing", headers=headers()).status_code == 200
    changed = client.put("/v1/pricing/pro-monthly", headers=headers(), json={
        "name": "Pro ماهانه", "amount_rial": 8990000,
        "duration_days": 30, "is_active": True,
    })
    assert changed.status_code == 200
    assert client.put("/v1/pricing/pro-monthly", headers=headers(), json={
        "name": "Pro", "amount_rial": -1, "duration_days": 30,
        "is_active": True,
    }).status_code == 422


def test_overview_combines_services_and_usage(client):
    response = client.get("/v1/overview", headers=headers())
    assert response.status_code == 200
    assert response.json()["users"] == 1
    assert response.json()["projects"] == 0
    assert response.json()["plans"] == 1
