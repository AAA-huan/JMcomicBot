"""阅读进度应用服务测试：视图默认值、页码校验、页数同步与重置审计。"""

import pytest

from src.database.repositories import (
    AuditEventRepository,
    MangaRepository,
    ReadingProgressRepository,
)
from src.service import OperationContext, ReadingProgressService
from src.service.reading_progress_service import ReadingProgressFileNotFoundError


@pytest.fixture()
def progress_repo(db_manager) -> ReadingProgressRepository:
    return ReadingProgressRepository(db_manager)


@pytest.fixture()
def audit_repo(db_manager) -> AuditEventRepository:
    return AuditEventRepository(db_manager)


@pytest.fixture()
def progress_service(
    progress_repo, manga_repo: MangaRepository, audit_repo
) -> ReadingProgressService:
    return ReadingProgressService(progress_repo, manga_repo, audit_repo)


def _add_whole_file(manga_repo: MangaRepository, tmp_path, manga_id="100", pages=10):
    """写入一本整本合并漫画并返回文件记录。"""
    pdf_path = tmp_path / f"{manga_id}-阅读漫画({pages}页).pdf"
    pdf_path.write_bytes(b"%PDF")
    manga_repo.upsert(manga_id, "阅读漫画", "作者", 1, pages)
    file = manga_repo.add_file(manga_id, str(pdf_path), pages)
    return file


def test_get_view_returns_none_for_missing_file(progress_service) -> None:
    assert progress_service.get_view(99999) is None


def test_get_view_defaults_without_progress_record(
    progress_service, progress_repo, manga_repo, tmp_path
) -> None:
    """文件存在但无进度时返回默认视图，且不创建进度记录。"""
    file = _add_whole_file(manga_repo, tmp_path)

    view = progress_service.get_view(file.id)

    assert view is not None
    assert view.file_id == file.id
    assert view.page_number == 1
    assert view.page_count == 10
    assert view.percent == 0.0
    assert view.updated_at is None
    assert progress_repo.get(file.id) is None


def test_get_view_reflects_saved_progress(
    progress_service, progress_repo, manga_repo, tmp_path
) -> None:
    file = _add_whole_file(manga_repo, tmp_path)
    progress_repo.upsert(
        manga_file_id=file.id, page_number=4, page_count=10, percent=0.4
    )

    view = progress_service.get_view(file.id)

    assert view is not None
    assert view.page_number == 4
    assert view.percent == 0.4


def test_update_rejects_missing_file(progress_service) -> None:
    with pytest.raises(ReadingProgressFileNotFoundError):
        progress_service.update(99999, 1, 10)


def test_update_rejects_invalid_page_count(
    progress_service, manga_repo, tmp_path
) -> None:
    file = _add_whole_file(manga_repo, tmp_path)
    with pytest.raises(ValueError, match="总页数必须大于 0"):
        progress_service.update(file.id, 1, 0)
    with pytest.raises(ValueError, match="总页数必须大于 0"):
        progress_service.update(file.id, 1, -5)


def test_update_rejects_page_out_of_range(
    progress_service, manga_repo, tmp_path
) -> None:
    file = _add_whole_file(manga_repo, tmp_path)
    with pytest.raises(ValueError, match="页码必须位于 1 到 10"):
        progress_service.update(file.id, 0, 10)
    with pytest.raises(ValueError, match="页码必须位于 1 到 10"):
        progress_service.update(file.id, 11, 10)


def test_update_writes_percent_and_syncs_page_count(
    progress_service, progress_repo, manga_repo, tmp_path
) -> None:
    """percent 由页码与总页数计算；页数纠正会同步到漫画记录。"""
    file = _add_whole_file(manga_repo, tmp_path)

    progress = progress_service.update(file.id, 3, 10)

    assert progress.percent == pytest.approx(0.3)
    assert progress_repo.get(file.id).page_count == 10

    # 阅读器解析出实际页数 12，再次上报时同步漫画总页数
    progress_service.update(file.id, 3, 12)
    assert manga_repo.get_file(file.id).page_count == 12
    assert progress_repo.get(file.id).percent == pytest.approx(3 / 12)


def test_update_page_count_requires_existing_file(progress_service) -> None:
    with pytest.raises(ReadingProgressFileNotFoundError):
        progress_service.update_page_count(99999, 10)


def test_reset_deletes_progress_and_audits_web_context(
    progress_service, progress_repo, audit_repo, manga_repo, tmp_path
) -> None:
    file = _add_whole_file(manga_repo, tmp_path)
    progress_repo.upsert(
        manga_file_id=file.id, page_number=5, page_count=10, percent=0.5
    )

    progress_service.reset(file.id, OperationContext.web("admin", "203.0.113.5"))

    assert progress_repo.get(file.id) is None
    events = audit_repo.list()
    assert [event.event_type for event in events] == ["reading.progress_reset"]
    assert events[0].source == "web"
    assert events[0].target_type == "manga_file"
    assert events[0].target_id == str(file.id)


def test_reset_defaults_to_system_context(
    progress_service, audit_repo, manga_repo, tmp_path
) -> None:
    file = _add_whole_file(manga_repo, tmp_path)

    progress_service.reset(file.id)

    events = audit_repo.list()
    assert events[0].source == "system"


def test_reset_missing_file_raises(progress_service) -> None:
    with pytest.raises(ReadingProgressFileNotFoundError):
        progress_service.reset(99999)


def test_list_recent_returns_latest_records(
    progress_service, progress_repo, manga_repo, tmp_path
) -> None:
    file = _add_whole_file(manga_repo, tmp_path)
    progress_repo.upsert(
        manga_file_id=file.id, page_number=2, page_count=10, percent=0.2
    )

    recent = progress_service.list_recent(limit=5)

    assert [item.manga_file_id for item in recent] == [file.id]
