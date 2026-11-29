"""操作任务服务生命周期测试：状态机、重排队、恢复取消与审计命名。"""

import json

import pytest

from src.database.repositories import (
    AuditEventRepository,
    OperationTaskRepository,
    TaskEventRepository,
)
from src.service import (
    OperationContext,
    OperationTaskService,
    TaskResult,
)


@pytest.fixture()
def operation_task_repo(db_manager) -> OperationTaskRepository:
    return OperationTaskRepository(db_manager)


@pytest.fixture()
def task_event_repo(db_manager) -> TaskEventRepository:
    return TaskEventRepository(db_manager)


@pytest.fixture()
def audit_event_repo(db_manager) -> AuditEventRepository:
    return AuditEventRepository(db_manager)


@pytest.fixture()
def operation_task_service(
    operation_task_repo, task_event_repo, audit_event_repo
) -> OperationTaskService:
    return OperationTaskService(operation_task_repo, task_event_repo, audit_event_repo)


def test_task_service_records_lifecycle_without_existing_manga(
    operation_task_service, operation_task_repo, task_event_repo, audit_event_repo
):
    """下载请求应能先于漫画资料入库，并完整记录生命周期。"""
    task = operation_task_service.create(
        "download", OperationContext.qq("10001", "20001"), manga_id="404"
    )
    assert isinstance(task, TaskResult)
    assert task.summary == "下载漫画 404"
    operation_task_service.start(task.id, "downloading")
    operation_task_service.succeed(
        task.id,
        metadata={"page_count": 12},
        context=OperationContext.qq("10001", "20001"),
    )

    stored = operation_task_repo.get(task.id)
    assert stored is not None
    assert stored.status == "succeeded"
    assert stored.progress == 100
    assert stored.attempt_count == 1
    assert [event.event_type for event in task_event_repo.list(task.id)] == [
        "download.requested",
        "download.started",
        "download.completed",
    ]
    assert [event.event_type for event in audit_event_repo.list()] == [
        "download.completed",
        "download.requested",
    ]


def test_duplicate_download_request_returns_existing_task(
    operation_task_service, operation_task_repo, task_event_repo, audit_event_repo
):
    """同一漫画存在活动下载时应返回原任务且不重复记录请求。"""
    context = OperationContext.qq("10001", "20001")

    first = operation_task_service.create("download", context, manga_id="404")
    duplicate = operation_task_service.create("download", context, manga_id="404")

    assert duplicate == first
    assert len(operation_task_repo.list()) == 1
    assert [event.event_type for event in task_event_repo.list(first.id)] == [
        "download.requested"
    ]
    assert [event.event_type for event in audit_event_repo.list()] == [
        "download.requested"
    ]


def test_task_state_machine_rejects_invalid_transitions(
    operation_task_service,
):
    """排队、运行和终态之间只能按明确状态机推进。"""
    context = OperationContext.qq("10001")
    cancelled = operation_task_service.create("download", context, manga_id="101")
    operation_task_service.cancel(cancelled.id)
    with pytest.raises(ValueError, match="cancelled 转换为 running"):
        operation_task_service.start(cancelled.id, "downloading")

    running = operation_task_service.create("download", context, manga_id="102")
    operation_task_service.start(running.id, "downloading")
    with pytest.raises(ValueError, match="running 转换为 cancelled"):
        operation_task_service.cancel(running.id)

    queued = operation_task_service.create("download", context, manga_id="103")
    with pytest.raises(ValueError, match="queued 转换为 succeeded"):
        operation_task_service.succeed(queued.id)


def test_failed_download_returns_persisted_result(
    operation_task_service, operation_task_repo, task_event_repo
):
    """下载失败应持久化稳定错误码，并返回渠道无关结果。"""
    context = OperationContext.web("admin", "127.0.0.1")
    task = operation_task_service.create("download", context, manga_id="500")
    operation_task_service.start(task.id, "downloading")

    result = operation_task_service.fail(
        task.id,
        error_code="download_failed",
        error_message="TimeoutError",
        context=context,
    )

    stored = operation_task_repo.get(task.id)
    assert result.status == "failed"
    assert result.error_code == "download_failed"
    assert result.error_message == "TimeoutError"
    assert stored is not None
    assert stored.finished_at is not None
    assert [event.event_type for event in task_event_repo.list(task.id)] == [
        "download.requested",
        "download.started",
        "download.failed",
    ]


def test_succeed_persists_chapter_metadata_to_events_and_audit(
    operation_task_service, task_event_repo, audit_event_repo
):
    """下载完成元数据（章节数/同步模式）应完整落库任务事件与审计。

    回归覆盖：章节化改造曾漏补任务事件白名单，succeed 携带 chapter_count
    时事件写入抛错，任务已置 succeeded 导致事件与审计双双缺失。
    """
    context = OperationContext.qq("10001", "20001")
    task = operation_task_service.create("download", context, manga_id="700")
    operation_task_service.start(task.id, "downloading")

    operation_task_service.succeed(
        task.id,
        metadata={"mode": "sync_missing", "chapter_count": 3, "page_count": 120},
        context=context,
    )

    events = task_event_repo.list(task.id)
    assert events[-1].event_type == "download.completed"
    assert json.loads(events[-1].metadata_json) == {
        "mode": "sync_missing",
        "chapter_count": 3,
        "page_count": 120,
    }
    audit_events = audit_event_repo.list()
    assert any(
        event.event_type == "download.completed"
        and event.metadata_json is not None
        and json.loads(event.metadata_json)["chapter_count"] == 3
        for event in audit_events
    )


def test_event_metadata_failure_keeps_task_recoverable(
    operation_task_service, operation_task_repo, task_event_repo
):
    """完成事件元数据校验失败时任务保持运行态，可由 fail 正常收尾。

    回归覆盖：修复前 succeed 先置终态 succeeded、后写事件抛错，导致
    fail 收尾再抛"不允许任务状态从 succeeded 转换为 failed"。
    """
    context = OperationContext.qq("10001")
    task = operation_task_service.create("download", context, manga_id="701")
    operation_task_service.start(task.id, "downloading")

    with pytest.raises(ValueError, match="未允许字段"):
        operation_task_service.succeed(task.id, metadata={"traceback": "secret"})

    stored = operation_task_repo.get(task.id)
    assert stored.status == "running"
    assert [event.event_type for event in task_event_repo.list(task.id)] == [
        "download.requested",
        "download.started",
    ]
    # 修复前此处抛"succeeded 转换为 failed"；修复后正常收尾
    operation_task_service.fail(task.id, "download_failed", "ValueError")
    assert operation_task_repo.get(task.id).status == "failed"


def test_requeue_resets_terminal_fields_and_increments_attempt_on_restart(
    operation_task_service, operation_task_repo
):
    """重新入队应复用原记录重置执行字段，再次启动时累加尝试次数。"""
    context = OperationContext.web("admin", "127.0.0.1")
    task = operation_task_service.create("download", context, manga_id="600")
    operation_task_service.start(task.id, "downloading")
    # 同一运行阶段的进度更新不得重复累加尝试次数
    operation_task_service.progress(task.id, "downloading", 50)
    assert operation_task_repo.get(task.id).attempt_count == 1
    operation_task_service.fail(
        task.id, "download_failed", "TimeoutError", context=context
    )

    requeued = operation_task_service.requeue(task.id, reason="manual_retry")

    stored = operation_task_repo.get(task.id)
    assert requeued.id == task.id
    assert requeued.status == "queued"
    assert stored is not None
    assert stored.stage == "queued"
    assert stored.progress is None
    assert stored.error_code is None
    assert stored.error_message is None
    assert stored.finished_at is None
    assert stored.attempt_count == 1

    operation_task_service.start(task.id, "downloading")

    restarted = operation_task_repo.get(task.id)
    assert restarted is not None
    assert restarted.attempt_count == 2


def test_requeue_rejects_active_download_for_same_manga(
    operation_task_service,
):
    """同漫画已有活动任务时不得复用旧记录重新入队。"""
    context = OperationContext.qq("10001")
    failed = operation_task_service.create("download", context, manga_id="601")
    operation_task_service.start(failed.id, "downloading")
    operation_task_service.fail(failed.id, "download_failed", "TimeoutError")
    operation_task_service.create("download", context, manga_id="601")

    with pytest.raises(ValueError, match="已有活动任务"):
        operation_task_service.requeue(failed.id)


def test_cancel_recovery_cancels_interrupted_task(
    operation_task_service, operation_task_repo, task_event_repo
):
    """拒绝启动恢复时，中断任务转为取消并记录事件。"""
    context = OperationContext.qq("10001")
    task = operation_task_service.create("download", context, manga_id="602")
    operation_task_service.start(task.id, "downloading")
    operation_task_service.recover_interrupted()

    result = operation_task_service.cancel_recovery(task.id)

    stored = operation_task_repo.get(task.id)
    assert result.status == "cancelled"
    assert stored is not None
    assert stored.stage == "cancelled"
    assert stored.error_code == "RECOVERY_CANCELLED"
    events = task_event_repo.list(task.id)
    assert events[-1].event_type == "download.cancelled"
    assert json.loads(events[-1].metadata_json) == {"reason": "recovery_cancelled"}

    with pytest.raises(ValueError, match="不允许取消恢复"):
        operation_task_service.cancel_recovery(task.id)


def test_web_context_records_source_actor_and_client_ip(
    operation_task_service, operation_task_repo, audit_event_repo
):
    """Web 调用应通过同一服务记录管理员身份和客户端 IP。"""
    context = OperationContext.web("admin", "203.0.113.10")
    task = operation_task_service.create("scan", context)
    operation_task_service.start(task.id, "scanning")
    operation_task_service.succeed(task.id, context=context)

    stored = operation_task_repo.get(task.id)
    assert stored is not None
    assert stored.source == "web"
    assert stored.requested_by == "admin"
    audit_events = audit_event_repo.list()
    assert {event.source for event in audit_events} == {"web"}
    assert {event.client_ip for event in audit_events} == {"203.0.113.10"}
    assert all(event.metadata_json is None for event in audit_events)


def test_web_context_requires_client_ip():
    with pytest.raises(ValueError, match="客户端 IP"):
        OperationContext.web("admin", " ")


def test_audit_event_names_align_to_spec(operation_task_service, audit_event_repo):
    """任务型审计事件名应严格对齐第 2.11 节领域前缀命名。"""
    expected = {
        "download": ("download.requested", "download.completed", "download.failed"),
        "delete": ("manga.delete_requested", "manga.deleted", "manga.delete_failed"),
        "backup": (
            "database.backup_requested",
            "database.backup_created",
            "database.backup_failed",
        ),
        "scan": (
            "library.scan_requested",
            "library.scan_completed",
            "library.scan_failed",
        ),
        "repair": (
            "library.repair_requested",
            "library.repair_completed",
            "library.repair_failed",
        ),
    }
    context = OperationContext.system()
    for task_type, (_requested, _succeeded, _failed) in expected.items():
        # 成功路径：产生 requested 与 succeeded 审计
        ok_task = operation_task_service.create(task_type, context)
        operation_task_service.start(ok_task.id, "working")
        operation_task_service.succeed(ok_task.id, context=context)
        # 失败路径：产生 requested 与 failed 审计
        bad_task = operation_task_service.create(task_type, context)
        operation_task_service.start(bad_task.id, "working")
        operation_task_service.fail(
            bad_task.id, f"{task_type}_failed", "error", context=context
        )

    event_types = {event.event_type for event in audit_event_repo.list()}
    for requested, succeeded, failed in expected.values():
        assert requested in event_types, f"缺失审计事件: {requested}"
        assert succeeded in event_types, f"缺失审计事件: {succeeded}"
        assert failed in event_types, f"缺失审计事件: {failed}"


def test_scan_task_accepts_full_metadata(operation_task_service, task_event_repo):
    """扫描任务的 metadata 应支持完整扫描统计字段。"""
    context = OperationContext.system()
    task = operation_task_service.create("scan", context)
    operation_task_service.start(task.id, "scanning")
    operation_task_service.succeed(
        task.id,
        metadata={
            "file_count": 12,
            "new_count": 3,
            "updated_count": 2,
            "missing_count": 1,
        },
        context=context,
    )

    events = task_event_repo.list(task.id)
    assert json.loads(events[-1].metadata_json) == {
        "file_count": 12,
        "new_count": 3,
        "updated_count": 2,
        "missing_count": 1,
    }
