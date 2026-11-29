"""WebSocket 客户端测试：地址校验、连接幂等、手动重连与消息回调。"""

import json
import threading
import time
from typing import Any, cast

import pytest

from src.websocket import client as ws_client_module
from src.websocket.client import WebSocketClient, _validate_ws_url


class _FakeWebSocketApp:
    """捕获构造参数并记录调用的 WebSocketApp 替身。"""

    instances: list = []

    def __init__(
        self,
        url,
        on_open=None,
        on_message=None,
        on_error=None,
        on_close=None,
        header=None,
    ) -> None:
        self.url = url
        self.header = header
        self.on_open = on_open
        self.on_message = on_message
        self.on_error = on_error
        self.on_close = on_close
        self.sock: Any = None
        self.close_calls = 0
        self.run_kwargs: dict = {}
        _FakeWebSocketApp.instances.append(self)

    def run_forever(self, **kwargs) -> None:
        self.run_kwargs = kwargs

    def close(self) -> None:
        self.close_calls += 1


@pytest.fixture()
def fake_app_cls(monkeypatch):
    _FakeWebSocketApp.instances = []
    monkeypatch.setattr(ws_client_module.websocket, "WebSocketApp", _FakeWebSocketApp)
    return _FakeWebSocketApp


def test_validate_ws_url_accepts_standard_addresses() -> None:
    """标准 ws/wss 地址应通过校验。"""
    assert _validate_ws_url("ws://127.0.0.1:3001/qq") is None
    assert _validate_ws_url("wss://example.com/ws") is None


def test_validate_ws_url_rejects_invalid_addresses() -> None:
    """空地址、错误协议、缺主机名与占位符端口都应给出明确的中文错误说明。"""
    assert "未配置" in str(_validate_ws_url(""))
    assert "ws:// 或 wss://" in str(_validate_ws_url("http://localhost:8080/qq"))
    assert "缺少主机名" in str(_validate_ws_url("ws:///qq"))
    assert "端口不是合法数字" in str(_validate_ws_url("ws://localhost:port/qq"))


def test_connect_skips_invalid_url_without_background_thread() -> None:
    """地址非法时不创建连接线程、不抛异常，WebUI 等其它功能保持可用。"""
    client = WebSocketClient(
        {"NAPCAT_WS_URL": "ws://localhost:port/qq", "NAPCAT_TOKEN": ""}
    )

    client.connect()
    client.connect()

    assert client.run_thread is None
    assert client.is_connected() is False
    assert client.close() is True


def test_connect_creates_app_with_auth_header(fake_app_cls) -> None:
    """正常配置时构造 WebSocketApp 并携带 Bearer 认证头。"""
    client = WebSocketClient(
        {
            "NAPCAT_WS_URL": "ws://127.0.0.1:3001/qq",
            "NAPCAT_TOKEN": "secret-token",
        }
    )

    client.connect()

    assert len(fake_app_cls.instances) == 1
    app = fake_app_cls.instances[0]
    assert app.url == "ws://127.0.0.1:3001/qq"
    assert app.header == {"Authorization": "Bearer secret-token"}
    assert client.ws is app
    # 替身 run_forever 立即返回，此处只断言运行线程已被创建
    assert client.run_thread is not None
    # run_forever 必须带库内置重连与心跳参数启动
    assert app.run_kwargs["reconnect"] == ws_client_module.RECONNECT_INTERVAL
    assert app.run_kwargs["ping_interval"] == ws_client_module.PING_INTERVAL
    client.close()


def test_connect_is_idempotent_while_connected(fake_app_cls) -> None:
    """已连接或 run_forever 线程存活时，重复 connect 不产生第二个连接。"""
    client = WebSocketClient(
        {"NAPCAT_WS_URL": "ws://127.0.0.1:3001/qq", "NAPCAT_TOKEN": ""}
    )

    client.connect()
    fake_app_cls.instances[0].sock = type("Sock", (), {"connected": True})()
    client.connect()

    assert len(fake_app_cls.instances) == 1


def test_connect_skips_while_run_thread_alive(fake_app_cls) -> None:
    """run_forever 线程存活（可能处于库内重连）时跳过重建。"""
    client = WebSocketClient(
        {"NAPCAT_WS_URL": "ws://127.0.0.1:3001/qq", "NAPCAT_TOKEN": ""}
    )
    release = threading.Event()

    def _alive_worker() -> None:
        release.wait(timeout=2)

    client.run_thread = threading.Thread(target=_alive_worker, daemon=True)
    client.run_thread.start()
    try:
        client.connect()
        assert fake_app_cls.instances == []
    finally:
        release.set()
        client.run_thread.join(timeout=2)


def test_request_reconnect_closes_current_connection(fake_app_cls, monkeypatch) -> None:
    """存在连接时手动重连先关闭当前连接，再交由库内重连或看门狗恢复。"""
    client = WebSocketClient(
        {"NAPCAT_WS_URL": "ws://127.0.0.1:3001/qq", "NAPCAT_TOKEN": ""}
    )
    client.connect()
    app = fake_app_cls.instances[0]
    reconnect_requested = threading.Event()
    monkeypatch.setattr(client, "connect", lambda: reconnect_requested.set())

    assert client.request_reconnect() is True

    assert app.close_calls == 1
    assert reconnect_requested.wait(timeout=2) is True


def test_request_reconnect_rejected_while_closing(fake_app_cls) -> None:
    """主动关闭进行中不再接受重连请求。"""
    client = WebSocketClient(
        {"NAPCAT_WS_URL": "ws://127.0.0.1:3001/qq", "NAPCAT_TOKEN": ""}
    )
    client._closing = True

    assert client.request_reconnect() is False


def test_request_reconnect_spawns_worker_when_never_connected(
    fake_app_cls, monkeypatch
) -> None:
    """连接从未建立时手动重连直接发起 connect。"""
    client = WebSocketClient(
        {"NAPCAT_WS_URL": "ws://127.0.0.1:3001/qq", "NAPCAT_TOKEN": ""}
    )
    called = threading.Event()
    monkeypatch.setattr(client, "connect", lambda: called.set())

    assert client.request_reconnect() is True

    assert called.wait(timeout=2) is True


def test_on_message_dispatches_parsed_json(fake_app_cls) -> None:
    """收到的 JSON 消息应解析后交给消息处理器。"""
    client = WebSocketClient(
        {"NAPCAT_WS_URL": "ws://127.0.0.1:3001/qq", "NAPCAT_TOKEN": ""}
    )
    received: list = []
    client.set_message_handler(received.append)

    fake_ws = cast(Any, _FakeWebSocketApp("ws://127.0.0.1:3001/qq"))
    client._on_message(fake_ws, json.dumps({"post_type": "message", "user_id": 1}))

    assert received == [{"post_type": "message", "user_id": 1}]


def test_on_message_raises_on_invalid_json(fake_app_cls) -> None:
    """非法 JSON 应完整抛出解析异常，不静默吞掉。"""
    client = WebSocketClient(
        {"NAPCAT_WS_URL": "ws://127.0.0.1:3001/qq", "NAPCAT_TOKEN": ""}
    )

    fake_ws = cast(Any, _FakeWebSocketApp("ws://127.0.0.1:3001/qq"))
    with pytest.raises(json.JSONDecodeError):
        client._on_message(fake_ws, "not-json")


def test_close_stops_watchdog_and_closes_connection(fake_app_cls) -> None:
    """close 应置位关闭标记、停止看门狗并关闭连接，幂等返回。"""
    client = WebSocketClient(
        {"NAPCAT_WS_URL": "ws://127.0.0.1:3001/qq", "NAPCAT_TOKEN": ""}
    )
    client.connect()
    app = fake_app_cls.instances[0]
    client.start_reconnect_manager()

    assert client.close(timeout=2) is True
    assert client._closing is True
    assert app.close_calls == 1
    # 重复 close 状态幂等（ws.close 本身可安全重复调用）
    assert client.close(timeout=2) is True


def test_watchdog_reconnects_after_run_thread_exits(fake_app_cls, monkeypatch) -> None:
    """看门狗在 run_forever 线程退出且非主动关闭时重建连接。"""
    # 加速看门狗轮询间隔
    monkeypatch.setattr(ws_client_module, "WATCHDOG_INTERVAL", 0.05)
    client = WebSocketClient(
        {"NAPCAT_WS_URL": "ws://127.0.0.1:3001/qq", "NAPCAT_TOKEN": ""}
    )
    reconnect_calls = threading.Event()

    def _fake_connect() -> None:
        reconnect_calls.set()

    monkeypatch.setattr(client, "connect", _fake_connect)
    # 模拟 run_forever 线程已退出
    dead_thread = threading.Thread(target=lambda: None)
    dead_thread.start()
    dead_thread.join()
    client.run_thread = dead_thread

    client.start_reconnect_manager()
    try:
        assert reconnect_calls.wait(timeout=2) is True
    finally:
        client.stop_reconnect_manager()
