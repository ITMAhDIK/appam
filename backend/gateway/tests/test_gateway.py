from types import SimpleNamespace
import time

import jwt
from fastapi.testclient import TestClient
import app as gateway


class FakeUpstreamResponse:
    status_code = 200
    headers = {"content-type": "application/json", "cache-control": "no-store"}

    async def aiter_raw(self):
        yield b'{"plans":[]}'
    async def aclose(self):
        return None


class FakeAsyncClient:
    requests = []
    def __init__(self, *args, **kwargs):
        pass
    def build_request(self, method, url, **kwargs):
        # Mirror the httpx.Request.headers interface while retaining kwargs
        # for assertions against request content and proxy options.
        forwarded_headers = kwargs.get("headers") or {}
        return SimpleNamespace(
            method=method,
            url=url,
            kwargs=kwargs,
            headers=forwarded_headers,
        )
    async def send(self, request, stream=True):
        self.requests.append(request)
        return FakeUpstreamResponse()
    async def aclose(self):
        pass


def test_billing_routes_are_allowlisted_and_authorization_is_forwarded(monkeypatch):
    monkeypatch.setattr(gateway.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.requests = []
    client = TestClient(gateway.app)
    signed_token = jwt.encode({
        "sub": "billing-owner-1",
        "iss": "appam-identity",
        "iat": int(time.time()) - 1,
        "exp": int(time.time()) + 600,
        "type": "access",
        "roles": ["user"],
    }, "identity-shared-secret-for-tests-only", algorithm="HS256")
    response = client.get("/api/billing/v1/plans", headers={"Authorization": "Bearer " + signed_token})
    assert response.status_code == 200
    assert response.json() == {"plans": []}
    request = FakeAsyncClient.requests[-1]
    assert request.url.endswith("/v1/plans")
    assert request.headers["authorization"] == "Bearer " + signed_token


def test_unapproved_billing_routes_and_methods_are_rejected():
    client = TestClient(gateway.app)
    assert client.get("/api/billing/v1/admin/refunds").status_code == 404
    assert client.delete("/api/billing/v1/wallet").status_code == 404
    assert client.get("/api/identity/v1/users").status_code == 404


def test_callback_route_is_get_only():
    client = TestClient(gateway.app)
    assert client.post("/api/billing/v1/payments/zarinpal/callback").status_code == 404
    assert gateway.route_allowed("billing", "v1/payments/zarinpal/callback", "GET") is True



def test_admin_routes_are_allowlisted_and_forward_authorization(monkeypatch):
    monkeypatch.setattr(gateway.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.requests = []
    client = TestClient(gateway.app)
    response = client.get("/api/admin/v1/overview",
                          headers={"Authorization": "Bearer admin-access-token"})
    assert response.status_code == 200
    request = FakeAsyncClient.requests[-1]
    assert request.url.endswith("/v1/overview")
    assert request.kwargs["headers"]["authorization"] == "Bearer admin-access-token"


def test_admin_write_routes_are_allowlisted_but_internal_api_is_not():
    assert gateway.route_allowed("admin", "v1/models/product", "PUT") is True
    assert gateway.route_allowed("admin", "v1/models/product/status", "PATCH") is True
    assert gateway.route_allowed("admin", "v1/users/u-123/status", "PATCH") is True
    assert gateway.route_allowed("admin", "v1/pricing/pro-monthly", "PUT") is True
    assert gateway.route_allowed("admin", "internal/models/product", "GET") is False
    assert gateway.route_allowed("admin", "v1/models/product/unknown", "DELETE") is False


def test_identity_auth_routes_are_allowlisted_and_forwarded(monkeypatch):
    monkeypatch.setattr(gateway.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.requests = []
    client = TestClient(gateway.app)
    response = client.post(
        "/api/identity/v1/auth/signup",
        headers={"Content-Type": "application/json"},
        json={"phone_or_email": "person@example.com", "password": "StrongPass123"},
    )
    assert response.status_code == 200
    request = FakeAsyncClient.requests[-1]
    assert request.url.endswith("/v1/auth/signup")
    assert request.method == "POST"
    assert gateway.route_allowed("identity", "v1/auth/verify", "POST") is True
    assert gateway.route_allowed("identity", "v1/auth/verification/resend", "POST") is True
    assert gateway.route_allowed("identity", "v1/auth/password-reset/request", "POST") is True
    assert gateway.route_allowed("identity", "v1/auth/password-reset/confirm", "POST") is True
    assert gateway.route_allowed("identity", "v1/auth/me", "GET") is True
    assert gateway.route_allowed("identity", "v1/users", "GET") is False
    assert gateway.route_allowed("identity", "v1/auth/login", "GET") is False


def test_project_create_route_is_allowlisted_but_internal_paths_are_not():
    assert gateway.route_allowed("projects", "v1/projects", "POST") is True
    assert gateway.route_allowed("projects", "v1/projects", "GET") is True
    assert gateway.route_allowed("projects", "v1/projects/project-123", "GET") is True
    assert gateway.route_allowed("projects", "internal/admin/projects", "GET") is False
    assert gateway.route_allowed("projects", "v1/projects/../users", "GET") is False


def test_orchestrator_plan_routes_are_allowlisted_but_internal_paths_are_not():
    assert gateway.route_allowed("orchestrator", "v1/plans", "POST") is True
    assert gateway.route_allowed("orchestrator", "v1/plans", "GET") is True
    assert gateway.route_allowed("orchestrator", "v1/plans/plan-123", "GET") is True
    assert gateway.route_allowed("orchestrator", "v1/plans/plan-123/approve", "POST") is True
    assert gateway.route_allowed("orchestrator", "v1/plans/plan-123/changes", "POST") is True
    assert gateway.route_allowed("orchestrator", "v1/plans/plan-123/approve", "GET") is False
    assert gateway.route_allowed("orchestrator", "internal/usage", "POST") is False


def test_android_build_routes_are_allowlisted_with_owner_scoped_methods():
    assert gateway.route_allowed("build", "health", "GET") is True
    assert gateway.ROUTES["build"].endswith("android-build.appam-builds.svc.cluster.local:8005")
    assert gateway.route_allowed("build", "v1/builds", "POST") is True
    assert gateway.route_allowed("build", "v1/builds", "GET") is True
    assert gateway.route_allowed("build", "v1/builds/build-123", "GET") is True
    assert gateway.route_allowed("build", "v1/builds/build-123/logs", "GET") is True
    assert gateway.route_allowed("build", "v1/builds/build-123/artifact", "GET") is True
    assert gateway.route_allowed("build", "v1/builds/build-123", "DELETE") is True
    assert gateway.route_allowed("build", "v1/builds/build-123/artifact", "DELETE") is False
    assert gateway.route_allowed("build", "internal/builds", "GET") is False


def test_orchestrator_studio_chat_route_is_allowlisted():
    assert gateway.route_allowed("orchestrator", "v1/projects/project_123/chat", "POST")
    assert not gateway.route_allowed("orchestrator", "v1/projects/project_123/chat", "GET")


def test_projects_workspace_routes_are_allowlisted_with_narrow_methods():
    project = "project-123"
    assert gateway.route_allowed("projects", f"v1/projects/{project}/versions/version-1", "GET")
    assert gateway.route_allowed("projects", f"v1/projects/{project}/versions/version-1/restore", "POST")
    assert gateway.route_allowed("projects", f"v1/projects/{project}/files/app/src/Main.kt", "GET")
    assert gateway.route_allowed("projects", f"v1/projects/{project}/files/app/src/Main.kt", "PUT")
    assert gateway.route_allowed("projects", f"v1/projects/{project}/files/app/src/Main.kt", "DELETE")
    assert gateway.route_allowed("projects", f"v1/projects/{project}/workspace/batch", "PUT")
    assert not gateway.route_allowed("projects", f"v1/projects/{project}/workspace/batch", "GET")
    assert not gateway.route_allowed("projects", f"v1/projects/{project}/versions/version-1", "DELETE")


def test_studio_conversation_routes_are_allowlisted_but_not_writable_messages():
    project = "project-123"
    conversation = "conversation-123"
    assert gateway.route_allowed("orchestrator", f"v1/projects/{project}/conversations", "GET")
    assert gateway.route_allowed("orchestrator", f"v1/projects/{project}/conversations", "POST")
    assert gateway.route_allowed("orchestrator", f"v1/projects/{project}/conversations/{conversation}/messages", "GET")
    assert not gateway.route_allowed("orchestrator", f"v1/projects/{project}/conversations/{conversation}/messages", "POST")


def test_preview_runtime_capabilities_are_read_only_and_allowlisted():
    assert gateway.route_allowed("preview", "v1/runtime/capabilities", "GET") is True
    assert gateway.route_allowed("preview", "v1/runtime/capabilities", "POST") is False
    assert gateway.route_allowed("preview", "v1/runtime/capabilities", "DELETE") is False


def test_android_runtime_routes_are_narrowly_allowlisted_for_http_and_websocket():
    assert gateway.route_allowed("runtime", "v1/runtime/capabilities", "GET") is True
    assert gateway.route_allowed("runtime", "v1/runtime/sessions", "POST") is True
    assert gateway.route_allowed("runtime", "v1/runtime/sessions/session-123", "GET") is True
    assert gateway.route_allowed("runtime", "v1/runtime/sessions/session-123", "DELETE") is True
    assert gateway.route_allowed("runtime", "v1/runtime/sessions/session-123/stream", "WEBSOCKET") is True
    assert gateway.route_allowed("runtime", "v1/runtime/sessions/session-123/stream", "GET") is False
    assert gateway.route_allowed("runtime", "v1/runtime/sessions/../other", "GET") is False
    assert gateway.route_allowed("runtime", "internal/debug", "GET") is False


def test_runtime_build_session_forwards_owner_scoped_build_request(monkeypatch):
    monkeypatch.setattr(gateway.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.requests = []
    client = TestClient(gateway.app)
    response = client.post(
        "/api/runtime/v1/runtime/sessions",
        json={"project_id": "project-123", "build_id": "build-123"},
        headers={"Authorization": "Bearer runtime-access-token"},
    )
    assert response.status_code == 200
    request = FakeAsyncClient.requests[-1]
    assert request.url.endswith("/v1/runtime/sessions")
    assert request.kwargs["headers"]["authorization"] == "Bearer runtime-access-token"
    assert request.kwargs["headers"]["content-type"] == "application/json"
    assert b'"build_id":"build-123"' in request.kwargs["content"]
