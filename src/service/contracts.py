"""QQ 命令与未来 Web API 共用的应用服务协议。"""

from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol

from src.database.models import ReadingSetting
from src.service.operation_context import OperationContext
from src.service.query_service import PageResult
from src.service.results import (
    BatchTaskResult,
    BlacklistBatchResult,
    BlacklistOutcome,
    DataExportResult,
    DownloadCancellationResult,
    DownloadPrepareResult,
    DownloadRequestItem,
    DownloadRequestResult,
    ImportPreview,
    MangaBlacklistItem,
    TaskCancellationResult,
    TaskResult,
)


class DownloadNotifier(Protocol):
    """下载过程通知回调；不传表示静默（Web/系统来源）。"""

    def message(self, text: str) -> None:
        """发送一条文本通知。"""
        raise NotImplementedError

    def file(self, file_path: str) -> None:
        """发送一个文件通知。"""
        raise NotImplementedError


class DownloadedChecker(Protocol):
    """下载入口共用的本地已下载判定，避免服务直接依赖具体仓储。"""

    def is_downloaded(self, manga_id: str) -> bool:
        """判断漫画是否已下载且本地文件实际存在。"""
        raise NotImplementedError

    def are_downloaded(self, manga_ids: List[str]) -> Dict[str, bool]:
        """批量判断漫画是否已下载，返回与请求 ID 对应的状态映射。"""
        raise NotImplementedError


class DownloadQueueGateway(Protocol):
    """下载应用服务依赖的最小队列能力。"""

    def cancel_download(self, manga_id: str) -> bool:
        """取消单个排队任务。"""
        raise NotImplementedError

    def cancel_all_downloads(self) -> int:
        """取消全部排队任务。"""
        raise NotImplementedError

    def find_active_download(self, manga_id: str) -> Optional[str]:
        """返回内存中活动下载任务的 ID，无活动任务时返回 None。"""
        raise NotImplementedError

    def request_download(
        self,
        manga_id: str,
        context: OperationContext,
        notifier: Optional[DownloadNotifier],
    ) -> DownloadRequestItem:
        """请求下载单个漫画并返回入队结果。"""
        raise NotImplementedError

    def enqueue_existing_task(
        self,
        manga_id: str,
        task_id: str,
        context: Optional[OperationContext] = None,
        mode: str = "album",
    ) -> bool:
        """把既有任务记录重新装入内存队列（批量重试与启动续传共用）。"""
        raise NotImplementedError

    def request_sync_update(
        self,
        manga_id: str,
        context: OperationContext,
        missing_count: int,
        notifier: Optional[DownloadNotifier] = None,
    ) -> DownloadRequestItem:
        """请求同步更新：只补缺失章节，绕过整本已下载拦截。"""
        raise NotImplementedError

    def pause(self) -> bool:
        """暂停下载队列，返回状态是否发生变化。"""
        raise NotImplementedError

    def resume(self) -> bool:
        """恢复下载队列，返回状态是否发生变化。"""
        raise NotImplementedError

    def is_paused(self) -> bool:
        """返回下载队列是否暂停。"""
        raise NotImplementedError


class DownloadService(Protocol):
    """下载任务应用服务接口。"""

    def cancel(self, manga_ids: List[str]) -> DownloadCancellationResult:
        """取消指定漫画的排队任务。"""
        raise NotImplementedError

    def cancel_all(self) -> DownloadCancellationResult:
        """取消全部排队任务。"""
        raise NotImplementedError

    def request(
        self,
        manga_ids: List[str],
        context: OperationContext,
        notifier: Optional[DownloadNotifier] = None,
    ) -> DownloadRequestResult:
        """校验、去重并请求下载。"""
        raise NotImplementedError

    def prepare(self, manga_ids: List[str]) -> DownloadPrepareResult:
        """同步预检批量下载，返回待入队与重复条目。"""
        raise NotImplementedError

    def enqueue_pending(
        self,
        manga_ids: List[str],
        context: OperationContext,
        notifier: Optional[DownloadNotifier] = None,
    ) -> DownloadRequestResult:
        """把预检通过的漫画逐个加入下载队列。"""
        raise NotImplementedError

    def pause(self) -> bool:
        """暂停下载队列，返回状态是否发生变化。"""
        raise NotImplementedError

    def resume(self) -> bool:
        """恢复下载队列，返回状态是否发生变化。"""
        raise NotImplementedError

    def is_paused(self) -> bool:
        """返回下载队列是否暂停。"""
        raise NotImplementedError

    def cancel_task(self, task_id: str) -> TaskCancellationResult:
        """取消尚未开始的下载任务。"""
        raise NotImplementedError

    def cancel_queued_tasks(self) -> int:
        """取消全部尚未开始的下载任务，返回取消数量。"""
        raise NotImplementedError

    def cancel_tasks(self, task_ids: List[str]) -> BatchTaskResult:
        """批量取消排队中的下载任务，逐项返回状态。"""
        raise NotImplementedError

    def retry_tasks(
        self, task_ids: List[str], context: OperationContext
    ) -> BatchTaskResult:
        """批量重试失败/中断的下载任务，复用原任务记录重新入队。"""
        raise NotImplementedError


class MangaBlacklistService(Protocol):
    """漫画黑名单应用服务接口。"""

    def add(
        self,
        manga_id: str,
        reason: Optional[str] = None,
        context: Optional[OperationContext] = None,
        *,
        cascade_delete: bool = True,
    ) -> BlacklistOutcome:
        """拉黑漫画，已存在时幂等返回。"""
        raise NotImplementedError

    def remove(
        self,
        manga_id: str,
        context: Optional[OperationContext] = None,
    ) -> BlacklistOutcome:
        """解除拉黑，不在黑名单时幂等返回。"""
        raise NotImplementedError

    def add_batch(
        self,
        manga_ids: List[str],
        reason: Optional[str] = None,
        context: Optional[OperationContext] = None,
    ) -> BlacklistBatchResult:
        """批量拉黑漫画。"""
        raise NotImplementedError

    def remove_batch(
        self,
        manga_ids: List[str],
        context: Optional[OperationContext] = None,
    ) -> BlacklistBatchResult:
        """批量解除拉黑。"""
        raise NotImplementedError

    def is_blacklisted(self, manga_id: str) -> bool:
        """判断漫画是否在黑名单中。"""
        raise NotImplementedError

    def list_blacklisted(
        self,
        page: int,
        page_size: int,
        search: Optional[str] = None,
    ) -> PageResult[MangaBlacklistItem]:
        """分页查询黑名单。"""
        raise NotImplementedError


class ReadingSettingService(Protocol):
    """阅读器偏好设置应用服务接口。"""

    def get_or_default(self, admin_id: int) -> ReadingSetting:
        """查询设置；未保存时返回全默认值且不落库。"""
        raise NotImplementedError

    def upsert(
        self,
        admin_id: int,
        payload: Dict[str, Any],
        context: Optional[OperationContext] = None,
    ) -> ReadingSetting:
        """整体更新设置，未传字段保留原值。"""
        raise NotImplementedError


class DataMigrationService(Protocol):
    """数据库导出与导入应用服务接口。"""

    def export_data(
        self, context: Optional[OperationContext] = None
    ) -> DataExportResult:
        """生成包含整库快照与一致性记录的 zip。"""
        raise NotImplementedError

    def validate_import(self, zip_source: bytes | Path) -> ImportPreview:
        """校验导入包并返回预览，不替换任何文件。"""
        raise NotImplementedError

    def apply_import(
        self,
        zip_source: bytes | Path,
        context: Optional[OperationContext] = None,
    ) -> None:
        """重新校验后替换整库；失败时自动恢复旧库并抛错。"""
        raise NotImplementedError


class TaskService(Protocol):
    """持久化操作任务的应用服务接口。"""

    def create(
        self,
        task_type: str,
        context: OperationContext,
        manga_id: Optional[str] = None,
        summary: Optional[str] = None,
        detail: Optional[Dict[str, Any]] = None,
    ) -> TaskResult:
        """创建任务并返回稳定任务快照。"""
        raise NotImplementedError

    def start(self, task_id: str, stage: str) -> TaskResult:
        """开始任务。"""
        raise NotImplementedError

    def progress(
        self,
        task_id: str,
        stage: str,
        progress: Optional[int],
        metadata: Optional[Dict[str, Any]] = None,
    ) -> TaskResult:
        """更新任务进度。"""
        raise NotImplementedError

    def succeed(
        self,
        task_id: str,
        metadata: Optional[Dict[str, Any]] = None,
        context: Optional[OperationContext] = None,
        audit_event_type: Optional[str] = None,
        stage: str = "completed",
    ) -> TaskResult:
        """完成任务。"""
        raise NotImplementedError

    def fail(
        self,
        task_id: str,
        error_code: str,
        error_message: str,
        context: Optional[OperationContext] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> TaskResult:
        """标记任务失败。"""
        raise NotImplementedError

    def cancel(self, task_id: str) -> TaskResult:
        """取消尚未开始的任务。"""
        raise NotImplementedError

    def requeue(self, task_id: str, reason: str = "") -> TaskResult:
        """将失败/中断的下载任务重新入队（复用原任务记录）。"""
        raise NotImplementedError

    def get(self, task_id: str) -> Optional[TaskResult]:
        """按任务 ID 返回任务快照，不存在时返回 None。"""
        raise NotImplementedError

    def update_detail(self, task_id: str, detail: Dict[str, Any]) -> TaskResult:
        """回写任务执行参数（如批量检查结果报告）。"""
        raise NotImplementedError

    def find_active_download(self, manga_id: str) -> Optional[TaskResult]:
        """查找同漫画尚未结束的下载任务。"""
        raise NotImplementedError

    def find_active_downloads(self, manga_ids: List[str]) -> Dict[str, TaskResult]:
        """批量查找尚未结束的下载任务，按漫画 ID 返回。"""
        raise NotImplementedError

    def list_active_downloads(self) -> List[TaskResult]:
        """列出全部尚未结束的下载任务（queued/running）。"""
        raise NotImplementedError

    def recover_interrupted(self) -> List[TaskResult]:
        """中断遗留的运行中任务，返回被中断的下载任务快照。"""
        raise NotImplementedError
