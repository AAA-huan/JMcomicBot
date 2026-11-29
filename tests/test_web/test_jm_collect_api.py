"""管理员收藏远程漫画 API 测试：只覆盖 HTTP 语义与路由接线。

业务规则（去重、已下载只补收藏、部分失败文案、本地状态计算）由
tests/test_service/test_jm_collect_service.py 覆盖，这里不重复断言。
"""

from src.database.repositories import FavoriteRepository
from tests.test_service.test_jm_collect_service import RecordingClient, make_detail
from tests.test_web.support import csrf_headers, create_client_for, setup_and_login


def _set_client(context, client: RecordingClient) -> None:
    context.dependencies.jm_collect_service.client_factory = lambda: client


def test_jm_collect_endpoint_requires_login_and_csrf(db_manager) -> None:
    """收藏接口未登录返回 401，已登录缺少 CSRF 头返回 403。"""
    client, _context = create_client_for(db_manager)

    with client:
        # 提供匹配的 CSRF 令牌，确保断言的是会话鉴权而不是中间件拦截
        client.cookies.set("jmbot_csrf", "not-logged-in")
        assert (
            client.post(
                "/api/v1/jm/albums/favorite",
                json={"album_ids": ["100"]},
                headers={"X-CSRF-Token": "not-logged-in"},
            ).status_code
            == 401
        )
        setup_and_login(client)
        assert (
            client.post(
                "/api/v1/jm/albums/favorite",
                json={"album_ids": ["100"]},
            ).status_code
            == 403
        )


def test_favorite_album_endpoint_returns_service_result(db_manager) -> None:
    """收藏接口透传服务结果，并真实写入管理员收藏记录。"""
    client, context = create_client_for(db_manager)
    _set_client(context, RecordingClient([make_detail()]))

    with client:
        setup_and_login(client)
        response = client.post(
            "/api/v1/jm/albums/favorite",
            json={"album_ids": ["100"]},
            headers=csrf_headers(client),
        )

    assert response.status_code == 200
    assert response.json() == {
        "collected_count": 1,
        "already_count": 0,
        "failed": [],
    }
    assert FavoriteRepository(db_manager).has_admin_favorite("100") is True


def test_favorite_album_endpoint_rejects_invalid_id(db_manager) -> None:
    """非法编号返回 400 中文错误码。"""
    client, context = create_client_for(db_manager)
    _set_client(context, RecordingClient([]))

    with client:
        setup_and_login(client)
        response = client.post(
            "/api/v1/jm/albums/favorite",
            json={"album_ids": ["abc"]},
            headers=csrf_headers(client),
        )

    assert response.status_code == 400
    assert response.json()["code"] == "JM_INVALID_ALBUM_ID"
