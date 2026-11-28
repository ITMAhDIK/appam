import time
import uuid
from urllib.parse import quote

import jwt
import pytest
from fastapi.testclient import TestClient

import app as projects


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(projects, "DATABASE_PATH", str(tmp_path / "projects.sqlite3"))
    projects.init_db()
    with TestClient(projects.app) as test_client:
        yield test_client


def auth(user_id=None):
    claims = {
        "sub": user_id or str(uuid.uuid4()), "roles": ["user"],
        "iss": "appam-identity", "iat": int(time.time()),
        "exp": int(time.time()) + 300, "type": "access",
    }
    token = jwt.encode(claims, projects.JWT_SECRET, algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


def create(client, headers, name="Demo"):
    response = client.post("/v1/projects", headers=headers,
                           json={"name": name, "platform": "android-kotlin"})
    assert response.status_code == 201
    return response.json()["project"]["id"]


def test_health_and_auth_required(client):
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/v1/projects").status_code == 401
    assert client.post("/v1/projects", json={"name": "No auth"}).status_code == 401


def test_project_lifecycle_and_owner_isolation(client):
    owner, stranger = auth(), auth()
    project_id = create(client, owner)
    assert client.get("/v1/projects", headers=owner).json()["total"] == 1
    assert client.get(f"/v1/projects/{project_id}", headers=stranger).status_code == 404
    assert client.patch(f"/v1/projects/{project_id}", headers=stranger,
                        json={"name": "Hijacked"}).status_code == 404
    assert client.delete(f"/v1/projects/{project_id}", headers=stranger).status_code == 404
    updated = client.patch(f"/v1/projects/{project_id}", headers=owner,
                           json={"name": "Renamed", "description": "Updated"}).json()
    assert updated["project"]["name"] == "Renamed"
    assert client.delete(f"/v1/projects/{project_id}", headers=owner).status_code == 204
    assert client.get(f"/v1/projects/{project_id}", headers=owner).status_code == 404


def test_file_crud_and_automatic_versioning(client):
    headers = auth()
    project_id = create(client, headers)
    put = client.put(f"/v1/projects/{project_id}/files/app/src/Main.kt", headers=headers,
                     json={"content": "fun main() = println(1)", "content_type": "text/x-kotlin"})
    assert put.status_code == 200
    first_version = put.json()["version"]
    assert first_version["sequence"] == 2
    read = client.get(f"/v1/projects/{project_id}/files/app/src/Main.kt", headers=headers)
    assert read.json()["file"]["content"] == "fun main() = println(1)"
    listing = client.get(f"/v1/projects/{project_id}/files", headers=headers).json()
    assert listing["total"] == 1
    assert client.put(f"/v1/projects/{project_id}/files/app/src/Main.kt", headers=headers,
                      json={"content": "fun main() = println(2)"}).status_code == 200
    assert client.delete(f"/v1/projects/{project_id}/files/app/src/Main.kt",
                         headers=headers).status_code == 200
    assert client.get(f"/v1/projects/{project_id}/files/app/src/Main.kt",
                      headers=headers).status_code == 404
    versions = client.get(f"/v1/projects/{project_id}/versions", headers=headers).json()
    assert versions["total"] == 4


def test_version_snapshot_and_restore(client):
    headers = auth()
    project_id = create(client, headers)
    path = f"/v1/projects/{project_id}/files/src/Main.kt"
    client.put(path, headers=headers, json={"content": "version one"})
    version_one = client.get(f"/v1/projects/{project_id}/versions", headers=headers).json()["items"][0]
    client.put(path, headers=headers, json={"content": "version two"})
    version_detail = client.get(
        f"/v1/projects/{project_id}/versions/{version_one['id']}", headers=headers
    )
    assert version_detail.json()["version"]["files"]["src/Main.kt"]["content"] == "version one"
    restored = client.post(
        f"/v1/projects/{project_id}/versions/{version_one['id']}/restore", headers=headers
    )
    assert restored.status_code == 200
    assert client.get(path, headers=headers).json()["file"]["content"] == "version one"
    assert restored.json()["version"]["sequence"] == 4


def test_versions_are_project_scoped(client):
    headers = auth()
    project_a, project_b = create(client, headers, "A"), create(client, headers, "B")
    version_a = client.get(f"/v1/projects/{project_a}/versions", headers=headers).json()["items"][0]
    assert client.get(
        f"/v1/projects/{project_b}/versions/{version_a['id']}", headers=headers
    ).status_code == 404


@pytest.mark.parametrize("bad_path", ["../secret", "/etc/passwd", "a//b", "a/./b", "a\\b"])
def test_rejects_unsafe_paths(client, bad_path):
    headers = auth()
    project_id = create(client, headers)
    encoded_path = quote(bad_path, safe="").replace(".", "%2E")
    response = client.put(f"/v1/projects/{project_id}/files/{encoded_path}", headers=headers,
                          json={"content": "x"})
    assert response.status_code == 400


def test_invalid_token_and_wrong_token_type(client):
    bad = {"Authorization": "Bearer not-a-jwt"}
    assert client.get("/v1/projects", headers=bad).status_code == 401
    claims = {"sub": str(uuid.uuid4()), "iss": "appam-identity",
              "iat": int(time.time()), "exp": int(time.time()) + 300, "type": "refresh"}
    token = jwt.encode(claims, projects.JWT_SECRET, algorithm="HS256")
    assert client.get("/v1/projects", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_validation_and_pagination(client):
    headers = auth()
    assert client.post("/v1/projects", headers=headers, json={"name": ""}).status_code == 422
    assert client.post("/v1/projects", headers=headers,
                       json={"name": "Bad platform", "platform": "ios"}).status_code == 422
    for i in range(3):
        create(client, headers, f"Project {i}")
    page = client.get("/v1/projects?limit=2&offset=1", headers=headers).json()
    assert page["total"] == 3 and len(page["items"]) == 2
    assert client.get("/v1/projects?limit=101", headers=headers).status_code == 422


def test_checkpoint(client):
    headers = auth()
    project_id = create(client, headers)
    response = client.post(f"/v1/projects/{project_id}/versions", headers=headers,
                           json={"message": "Before refactor"})
    assert response.status_code == 201
    assert response.json()["version"]["sequence"] == 2


def test_workspace_batch_does_not_partially_apply_invalid_payload(client):
    headers = auth()
    project_id = create(client, headers)
    payload = {"batch_id": "invalid-batch", "files": [
        {"path": "valid.txt", "content": "valid"},
        {"path": "../escape.txt", "content": "invalid"},
    ]}
    response = client.put(f"/v1/projects/{project_id}/workspace/batch",
                          headers=headers, json=payload)
    assert response.status_code == 400
    assert client.get(f"/v1/projects/{project_id}/files", headers=headers).json()["total"] == 0
    assert client.get(f"/v1/projects/{project_id}/versions", headers=headers).json()["total"] == 1


def test_workspace_batch_rejects_reused_key_with_different_message(client):
    headers = auth()
    project_id = create(client, headers)
    first = {"batch_id": "same-key", "message": "first", "files": [
        {"path": "Main.kt", "content": "class Main"}
    ]}
    assert client.put(f"/v1/projects/{project_id}/workspace/batch",
                      headers=headers, json=first).status_code == 200
    changed = {**first, "message": "second"}
    assert client.put(f"/v1/projects/{project_id}/workspace/batch",
                      headers=headers, json=changed).status_code == 409


def test_workspace_batch_uses_compare_and_swap_and_keeps_retries_idempotent(client):
    headers = auth()
    project_id = create(client, headers)
    initial = client.get(f"/v1/projects/{project_id}/versions", headers=headers).json()["items"][0]["id"]
    first = {
        "batch_id": "cas-first",
        "message": "AI edit",
        "expected_version_id": initial,
        "files": [{"path": "Main.kt", "content": "class Main"}],
    }
    applied = client.put(f"/v1/projects/{project_id}/workspace/batch",
                         headers=headers, json=first)
    assert applied.status_code == 200
    # Retrying the exact same batch remains idempotent even though its base version is now old.
    replay = client.put(f"/v1/projects/{project_id}/workspace/batch",
                        headers=headers, json=first)
    assert replay.status_code == 200
    assert replay.json() == applied.json()

    stale = {
        "batch_id": "cas-stale",
        "message": "stale AI edit",
        "expected_version_id": initial,
        "files": [{"path": "Settings.kt", "content": "class Settings"}],
    }
    rejected = client.put(f"/v1/projects/{project_id}/workspace/batch",
                          headers=headers, json=stale)
    assert rejected.status_code == 409
    assert client.get(f"/v1/projects/{project_id}/files/Main.kt",
                      headers=headers).json()["file"]["content"] == "class Main"
    assert client.get(f"/v1/projects/{project_id}/files/Settings.kt",
                      headers=headers).status_code == 404
    assert client.get(f"/v1/projects/{project_id}/versions",
                      headers=headers).json()["total"] == 2



def test_admin_project_inventory_requires_internal_token_and_is_paginated(client, monkeypatch):
    monkeypatch.setattr(projects, "ADMIN_INTERNAL_TOKEN", "admin-projects-internal-token")
    owner = auth()
    project_a = create(client, owner, "Admin inventory A")
    project_b = create(client, owner, "Admin inventory B")
    path = f"/internal/admin/projects?limit=1&offset=0"
    assert client.get(path).status_code == 401
    assert client.get(path, headers={
        "X-Appam-Internal-Token": "wrong-token"
    }).status_code == 401
    result = client.get(path, headers={
        "X-Appam-Internal-Token": "admin-projects-internal-token"
    })
    assert result.status_code == 200
    assert result.json()["total"] == 2
    assert len(result.json()["items"]) == 1
    assert result.json()["items"][0]["id"] in {project_a, project_b}
