"""WebUI 漫画与任务只读查询服务。"""

from dataclasses import dataclass, replace
from datetime import datetime
from math import ceil
from typing import Any, Dict, Generic, Optional, TypeVar

from src.database.models import Manga, MangaFile, OperationTask
from src.database.repositories import (
    AuditEventRepository,
    FavoriteRepository,
    FolderRepository,
    MangaBlacklistRepository,
    MangaRepository,
    MangaTagRepository,
    OperationTaskRepository,
)

T = TypeVar("T")


@dataclass(frozen=True)
class PageResult(Generic[T]):
    """统一分页结果。"""

    items: tuple[T, ...]
    page: int
    page_size: int
    total: int
    pages: int


@dataclass(frozen=True)
class AuditEventResult:
    """审计公开摘要；不回传任意元数据、请求正文或内部异常。"""

    id: int
    event_type: str
    source: str
    result: str
    actor_user_id: Optional[str]
    actor_group_id: Optional[str]
    client_ip: Optional[str]
    target_type: Optional[str]
    target_id: Optional[str]
    error_code: Optional[str]
    created_at: datetime


class AuditQueryService:
    """提供认证后可查看的分页审计摘要。"""

    def __init__(self, repository: AuditEventRepository) -> None:
        self.repository = repository

    def list(
        self,
        page: int,
        page_size: int,
        event_type: Optional[str],
        source: Optional[str],
    ) -> PageResult[AuditEventResult]:
        """查询审计记录，并显式限定浏览器可见字段。"""
        events, total = self.repository.search(page, page_size, event_type, source)
        return PageResult(
            items=tuple(
                AuditEventResult(
                    id=event.id,
                    event_type=event.event_type,
                    source=event.source,
                    result=event.result,
                    actor_user_id=event.actor_user_id,
                    actor_group_id=event.actor_group_id,
                    client_ip=event.client_ip,
                    target_type=event.target_type,
                    target_id=event.target_id,
                    error_code=event.error_code,
                    created_at=event.created_at,
                )
                for event in events
            ),
            page=page,
            page_size=page_size,
            total=total,
            pages=ceil(total / page_size),
        )


@dataclass(frozen=True)
class MangaFileResult:
    """可安全返回浏览器的漫画文件摘要。"""

    id: int
    display_name: str
    file_size_bytes: int
    page_count: int
    status: str
    # 章节化字段：chapter_index 0 表示旧整本合并文件，章节从 1 开始
    chapter_index: int = 0
    chapter_title: Optional[str] = None
    photo_id: Optional[str] = None


@dataclass(frozen=True)
class MangaResult:  # pylint: disable=too-many-instance-attributes
    """可安全返回浏览器的漫画详情。"""

    id: str
    title: str
    author: str
    description: Optional[str]
    chapter_count: int
    page_count: int
    status: str
    downloaded_at: datetime
    updated_at: datetime
    tags: tuple[str, ...]
    files: tuple[MangaFileResult, ...]
    is_favorite: bool = False
    is_blacklisted: bool = False
    remote_metadata: Optional[Dict[str, Any]] = None
    # 漫画所在的本地自定义文件夹 ID 列表（详情接口返回，列表接口不填）
    folder_ids: tuple[int, ...] = ()
    # 整本汇总进度：就绪章节数（整本记录计为 1）与已读完章节数
    ready_chapter_count: int = 0
    chapters_read: int = 0


@dataclass(frozen=True)
class OperationTaskResult:  # pylint: disable=too-many-instance-attributes
    """可安全返回浏览器的持久化任务详情。"""

    id: str
    task_type: str
    source: str
    status: str
    stage: str
    progress: Optional[int]
    manga_id: Optional[str]
    summary: str
    error_code: Optional[str]
    error_message: Optional[str]
    created_at: datetime
    started_at: Optional[datetime]
    updated_at: datetime
    finished_at: Optional[datetime]
    # 任务执行参数（如批量检查更新报告），无参数任务为 None
    detail: Optional[Dict[str, Any]] = None


class MangaQueryService:
    """提供漫画分页和详情只读查询。"""

    def __init__(  # pylint: disable=too-many-arguments
        self,
        manga_repository: MangaRepository,
        tag_repository: MangaTagRepository,
        favorite_repository: Optional[FavoriteRepository] = None,
        blacklist_repository: Optional[MangaBlacklistRepository] = None,
        folder_repository: Optional[FolderRepository] = None,
    ) -> None:
        self.manga_repository = manga_repository
        self.tag_repository = tag_repository
        self.favorite_repository = (
            favorite_repository
            if favorite_repository is not None
            else FavoriteRepository(manga_repository.db_manager)
        )
        self.blacklist_repository = (
            blacklist_repository
            if blacklist_repository is not None
            else MangaBlacklistRepository(manga_repository.db_manager)
        )
        self.folder_repository = (
            folder_repository
            if folder_repository is not None
            else FolderRepository(manga_repository.db_manager)
        )

    def _to_result(self, manga: Manga, chapters_read: int = 0) -> MangaResult:
        return MangaResult(
            id=manga.id,
            title=manga.title,
            author=manga.author,
            description=manga.description,
            remote_metadata=manga.remote_metadata,
            chapter_count=manga.chapter_count,
            page_count=manga.page_count,
            status=manga.status,
            downloaded_at=manga.downloaded_at,
            updated_at=manga.updated_at,
            tags=tuple(self.tag_repository.list_for_manga(manga.id)),
            files=tuple(self._file_to_result(item) for item in manga.files),
            ready_chapter_count=self._ready_chapter_count(manga),
            chapters_read=chapters_read,
        )

    @staticmethod
    def _ready_chapter_count(manga: Manga) -> int:
        """统计就绪章节数：正章节计数；仅整本记录时计为 1。"""
        ready_files = [f for f in manga.files if f.status == "ready"]
        chapter_count = len([f for f in ready_files if f.chapter_index > 0])
        if chapter_count > 0:
            return chapter_count
        return 1 if ready_files else 0

    @staticmethod
    def _file_to_result(manga_file: MangaFile) -> MangaFileResult:
        return MangaFileResult(
            id=manga_file.id,
            display_name=manga_file.display_name,
            file_size_bytes=manga_file.file_size_bytes,
            page_count=manga_file.page_count,
            status=manga_file.status,
            chapter_index=manga_file.chapter_index,
            chapter_title=manga_file.chapter_title,
            photo_id=manga_file.photo_id,
        )

    def list(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        page: int,
        page_size: int,
        search: Optional[str],
        status: Optional[str],
        tag: Optional[str],
        sort: str,
        order: str = "desc",
        favorite_only: bool = False,
        unfavorite_only: bool = False,
        admin_id: int = 1,
        history_only: bool = False,
        blacklist_only: bool = False,
        folder_id: Optional[int] = None,
    ) -> PageResult[MangaResult]:
        """按受控条件分页查询漫画。"""
        mangas, total = self.manga_repository.search(
            page,
            page_size,
            search,
            status,
            tag,
            sort,
            order,
            favorite_owner_id=str(admin_id) if favorite_only else None,
            unfavorite_owner_id=str(admin_id) if unfavorite_only else None,
            folder_id=folder_id,
            history_only=history_only,
            blacklist_only=blacklist_only,
        )
        manga_ids = [manga.id for manga in mangas]
        favorite_ids = self.favorite_repository.ids_for_mangas(
            "web_admin", str(admin_id), manga_ids
        )
        blacklisted_ids = self.blacklist_repository.ids_for_mangas(manga_ids)
        read_counts = self.manga_repository.reading_summary_for_mangas(manga_ids)
        return PageResult(
            items=tuple(
                replace(
                    self._to_result(manga, read_counts.get(manga.id, 0)),
                    is_favorite=manga.id in favorite_ids,
                    is_blacklisted=manga.id in blacklisted_ids,
                )
                for manga in mangas
            ),
            page=page,
            page_size=page_size,
            total=total,
            pages=ceil(total / page_size),
        )

    def get(self, manga_id: str, admin_id: int = 1) -> Optional[MangaResult]:
        """按漫画 ID 查询公开详情。"""
        manga = self.manga_repository.get(manga_id, include_deleted=True)
        if manga is None:
            return None
        read_counts = self.manga_repository.reading_summary_for_mangas([manga_id])
        return replace(
            self._to_result(manga, read_counts.get(manga_id, 0)),
            is_favorite=self.favorite_repository.get(
                "web_admin", str(admin_id), manga_id
            )
            is not None,
            is_blacklisted=self.blacklist_repository.exists(manga_id),
            folder_ids=tuple(self.folder_repository.folders_for_manga(manga_id)),
        )


class TaskQueryService:
    """提供操作任务分页和详情只读查询。"""

    def __init__(self, task_repository: OperationTaskRepository) -> None:
        self.task_repository = task_repository

    @staticmethod
    def _to_result(task: OperationTask) -> OperationTaskResult:
        return OperationTaskResult(
            id=task.id,
            task_type=task.task_type,
            source=task.source,
            status=task.status,
            stage=task.stage,
            progress=task.progress,
            manga_id=task.manga_id,
            summary=task.summary,
            error_code=task.error_code,
            error_message=task.error_message,
            created_at=task.created_at,
            started_at=task.started_at,
            updated_at=task.updated_at,
            finished_at=task.finished_at,
            detail=task.detail,
        )

    def list(
        self,
        page: int,
        page_size: int,
        task_type: Optional[str],
        status: Optional[str],
        manga_id: Optional[str],
        created_after: Optional[datetime] = None,
        created_before: Optional[datetime] = None,
    ) -> PageResult[OperationTaskResult]:
        """按受控条件分页查询任务。"""
        tasks, total = self.task_repository.search(
            page, page_size, task_type, status, manga_id, created_after, created_before
        )
        return PageResult(
            items=tuple(self._to_result(task) for task in tasks),
            page=page,
            page_size=page_size,
            total=total,
            pages=ceil(total / page_size),
        )

    def get(self, task_id: str) -> Optional[OperationTaskResult]:
        """按任务 ID 查询公开详情。"""
        task = self.task_repository.get(task_id)
        return self._to_result(task) if task is not None else None
