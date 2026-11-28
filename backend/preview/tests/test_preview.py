import importlib.util
import asyncio
import json
import time
from pathlib import Path

import httpx
import jwt
import pytest
from fastapi import Request
from fastapi.testclient import TestClient

import app as preview_app

SECRET = "preview-engine-tests-secret-with-more-than-32-characters"


def token(user_id="owner-1"):
    raw = jwt.encode({
        "sub": user_id, "iss": "appam-identity", "iat": 1700000000,
        "exp": 1900000000, "type": "access", "roles": ["user"],
    }, SECRET, algorithm="HS256")
    return {"Authorization": f"Bearer {raw}"}


def files(title="My App"):
    return {
        "appam.preview.json": {"content": json.dumps({
            "schema_version": 1,
            "app": {"name": title, "theme": "light", "primary_color": "#1255aa"},
            "screens": [
                {"id": "home", "title": "Home", "components": [
                    {"type": "heading", "text": "Welcome"},
                    {"type": "text", "text": "Your dashboard"},
                    {"type": "button", "text": "Open settings", "target": "settings"},
                ]},
                {"id": "settings", "title": "Settings", "components": [
                    {"type": "input", "label": "Name", "placeholder": "Your name"},
                    {"type": "list", "items": ["Profile", "Privacy"]},
                    {"type": "button", "text": "Back", "target": "home"},
                ]},
            ],
        })},
        "app/src/main/java/MainActivity.kt": {"content": "class MainActivity"},
    }


class FakeProjects:
    def __init__(self):
        self.versions = {"v1": {"id": "v1", "project_id": "project-1", "files": files()}}
        self.latest = "v1"

    async def get(self, path, headers):
        class Response:
            def __init__(self, status, payload):
                self.status_code, self.payload = status, payload
            def json(self):
                return self.payload

        if headers.get("Authorization") != token()["Authorization"]:
            return Response(404, {})
        if path == "/v1/projects/project-1":
            return Response(200, {
                "project": {"id": "project-1", "name": "My App"},
                "latest_version": {"id": self.latest},
            })
        prefix = "/v1/projects/project-1/versions/"
        if path.startswith(prefix):
            version_id = path[len(prefix):]
            item = self.versions.get(version_id)
            return Response(200, {"version": item}) if item else Response(404, {})
        return Response(404, {})


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(preview_app, "DATABASE_PATH", str(tmp_path / "preview.sqlite3"))
    monkeypatch.setattr(preview_app, "JWT_SECRET", SECRET)
    fake = FakeProjects()

    async def override_projects():
        yield fake

    preview_app.app.dependency_overrides[preview_app.get_projects_client] = override_projects
    preview_app.init_db()
    with TestClient(preview_app.app) as test_client:
        yield test_client, fake
    preview_app.app.dependency_overrides.clear()


def create_session(client, headers=None, **payload):
    return client.post("/v1/previews", headers=headers or token(), json={
        "project_id": "project-1", **payload
    })


def test_preview_requires_authentication(client):
    c, _ = client
    assert c.post("/v1/previews", json={"project_id": "project-1"}).status_code == 401
    assert c.get("/v1/previews").status_code == 401


def test_creates_owner_scoped_preview_from_latest_workspace_version(client):
    c, _ = client
    response = create_session(c)
    assert response.status_code == 201
    view = response.json()["session"]
    assert view["project_version_id"] == "v1"
    assert view["screen_count"] == 2
    assert view["preview_mode"] == "design"
    assert "No Android Emulator runtime is deployed" in view["runtime_note"]
    assert c.get(f"/v1/previews/{view['id']}", headers=token()).status_code == 200
    assert c.get(f"/v1/previews/{view['id']}", headers=token("stranger")).status_code == 404


def test_document_is_safe_escaped_and_has_restrictive_security_headers(client):
    c, fake = client
    fake.versions["xss"] = {
        "id": "xss", "project_id": "project-1",
        "files": files('<img src=x onerror="alert(1)">'),
    }
    session = create_session(c, project_version_id="xss").json()["session"]
    response = c.get(session["document_url"], headers=token())
    assert response.status_code == 200
    assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in response.text
    assert "<script" not in response.text
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert 'content="default-src \'none\'; style-src \'unsafe-inline\'; img-src data:; font-src \'none\'; connect-src \'none\'; script-src \'none\'; object-src \'none\'; base-uri \'none\'; form-action \'none\'"' in response.text
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert c.get(session["document_url"], headers=token("another-user")).status_code == 404


def test_new_workspace_version_refreshes_preview_revision(client):
    c, fake = client
    session = create_session(c).json()["session"]
    fake.versions["v2"] = {"id": "v2", "project_id": "project-1", "files": files("Updated App")}
    fake.latest = "v2"
    refreshed = c.post(f"/v1/previews/{session['id']}/refresh", headers=token())
    assert refreshed.status_code == 200
    assert refreshed.json()["changed"] is True
    assert refreshed.json()["session"]["revision"] == 2
    assert refreshed.json()["session"]["project_version_id"] == "v2"
    unchanged = c.post(f"/v1/previews/{session['id']}/refresh", headers=token())
    assert unchanged.status_code == 200 and unchanged.json()["changed"] is False


def test_older_workspace_without_preview_manifest_gets_explicit_placeholder(client):
    c, fake = client
    fake.versions["v2"] = {
        "id": "v2", "project_id": "project-1",
        "files": {"app/src/main/java/MainActivity.kt": {"content": "class MainActivity"}},
    }
    fake.latest = "v2"
    session = create_session(c).json()["session"]
    html_response = c.get(session["document_url"], headers=token())
    assert html_response.status_code == 200
    assert "Add appam.preview.json" in html_response.text
    assert "does not execute the Android APK" in html_response.text


def test_malformed_manifest_is_rejected_and_does_not_create_session(client):
    c, fake = client
    fake.versions["broken"] = {
        "id": "broken", "project_id": "project-1",
        "files": {"appam.preview.json": {"content": "{not-json"}},
    }
    response = create_session(c, project_version_id="broken")
    assert response.status_code == 422
    assert c.get("/v1/previews", headers=token()).json()["items"] == []


def test_session_can_be_closed_and_cannot_be_reused(client):
    c, _ = client
    session = create_session(c).json()["session"]
    closed = c.delete(f"/v1/previews/{session['id']}", headers=token())
    assert closed.status_code == 200 and closed.json()["status"] == "closed"
    assert c.get(f"/v1/previews/{session['id']}", headers=token()).status_code == 410


def test_active_session_quota_is_enforced(client, monkeypatch):
    c, _ = client
    monkeypatch.setattr(preview_app, "MAX_ACTIVE_SESSIONS_PER_USER", 1)
    assert create_session(c).status_code == 201
    assert create_session(c).status_code == 429
    assert create_session(c, headers=token("other-user")).status_code == 404


def test_requested_old_version_is_honored(client):
    c, fake = client
    fake.versions["v0"] = {
        "id": "v0", "project_id": "project-1", "files": files("Previous"),
    }
    session = create_session(c, project_version_id="v0").json()["session"]
    assert session["project_version_id"] == "v0"
    response = c.get(session["document_url"], headers=token())
    assert "Previous" in response.text


def test_device_layout_override_is_validated(client):
    c, _ = client
    session = create_session(c).json()["session"]
    tablet = c.get(f"{session['document_url']}?device=tablet", headers=token())
    invalid = c.get(f"{session['document_url']}?device=watch", headers=token())
    assert tablet.status_code == 200
    assert "900px" in tablet.text
    assert invalid.status_code == 422


def test_real_projects_service_snapshot_and_live_refresh(tmp_path, monkeypatch):
    project_app_path = Path(__file__).resolve().parents[2] / "projects" / "app.py"
    spec = importlib.util.spec_from_file_location("appam_projects_service", project_app_path)
    projects_service = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(projects_service)
    monkeypatch.setattr(projects_service, "DATABASE_PATH", str(tmp_path / "projects.sqlite3"))
    monkeypatch.setattr(projects_service, "JWT_SECRET", SECRET)
    monkeypatch.setattr(preview_app, "DATABASE_PATH", str(tmp_path / "preview-integration.sqlite3"))
    monkeypatch.setattr(preview_app, "JWT_SECRET", SECRET)
    projects_service.init_db()

    async def real_projects_client():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=projects_service.app),
            base_url="http://projects.test",
        ) as api_client:
            yield api_client

    preview_app.app.dependency_overrides[preview_app.get_projects_client] = real_projects_client
    preview_app.init_db()
    try:
        with TestClient(projects_service.app) as projects_client:
            created = projects_client.post("/v1/projects", headers=token(), json={"name": "Integration Demo"})
            assert created.status_code == 201
            project_id = created.json()["project"]["id"]
            manifest = files()["appam.preview.json"]["content"]
            written = projects_client.put(
                f"/v1/projects/{project_id}/files/appam.preview.json",
                headers=token(),
                json={"content": manifest, "content_type": "application/json"},
            )
            assert written.status_code == 200

            with TestClient(preview_app.app) as preview_client:
                response = preview_client.post(
                    "/v1/previews", headers=token(),
                    json={"project_id": project_id, "device": "phone"},
                )
                assert response.status_code == 201
                session = response.json()["session"]
                first_document = preview_client.get(session["document_url"], headers=token())
                assert first_document.status_code == 200
                assert "Your dashboard" in first_document.text

                changed_manifest = files("Live update").get("appam.preview.json")["content"]
                projects_client.put(
                    f"/v1/projects/{project_id}/files/appam.preview.json",
                    headers=token(),
                    json={"content": changed_manifest, "content_type": "application/json"},
                )
                refreshed = preview_client.post(
                    f"/v1/previews/{session['id']}/refresh", headers=token(),
                )
                assert refreshed.status_code == 200
                assert refreshed.json()["changed"] is True
                latest_document = preview_client.get(session["document_url"], headers=token())
                assert "Live update" in latest_document.text
    finally:
        preview_app.app.dependency_overrides.clear()


def test_sse_stream_emits_workspace_version_update(client, monkeypatch):
    c, fake = client
    session = create_session(c).json()["session"]
    fake.versions["v2"] = {"id": "v2", "project_id": "project-1", "files": files("Live update")}
    fake.latest = "v2"
    monkeypatch.setattr(preview_app, "POLL_INTERVAL_SECONDS", 0)

    class DisconnectAfterOneUpdate:
        calls = 0
        async def is_disconnected(self):
            self.calls += 1
            return self.calls > 1

    async def collect_events():
        request = DisconnectAfterOneUpdate()
        response = await preview_app.preview_events(
            session["id"],
            request,
            authorization=token()["Authorization"],
            user={"id": "owner-1"},
            projects=fake,
        )
        chunks = []
        async for chunk in response.body_iterator:
            chunks.append(chunk.decode() if isinstance(chunk, bytes) else chunk)
        return "".join(chunks)

    events = asyncio.run(collect_events())
    assert "event: ready" in events
    assert "event: update" in events
    assert '"project_version_id": "v2"' in events


def test_runtime_capabilities_never_claim_android_execution_without_a_controller(client):
    c, _ = client
    response = c.get("/v1/runtime/capabilities")
    assert response.status_code == 200
    body = response.json()
    assert body["design_preview"] is True
    assert body["android_emulator"] is False
    assert body["apk_execution"] is False
    assert body["screen_stream"] is False
    assert body["touch_input"] is False
    assert body["status"] == "design_only"


def test_preview_session_exposes_machine_readable_design_only_capabilities(client):
    c, _ = client
    response = create_session(c)
    assert response.status_code == 201
    session = response.json()["session"]
    assert session["preview_mode"] == "design"
    assert session["runtime_capabilities"] == {
        "design_preview": True,
        "android_emulator": False,
        "apk_execution": False,
        "screen_stream": False,
        "touch_input": False,
    }
    assert "no android emulator runtime is deployed" in session["runtime_note"].lower()
