"""审计事件仓储测试。"""

from datetime import timedelta

import json

import pytest
from sqlalchemy import update

from src.database.models import AuditEvent, utc_now
from src.database.repositories import AuditEventRepository


@pytest.fixture()
def audit_event_repo(db_manager) -> AuditEventRepository:
    return AuditEventRepository(db_manager)


def test_audit_event_records_only_whitelisted_metadata(audit_event_repo):
    event = audit_event_repo.record(
        event_type="download.requested",
        source="qq",
        result="accepted",
        actor_user_id="10001",
        target_type="manga",
        target_id="123",
        metadata={"retry_count": 0},
    )

    assert json.loads(event.metadata_json) == {"retry_count": 0}
    with pytest.raises(ValueError, match="未允许字段"):
        audit_event_repo.record(
            event_type="web.login_failed",
            source="web",
            result="failed",
            metadata={"password": "secret"},
        )


def test_recovery_audit_metadata_is_whitelisted(audit_event_repo):
    """启动恢复汇总审计应允许记录恢复与续传数量。"""
    event = audit_event_repo.record(
        event_type="bot.tasks_recovered",
        source="system",
        result="succeeded",
        target_type="bot",
        target_id="self",
        metadata={"recovered_count": 2, "resumed_count": 1},
    )

    assert json.loads(event.metadata_json) == {
        "recovered_count": 2,
        "resumed_count": 1,
    }


def test_delete_expired_audit_keeps_long_retention(db_manager, audit_event_repo):
    """delete_expired 应分批删除普通过期审计，保留删除与安全类长期类型。"""
    audit_event_repo.record(
        event_type="download.completed", source="qq", result="succeeded"
    )
    audit_event_repo.record(event_type="manga.deleted", source="qq", result="succeeded")
    audit_event_repo.record(
        event_type="web.login_failed", source="web", result="failed"
    )
    with db_manager.get_session() as session:
        session.execute(
            update(AuditEvent).values(created_at=utc_now() - timedelta(days=400))
        )
        session.commit()

    assert audit_event_repo.count_expired(utc_now(), 365) == 1
    removed = audit_event_repo.delete_expired(utc_now(), 365, batch_size=1)

    assert removed == 1
    remaining = {event.event_type for event in audit_event_repo.list()}
    assert remaining == {"manga.deleted", "web.login_failed"}
