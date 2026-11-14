"""远程章节检查更新与同步更新服务测试。"""

from typing import List, Optional, Tuple

import pytest
from jmcomic import MissingAlbumPhotoException

from src.database.repositories import (
    AuditEventRepository,
    MangaRepository,
    MangaTagRepository,
    OperationTaskRepository,
    TaskEventRepository,
)
from src.service import MangaUpdateService, OperationContext, OperationTaskService
from src.service.manga_update_service import (
    MangaUpdateError,
    compute_missing_chapters,
)
from src.service.results import DownloadRequestItem


class _FakeAlbum:
    """供远程快照构造的本子替身。"""

    def __init__(self, episodes: List[Tuple[str, str, str]]) -> None:
        self.episode_list = episodes
        self.name = "远程漫画"
        self.authors: List[str] = ["作者"]
        self.tags: List[str] = ["标签"]
        self.description = "简介"
        self.page_count = 0
        self.pub_date = ""
        self.update_date = ""
        self.works: List[str] = []
        self.actors: List[str] = []


class _FakeRemoteClient:
    """返回固定远程章节的搜索客户端替身。"""

    def __init__(
        self,
        episodes: List[Tuple[str, str, str]],
        fail_ids: Optional[set] = None,
    ) -> None:
        self.episodes = episodes
        self.fail_ids = fail_ids or set()

    def search_author(self, author: str, page: int = 1):
        raise NotImplementedError

    def get_album_detail(self, album_id: str) -> _FakeAlbum:
        if album_id in self.fail_ids:
            raise MissingAlbumPhotoException("下架", {"album_id": album_id})
        return _FakeAlbum(self.episodes)


class _FakeDownloadQueue:
    """记录同步更新入队请求的队列替身；任务经真实任务服务创建。"""

    def __init__(self, task_service=None) -> None:
        self.task_service = task_service
        self.requests: List[Tuple[str, int]] = []

    def request_sync_update(
        self, manga_id: str, context, missing_count: int, notifier=None
    ) -> DownloadRequestItem:
        self.requests.append((manga_id, missing_count))
        if self.task_service is not None:
            task = self.task_service.create(
                "download",
                context,
                manga_id=manga_id,
                summary=f"同步更新缺失章节（{missing_count} 章）",
                detail={"mode": "sync_missing"},
            )
            task_id = task.id
        else:
            task_id = "t-1"
        return DownloadRequestItem(manga_id=manga_id, status="queued", task_id=task_id)

    def cancel_download(self, manga_id: str) -> bool:
        del manga_id
        return False

    def cancel_all_downloads(self) -> int:
        return 0

    def find_active_download(self, manga_id: str) -> Optional[str]:
        del manga_id
        return None

    def request_download(self, manga_id: str, context, notifier) -> DownloadRequestItem:
        del manga_id, context, notifier
        return DownloadRequestItem(manga_id="x", status="queued", task_id=None)

    def enqueue_existing_task(self, manga_id, task_id, context=None, mode="album"):
        del manga_id, task_id, context, mode
        return True

    def pause(self) -> bool:
        return False

    def resume(self) -> bool:
        return False

    def is_paused(self) -> bool:
        return False


def _build_task_service(db_manager) -> OperationTaskService:
    return OperationTaskService(
        OperationTaskRepository(db_manager),
        TaskEventRepository(db_manager),
        AuditEventRepository(db_manager),
    )


def _write_pdf(path, pages: int = 1) -> None:
    """生成仅含空白页的最小合法 PDF。"""
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=72, height=72)
    with open(path, "wb") as stream:
        writer.write(stream)
    writer.close()


def _build_service(
    db_manager,
    manga_repo: MangaRepository,
    client: _FakeRemoteClient,
) -> MangaUpdateService:
    task_service = _build_task_service(db_manager)
    return MangaUpdateService(
        manga_repository=manga_repo,
        audit_repository=AuditEventRepository(db_manager),
        operation_task_service=task_service,
        download_queue=_FakeDownloadQueue(task_service),
        client_factory=lambda: client,
    )


REMOTE_EPISODES = [
    ("111", "1", "第一章"),
    ("222", "2", "第二章"),
    ("333", "3", "第三章"),
]


class TestComputeMissingChapters:
    """compute_missing_chapters 章节对比纯函数测试。"""

    def test_missing_by_photo_id(self) -> None:
        class _File:
            def __init__(self, status: str, chapter_index: int, photo_id) -> None:
                self.status = status
                self.chapter_index = chapter_index
                self.photo_id = photo_id

        files = [
            _File("ready", 1, "111"),
            _File("ready", 2, "222"),
        ]
        missing, cannot_compare = compute_missing_chapters(REMOTE_EPISODES, files)
        assert cannot_compare is False
        assert [chapter["photo_id"] for chapter in missing] == ["333"]

    def test_whole_record_cannot_compare(self) -> None:
        class _File:
            status = "ready"
            chapter_index = 0
            photo_id = None

        missing, cannot_compare = compute_missing_chapters(REMOTE_EPISODES, [_File()])
        assert cannot_compare is True
        assert [chapter["photo_id"] for chapter in missing] == ["111", "222", "333"]

    def test_non_ready_files_ignored(self) -> None:
        class _File:
            def __init__(self, status: str, chapter_index: int, photo_id) -> None:
                self.status = status
                self.chapter_index = chapter_index
                self.photo_id = photo_id

        files = [_File("missing", 1, "111")]
        missing, cannot_compare = compute_missing_chapters(REMOTE_EPISODES, files)
        assert cannot_compare is False
        assert len(missing) == 3


def test_check_update_reports_missing_and_refreshes_metadata(
    tmp_path, db_manager, manga_repo: MangaRepository, tag_repo: MangaTagRepository
) -> None:
    """检查更新应返回缺失清单、刷新 remote_metadata 并写审计。"""
    del tag_repo
    manga_repo.upsert("100", "本地漫画", "作者", chapter_count=2, page_count=2)
    manga_repo.upsert("404", "已下架漫画", "作者", chapter_count=1, page_count=1)
    manga_repo.upsert("300", "整本漫画", "作者", chapter_count=3, page_count=1)
    _write_pdf(tmp_path / "300-整本.pdf")
    manga_repo.add_file("300", str(tmp_path / "300-整本.pdf"))
    service = _build_service(
        db_manager,
        manga_repo,
        _FakeRemoteClient(REMOTE_EPISODES, fail_ids={"404"}),
    )
    context = OperationContext.web("1", "127.0.0.1")

    report = service.check_update("100", context)
    assert report["remote_count"] == 3
    assert report["local_count"] == 0
    assert report["cannot_compare"] is False
    assert [chapter["photo_id"] for chapter in report["missing_chapters"]] == [
        "111",
        "222",
        "333",
    ]
    assert all(chapter["downloaded"] is False for chapter in report["remote_chapters"])
    refreshed = manga_repo.get("100")
    assert refreshed is not None and refreshed.remote_metadata is not None
    assert refreshed.remote_metadata["chapter_count"] == 3

    events = AuditEventRepository(db_manager).list()
    assert any(event.event_type == "manga.update_checked" for event in events)

    whole_report = service.check_update("300", context, write_audit=False)
    assert whole_report["cannot_compare"] is True
    assert whole_report["local_count"] == 1

    with pytest.raises(MangaUpdateError) as exc_info:
        service.check_update("404", context, write_audit=False)
    assert exc_info.value.error_code == "JM_ALBUM_NOT_FOUND"

    with pytest.raises(MangaUpdateError) as exc_info:
        service.check_update("999", context, write_audit=False)
    assert exc_info.value.error_code == "MANGA_NOT_FOUND"


def test_request_sync_update_enqueues_missing_only(
    tmp_path, db_manager, manga_repo: MangaRepository, tag_repo: MangaTagRepository
) -> None:
    """同步更新只对存在缺失的漫画入队；无缺失返回 ALREADY_UP_TO_DATE。"""
    del tag_repo
    manga_repo.upsert("100", "章节漫画", "作者", chapter_count=3, page_count=2)
    chapter_dir = tmp_path / "100"
    chapter_dir.mkdir()
    _write_pdf(chapter_dir / "100-c1.pdf")
    manga_repo.add_chapter_file(
        "100",
        1,
        str(chapter_dir / "100-c1.pdf"),
        1,
        photo_id="111",
        chapter_title="第一章",
    )
    service = _build_service(
        db_manager,
        manga_repo,
        _FakeRemoteClient(REMOTE_EPISODES, fail_ids={"404"}),
    )
    context = OperationContext.web("1", "127.0.0.1")

    result = service.request_sync_update("100", context)
    assert result["status"] == "queued"
    assert result["task_id"]

    tasks = OperationTaskRepository(db_manager).list()
    sync_tasks = [
        task
        for task in tasks
        if task.detail and task.detail.get("mode") == "sync_missing"
    ]
    assert len(sync_tasks) == 1
    assert sync_tasks[0].summary == "同步更新缺失章节（2 章）"

    # 补齐全部章节后再次同步 → ALREADY_UP_TO_DATE
    for photo_id, index, title in REMOTE_EPISODES:
        _write_pdf(chapter_dir / f"100-c{index}.pdf")
        manga_repo.add_chapter_file(
            "100",
            int(index),
            str(chapter_dir / f"100-c{index}.pdf"),
            1,
            photo_id=photo_id,
            chapter_title=title,
        )
    with pytest.raises(MangaUpdateError) as exc_info:
        service.request_sync_update("100", context)
    assert exc_info.value.error_code == "ALREADY_UP_TO_DATE"

    # 整本记录无法章节化比对 → MANGA_NOT_CHAPTERIZED
    manga_repo.upsert("300", "整本漫画", "作者", chapter_count=3, page_count=1)
    _write_pdf(tmp_path / "300-整本.pdf")
    manga_repo.add_file("300", str(tmp_path / "300-整本.pdf"))
    with pytest.raises(MangaUpdateError) as exc_info:
        service.request_sync_update("300", context)
    assert exc_info.value.error_code == "MANGA_NOT_CHAPTERIZED"


def test_run_batch_check_writes_report_and_succeeds(
    tmp_path, db_manager, manga_repo: MangaRepository, tag_repo: MangaTagRepository
) -> None:
    """批量检查更新应逐本生成报告、按缺失数排序并回写任务 detail。"""
    del tag_repo
    manga_repo.upsert("100", "章节漫画", "作者", chapter_count=3, page_count=0)
    manga_repo.upsert("200", "整本漫画", "作者", chapter_count=1, page_count=1)
    _write_pdf(tmp_path / "200-整本.pdf")
    manga_repo.add_file("200", str(tmp_path / "200-整本.pdf"))
    service = _build_service(
        db_manager,
        manga_repo,
        _FakeRemoteClient(REMOTE_EPISODES, fail_ids={"404"}),
    )
    context = OperationContext.web("1", "127.0.0.1")

    task = service.operation_task_service.create(
        task_type="check_update", context=context, detail={"manga_ids": ["100", "200"]}
    )
    service.run_batch_check(task.id, ["100", "200"], context)

    finished = service.operation_task_service.get(task.id)
    assert finished is not None and finished.status == "succeeded"
    assert finished.detail is not None
    reports = finished.detail["result"]
    # 两本均缺 3 章（整本记录按无法比对计入全部缺失），并列时按漫画ID升序
    assert [report["manga_id"] for report in reports] == ["100", "200"]
    assert reports[0]["missing_count"] == 3
    assert reports[1]["missing_count"] == 3
    assert reports[0]["error"] is None
