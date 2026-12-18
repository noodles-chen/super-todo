from datetime import timedelta

from app.models import utc_now


def create_task(client, title="准备发布", **overrides):
    payload = {
        "title": title,
        "body": "验证正文搜索",
        "status": "todo",
        "start_at": None,
        "due_at": None,
        "all_day": False,
        "reminder_at": None,
        **overrides,
    }
    response = client.post("/api/v1/tasks", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def test_task_lifecycle_and_filters(client):
    first = create_task(client, "准备发布")
    second = create_task(client, "整理资料")
    response = client.get("/api/v1/tasks", params={"status": "todo", "sort_by": "manual"})
    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [first["id"], second["id"]]

    response = client.post(f"/api/v1/tasks/{first['id']}/complete")
    assert response.json()["status"] == "completed"
    assert response.json()["completed_at"]

    active = client.get("/api/v1/tasks", params={"status": "todo"}).json()
    assert active["total"] == 1
    restored = client.post(f"/api/v1/tasks/{first['id']}/restore").json()
    assert restored["status"] == "todo"
    assert restored["completed_at"] is None


def test_schedule_validation_and_snooze(client):
    now = utc_now()
    response = client.post(
        "/api/v1/tasks",
        json={
            "title": "错误时间",
            "start_at": (now + timedelta(hours=2)).isoformat() + "Z",
            "due_at": (now + timedelta(hours=1)).isoformat() + "Z",
        },
    )
    assert response.status_code == 422

    task = create_task(client, "需要提醒")
    response = client.post(f"/api/v1/tasks/{task['id']}/snooze", json={"minutes": 10})
    assert response.status_code == 200
    assert response.json()["reminder_at"]


def test_full_text_search_title_and_body(client):
    create_task(client, "Demo 发布清单", body="检查数据库迁移")
    create_task(client, "写周报", body="整理本周完成事项")
    create_task(client, "E2E 任务 10001", body="自动验收")

    title_result = client.get("/api/v1/tasks", params={"q": "Demo"}).json()
    assert title_result["total"] == 1
    assert title_result["items"][0]["title"] == "Demo 发布清单"

    body_result = client.get("/api/v1/tasks", params={"q": "数据库"}).json()
    assert body_result["total"] == 1
    assert body_result["items"][0]["title"] == "Demo 发布清单"

    phrase_result = client.get(
        "/api/v1/tasks", params={"q": "E2E 任务 10001"}
    ).json()
    assert phrase_result["total"] == 1
