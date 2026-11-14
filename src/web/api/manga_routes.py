"""漫画查询、元数据修改与删除 API。"""

from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Callable, List, NoReturn, Optional

import os

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from src.logging.logger_config import logger
from src.service import (
    BlacklistBatchResult,
    BlacklistOutcome,
    MangaDeleteOutcome,
    MangaUpdateError,
)
from src.service.manga_service import (
    ADMIN_FAVORITE_DELETE_MESSAGE,
    MangaFileDownloadError,
)
from src.service.web_auth_service import AuthenticatedSession
from src.web.dependencies import WebDependencies
from src.web.errors import ApiError

from .common import build_operation_context

AuthenticateCallable = Callable[..., AuthenticatedSession]

# 批量删除单次请求上限，避免一个请求内执行过多磁盘操作
BATCH_DELETE_LIMIT = 100


def _remove_temp_export(file_path: Path) -> None:
    """响应完成后删除临时导出文件；删除失败仅记录，不影响已完成的响应。"""
    try:
        os.remove(file_path)
    except OSError as error:
        logger.error(f"删除临时导出文件失败: {file_path}, {error}")


class MangaMetadataPatchRequest(BaseModel):
    """漫画元数据修改请求，只允许白名单字段。"""

    title: Optional[str] = Field(default=None, max_length=255)
    author: Optional[str] = Field(default=None, max_length=255)
    tags: Optional[List[str]] = None


class MangaBatchDeleteRequest(BaseModel):
    """批量删除请求。"""

    manga_ids: List[str] = Field(min_length=1, max_length=BATCH_DELETE_LIMIT)


class MangaBlacklistRequest(BaseModel):
    """拉黑请求，原因可选。"""

    reason: Optional[str] = Field(default=None, max_length=255)


class MangaBatchBlacklistRequest(MangaBlacklistRequest):
    """批量拉黑请求。"""

    manga_ids: List[str] = Field(min_length=1, max_length=BATCH_DELETE_LIMIT)


class MangaBatchUnblacklistRequest(BaseModel):
    """批量解除拉黑请求。"""

    manga_ids: List[str] = Field(min_length=1, max_length=BATCH_DELETE_LIMIT)


class MangaBatchCheckUpdateRequest(BaseModel):
    """批量检查更新请求；manga_ids 缺省为全部本地漫画。"""

    manga_ids: Optional[List[str]] = Field(default=None, max_length=BATCH_DELETE_LIMIT)


class MangaBatchSyncUpdateRequest(BaseModel):
    """批量同步更新请求。"""

    manga_ids: List[str] = Field(min_length=1, max_length=BATCH_DELETE_LIMIT)


def _blacklist_batch_payload(result: BlacklistBatchResult) -> dict[str, object]:
    """把批量黑名单结果转换为稳定响应结构。"""
    return {
        "items": [asdict(outcome) for outcome in result.outcomes],
        "changed_count": result.changed_count,
        "unchanged_count": result.unchanged_count,
    }


def _raise_delete_error(outcome: MangaDeleteOutcome) -> None:
    """把单个删除失败结果映射为明确的 HTTP 错误。"""
    if outcome.error_code == "admin_favorite":
        raise ApiError(409, "MANGA_ADMIN_FAVORITE", ADMIN_FAVORITE_DELETE_MESSAGE)
    if outcome.error_code == "file_not_found":
        raise ApiError(404, "MANGA_NOT_FOUND", "未找到指定漫画")
    if outcome.error_code == "download_conflict":
        raise ApiError(409, "MANGA_DOWNLOADING", "漫画正在下载中，无法删除")
    if outcome.error_code == "send_conflict":
        raise ApiError(409, "MANGA_SENDING", "漫画文件正在发送中，无法删除")
    if outcome.error_code == "delete_directory_missing":
        raise ApiError(500, "DOWNLOAD_DIRECTORY_MISSING", "下载目录不存在，请检查配置")
    raise ApiError(500, "DELETE_FAILED", "删除漫画失败")


def _parse_chapter_param(chapters: Optional[str]) -> Optional[List[int]]:
    """解析 chapters 查询参数（逗号分隔章节序号），空值表示全部章节。"""
    if chapters is None or not chapters.strip():
        return None
    chapter_list: List[int] = []
    for part in chapters.split(","):
        token = part.strip()
        if not token:
            continue
        try:
            index = int(token)
        except ValueError as error:
            raise ApiError(
                400, "INVALID_CHAPTERS", f"章节序号必须是整数: {token}"
            ) from error
        if index < 1:
            raise ApiError(400, "INVALID_CHAPTERS", f"章节序号必须从 1 开始: {token}")
        chapter_list.append(index)
    return chapter_list or None


def _raise_update_error(error: MangaUpdateError) -> NoReturn:
    """把检查/同步更新失败映射为明确的 HTTP 错误；必然抛出，不返回。"""
    raise ApiError(error.status, error.error_code, str(error))


def _raise_export_error(error: MangaFileDownloadError) -> None:
    """把导出解析失败映射为明确的 HTTP 错误。"""
    if error.error_code == "MANGA_NOT_FOUND":
        raise ApiError(404, "MANGA_NOT_FOUND", error.message)
    if error.error_code == "MANGA_FAVORITED":
        raise ApiError(409, "MANGA_FAVORITED", error.message)
    if error.error_code == "MISSING_CHAPTERS":
        raise ApiError(400, "MISSING_CHAPTERS", error.message)
    if error.error_code == "INVALID_EXPORT_FORMAT":
        raise ApiError(400, "INVALID_EXPORT_FORMAT", error.message)
    if error.error_code == "FILE_PATH_INVALID":
        raise ApiError(500, "FILE_PATH_INVALID", error.message)
    # FILE_MISSING 及未知编码按资源不存在处理
    raise ApiError(404, error.error_code, error.message)


def create_manga_router(
    dependencies: WebDependencies, authenticate: AuthenticateCallable
) -> APIRouter:
    """创建漫画查询、元数据修改与删除路由。"""
    router = APIRouter(tags=["漫画"])

    @router.get("/mangas")
    def list_mangas(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        authenticated: Annotated[AuthenticatedSession, Depends(authenticate)],
        page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=100)] = 20,
        search: Optional[str] = None,
        manga_status: Annotated[Optional[str], Query(alias="status")] = None,
        tag: Optional[str] = None,
        sort: str = "downloaded_at",
        order: Annotated[str, Query(pattern="^(asc|desc)$")] = "desc",
        favorite_only: bool = False,
        history_only: bool = False,
        blacklist_only: bool = False,
        folder_id: Annotated[Optional[int], Query(ge=1)] = None,
    ) -> dict[str, object]:
        # 伪状态「已下载未收藏」在路由层拆解为 已下载 + 未收藏筛选，
        # 不进入仓储状态白名单，其余非法状态仍由白名单校验拒绝为 400。
        unfavorite_only = manga_status == "downloaded_unfavorited"
        if unfavorite_only:
            manga_status = "downloaded"
        try:
            return asdict(
                dependencies.manga_query_service.list(
                    page,
                    page_size,
                    search,
                    manga_status,
                    tag,
                    sort,
                    order,
                    favorite_only=favorite_only,
                    unfavorite_only=unfavorite_only,
                    history_only=history_only,
                    blacklist_only=blacklist_only,
                    folder_id=folder_id,
                    admin_id=authenticated.admin_id,
                )
            )
        except ValueError as error:
            raise ApiError(400, "INVALID_QUERY", str(error)) from error

    @router.get("/mangas/blacklist")
    def list_blacklisted_mangas(
        authenticated: Annotated[AuthenticatedSession, Depends(authenticate)],
        page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=100)] = 20,
        search: Optional[str] = None,
    ) -> dict[str, object]:
        """分页查询黑名单；该静态路径必须先于 /mangas/{manga_id} 注册。"""
        del authenticated
        return asdict(
            dependencies.manga_blacklist_service.list_blacklisted(
                page, page_size, search
            )
        )

    @router.post("/mangas/blacklist:batch")
    def batch_blacklist_mangas(
        body: MangaBatchBlacklistRequest,
        request: Request,
        authenticated: Annotated[AuthenticatedSession, Depends(authenticate)],
    ) -> dict[str, object]:
        """批量拉黑漫画，返回每一项的结构化结果。"""
        context = build_operation_context(request, authenticated)
        try:
            result = dependencies.manga_blacklist_service.add_batch(
                list(body.manga_ids), body.reason, context
            )
        except ValueError as error:
            raise ApiError(400, "INVALID_BLACKLIST_REQUEST", str(error)) from error
        return _blacklist_batch_payload(result)

    @router.delete("/mangas/blacklist:batch")
    def batch_unblacklist_mangas(
        body: MangaBatchUnblacklistRequest,
        request: Request,
        authenticated: Annotated[AuthenticatedSession, Depends(authenticate)],
    ) -> dict[str, object]:
        """批量解除拉黑漫画，返回每一项的结构化结果。"""
        context = build_operation_context(request, authenticated)
        try:
            result = dependencies.manga_blacklist_service.remove_batch(
                list(body.manga_ids), context
            )
        except ValueError as error:
            raise ApiError(400, "INVALID_BLACKLIST_REQUEST", str(error)) from error
        return _blacklist_batch_payload(result)

    @router.get("/mangas/{manga_id}")
    def get_manga(
        manga_id: str,
        authenticated: Annotated[AuthenticatedSession, Depends(authenticate)],
    ) -> dict[str, object]:
        manga = dependencies.manga_query_service.get(manga_id, authenticated.admin_id)
        if manga is None:
            raise ApiError(404, "MANGA_NOT_FOUND", "未找到指定漫画")
        return asdict(manga)

    @router.get("/mangas/{manga_id}/files")
    def list_manga_files(
        manga_id: str,
        authenticated: Annotated[AuthenticatedSession, Depends(authenticate)],
    ) -> list[dict[str, object]]:
        manga = dependencies.manga_query_service.get(manga_id, authenticated.admin_id)
        if manga is None:
            raise ApiError(404, "MANGA_NOT_FOUND", "未找到指定漫画")
        return [asdict(item) for item in manga.files]

    @router.get("/mangas/{manga_id}/export")
    def export_manga(
        manga_id: str,
        request: Request,
        authenticated: Annotated[AuthenticatedSession, Depends(authenticate)],
        export_format: Annotated[
            str, Query(alias="format", pattern="^(pdf|zip)$")
        ] = "pdf",
        chapters: Optional[str] = None,
    ) -> FileResponse:
        """导出漫画：format=pdf 合并导出（默认），format=zip 章节打包导出。

        Cookie 鉴权 GET 直链，浏览器可直接下载；临时合并/打包文件在
        响应完成后删除。chapters 仅对 zip 生效，缺省导出全部就绪章节。
        """
        chapter_list = _parse_chapter_param(chapters)
        context = build_operation_context(request, authenticated)
        try:
            file_path, download_name, is_temporary = (
                dependencies.manga_service.resolve_export(
                    manga_id, export_format, chapter_list, context
                )
            )
        except MangaFileDownloadError as error:
            _raise_export_error(error)
            raise  # 上一行必然抛出；此处满足类型检查器
        background = (
            BackgroundTask(_remove_temp_export, file_path) if is_temporary else None
        )
        return FileResponse(
            file_path,
            filename=download_name,
            media_type=(
                "application/pdf" if export_format == "pdf" else "application/zip"
            ),
            background=background,
        )

    @router.post("/mangas/check-updates", status_code=202)
    def batch_check_manga_updates(
        request: Request,
        authenticated: Annotated[AuthenticatedSession, Depends(authenticate)],
        body: Optional[MangaBatchCheckUpdateRequest] = None,
    ) -> dict[str, object]:
        """批量检查更新：创建后台任务，逐本对比远程章节，报告在任务页读取。"""
        context = build_operation_context(request, authenticated)
        manga_ids = (
            list(body.manga_ids)
            if body is not None and body.manga_ids is not None
            else None
        )
        try:
            task = dependencies.manga_update_service.start_batch_check(
                manga_ids, context
            )
        except MangaUpdateError as error:
            _raise_update_error(error)
        return {"task_id": task.id, "status": task.status}

    @router.post("/mangas/sync-updates")
    def batch_sync_manga_updates(
        body: MangaBatchSyncUpdateRequest,
        request: Request,
        authenticated: Annotated[AuthenticatedSession, Depends(authenticate)],
    ) -> dict[str, object]:
        """对确认缺失的漫画批量发起同步更新，单本失败不中断批次。"""
        context = build_operation_context(request, authenticated)
        try:
            items = dependencies.manga_update_service.batch_sync_updates(
                list(body.manga_ids), context
            )
        except MangaUpdateError as error:
            _raise_update_error(error)
        return {"items": items}

    @router.post("/mangas/{manga_id}/check-update")
    def check_manga_update(
        manga_id: str,
        request: Request,
        authenticated: Annotated[AuthenticatedSession, Depends(authenticate)],
    ) -> dict[str, object]:
        """检查单本漫画的远程章节更新，返回缺失清单并刷新站点快照。"""
        context = build_operation_context(request, authenticated)
        try:
            result = dependencies.manga_update_service.check_update(manga_id, context)
        except MangaUpdateError as error:
            _raise_update_error(error)
        return result

    @router.post("/mangas/{manga_id}/sync-update")
    def sync_manga_update(
        manga_id: str,
        request: Request,
        authenticated: Annotated[AuthenticatedSession, Depends(authenticate)],
    ) -> dict[str, object]:
        """把远程缺失章节加入下载队列（只下载缺失章节）。"""
        context = build_operation_context(request, authenticated)
        try:
            result = dependencies.manga_update_service.request_sync_update(
                manga_id, context
            )
        except MangaUpdateError as error:
            _raise_update_error(error)
        return result

    def change_favorite(
        manga_id: str,
        favorite: bool,
        request: Request,
        authenticated: AuthenticatedSession,
    ) -> dict[str, object]:
        """收藏归属只使用服务端认证账户，不接受客户端指定身份。"""
        try:
            changed = dependencies.favorite_service.set_favorite(
                authenticated.admin_id,
                manga_id,
                favorite,
                build_operation_context(request, authenticated),
            )
        except LookupError as error:
            raise ApiError(404, "MANGA_NOT_FOUND", "未找到指定漫画") from error
        return {"manga_id": manga_id, "is_favorite": favorite, "changed": changed}

    @router.put("/mangas/{manga_id}/favorite")
    def add_favorite(
        manga_id: str,
        request: Request,
        authenticated: Annotated[AuthenticatedSession, Depends(authenticate)],
    ) -> dict[str, object]:
        """幂等收藏漫画。"""
        return change_favorite(manga_id, True, request, authenticated)

    @router.delete("/mangas/{manga_id}/favorite")
    def remove_favorite(
        manga_id: str,
        request: Request,
        authenticated: Annotated[AuthenticatedSession, Depends(authenticate)],
    ) -> dict[str, object]:
        """幂等取消收藏。"""
        return change_favorite(manga_id, False, request, authenticated)

    @router.post("/mangas/{manga_id}/blacklist")
    def blacklist_manga(
        manga_id: str,
        request: Request,
        authenticated: Annotated[AuthenticatedSession, Depends(authenticate)],
        body: Optional[MangaBlacklistRequest] = None,
    ) -> dict[str, object]:
        """拉黑单个漫画；已拉黑时返回 changed=false。"""
        context = build_operation_context(request, authenticated)
        try:
            outcome: BlacklistOutcome = dependencies.manga_blacklist_service.add(
                manga_id,
                body.reason if body else None,
                context,
            )
        except ValueError as error:
            raise ApiError(400, "INVALID_BLACKLIST_REQUEST", str(error)) from error
        return asdict(outcome)

    @router.delete("/mangas/{manga_id}/blacklist")
    def unblacklist_manga(
        manga_id: str,
        request: Request,
        authenticated: Annotated[AuthenticatedSession, Depends(authenticate)],
    ) -> dict[str, object]:
        """解除单个漫画的拉黑；未拉黑时返回 changed=false。"""
        context = build_operation_context(request, authenticated)
        try:
            outcome: BlacklistOutcome = dependencies.manga_blacklist_service.remove(
                manga_id, context
            )
        except ValueError as error:
            raise ApiError(400, "INVALID_BLACKLIST_REQUEST", str(error)) from error
        return asdict(outcome)

    @router.patch("/mangas/{manga_id}")
    def patch_manga(
        manga_id: str,
        body: MangaMetadataPatchRequest,
        request: Request,
        authenticated: Annotated[AuthenticatedSession, Depends(authenticate)],
    ) -> dict[str, object]:
        """按白名单修改标题、作者与标签，并写审计。"""
        context = build_operation_context(request, authenticated)
        fields = {name: getattr(body, name) for name in body.model_fields_set}
        try:
            updated = dependencies.manga_service.patch_metadata(
                manga_id, fields, context
            )
        except ValueError as error:
            raise ApiError(400, "INVALID_MANGA_METADATA", str(error)) from error
        if not updated:
            raise ApiError(404, "MANGA_NOT_FOUND", "未找到指定漫画")
        manga = dependencies.manga_query_service.get(manga_id, authenticated.admin_id)
        if manga is None:
            raise ApiError(404, "MANGA_NOT_FOUND", "未找到指定漫画")
        return asdict(manga)

    @router.delete("/mangas/{manga_id}")
    def delete_manga(
        manga_id: str,
        request: Request,
        authenticated: Annotated[AuthenticatedSession, Depends(authenticate)],
    ) -> dict[str, object]:
        """删除单个漫画；重复删除返回 404，不产生重复副作用。"""
        context = build_operation_context(request, authenticated)
        result = dependencies.manga_service.delete([manga_id], context)
        outcome = result.outcomes[0]
        if not outcome.succeeded:
            _raise_delete_error(outcome)
        return {
            "task_id": result.task_id,
            "manga_id": manga_id,
            "deleted": True,
            "deleted_file_count": outcome.deleted_file_count,
        }

    @router.post("/mangas/batch-delete")
    def batch_delete_mangas(
        body: MangaBatchDeleteRequest,
        request: Request,
        authenticated: Annotated[AuthenticatedSession, Depends(authenticate)],
    ) -> dict[str, object]:
        """批量删除漫画，返回每个对象的结构化结果。"""
        context = build_operation_context(request, authenticated)
        result = dependencies.manga_service.delete(list(body.manga_ids), context)
        return {
            "task_id": result.task_id,
            "items": [
                {
                    "manga_id": outcome.manga_id,
                    "succeeded": outcome.succeeded,
                    "error_code": outcome.error_code,
                    "deleted_file_count": outcome.deleted_file_count,
                    "error_message": (
                        ADMIN_FAVORITE_DELETE_MESSAGE
                        if outcome.error_code == "admin_favorite"
                        else None
                    ),
                }
                for outcome in result.outcomes
            ],
            "succeeded_count": result.succeeded_count,
            "failed_count": result.failed_count,
        }

    return router
