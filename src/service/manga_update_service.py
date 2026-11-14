"""远程章节检查更新与缺失章节同步服务（仅 WebUI 入口）。

对比远程站点章节列表与本地就绪章节（按 photo_id 匹配），支持：
- 单本检查更新：返回远程/本地章数与缺失清单，同时刷新站点快照；
- 单本同步更新：把缺失章节逐章下载入库（detail.mode=sync_missing）；
- 全库批量检查更新：后台任务逐本对比并回写报告。
"""

from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import threading
import time

from jmcomic import MissingAlbumPhotoException

from src.database.repositories import AuditEventRepository, MangaRepository
from src.logging.logger_config import logger
from src.utils.manga_enrichment import build_remote_metadata

from .contracts import DownloadQueueGateway, TaskService
from .jm_search_service import SearchClient, create_search_client
from .operation_context import OperationContext
from .results import TaskResult

# 批量检查更新每本之间的间隔秒数，降低远程请求频率
CHECK_UPDATE_INTERVAL_SECONDS = 0.5

# 批量检查/同步更新单次漫画数量上限
BATCH_UPDATE_LIMIT = 100


class MangaUpdateError(Exception):
    """章节检查/同步更新的稳定中文业务错误，error_code 供接口层映射。"""

    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.error_code = code
        self.status = status


def compute_missing_chapters(
    episode_list: Sequence[Tuple[str, ...]],
    local_files: Sequence[Any],
) -> Tuple[List[Dict[str, Any]], bool]:
    """按 photo_id 对比远程章节与本地就绪章节

    本地章节记录缺少 photo_id 时（扫描入库尚未联网补全）无法可靠匹配，
    一律视为缺失，由同步更新重新下载后按 (漫画ID, 章节序号) 幂等归位。
    旧整本记录（chapter_index=0）无法按章节比对，返回 cannot_compare=True，
    缺失章节为远程全部章节。

    Args:
        episode_list: album.episode_list，[(photo_id, photo_index, photo_title), ...]
        local_files: 漫画的文件记录列表（MangaFile 或同形状替身）

    Returns:
        Tuple[List[Dict[str, Any]], bool]: (缺失章节列表, 是否无法按章节比对)
    """
    ready_files = [f for f in local_files if f.status == "ready"]
    has_whole = any(f.chapter_index == 0 for f in ready_files)
    chapter_files = [f for f in ready_files if f.chapter_index > 0]
    cannot_compare = has_whole and not chapter_files
    remote_chapters: List[Dict[str, Any]] = [
        {
            "photo_id": str(chapter[0]),
            "index": int(chapter[1]),
            "title": str(chapter[2]),
        }
        for chapter in episode_list
    ]
    local_photo_ids = {f.photo_id for f in chapter_files if f.photo_id}
    missing = [
        chapter
        for chapter in remote_chapters
        if chapter["photo_id"] not in local_photo_ids
    ]
    return missing, cannot_compare


class MangaUpdateService:
    """远程章节对比与缺失章节同步；远程请求使用独立客户端不占用机器人 Cookie。"""

    def __init__(
        self,
        manga_repository: MangaRepository,
        audit_repository: AuditEventRepository,
        operation_task_service: TaskService,
        download_queue: DownloadQueueGateway,
        client_factory: Callable[[], SearchClient] = create_search_client,
    ) -> None:
        self.manga_repository = manga_repository
        self.audit_repository = audit_repository
        self.operation_task_service = operation_task_service
        self.download_queue = download_queue
        self.client_factory = client_factory

    def check_update(
        self,
        manga_id: str,
        context: Optional[OperationContext] = None,
        write_audit: bool = True,
    ) -> Dict[str, Any]:
        """拉取远程章节列表并与本地对比，返回缺失清单并刷新站点快照

        Raises:
            MangaUpdateError: MANGA_NOT_FOUND / JM_ALBUM_NOT_FOUND（409）/
                JM_CHECK_UPDATE_FAILED（502）。
        """
        manga = self.manga_repository.get(manga_id)
        if manga is None:
            raise MangaUpdateError("MANGA_NOT_FOUND", f"未找到漫画 {manga_id}", 404)
        try:
            album = self.client_factory().get_album_detail(manga_id)
        except MissingAlbumPhotoException:
            raise MangaUpdateError(
                "JM_ALBUM_NOT_FOUND", "漫画不存在或已下架", 409
            ) from None
        # 网络和站点接口异常可能包含原始响应，只暴露异常类型。
        except Exception as error:  # pylint: disable=broad-exception-caught
            raise MangaUpdateError(
                "JM_CHECK_UPDATE_FAILED",
                f"远程章节读取失败（{type(error).__name__}），请检查网络后重试",
                502,
            ) from None

        remote_chapters: List[Dict[str, Any]] = [
            {"photo_id": str(ch[0]), "index": int(ch[1]), "title": str(ch[2])}
            for ch in album.episode_list
        ]
        missing, cannot_compare = compute_missing_chapters(
            album.episode_list, manga.files
        )
        missing_photo_ids = {chapter["photo_id"] for chapter in missing}
        for chapter in remote_chapters:
            chapter["downloaded"] = chapter["photo_id"] not in missing_photo_ids
        ready_files = [f for f in manga.files if f.status == "ready"]
        local_count = len([f for f in ready_files if f.chapter_index > 0]) or (
            1 if ready_files else 0
        )
        # 同时把远程快照写入 remote_metadata，详情页「站点当前」随之刷新
        self.manga_repository.update_scan_metadata(
            manga_id, build_remote_metadata(album)
        )
        if write_audit:
            operation_context = context or OperationContext.system()
            self.audit_repository.record(
                event_type="manga.update_checked",
                source=operation_context.source,
                result="succeeded",
                actor_user_id=operation_context.actor_user_id,
                actor_group_id=operation_context.actor_group_id,
                client_ip=operation_context.client_ip,
                target_type="manga",
                target_id=manga_id,
                metadata={
                    "remote_count": len(remote_chapters),
                    "missing_count": len(missing),
                },
            )
        return {
            "manga_id": manga_id,
            "title": manga.title,
            "remote_chapters": remote_chapters,
            "missing_chapters": missing,
            "local_count": local_count,
            "remote_count": len(remote_chapters),
            "cannot_compare": cannot_compare,
        }

    def request_sync_update(
        self,
        manga_id: str,
        context: OperationContext,
    ) -> Dict[str, Any]:
        """检查缺失章节并创建 sync_missing 下载任务

        同步更新绕过整本已下载拦截，但绕不过同漫画活动任务去重；
        本地仍为整本合并文件时拒绝并提示先章节化。

        Returns:
            Dict[str, Any]: {"task_id", "status"}，status 为 queued 或 duplicate

        Raises:
            MangaUpdateError: MANGA_NOT_FOUND / JM_* / ALREADY_UP_TO_DATE /
                MANGA_NOT_CHAPTERIZED。
        """
        report = self.check_update(manga_id, context)
        missing = report["missing_chapters"]
        if not missing:
            raise MangaUpdateError(
                "ALREADY_UP_TO_DATE", "本地章节已与站点一致，无需同步更新", 409
            )
        if report["cannot_compare"]:
            raise MangaUpdateError(
                "MANGA_NOT_CHAPTERIZED",
                "本地仍为整本合并文件，请先在维护页执行章节化拆分或重新下载",
                409,
            )
        result = self.download_queue.request_sync_update(
            manga_id, context, len(missing)
        )
        return {"task_id": result.task_id, "status": result.status}

    def start_batch_check(
        self,
        manga_ids: Optional[List[str]],
        context: OperationContext,
    ) -> TaskResult:
        """创建批量检查更新任务并启动后台执行线程

        Args:
            manga_ids: 指定检查的漫画 ID 列表；None 表示全库（排除已删除）。
                上限 100 本
            context: 操作来源上下文

        Returns:
            TaskResult: 已创建的 check_update 任务（queued）

        Raises:
            MangaUpdateError: INVALID_BATCH_REQUEST 数量超限。
        """
        if manga_ids is not None and len(manga_ids) > BATCH_UPDATE_LIMIT:
            raise MangaUpdateError(
                "INVALID_BATCH_REQUEST",
                f"单次最多检查 {BATCH_UPDATE_LIMIT} 个漫画",
                400,
            )
        task = self.operation_task_service.create(
            task_type="check_update",
            context=context,
            detail={"manga_ids": manga_ids},
        )
        threading.Thread(
            target=self.run_batch_check,
            args=(task.id, manga_ids, context),
            daemon=True,
            name="check-update-batch",
        ).start()
        return task

    def batch_sync_updates(
        self,
        manga_ids: List[str],
        context: OperationContext,
    ) -> List[Dict[str, Any]]:
        """对确认缺失的漫画逐本发起同步更新，单本失败不中断批次

        Returns:
            List[Dict[str, Any]]: 每本 {"manga_id", "task_id", "status", "error"}
        """
        if len(manga_ids) > BATCH_UPDATE_LIMIT:
            raise MangaUpdateError(
                "INVALID_BATCH_REQUEST",
                f"单次最多同步 {BATCH_UPDATE_LIMIT} 个漫画",
                400,
            )
        results: List[Dict[str, Any]] = []
        for manga_id in manga_ids:
            try:
                item = self.request_sync_update(manga_id, context)
                results.append({"manga_id": manga_id, **item, "error": None})
            except MangaUpdateError as error:
                results.append(
                    {
                        "manga_id": manga_id,
                        "task_id": None,
                        "status": "failed",
                        "error": str(error),
                    }
                )
        return results

    def run_batch_check(
        self,
        task_id: str,
        manga_ids: Optional[List[str]],
        context: OperationContext,
    ) -> None:
        """执行批量检查更新后台任务：逐本串行对比并回写报告

        每完成一本发布任务进度；全部完成后把报告数组回写 detail["result"]
        并把任务标记成功。单本失败记录错误后继续，不中断批次。
        """
        if manga_ids is None:
            manga_ids = [manga.id for manga in self.manga_repository.get_all()]
        total = len(manga_ids)
        self.operation_task_service.start(task_id, "checking")
        reports: List[Dict[str, Any]] = []
        for position, target_id in enumerate(manga_ids):
            manga = self.manga_repository.get(target_id)
            report: Dict[str, Any] = {
                "manga_id": target_id,
                "title": manga.title if manga is not None else "",
                "remote_count": 0,
                "local_count": 0,
                "missing_count": 0,
                "error": None,
            }
            try:
                result = self.check_update(target_id, context, write_audit=False)
                report.update(
                    {
                        "title": result["title"],
                        "remote_count": result["remote_count"],
                        "local_count": result["local_count"],
                        "missing_count": len(result["missing_chapters"]),
                    }
                )
            except MangaUpdateError as error:
                report["error"] = f"{error.error_code}: {error}"
                logger.warning(f"批量检查更新：漫画 {target_id} 失败: {error}")
            reports.append(report)
            percent = int(((position + 1) / total) * 100) if total else 100
            self.operation_task_service.progress(task_id, "checking", percent)
            if position < total - 1:
                time.sleep(CHECK_UPDATE_INTERVAL_SECONDS)
        # 报告按缺失章数降序，缺失最多的排在最前便于优先同步
        reports.sort(key=lambda item: (-item["missing_count"], item["manga_id"]))
        self.operation_task_service.update_detail(
            task_id, {"manga_ids": manga_ids, "result": reports}
        )
        self.operation_task_service.succeed(
            task_id,
            metadata={"checked_count": total},
            context=context,
        )
