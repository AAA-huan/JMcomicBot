"""章节检查更新与同步更新 API 集成测试。"""

from dataclasses import replace
from pathlib import Path
from typing import Any, List, Tuple

from starlette.testclient import TestClient

from src.service.manga_update_service import MangaUpdateError
from tests.test_web.support import (
    build_web_context,
    create_test_client,
    csrf_headers,
    setup_and_login,
)


class _FakeAlbum:
    """供远程快照构造的本子替身。"""

    def __init__(self, episodes: List[Tuple[str, str, str]]) -> None:
        self.episode_list = episodes
        self.name = "远程漫画"
        self.authors: List[str] = ["作者"]
        self.tags: List[str] = ["标签"]
        self.description = "简介"
        self.page_count = 0
        self.pub_date = ""
        self.update_date = ""
        self.works: List[str] = []
        self.actors: List[str] = []


class _StubUpdateService:
    """替换 WebDependencies 中 manga_update_service 的可控替身。"""

    def __init__(
        self,
        episodes: List[Tuple[str, str, str]],
        fail_ids: set | None = None,
    ) -> None:
        self.episodes = episodes
        self.fail_ids = fail_ids or set()
        self.batch_calls: List[Any] = []
        self.sync_calls: List[str] = []

    def check_update(
        self, manga_id: str, context=None, write_audit: bool = True
    ) -> dict:
        del context, write_audit
        if manga_id in self.fail_ids:
            raise MangaUpdateError("JM_ALBUM_NOT_FOUND", "漫画不存在或已下架", 409)
        missing = [
            {"photo_id": photo_id, "index": index, "title": title}
            for photo_id, index, title in self.episodes
        ]
        return {
            "manga_id": manga_id,
            "title": f"漫画{manga_id}",
            "remote_chapters": [
                {**chapter, "downloaded": False} for chapter in missing
            ],
            "missing_chapters": missing,
            "local_count": 0,
            "remote_count": len(self.episodes),
            "cannot_compare": False,
        }

    def request_sync_update(self, manga_id: str, context=None) -> dict:
        del context
        self.sync_calls.append(manga_id)
        return {"task_id": "task-sync-1", "status": "queued"}

    def start_batch_check(self, manga_ids, context=None):
        del context
        self.batch_calls.append(manga_ids)
        return type("Task", (), {"id": "task-batch-1", "status": "queued"})()

    def batch_sync_updates(self, manga_ids, context=None) -> list:
        del context
        return [
            {
                "manga_id": manga_id,
                "task_id": "task-sync-1",
                "status": "queued",
                "error": None,
            }
            for manga_id in manga_ids
        ]


EPISODES = [("111", "1", "第一章"), ("222", "2", "第二章")]


def _make_client_with_stub(db_manager, service: _StubUpdateService):
    """构造注入检查更新替身的测试客户端，返回 (client, 上下文)。"""
    root = Path(db_manager.db_dir).parent
    context = build_web_context(db_manager, root)
    dependencies = replace(context.dependencies, manga_update_service=service)
    return create_test_client(dependencies), context


def _post(client: TestClient, path: str, json: Any = None) -> Any:
    return client.post(path, json=json, headers=csrf_headers(client))


def test_check_update_returns_missing_list(db_manager) -> None:
    """检查更新接口应返回远程/本地章数与缺失清单。"""
    stub = _StubUpdateService(EPISODES)
    client, _context = _make_client_with_stub(db_manager, stub)
    with client:
        setup_and_login(client)
        response = _post(client, "/api/v1/mangas/100/check-update")

    assert response.status_code == 200
    payload = response.json()
    assert payload["remote_count"] == 2
    assert payload["local_count"] == 0
    assert payload["cannot_compare"] is False
    assert [chapter["photo_id"] for chapter in payload["missing_chapters"]] == [
        "111",
        "222",
    ]


def test_check_update_offline_manga_returns_409(db_manager) -> None:
    """漫画已下架时返回 409 JM_ALBUM_NOT_FOUND。"""
    stub = _StubUpdateService(EPISODES, fail_ids={"100"})
    client, _context = _make_client_with_stub(db_manager, stub)
    with client:
        setup_and_login(client)
        response = _post(client, "/api/v1/mangas/100/check-update")

    assert response.status_code == 409
    assert response.json()["code"] == "JM_ALBUM_NOT_FOUND"


def test_sync_update_returns_task(db_manager) -> None:
    """同步更新接口应返回任务 ID 与状态。"""
    stub = _StubUpdateService(EPISODES)
    client, _context = _make_client_with_stub(db_manager, stub)
    with client:
        setup_and_login(client)
        response = _post(client, "/api/v1/mangas/100/sync-update")

    assert response.status_code == 200
    assert response.json() == {"task_id": "task-sync-1", "status": "queued"}
    assert stub.sync_calls == ["100"]


def test_batch_check_update_creates_task(db_manager) -> None:
    """批量检查更新接口应创建后台任务并返回任务 ID。"""
    stub = _StubUpdateService(EPISODES)
    client, _context = _make_client_with_stub(db_manager, stub)
    with client:
        setup_and_login(client)
        response = _post(
            client,
            "/api/v1/mangas/check-updates",
            {"manga_ids": ["100", "200"]},
        )

    assert response.status_code == 202
    assert response.json() == {"task_id": "task-batch-1", "status": "queued"}
    assert stub.batch_calls == [["100", "200"]]


def test_batch_check_update_without_ids_checks_all(db_manager) -> None:
    """批量检查更新不传 manga_ids 时表示全库。"""
    stub = _StubUpdateService(EPISODES)
    client, _context = _make_client_with_stub(db_manager, stub)
    with client:
        setup_and_login(client)
        response = _post(client, "/api/v1/mangas/check-updates")

    assert response.status_code == 202
    assert stub.batch_calls == [None]


def test_batch_sync_updates_returns_items(db_manager) -> None:
    """批量同步更新接口应逐本返回任务状态。"""
    stub = _StubUpdateService(EPISODES)
    client, _context = _make_client_with_stub(db_manager, stub)
    with client:
        setup_and_login(client)
        response = _post(
            client,
            "/api/v1/mangas/sync-updates",
            {"manga_ids": ["100", "200"]},
        )

    assert response.status_code == 200
    items = response.json()["items"]
    assert [item["manga_id"] for item in items] == ["100", "200"]
    assert all(item["status"] == "queued" for item in items)
