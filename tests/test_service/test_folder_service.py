"""文件夹应用服务测试：名称校验、成员批量、排序与审计。"""

import pytest

from src.database.repositories import (
    AuditEventRepository,
    FolderRepository,
    MangaRepository,
)
from src.service import OperationContext
from src.service.folder_service import FolderNameConflict, FolderService


@pytest.fixture()
def folder_repo(db_manager) -> FolderRepository:
    return FolderRepository(db_manager)


@pytest.fixture()
def audit_repo(db_manager) -> AuditEventRepository:
    return AuditEventRepository(db_manager)


@pytest.fixture()
def folder_service(folder_repo, audit_repo) -> FolderService:
    return FolderService(folder_repo, audit_repo)


def _add_manga(db_manager, manga_id: str, title: str = "漫画"):
    MangaRepository(db_manager, download_root="").upsert(manga_id, title, "作者", 1, 10)


def test_create_folder_normalizes_and_audits(
    folder_service, folder_repo, audit_repo
) -> None:
    item = folder_service.create_folder(
        "  分组  ", OperationContext.web("admin", "127.0.0.1")
    )

    assert item.name == "分组"
    assert item.manga_count == 0
    assert folder_repo.get_by_name("分组") is not None
    events = audit_repo.list()
    assert [event.event_type for event in events] == ["folder.created"]
    assert events[0].source == "web"


def test_create_folder_conflict_is_idempotent_guard(folder_service) -> None:
    folder_service.create_folder("分组")
    with pytest.raises(FolderNameConflict):
        folder_service.create_folder("分组")


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("", "不能为空"),
        ("   ", "不能为空"),
        (None, "必须是字符串"),
        (123, "必须是字符串"),
        ("长" * 65, "长度不能超过"),
    ],
)
def test_create_folder_rejects_invalid_name(folder_service, name, message) -> None:
    with pytest.raises(ValueError, match=message):
        folder_service.create_folder(name)


def test_rename_folder_conflicts_with_other_folder(folder_service) -> None:
    first = folder_service.create_folder("甲")
    folder_service.create_folder("乙")
    with pytest.raises(FolderNameConflict):
        folder_service.rename_folder(first.id, "乙")


def test_rename_folder_to_same_name_is_allowed(
    folder_service, folder_repo, audit_repo
) -> None:
    """重命名为当前名称不触发冲突，并写 renamed 审计。"""
    first = folder_service.create_folder("甲")
    item = folder_service.rename_folder(first.id, "甲")
    assert item.name == "甲"
    assert "folder.renamed" in {e.event_type for e in audit_repo.list()}


def test_rename_missing_folder_raises_lookup(folder_service) -> None:
    with pytest.raises(LookupError):
        folder_service.rename_folder(99999, "不存在")


def test_set_folder_order_updates_and_audits(
    folder_service, folder_repo, audit_repo
) -> None:
    folder = folder_service.create_folder("甲")
    item = folder_service.set_folder_order(folder.id, 5)
    assert item.sort_order == 5
    assert folder_repo.get(folder.id).sort_order == 5
    assert "folder.updated" in {e.event_type for e in audit_repo.list()}
    with pytest.raises(LookupError):
        folder_service.set_folder_order(99999, 1)


def test_delete_folder_cascades_members_and_audits(
    folder_service, folder_repo, audit_repo, db_manager
) -> None:
    """删除文件夹清理成员关系，漫画本体保留。"""
    _add_manga(db_manager, "100")
    folder = folder_service.create_folder("分组")
    folder_service.add_mangas(folder.id, ["100"])

    folder_service.delete_folder(folder.id)

    assert folder_repo.get(folder.id) is None
    assert folder_repo.folders_for_manga("100") == []
    assert MangaRepository(db_manager, download_root="").get("100") is not None
    event_types = {event.event_type for event in audit_repo.list()}
    assert {"folder.created", "folder.members_changed", "folder.deleted"} <= event_types
    with pytest.raises(LookupError):
        folder_service.delete_folder(folder.id)


def test_add_mangas_deduplicates_keeps_order_and_audits(
    folder_service, folder_repo, audit_repo, db_manager
) -> None:
    _add_manga(db_manager, "100")
    _add_manga(db_manager, "200")
    folder = folder_service.create_folder("分组")

    result = folder_service.add_mangas(folder.id, ["200", "100", "200"])

    # 返回值保留首次出现的去重顺序；仓储成员集合与顺序无关
    assert result == {"added": ["200", "100"], "unchanged_count": 0}
    assert sorted(folder_repo.member_ids(folder.id)) == ["100", "200"]
    members_audits = [
        event
        for event in audit_repo.list()
        if event.event_type == "folder.members_changed"
    ]
    assert len(members_audits) == 1


def test_add_mangas_reports_unchanged_for_existing_members(
    folder_service, db_manager
) -> None:
    _add_manga(db_manager, "100")
    folder = folder_service.create_folder("分组")
    folder_service.add_mangas(folder.id, ["100"])

    result = folder_service.add_mangas(folder.id, ["100"])

    assert result == {"added": [], "unchanged_count": 1}


def test_add_mangas_rejects_missing_manga_without_partial_write(
    folder_service, folder_repo, db_manager
) -> None:
    """包含不存在的漫画时整体拒绝，不做部分写入。"""
    _add_manga(db_manager, "100")
    folder = folder_service.create_folder("分组")

    with pytest.raises(ValueError, match="漫画不存在或已删除"):
        folder_service.add_mangas(folder.id, ["100", "404"])

    assert folder_repo.member_ids(folder.id) == []


@pytest.mark.parametrize(
    "manga_ids",
    [
        [],
        ["abc"],
        [""],
        [123],
        ["1" * 33],
        [str(index) for index in range(101)],
    ],
)
def test_add_mangas_rejects_invalid_requests(
    folder_service, db_manager, manga_ids
) -> None:
    _add_manga(db_manager, "100")
    folder = folder_service.create_folder("分组")
    with pytest.raises(ValueError):
        folder_service.add_mangas(folder.id, manga_ids)


def test_remove_mangas_audits_only_when_changed(
    folder_service, folder_repo, audit_repo, db_manager
) -> None:
    _add_manga(db_manager, "100")
    folder = folder_service.create_folder("分组")
    folder_service.add_mangas(folder.id, ["100"])

    result = folder_service.remove_mangas(folder.id, ["100", "100"])
    assert result == {"removed_count": 1}
    assert folder_repo.member_ids(folder.id) == []

    result = folder_service.remove_mangas(folder.id, ["100"])
    assert result == {"removed_count": 0}

    removed_audits = [
        event
        for event in audit_repo.list()
        if event.event_type == "folder.members_changed"
        and event.metadata_json is not None
        and "removed" in event.metadata_json
    ]
    assert len(removed_audits) == 1


def test_folders_for_manga_lists_all_parents(
    folder_service, folder_repo, db_manager
) -> None:
    _add_manga(db_manager, "100")
    first = folder_service.create_folder("甲")
    second = folder_service.create_folder("乙")
    folder_service.add_mangas(first.id, ["100"])
    folder_service.add_mangas(second.id, ["100"])

    assert sorted(folder_service.folders_for_manga("100")) == sorted(
        [first.id, second.id]
    )
    assert folder_repo.folders_for_manga("404") == []
