"""QQ 命令执行器测试共享脚手架。

提供权限管理器、下载管理器替身与带消息捕获的执行器构造函数，
供 test_executor.py 与 test_blacklist_command.py 复用。
"""

from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

from src.command.executor import CommandExecutor
from src.database.repositories import (
    AuditEventRepository,
    MangaRepository,
    MangaTagRepository,
)
from src.service import (
    DownloadQueueService,
    MangaService,
    OperationContext,
    OperationTaskService,
)
from src.service.results import DownloadRequestItem


class AllowAllPermissionManager:
    """测试用权限管理器，允许所有普通命令、删除命令与拉黑命令"""

    def __init__(self, blacklist_allowed: bool = True) -> None:
        self.blacklist_allowed = blacklist_allowed
        self.blacklist_checks: List[str] = []

    @staticmethod
    def check_user_permission(
        user_id: str, group_id: Optional[str], private: bool
    ) -> None:
        """允许所有普通命令。"""
        del user_id, group_id, private

    @staticmethod
    def check_delete_permission(user_id: str) -> None:
        """允许所有删除命令。"""
        del user_id

    def check_blacklist_permission(self, user_id: str) -> bool:
        """记录检查并按配置决定是否放行。"""
        self.blacklist_checks.append(user_id)
        if not self.blacklist_allowed:
            raise ValueError(f"用户 {user_id} 没有拉黑漫画的权限")
        return True


class FakeDownloadManager:
    """仅提供 executor 测试所需属性的下载管理器替身"""

    def __init__(self) -> None:
        self.downloading_mangas: Dict[str, bool] = {}
        self.queued_tasks: Dict[str, Any] = {}
        self.requested: List[str] = []

    def request_download(
        self,
        manga_id: str,
        context: OperationContext,
        notifier: Optional[Any],
    ) -> DownloadRequestItem:
        """记录请求并返回排队结果。"""
        del context, notifier
        self.requested.append(manga_id)
        return DownloadRequestItem(manga_id=manga_id, status="queued", task_id=None)

    def find_active_download(self, manga_id: str) -> Optional[str]:
        """恒定返回无活动任务（隐式返回 None，与真实签名一致）。"""
        del manga_id

    def cancel_download(self, manga_id: str) -> bool:
        """按 queued_tasks 内容模拟取消。"""
        if manga_id not in self.queued_tasks:
            return False
        del self.queued_tasks[manga_id]
        return True

    def cancel_all_downloads(self) -> int:
        """清空队列并返回取消数量。"""
        cancelled_count = len(self.queued_tasks)
        self.queued_tasks.clear()
        return cancelled_count

    def is_download_active(self, manga_id: str) -> bool:
        """与真实实现一致：排队或下载中的漫画视为活动任务。"""
        return manga_id in self.queued_tasks or manga_id in self.downloading_mangas


def build_executor(  # pylint: disable=too-many-arguments
    download_path: str,
    messages: List[str],
    download_manager: Any = None,
    manga_repo: Optional[MangaRepository] = None,
    tag_repo: Optional[MangaTagRepository] = None,
    file_sender: Optional[Callable[..., None]] = None,
    manga_service: Optional[Any] = None,
    blacklist_service: Optional[Any] = None,
    permission_manager: Optional[AllowAllPermissionManager] = None,
    extra_config: Optional[Dict[str, Any]] = None,
) -> CommandExecutor:
    """构造具备消息捕获能力的命令执行器

    extra_config 用于覆盖默认配置项（如 FILE_SEND_BATCH_SIZE）。
    """
    config: Dict[str, Any] = {
        "MANGA_DOWNLOAD_PATH": download_path,
        "FILE_SEND_BATCH_SIZE": 10,
    }
    if extra_config:
        config.update(extra_config)

    def message_sender(
        user_id: str, message: str, group_id: Optional[str], private: bool
    ) -> None:
        del user_id, group_id, private
        messages.append(message)

    return CommandExecutor(
        message_sender=message_sender,
        file_sender=file_sender or (lambda *_args, **_kwargs: None),
        download_manager=download_manager or FakeDownloadManager(),
        config=config,
        self_id_getter=lambda: "bot",
        permission_manager=permission_manager or AllowAllPermissionManager(),
        download_service=DownloadQueueService(
            download_manager or FakeDownloadManager(),
            task_service=SimpleNamespace(  # type: ignore[arg-type]
                find_active_download=lambda _manga_id: None
            ),
        ),
        manga_service=manga_service
        or SimpleNamespace(delete=lambda *_args, **_kwargs: None),
        manga_repo=manga_repo,
        tag_repo=tag_repo,
        blacklist_service=blacklist_service,
    )


def build_manga_service(
    download_path: str,
    manga_repo: MangaRepository,
    tag_repo: MangaTagRepository,
    operation_task_service: OperationTaskService,
    audit_repository: AuditEventRepository,
    download_manager: Any,
    send_conflict_checker: Optional[Callable[[str], bool]] = None,
) -> MangaService:
    """构造使用真实仓储的删除服务，供 executor 删除测试复用"""
    return MangaService(
        manga_repository=manga_repo,
        tag_repository=tag_repo,
        audit_repository=audit_repository,
        operation_task_service=operation_task_service,
        download_root=download_path,
        download_conflict_checker=download_manager.is_download_active,
        send_conflict_checker=send_conflict_checker or (lambda _manga_id: False),
    )


def add_manga_with_pdf(
    manga_repo: MangaRepository,
    tmp_path,
    manga_id: str,
    chapter_count: int,
) -> None:
    """写入测试漫画元数据并生成对应 PDF 文件"""
    pdf_path = tmp_path / f"{manga_id}-标题({chapter_count}章).pdf"
    pdf_path.write_bytes(b"%PDF")
    manga_repo.upsert(
        manga_id=manga_id,
        title=f"标题{manga_id}",
        author="作者",
        chapter_count=chapter_count,
        page_count=100,
    )
    manga_repo.add_file(manga_id, str(pdf_path))
