def ingest_token(client):
    return client.get("/api/v1/settings/ingest-token").json()["token"]


def test_ingest_requires_token_and_is_idempotent(client):
    payload = {
        "source": "codex",
        "external_id": "thread-42",
        "title": "从 Codex 创建",
        "body": "不要覆盖本地编辑",
    }
    assert client.post("/api/v1/ingest/tasks", json=payload).status_code == 401
    headers = {"Authorization": f"Bearer {ingest_token(client)}"}
    first = client.post("/api/v1/ingest/tasks", json=payload, headers=headers)
    assert first.status_code == 200
    assert first.json()["created"] is True
    task_id = first.json()["task"]["id"]
    client.patch(f"/api/v1/tasks/{task_id}", json={"title": "本地已编辑"})
    duplicate = client.post(
        "/api/v1/ingest/tasks",
        json={**payload, "title": "来源更新标题"},
        headers=headers,
    )
    assert duplicate.json()["created"] is False
    assert duplicate.json()["task"]["title"] == "本地已编辑"


def test_backup_restore_preserves_ingest_token(client):
    token = ingest_token(client)
    client.post("/api/v1/tasks", json={"title": "备份中的任务"})
    exported = client.get("/api/v1/backup/export")
    assert exported.status_code == 200
    payload = exported.json()
    assert payload["schema_version"] == 4
    assert "quadrants" not in payload
    assert "quadrant_id" not in payload["tasks"][0]
    assert "ingest_token" not in payload["settings"]
    assert "priority" not in payload["tasks"][0]
    task_id = payload["tasks"][0]["id"]

    client.delete(f"/api/v1/tasks/{task_id}")
    restored = client.post("/api/v1/backup/restore", json=payload)
    assert restored.status_code == 200, restored.text
    assert client.get("/api/v1/tasks").json()["total"] == 1
    assert "priority" not in client.get(f"/api/v1/tasks/{task_id}").json()
    assert ingest_token(client) == token
