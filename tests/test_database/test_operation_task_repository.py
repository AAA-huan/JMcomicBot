"""操作任务与任务事件仓储测试。"""

from datetime import timedelta

import json

import pytest
from sqlalchemy import update

from src.database.models import utc_now
from src.database.repositories import OperationTaskRepository, TaskEventRepository


@pytest.fixture()
def operation_task_repo(db_manager) -> OperationTaskRepository:
    return OperationTaskRepository(db_manager)


@pytest.fixture()
def task_event_repo(db_manager) -> TaskEventRepository:
    return TaskEventRepository(db_manager)


def test_create_task_and_find_active_download(operation_task_repo, manga_repo):
    manga_repo.upsert(
        manga_id="123", title="测试漫画", author="", chapter_count=1, page_count=1
    )
    task = operation_task_repo.create(
        task_type="download", source="qq", requested_by="10001", manga_id="123"
    )

    assert task.status == "queued"
    assert task.progress is None
    assert task.summary == "下载漫画 123"
    active = operation_task_repo.find_active_download("123")
    assert active is not None
    assert active.id == task.id


def test_invalid_task_type_and_source_are_rejected(operation_task_repo):
    with pytest.raises(ValueError, match="任务类型"):
        operation_task_repo.create("unknown", "qq")
    with pytest.raises(ValueError, match="任务来源"):
        operation_task_repo.create("scan", "api")


def test_task_event_is_ordered_and_metadata_is_whitelisted(
    operation_task_repo, task_event_repo
):
    task = operation_task_repo.create("scan", "system")
    first = task_event_repo.append(
        task.id,
        event_type="scan.started",
        stage="scanning",
        metadata={"file_count": 2},
    )
    second = task_event_repo.append(
        task.id,
        event_type="scan.progress",
        stage="scanning",
        progress=50,
        metadata={"file_count": 1, "duration_ms": 20},
    )

    assert [event.id for event in task_event_repo.list(task.id)] == [
        first.id,
        second.id,
    ]
    assert json.loads(second.metadata_json) == {"file_count": 1, "duration_ms": 20}
    with pytest.raises(ValueError, match="未允许字段"):
        task_event_repo.append(
            task.id,
            event_type="scan.failed",
            stage="failed",
            metadata={"traceback": "secret"},
        )


def test_update_state_with_event_is_atomic(operation_task_repo, task_event_repo):
    """状态转换与事件写入应原子提交：事件校验失败时状态不得被半途推进。"""
    task = operation_task_repo.create("download", "qq")
    operation_task_repo.update_state(task.id, "running", "downloading")

    with pytest.raises(ValueError, match="未允许字段"):
        operation_task_repo.update_state(
            task.id,
            "succeeded",
            "completed",
            100,
            event_type="download.completed",
            event_metadata={"chapter_count": 3, "traceback": "secret"},
        )

    stored = operation_task_repo.get(task.id)
    assert stored.status == "running"
    assert stored.progress is None
    assert task_event_repo.list(task.id) == []
    # 状态未被终态卡死，仍可正常转入 failed 收尾
    operation_task_repo.update_state(
        stored.id, "failed", "failed", error_code="download_failed"
    )
    assert operation_task_repo.get(task.id).status == "failed"


def test_update_state_persists_event_in_same_commit(
    operation_task_repo, task_event_repo
):
    """携带合法事件参数的状态转换应一次提交任务状态与任务事件。"""
    task = operation_task_repo.create("download", "qq")
    operation_task_repo.update_state(task.id, "running", "downloading")

    operation_task_repo.update_state(
        task.id,
        "succeeded",
        "completed",
        100,
        event_type="download.completed",
        event_progress=100,
        event_metadata={"chapter_count": 8, "page_count": 300},
    )

    events = task_event_repo.list(task.id)
    assert [event.event_type for event in events] == ["download.completed"]
    assert events[0].stage == "completed"
    assert events[0].progress == 100
    assert json.loads(events[0].metadata_json) == {
        "chapter_count": 8,
        "page_count": 300,
    }
    stored = operation_task_repo.get(task.id)
    assert stored.status == "succeeded"


def test_running_tasks_are_interrupted_on_recovery(db_manager, operation_task_repo):
    task = operation_task_repo.create("backup", "system")
    with db_manager.get_session() as session:
        stored = session.get(type(task), task.id)
        stored.status = "running"
        session.commit()

    interrupted_tasks = operation_task_repo.interrupt_running()
    assert [item.id for item in interrupted_tasks] == [task.id]
    assert interrupted_tasks[0].status == "interrupted"
    interrupted = operation_task_repo.get(task.id)
    assert interrupted.status == "interrupted"
    assert interrupted.finished_at is not None


def test_delete_expired_tasks_removes_only_terminal_finished(
    db_manager, operation_task_repo
):
    """delete_expired 应分批删除终态且超过保留期的任务，保留运行中任务。"""
    expired_ids = []
    for _ in range(3):
        expired_task = operation_task_repo.create("download", "qq", "10001")
        with db_manager.get_session() as session:
            stored = session.get(type(expired_task), expired_task.id)
            stored.status = "succeeded"
            stored.finished_at = utc_now() - timedelta(days=200)
            session.commit()
        expired_ids.append(expired_task.id)
    running_task = operation_task_repo.create("download", "qq", "10002")
    with db_manager.get_session() as session:
        stored = session.get(type(running_task), running_task.id)
        stored.status = "running"
        session.commit()

    assert operation_task_repo.count_expired(utc_now(), 180) == 3
    removed = operation_task_repo.delete_expired(utc_now(), 180, batch_size=1)

    assert removed == 3
    for expired_id in expired_ids:
        assert operation_task_repo.get(expired_id) is None
    assert operation_task_repo.get(running_task.id) is not None


def test_delete_expired_rejects_invalid_batch_size(operation_task_repo):
    """批次大小非法时清理应明确报错，而不是静默全表删除。"""
    with pytest.raises(ValueError, match="批次大小"):
        operation_task_repo.delete_expired(utc_now(), 180, batch_size=0)
