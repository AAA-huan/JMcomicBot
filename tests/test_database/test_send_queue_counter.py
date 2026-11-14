"""文件发送队列计数与批量进度回归测试"""

from threading import Lock
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
import queue
import threading
import time

from src.command.executor import CommandExecutor
from src.database.repositories import (
    AuditEventRepository,
    OperationTaskRepository,
    TaskEventRepository,
)
from src.message.manager import MessageManager, SendTask
from src.service import DownloadQueueService, MangaService, OperationTaskService


class _PermissionManager:
    """测试用权限管理器"""

    @staticmethod
    def check_user_permission(*_args: Any) -> None:
        return None


class _DownloadManager:
    """仅提供发送流程所需状态的下载管理器替身"""

    def __init__(self) -> None:
        self.downloading_mangas: Dict[str, bool] = {}

    @staticmethod
    def cancel_download(_manga_id: str) -> bool:
        return False

    @staticmethod
    def cancel_all_downloads() -> int:
        return 0


def _build_executor(download_path: str, messages: List[str]) -> CommandExecutor:
    """构造使用即时成功文件发送器的命令执行器"""

    def message_sender(*args: Any) -> None:
        messages.append(str(args[1]))

    download_manager = _DownloadManager()
    return CommandExecutor(
        message_sender=message_sender,
        file_sender=lambda *_args, **_kwargs: None,
        download_manager=download_manager,
        config={
            "MANGA_DOWNLOAD_PATH": download_path,
            "FILE_SEND_BATCH_SIZE": 2,
            "FILE_SEND_BATCH_INTERVAL": 1,
        },
        self_id_getter=lambda: "bot",
        permission_manager=_PermissionManager(),
        download_service=DownloadQueueService(
            download_manager,
            task_service=SimpleNamespace(  # type: ignore[arg-type]
                find_active_download=lambda _manga_id: None
            ),
        ),
        manga_service=SimpleNamespace(delete=lambda *_args, **_kwargs: None),
    )


def test_resend_queue_count_returns_to_zero(tmp_path, monkeypatch) -> None:
    """重发任务入队时登记计数，处理完成后应回到零而非负数"""
    monkeypatch.setattr(MessageManager, "_start_file_queue_worker", lambda self: None)
    manager = MessageManager(config={})
    pdf_path = tmp_path / "350234-漫画(1章).pdf"
    pdf_path.write_bytes(b"%PDF")
    manager._pending_errors = [
        {
            "user_id": "10001",
            "group_id": None,
            "private": True,
            "content_type": "file",
            "content": str(pdf_path),
            "awaiting_resend": True,
        }
    ]

    assert manager.resend_pending_files("10001") == 1
    assert manager.get_send_queue_status()["queue_size"] == 1

    task = manager._file_queue.get_nowait()
    monkeypatch.setattr(manager, "_send_file_with_retry", lambda _task: None)
    manager._process_send_task(task)

    assert manager.get_send_queue_status()["queue_size"] == 0


def _build_manga_service(
    download_path: str,
    manga_repo: Any,
    tag_repo: Any,
    db_manager: Any,
) -> Any:
    """构造使用真实仓储的漫画服务，供发送流程解析文件来源"""
    return MangaService(
        manga_repository=manga_repo,
        tag_repository=tag_repo,
        audit_repository=AuditEventRepository(db_manager),
        operation_task_service=OperationTaskService(
            OperationTaskRepository(db_manager),
            TaskEventRepository(db_manager),
            AuditEventRepository(db_manager),
        ),
        download_root=download_path,
        download_conflict_checker=lambda _manga_id: False,
        send_conflict_checker=lambda _manga_id: False,
    )


def test_batch_progress_uses_file_total(
    tmp_path, db_manager, manga_repo, tag_repo, monkeypatch
) -> None:
    """多本单文件漫画应按文件总数在第2、4个文件后报告进度"""
    manga_ids = [str(350230 + index) for index in range(5)]
    for manga_id in manga_ids:
        pdf_path = tmp_path / f"{manga_id}-漫画(1章).pdf"
        pdf_path.write_bytes(b"%PDF")
        manga_repo.upsert(
            manga_id=manga_id,
            title=f"漫画{manga_id}",
            author="作者",
            chapter_count=1,
            page_count=1,
        )
        manga_repo.add_file(manga_id, str(pdf_path))

    messages: List[str] = []
    sleep_calls: List[float] = []
    executor = _build_executor(str(tmp_path), messages)
    # 注入真实仓储与漫画服务，使发送流程能按 DB 记录解析整本文件
    executor.manga_repo = manga_repo
    executor.manga_service = _build_manga_service(
        str(tmp_path), manga_repo, tag_repo, db_manager
    )
    monkeypatch.setattr(
        "src.command.executor.time.sleep", lambda seconds: sleep_calls.append(seconds)
    )

    executor._send_manga_files("10001", manga_ids, None, True)

    progress_messages = [message for message in messages if "发送进度" in message]
    assert len(progress_messages) == 2
    assert "已发送 2 个文件" in progress_messages[0]
    assert "已发送 4 个文件" in progress_messages[1]
    assert sleep_calls == [1.0, 1.0]


def test_no_progress_pause_after_final_file(
    tmp_path, db_manager, manga_repo, tag_repo, monkeypatch
) -> None:
    """最后一个文件恰好达到批次大小时不应再报告进度或休眠"""
    manga_ids = [str(350240 + index) for index in range(10)]
    for manga_id in manga_ids:
        pdf_path = tmp_path / f"{manga_id}-漫画(1章).pdf"
        pdf_path.write_bytes(b"%PDF")
        manga_repo.upsert(
            manga_id=manga_id,
            title=f"漫画{manga_id}",
            author="作者",
            chapter_count=1,
            page_count=1,
        )
        manga_repo.add_file(manga_id, str(pdf_path))

    messages: List[str] = []
    sleep_calls: List[float] = []
    executor = _build_executor(str(tmp_path), messages)
    executor.manga_repo = manga_repo
    executor.manga_service = _build_manga_service(
        str(tmp_path), manga_repo, tag_repo, db_manager
    )
    executor.update_batch_settings(batch_size=10)
    monkeypatch.setattr(
        "src.command.executor.time.sleep", lambda seconds: sleep_calls.append(seconds)
    )

    executor._send_manga_files("10001", manga_ids, None, True)

    assert not any("发送进度" in message for message in messages)
    assert sleep_calls == []


def test_is_manga_sending_detects_current_and_queued() -> None:
    """is_manga_sending 应识别正在发送与排队中的漫画文件。"""
    manager = object.__new__(MessageManager)
    manager._current_sending_file = "350236-标题(2章).pdf"
    manager._file_queue = queue.Queue()
    manager._file_queue.put(
        SendTask(
            user_id="10001",
            file_path="/tmp/350234-标题(1章).pdf",
            group_id=None,
            private=True,
        )
    )

    assert manager.is_manga_sending("350236") is True
    assert manager.is_manga_sending("350234") is True
    assert manager.is_manga_sending("350999") is False


def test_send_queue_status_reports_pending_and_active() -> None:
    """发送队列任务总数含正在发送的文件，pending_count 只算排队。"""
    manager = object.__new__(MessageManager)
    manager._queue_count_lock = Lock()
    manager._queue_running = True
    manager._paused = False
    manager._queue_count = 2
    manager._current_sending_file = "350236-标题(2章).pdf"

    status = manager.get_send_queue_status()

    assert status["running"] is True
    assert status["paused"] is False
    assert status["queue_size"] == 2
    assert status["pending_count"] == 1
    assert status["current_file"] == "350236-标题(2章).pdf"


def test_send_queue_status_without_active_file() -> None:
    """没有正在发送的文件时待处理数等于任务总数。"""
    manager = object.__new__(MessageManager)
    manager._queue_count_lock = Lock()
    manager._queue_running = True
    manager._paused = False
    manager._queue_count = 3
    manager._current_sending_file = None

    status = manager.get_send_queue_status()

    assert status["queue_size"] == 3
    assert status["pending_count"] == 3
    assert status["current_file"] is None


def test_send_queue_pause_resume_idempotent(monkeypatch) -> None:
    """暂停/恢复幂等，get_send_queue_status 反映 paused 字段。"""
    monkeypatch.setattr(MessageManager, "_start_file_queue_worker", lambda self: None)
    manager = MessageManager(config={})

    assert manager.is_paused() is False
    assert manager.pause() is True
    assert manager.pause() is False
    assert manager.is_paused() is True
    assert manager.get_send_queue_status()["paused"] is True
    assert manager.resume() is True
    assert manager.resume() is False
    assert manager.get_send_queue_status()["paused"] is False


def test_send_queue_pause_persisted_via_settings_service(monkeypatch) -> None:
    """暂停状态经 SettingsService 持久化，新实例读取时恢复为暂停。"""
    monkeypatch.setattr(MessageManager, "_start_file_queue_worker", lambda self: None)

    class _Settings:
        def __init__(self) -> None:
            self.paused = False

        def is_send_queue_paused(self) -> bool:
            return self.paused

        def set_send_queue_paused(self, paused: bool) -> None:
            self.paused = paused

    settings = _Settings()
    manager = MessageManager(config={}, settings_service=settings)
    assert settings.paused is False
    manager.pause()
    assert settings.paused is True

    # 模拟重启：新实例从持久化状态读取到暂停
    restarted = MessageManager(config={}, settings_service=settings)
    assert restarted.is_paused() is True
    restarted.resume()
    assert settings.paused is False


def test_send_queue_pause_blocks_and_resume_continues(tmp_path) -> None:
    """暂停后工作线程不发送新文件，恢复后继续并完成等待中的 send_file。"""
    sent: List[str] = []

    class _Socket:
        sock = SimpleNamespace(connected=True)

        def send(self, payload: str) -> None:
            sent.append(payload)

    manager = MessageManager(config={})
    manager.ws_client = SimpleNamespace(ws=_Socket())
    manager.file_send_interval = 0.01
    pdf = tmp_path / "350300-Test(1章).pdf"
    pdf.write_bytes(b"%PDF")

    assert manager.pause() is True

    outcome: Dict[str, object] = {}

    def _send() -> None:
        try:
            manager.send_file("10001", str(pdf))
            outcome["done"] = True
        except Exception as error:  # pylint: disable=broad-exception-caught
            outcome["error"] = str(error)

    sender = threading.Thread(target=_send, daemon=True)
    sender.start()
    time.sleep(0.6)
    # 暂停期间不取新任务：文件未发送，等待线程也未返回
    assert sent == []
    assert outcome == {}

    assert manager.resume() is True
    sender.join(timeout=10)
    assert outcome.get("done") is True
    assert len(sent) == 1
    manager.stop(timeout=3)


def _build_message_manager_with_tasks(db_manager) -> MessageManager:
    """构造注入真实 OperationTaskService 的消息管理器，不启动后台线程。"""
    task_service = OperationTaskService(
        OperationTaskRepository(db_manager),
        TaskEventRepository(db_manager),
        AuditEventRepository(db_manager),
    )
    manager = MessageManager(config={})
    manager.operation_task_service = task_service
    manager.task_log_repo = None
    return manager


def test_send_task_persists_operation_task_on_enqueue(
    db_manager, tmp_path, monkeypatch
) -> None:
    """入队发送任务时在 operation_task 创建 send 记录，含文件名摘要与漫画 ID。"""
    monkeypatch.setattr(MessageManager, "_start_file_queue_worker", lambda self: None)
    manager = _build_message_manager_with_tasks(db_manager)
    service = manager.operation_task_service

    pdf = tmp_path / "350123-标题(2章).pdf"
    pdf.write_bytes(b"%PDF")
    task = SendTask(
        user_id="10001",
        file_path=str(pdf),
        group_id=None,
        private=True,
        source="qq",
        requested_by="10001",
    )
    manager._enqueue_file_task(task)

    assert task.operation_task_id is not None
    stored = service.get(task.operation_task_id)
    assert stored.task_type == "send"
    assert stored.status == "queued"
    assert stored.manga_id == "350123"
    assert stored.source == "qq"
    assert "发送 350123-标题(2章).pdf 至 私聊 10001" == stored.summary


def test_send_task_lifecycle_updates_operation_task(
    db_manager, tmp_path, monkeypatch
) -> None:
    """发送成功时 operation_task 记录 running → succeeded。"""
    monkeypatch.setattr(MessageManager, "_start_file_queue_worker", lambda self: None)
    manager = _build_message_manager_with_tasks(db_manager)
    service = manager.operation_task_service

    pdf = tmp_path / "350124-标题(1章).pdf"
    pdf.write_bytes(b"%PDF")
    task = SendTask(
        user_id="10001",
        file_path=str(pdf),
        group_id=None,
        private=False,
        source="qq",
        requested_by="10001",
    )
    manager._enqueue_file_task(task)
    task_id = task.operation_task_id

    # 群聊来源，模拟发送成功（绕过真实 WebSocket）
    monkeypatch.setattr(manager, "_send_file_with_retry", lambda _task: None)
    manager._process_send_task(task)

    assert service.get(task_id).status == "succeeded"
    assert "群聊" in service.get(task_id).summary


def test_send_task_failure_marks_operation_task_failed(
    db_manager, tmp_path, monkeypatch
) -> None:
    """发送抛异常时 operation_task 记录置为 failed 并保留错误信息。"""
    monkeypatch.setattr(MessageManager, "_start_file_queue_worker", lambda self: None)
    manager = _build_message_manager_with_tasks(db_manager)
    service = manager.operation_task_service

    pdf = tmp_path / "350125-标题(1章).pdf"
    pdf.write_bytes(b"%PDF")
    task = SendTask(
        user_id="10001",
        file_path=str(pdf),
        group_id=None,
        private=True,
        source="qq",
        requested_by="10001",
    )
    manager._enqueue_file_task(task)
    task_id = task.operation_task_id

    def _boom(_task):
        raise RuntimeError("WebSocket连接未建立")

    monkeypatch.setattr(manager, "_send_file_with_retry", _boom)
    manager._process_send_task(task)

    result = service.get(task_id)
    assert result.status == "failed"
    assert result.error_code == "SEND_FAILED"


def test_send_operation_task_skipped_without_service(tmp_path, monkeypatch) -> None:
    """未注入任务服务时发送流程照常工作，不创建任何任务记录。"""
    monkeypatch.setattr(MessageManager, "_start_file_queue_worker", lambda self: None)
    manager = MessageManager(config={})
    assert manager.operation_task_service is None

    pdf = tmp_path / "350126-标题(1章).pdf"
    pdf.write_bytes(b"%PDF")
    task = SendTask(user_id="10001", file_path=str(pdf), group_id=None, private=True)
    manager._enqueue_file_task(task)

    assert task.operation_task_id is None


def test_cleanup_after_send_removes_file_only_on_success(tmp_path, monkeypatch) -> None:
    """临时合并文件发送成功后删除；失败时保留供断线重发机制使用"""
    monkeypatch.setattr(MessageManager, "_start_file_queue_worker", lambda self: None)
    manager = MessageManager(config={})
    merged_path = tmp_path / "350234-漫画(2章).pdf"
    merged_path.write_bytes(b"%PDF")

    monkeypatch.setattr(manager, "_send_file_with_retry", lambda _task: None)
    task = SendTask(
        user_id="10001",
        file_path=str(merged_path),
        group_id=None,
        private=True,
        cleanup_after_send=True,
    )
    manager._process_send_task(task)

    assert task.status == "done"
    assert not merged_path.exists()

    # 发送失败时临时文件保留，等待用户「重发重发」确认
    merged_path.write_bytes(b"%PDF")

    def fail_send(_task) -> None:
        raise RuntimeError("WebSocket连接未建立")

    monkeypatch.setattr(manager, "_send_file_with_retry", fail_send)
    failed_task = SendTask(
        user_id="10001",
        file_path=str(merged_path),
        group_id=None,
        private=True,
        cleanup_after_send=True,
    )
    manager._process_send_task(failed_task)

    assert failed_task.status == "failed"
    assert merged_path.exists()
