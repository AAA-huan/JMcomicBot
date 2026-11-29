"""配置页 option.yml 网页编辑接口与新配置项测试：只覆盖 HTTP 语义。

校验分支、环境覆盖标记与启动项落盘行为由
tests/test_service/test_option_file_service.py 与
tests/test_service/test_settings_service.py 覆盖。
"""

from pathlib import Path

from tests.test_web.support import create_client_for, csrf_headers, setup_and_login


def _make_client(db_manager):
    """构造测试客户端（option_file_service 已由 build_web_context 注入）。"""
    client, _context = create_client_for(db_manager)
    return client


def test_option_file_get_returns_empty_when_missing(db_manager) -> None:
    """文件不存在时 GET 返回空串。"""
    client = _make_client(db_manager)
    with client:
        setup_and_login(client)
        response = client.get("/api/v1/settings/option-file")
        assert response.status_code == 200
        assert response.json() == {"content": ""}


def test_option_file_put_creates_and_returns_content(db_manager) -> None:
    """PUT 保存合法 YAML 后返回内容，文件落盘。"""
    client = _make_client(db_manager)
    content = "download:\n  image:\n    suffix: .jpg\n"
    with client:
        setup_and_login(client)
        headers = csrf_headers(client)
        response = client.put(
            "/api/v1/settings/option-file",
            json={"content": content},
            headers=headers,
        )
        assert response.status_code == 200
        assert response.json()["updated"] is True
        assert response.json()["content"] == content

    # 文件应落在 build_web_context 构造的 download_root 下（与 option_file_service 路径一致）
    root = Path(db_manager.db_dir).parent
    option_path = root / "option.yml"
    assert option_path.exists()
    assert option_path.read_text(encoding="utf-8") == content


def test_option_file_put_rejects_invalid_content(db_manager) -> None:
    """非法 YAML 与顶层非字典均返回 400 OPTION_FILE_INVALID。"""
    client = _make_client(db_manager)
    with client:
        setup_and_login(client)
        headers = csrf_headers(client)
        non_dict = client.put(
            "/api/v1/settings/option-file",
            json={"content": "- a\n- b\n"},
            headers=headers,
        )
        invalid_yaml = client.put(
            "/api/v1/settings/option-file",
            json={"content": "not: {valid\n"},
            headers=headers,
        )

    assert non_dict.status_code == 400
    assert non_dict.json()["code"] == "OPTION_FILE_INVALID"
    assert "顶层必须是字典" in non_dict.json()["message"]
    assert invalid_yaml.status_code == 400
    assert invalid_yaml.json()["code"] == "OPTION_FILE_INVALID"


def test_option_file_get_requires_auth(db_manager) -> None:
    """未登录访问 option-file 返回 401。"""
    client = _make_client(db_manager)
    with client:
        response = client.get("/api/v1/settings/option-file")
        assert response.status_code == 401


def test_new_settings_listed_in_config_api(db_manager) -> None:
    """DB_ECHO 与 WEBUI_DEV_ORIGINS 应出现在配置列表。"""
    client = _make_client(db_manager)
    with client:
        setup_and_login(client)
        listing = client.get("/api/v1/settings")
        keys = {item["key"] for item in listing.json()["items"]}
        assert "DB_ECHO" in keys
        assert "WEBUI_DEV_ORIGINS" in keys


def test_webui_dev_origins_patch_roundtrip_and_invalid_mapping(db_manager) -> None:
    """WEBUI_DEV_ORIGINS 合法值返回 200，非法来源返回 400。"""
    client = _make_client(db_manager)
    with client:
        setup_and_login(client)
        headers = csrf_headers(client)

        empty = client.patch(
            "/api/v1/settings/WEBUI_DEV_ORIGINS",
            json={"value": ""},
            headers=headers,
        )
        valid = client.patch(
            "/api/v1/settings/WEBUI_DEV_ORIGINS",
            json={"value": "http://127.0.0.1:5173,https://localhost:5173"},
            headers=headers,
        )
        invalid = client.patch(
            "/api/v1/settings/WEBUI_DEV_ORIGINS",
            json={"value": "ftp://bad-origin,http://good:5173"},
            headers=headers,
        )

    assert empty.status_code == 200
    assert empty.json()["value"] == ""
    assert valid.status_code == 200
    assert invalid.status_code == 400
    assert invalid.json()["code"] == "SETTING_INVALID_VALUE"
    assert "ftp://bad-origin" in invalid.json()["message"]


def test_blacklist_delete_binding_patch_roundtrip(db_manager) -> None:
    """绑定开关可修改，响应携带 effect 与 restart_required 标记。"""
    client = _make_client(db_manager)
    with client:
        setup_and_login(client)

        headers = csrf_headers(client)
        updated = client.patch(
            "/api/v1/settings/BLACKLIST_DELETE_BINDING",
            json={"value": True},
            headers=headers,
        )
        refreshed = client.get("/api/v1/settings")
        item = next(
            item
            for item in refreshed.json()["items"]
            if item["key"] == "BLACKLIST_DELETE_BINDING"
        )
        invalid = client.patch(
            "/api/v1/settings/BLACKLIST_DELETE_BINDING",
            json={"value": "true"},
            headers=headers,
        )

    assert updated.status_code == 200
    assert updated.json()["value"] is True
    assert updated.json()["effect"] == "restart"
    assert updated.json()["restart_required"] is True
    assert item["value"] is True
    assert item["restart_required"] is True
    assert invalid.status_code == 400
    assert invalid.json()["code"] == "SETTING_INVALID_VALUE"
