"""旧库章节化拆分服务测试。"""

from pathlib import Path
from typing import List, Optional, Tuple

import pytest
from jmcomic import MissingAlbumPhotoException
from pypdf import PdfWriter

from src.database.repositories import (
    AuditEventRepository,
    MangaRepository,
    MangaTagRepository,
    OperationTaskRepository,
    TaskEventRepository,
)
from src.service import OperationContext, OperationTaskService
from src.service.chapterize_service import ChapterizeService


class _FakeAlbum:
    def __init__(self, episodes: List[Tuple[str, str, str]]) -> None:
        self.episode_list = episodes


class _FakePhoto:
    def __init__(self, pages: int) -> None:
        self._pages = pages

    def __len__(self) -> int:
        return self._pages


class _FakeSplitClient:
    """返回固定章节列表与页数的远程客户端替身。"""

    def __init__(
        self,
        episodes: List[Tuple[str, str, str]],
        page_counts: List[int],
        fail_ids: Optional[set] = None,
    ) -> None:
        self.episodes = episodes
        self.page_counts = page_counts
        self.fail_ids = fail_ids or set()

    def search_author(self, author: str, page: int = 1):
        raise NotImplementedError

    def get_album_detail(self, album_id: str) -> _FakeAlbum:
        if album_id in self.fail_ids:
            raise MissingAlbumPhotoException("下架", {"album_id": album_id})
        return _FakeAlbum(self.episodes)

    def get_photo_detail(self, photo_id: str, **_kwargs) -> _FakePhoto:
        for position, (chapter_id, _index, _title) in enumerate(self.episodes):
            if chapter_id == photo_id:
                return _FakePhoto(self.page_counts[position])
        raise AssertionError(f"未知章节: {photo_id}")


def _write_pdf(path: Path, pages: int) -> None:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=72, height=72)
    with open(path, "wb") as stream:
        writer.write(stream)
    writer.close()


def _build_task_service(db_manager) -> OperationTaskService:
    return OperationTaskService(
        OperationTaskRepository(db_manager),
        TaskEventRepository(db_manager),
        AuditEventRepository(db_manager),
    )


def _build_service(
    db_manager,
    manga_repo: MangaRepository,
    client: _FakeSplitClient,
    busy_ids: Optional[set] = None,
) -> ChapterizeService:
    return ChapterizeService(
        manga_repository=manga_repo,
        audit_repository=AuditEventRepository(db_manager),
        operation_task_service=_build_task_service(db_manager),
        download_root=str(Path(db_manager.db_dir).parent),
        client_factory=lambda: client,
        download_conflict_checker=lambda manga_id: manga_id in (busy_ids or set()),
    )


REMOTE_EPISODES = [
    ("111", "1", "第一章"),
    ("222", "2", "第二章"),
]


def _make_whole_manga(
    manga_repo: MangaRepository, root: Path, manga_id: str, pages: int
) -> Path:
    """写入整本合并记录并返回合并 PDF 路径。"""
    manga_repo.upsert(
        manga_id=manga_id,
        title=f"漫画{manga_id}",
        author="作者",
        chapter_count=len(REMOTE_EPISODES),
        page_count=pages,
    )
    whole_path = root / f"{manga_id}-整本({len(REMOTE_EPISODES)}章).pdf"
    _write_pdf(whole_path, pages)
    manga_repo.add_file(manga_id, str(whole_path), pages)
    return whole_path


def test_split_success_creates_chapters_and_removes_whole(
    tmp_path, db_manager, manga_repo: MangaRepository, tag_repo: MangaTagRepository
) -> None:
    """页数校验通过时按页区间切分，注册章节记录并删除整本。"""
    del tag_repo
    root = Path(db_manager.db_dir).parent
    whole_path = _make_whole_manga(manga_repo, root, "100", pages=3)
    client = _FakeSplitClient(REMOTE_EPISODES, page_counts=[1, 2])
    service = _build_service(db_manager, manga_repo, client)
    context = OperationContext.web("1", "127.0.0.1")

    task = service.operation_task_service.create(
        task_type="split", context=context, detail={"manga_ids": ["100"]}
    )
    service.run(task.id, ["100"], context)

    finished = service.operation_task_service.get(task.id)
    assert finished is not None and finished.status == "succeeded"
    reports = finished.detail["result"]
    assert reports[0]["status"] == "succeeded"

    chapter_dir = root / "100"
    assert (chapter_dir / "100-c1.pdf").is_file()
    assert (chapter_dir / "100-c2.pdf").is_file()
    assert not whole_path.exists()
    manga = manga_repo.get("100")
    assert manga is not None
    chapter_indexes = sorted(f.chapter_index for f in manga.files)
    assert chapter_indexes == [1, 2]
    photo_ids = {f.photo_id for f in manga.files}
    assert photo_ids == {"111", "222"}
    # 页数总和与原整本一致
    assert manga.page_count == 3
    events = AuditEventRepository(db_manager).list()
    assert any(event.event_type == "manga.chapterized" for event in events)


def test_split_page_mismatch_keeps_whole(
    tmp_path, db_manager, manga_repo: MangaRepository, tag_repo: MangaTagRepository
) -> None:
    """站点逐章页数与本地页数不一致时保持整本原样并报告原因。"""
    del tag_repo
    root = Path(db_manager.db_dir).parent
    whole_path = _make_whole_manga(manga_repo, root, "100", pages=3)
    client = _FakeSplitClient(REMOTE_EPISODES, page_counts=[1, 1])
    service = _build_service(db_manager, manga_repo, client)
    context = OperationContext.web("1", "127.0.0.1")

    task = service.operation_task_service.create(
        task_type="split", context=context, detail={"manga_ids": ["100"]}
    )
    service.run(task.id, ["100"], context)

    finished = service.operation_task_service.get(task.id)
    reports = finished.detail["result"]  # type: ignore[union-attr]
    assert reports[0]["status"] == "failed"
    assert "不一致" in reports[0]["reason"]
    # 整本原样保留
    assert whole_path.exists()
    manga = manga_repo.get("100")
    assert manga is not None and len(manga.files) == 1
    assert manga.files[0].chapter_index == 0


def test_split_offline_manga_reports_failure(
    tmp_path, db_manager, manga_repo: MangaRepository, tag_repo: MangaTagRepository
) -> None:
    """远程已下架的漫画拆分失败并保留整本。"""
    del tag_repo
    root = Path(db_manager.db_dir).parent
    whole_path = _make_whole_manga(manga_repo, root, "100", pages=3)
    client = _FakeSplitClient(REMOTE_EPISODES, page_counts=[1, 2], fail_ids={"100"})
    service = _build_service(db_manager, manga_repo, client)
    context = OperationContext.web("1", "127.0.0.1")

    task = service.operation_task_service.create(
        task_type="split", context=context, detail={"manga_ids": ["100"]}
    )
    service.run(task.id, ["100"], context)

    finished = service.operation_task_service.get(task.id)
    reports = finished.detail["result"]  # type: ignore[union-attr]
    assert reports[0]["status"] == "failed"
    assert "下架" in reports[0]["reason"]
    assert whole_path.exists()


def test_split_downloading_manga_skipped(
    tmp_path, db_manager, manga_repo: MangaRepository, tag_repo: MangaTagRepository
) -> None:
    """正在下载中的漫画跳过拆分并报告。"""
    del tag_repo
    root = Path(db_manager.db_dir).parent
    whole_path = _make_whole_manga(manga_repo, root, "100", pages=3)
    client = _FakeSplitClient(REMOTE_EPISODES, page_counts=[1, 2])
    service = _build_service(db_manager, manga_repo, client, busy_ids={"100"})
    context = OperationContext.web("1", "127.0.0.1")

    task = service.operation_task_service.create(
        task_type="split", context=context, detail={"manga_ids": ["100"]}
    )
    service.run(task.id, ["100"], context)

    finished = service.operation_task_service.get(task.id)
    reports = finished.detail["result"]  # type: ignore[union-attr]
    assert reports[0]["status"] == "skipped"
    assert "下载" in reports[0]["reason"]
    assert whole_path.exists()


def test_start_rejects_over_limit(db_manager, manga_repo: MangaRepository) -> None:
    """单次拆分超过 100 本时拒绝请求。"""
    service = _build_service(
        db_manager, manga_repo, _FakeSplitClient(REMOTE_EPISODES, page_counts=[1, 2])
    )
    with pytest.raises(ValueError, match="100"):
        service.start([str(index) for index in range(101)], OperationContext.system())


def test_run_without_candidates_succeeds_empty(
    tmp_path, db_manager, manga_repo: MangaRepository, tag_repo: MangaTagRepository
) -> None:
    """没有整本候选时任务成功且报告为空。"""
    del tag_repo
    service = _build_service(
        db_manager, manga_repo, _FakeSplitClient(REMOTE_EPISODES, page_counts=[1, 2])
    )
    context = OperationContext.web("1", "127.0.0.1")

    task = service.operation_task_service.create(
        task_type="split", context=context, detail={"manga_ids": None}
    )
    service.run(task.id, None, context)

    finished = service.operation_task_service.get(task.id)
    assert finished is not None and finished.status == "succeeded"
    assert finished.detail is not None
    assert finished.detail["result"] == []
