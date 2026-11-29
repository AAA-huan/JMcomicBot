"""WebUI 只读查询服务测试：分页、筛选、标记与任务查询。"""

from datetime import datetime, timedelta

from src.database.models import utc_now
from src.database.repositories import (
    FavoriteRepository,
    FolderRepository,
    MangaBlacklistRepository,
    MangaRepository,
    MangaTagRepository,
    OperationTaskRepository,
)
from src.service.operation_context import OperationContext
from src.service.query_service import MangaQueryService, TaskQueryService


def _build_query_service(manga_repo: MangaRepository) -> MangaQueryService:
    """构造使用真实仓储的漫画查询服务。"""
    return MangaQueryService(manga_repo, MangaTagRepository(manga_repo.db_manager))


def _add_manga(
    manga_repo: MangaRepository,
    manga_id: str,
    title: str,
    status=None,
    chapter_count: int = 1,
) -> None:
    if status is not None:
        manga_repo.upsert(manga_id, title, "作者", chapter_count, 10, status=status)
    else:
        manga_repo.upsert(manga_id, title, "作者", chapter_count, 10)


def _add_whole_file(
    manga_repo: MangaRepository, tmp_path, manga_id: str, pages: int = 10
):
    pdf_path = tmp_path / f"{manga_id}-标题({pages}页).pdf"
    pdf_path.write_bytes(b"%PDF")
    manga_repo.add_file(manga_id, str(pdf_path), pages)


def test_list_paginates_with_desc_order_by_default(
    manga_repo, db_manager, tmp_path
) -> None:
    _add_manga(manga_repo, "100", "甲")
    _add_manga(manga_repo, "200", "乙")
    service = _build_query_service(manga_repo)

    result = service.list(
        1, 1, search=None, status=None, tag=None, sort="downloaded_at"
    )

    assert result.total == 2
    assert result.pages == 2
    assert result.page_size == 1
    assert [item.id for item in result.items] == ["200"]

    second = service.list(
        2, 1, search=None, status=None, tag=None, sort="downloaded_at"
    )
    assert [item.id for item in second.items] == ["100"]


def test_list_search_and_status_filters(manga_repo) -> None:
    _add_manga(manga_repo, "100", "科幻漫画")
    _add_manga(manga_repo, "200", "恋爱漫画", status="favorited")
    service = _build_query_service(manga_repo)

    by_search = service.list(
        1, 20, search="科幻", status=None, tag=None, sort="downloaded_at"
    )
    assert [item.id for item in by_search.items] == ["100"]

    by_status = service.list(
        1, 20, search=None, status="favorited", tag=None, sort="downloaded_at"
    )
    assert [item.id for item in by_status.items] == ["200"]


def test_list_tag_filter(manga_repo, db_manager) -> None:
    _add_manga(manga_repo, "100", "甲")
    MangaTagRepository(db_manager).add("恋爱", "100")
    _add_manga(manga_repo, "200", "乙")
    service = _build_query_service(manga_repo)

    result = service.list(
        1, 20, search=None, status=None, tag="恋爱", sort="downloaded_at"
    )

    assert [item.id for item in result.items] == ["100"]
    assert result.items[0].tags == ("恋爱",)


def test_list_favorite_and_blacklist_flags_and_filters(manga_repo, db_manager) -> None:
    favorite_repo = FavoriteRepository(db_manager)
    blacklist_repo = MangaBlacklistRepository(db_manager)
    _add_manga(manga_repo, "100", "已收藏")
    _add_manga(manga_repo, "200", "已拉黑")
    _add_manga(manga_repo, "300", "普通")
    favorite_repo.set_favorite("web_admin", "1", "100", True)
    blacklist_repo.add("200", None, None, "system", None)
    service = _build_query_service(manga_repo)

    result = service.list(
        1, 20, search=None, status=None, tag=None, sort="downloaded_at"
    )
    flags = {item.id: (item.is_favorite, item.is_blacklisted) for item in result.items}
    assert flags == {"100": (True, False), "200": (False, True), "300": (False, False)}

    favorite_only = service.list(
        1,
        20,
        search=None,
        status=None,
        tag=None,
        sort="downloaded_at",
        favorite_only=True,
    )
    assert [item.id for item in favorite_only.items] == ["100"]

    blacklist_only = service.list(
        1,
        20,
        search=None,
        status=None,
        tag=None,
        sort="downloaded_at",
        blacklist_only=True,
    )
    assert [item.id for item in blacklist_only.items] == ["200"]

    unfavorite_only = service.list(
        1,
        20,
        search=None,
        status=None,
        tag=None,
        sort="downloaded_at",
        unfavorite_only=True,
    )
    assert {item.id for item in unfavorite_only.items} == {"200", "300"}


def test_list_folder_filter(manga_repo, db_manager, tmp_path) -> None:
    folder_repo = FolderRepository(db_manager)
    folder = folder_repo.create("分组")
    _add_manga(manga_repo, "100", "在夹内")
    _add_manga(manga_repo, "200", "在夹外")
    folder_repo.add_members(folder.id, ["100"])
    service = _build_query_service(manga_repo)

    result = service.list(
        1,
        20,
        search=None,
        status=None,
        tag=None,
        sort="downloaded_at",
        folder_id=folder.id,
    )

    assert [item.id for item in result.items] == ["100"]


def test_list_history_only_uses_read_time(manga_repo, db_manager, tmp_path) -> None:
    """history_only 只返回有阅读进度的漫画，且列表不带 folder_ids 明细。"""
    _add_manga(manga_repo, "100", "读过的")
    _add_manga(manga_repo, "200", "没读的")
    _add_whole_file(manga_repo, tmp_path, "100")
    file_id = manga_repo.get("100").files[0].id
    from src.database.repositories import ReadingProgressRepository

    progress_repo = ReadingProgressRepository(db_manager)
    progress_repo.upsert(
        manga_file_id=file_id, page_number=1, page_count=10, percent=0.1
    )
    service = _build_query_service(manga_repo)

    result = service.list(
        1,
        20,
        search=None,
        status=None,
        tag=None,
        sort="downloaded_at",
        history_only=True,
    )

    assert [item.id for item in result.items] == ["100"]
    assert result.items[0].folder_ids == ()


def test_ready_chapter_count_counts_chapter_files(
    manga_repo, db_manager, tmp_path
) -> None:
    """章节化记录的就绪章节数按正章节计数；整本记录计为 1。"""
    _add_manga(manga_repo, "100", "章节漫画", chapter_count=2)
    _add_manga(manga_repo, "200", "整本漫画", chapter_count=1)
    chapter_one = tmp_path / "100-c1.pdf"
    chapter_two = tmp_path / "100-c2.pdf"
    chapter_one.write_bytes(b"%PDF")
    chapter_two.write_bytes(b"%PDF")
    manga_repo.add_chapter_file(
        "100", 1, str(chapter_one), 5, photo_id="111", chapter_title="第一章"
    )
    manga_repo.add_chapter_file(
        "100", 2, str(chapter_two), 7, photo_id="222", chapter_title="第二章"
    )
    whole = tmp_path / "200-整本.pdf"
    whole.write_bytes(b"%PDF")
    manga_repo.add_file("200", str(whole), 2)
    service = _build_query_service(manga_repo)

    detail = service.get("100")
    whole_detail = service.get("200")

    assert detail.ready_chapter_count == 2
    assert whole_detail.ready_chapter_count == 1


def test_get_returns_detail_with_flags_and_folder_ids(
    manga_repo, db_manager, tmp_path
) -> None:
    _add_manga(manga_repo, "100", "详情漫画")
    _add_whole_file(manga_repo, tmp_path, "100")
    FavoriteRepository(db_manager).set_favorite("web_admin", "1", "100", True)
    MangaBlacklistRepository(db_manager).add("100", None, None, "system", None)
    folder_repo = FolderRepository(db_manager)
    folder = folder_repo.create("分组")
    folder_repo.add_members(folder.id, ["100"])
    service = _build_query_service(manga_repo)

    detail = service.get("100", admin_id=1)

    assert detail is not None
    assert detail.title == "详情漫画"
    assert detail.is_favorite is True
    assert detail.is_blacklisted is True
    assert detail.folder_ids == (folder.id,)
    assert detail.files[0].page_count == 10
    assert detail.chapters_read == 0

    assert service.get("99999") is None


def test_get_includes_deleted_manga_for_admin_view(
    manga_repo, db_manager, tmp_path
) -> None:
    """详情查询包含已删除记录，供黑名单筛选页展示。"""
    _add_manga(manga_repo, "100", "已删除")
    manga_repo.mark_manga_deleting("100")
    manga_repo.mark_manga_deleted("100")
    service = _build_query_service(manga_repo)

    detail = service.get("100")

    assert detail is not None
    assert detail.status == "deleted"


def test_task_query_service_lists_and_maps_results(db_manager) -> None:
    task_repo = OperationTaskRepository(db_manager)
    task_service_repo = task_repo
    task = task_service_repo.create(
        task_type="download",
        source="web",
        requested_by="admin",
        manga_id="100",
    )
    service = TaskQueryService(task_repo)

    result = service.list(1, 20, task_type=None, status=None, manga_id=None)

    assert result.total == 1
    item = result.items[0]
    assert item.id == task.id
    assert item.task_type == "download"
    assert item.summary == "下载漫画 100"

    by_manga = service.list(1, 20, task_type=None, status=None, manga_id="100")
    assert by_manga.total == 1
    none_by_manga = service.list(1, 20, task_type=None, status=None, manga_id="999")
    assert none_by_manga.total == 0

    assert service.get(task.id).manga_id == "100"
    assert service.get("missing-task") is None


def test_task_query_filters_by_time_window(db_manager) -> None:
    """created_after/before 过滤按创建时间裁剪结果。"""
    task_repo = OperationTaskRepository(db_manager)
    task_repo.create("scan", "system")
    service = TaskQueryService(task_repo)
    now = utc_now()

    recent = service.list(
        1,
        20,
        task_type=None,
        status=None,
        manga_id=None,
        created_after=now - timedelta(minutes=1),
        created_before=now + timedelta(minutes=1),
    )
    assert recent.total == 1

    future_only = service.list(
        1,
        20,
        task_type=None,
        status=None,
        manga_id=None,
        created_after=now + timedelta(hours=1),
    )
    assert future_only.total == 0


def test_operation_context_is_not_required_by_query_services(manga_repo) -> None:
    """查询服务为纯只读，不依赖操作上下文类型。"""
    service = _build_query_service(manga_repo)
    assert isinstance(service, MangaQueryService)
    assert OperationContext.system().source == "system"
