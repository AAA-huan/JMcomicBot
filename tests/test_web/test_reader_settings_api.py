"""阅读器设置 Web API 测试：只覆盖 HTTP 语义。

默认值、部分更新、校验拒绝与审计行为由
tests/test_service/test_reading_setting_service.py 覆盖。
"""

from pathlib import Path

from starlette.testclient import TestClient

from src.database.database import DatabaseManager
from src.database.repositories import ReadingSettingRepository
from tests.test_web.support import (
    build_web_context,
    create_test_client,
    csrf_headers,
    setup_and_login,
)


def _make_client(db_manager: DatabaseManager) -> TestClient:
    """构造阅读设置接口测试客户端。"""
    root = Path(db_manager.db_dir).parent
    context = build_web_context(db_manager, root)
    return create_test_client(context.dependencies)


def test_reader_settings_require_login_and_csrf(db_manager) -> None:
    """读写接口必须经过登录；写接口必须携带 CSRF。"""
    client = _make_client(db_manager)
    with client:
        assert client.get("/api/v1/reader/settings").status_code == 401
        assert client.put("/api/v1/reader/settings", json={}).status_code == 403
        client.cookies.set("jmbot_csrf", "csrf-token")
        response = client.put(
            "/api/v1/reader/settings",
            json={},
            headers={"X-CSRF-Token": "csrf-token"},
        )
        assert response.status_code == 401
        assert response.json()["code"] == "AUTH_REQUIRED"


def test_reader_settings_roundtrip_and_persistence(db_manager) -> None:
    """GET 返回默认值且不落库；PUT 部分更新后读取保持一致。"""
    client = _make_client(db_manager)
    with client:
        setup_and_login(client)
        headers = csrf_headers(client)

        initial = client.get("/api/v1/reader/settings")
        assert initial.status_code == 200
        assert initial.json()["reading_mode"] == "normal"
        assert initial.json()["updated_at"] is not None
        assert ReadingSettingRepository(db_manager).get(1) is None

        saved = client.put(
            "/api/v1/reader/settings",
            json={"reading_mode": "manga", "prefetch_pages": 5},
            headers=headers,
        )
        assert saved.status_code == 200
        assert saved.json()["reading_mode"] == "manga"
        assert saved.json()["prefetch_pages"] == 5

        reloaded = client.get("/api/v1/reader/settings")
        assert reloaded.status_code == 200
        assert reloaded.json()["reading_mode"] == "manga"
        assert reloaded.json()["prefetch_pages"] == 5

    stored = ReadingSettingRepository(db_manager).get(1)
    assert stored is not None
    assert stored.reading_mode == "manga"


def test_reader_settings_invalid_value_maps_to_400(db_manager) -> None:
    """非法值返回稳定的 400 错误码（具体校验规则由服务层覆盖）。"""
    client = _make_client(db_manager)
    with client:
        setup_and_login(client)
        headers = csrf_headers(client)
        invalid_mode = client.put(
            "/api/v1/reader/settings",
            json={"reading_mode": "single"},
            headers=headers,
        )

    assert invalid_mode.status_code == 400
    assert invalid_mode.json()["code"] == "READER_SETTING_INVALID"
