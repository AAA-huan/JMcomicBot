"""旧库章节化拆分服务：把整本合并 PDF 按页区间切分为章节 PDF。

拆分依赖远程章节信息：逐章页数与本地 PDF 页数校验一致才切分，校验失败
的漫画保持整本原样并在报告中说明原因，不做离线猜测。拆分会删除原合并
PDF，旧整本阅读进度随整本记录删除，章节进度按章重新开始。
"""

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import threading

from jmcomic import MissingAlbumPhotoException
from pypdf import PdfReader, PdfWriter

from src.database.models import Manga, MangaFile
from src.database.repositories import AuditEventRepository, MangaRepository
from src.logging.logger_config import logger
from src.utils.manga_enrichment import fetch_chapter_page_counts
from src.utils.pdf_merge import read_pdf_page_count

from .contracts import TaskService
from .jm_search_service import SearchClient, create_search_client
from .operation_context import OperationContext
from .results import TaskResult

# 单次拆分漫画数量上限
CHAPTERIZE_LIMIT = 100


class ChapterizeService:
    """旧库章节化拆分服务，仅 WebUI 维护页入口。"""

    def __init__(
        self,
        manga_repository: MangaRepository,
        audit_repository: AuditEventRepository,
        operation_task_service: TaskService,
        download_root: str,
        client_factory: Callable[[], SearchClient] = create_search_client,
        download_conflict_checker: Optional[Callable[[str], bool]] = None,
    ) -> None:
        self.manga_repository = manga_repository
        self.audit_repository = audit_repository
        self.operation_task_service = operation_task_service
        self.download_root = download_root
        self.client_factory = client_factory
        self.download_conflict_checker = download_conflict_checker or (
            lambda _manga_id: False
        )

    def start(
        self,
        manga_ids: Optional[List[str]],
        context: OperationContext,
    ) -> TaskResult:
        """创建拆分任务并启动后台执行线程

        Args:
            manga_ids: 指定拆分的漫画 ID 列表；None 表示全部整本候选。
                上限 100 本
            context: 操作来源上下文

        Returns:
            TaskResult: 已创建的 split 任务（queued）

        Raises:
            ValueError: 数量超限时
        """
        if manga_ids is not None and len(manga_ids) > CHAPTERIZE_LIMIT:
            raise ValueError(f"单次最多拆分 {CHAPTERIZE_LIMIT} 个漫画")
        task = self.operation_task_service.create(
            task_type="split",
            context=context,
            detail={"manga_ids": manga_ids},
        )
        threading.Thread(
            target=self.run,
            args=(task.id, manga_ids, context),
            daemon=True,
            name="chapterize-split",
        ).start()
        return task

    def candidates(
        self, manga_ids: Optional[List[str]]
    ) -> List[Tuple[Manga, MangaFile]]:
        """枚举拆分候选：chapter_index=0 且 ready 的整本记录

        指定漫画列表时逐个查询；记录缺失或非整本记录的不作为候选。
        """
        pairs: List[Tuple[Manga, MangaFile]] = []
        if manga_ids is None:
            return self.manga_repository.list_whole_ready_files()
        for manga_id in manga_ids:
            manga = self.manga_repository.get(manga_id)
            if manga is None:
                continue
            whole_file = next(
                (
                    f
                    for f in manga.files
                    if f.chapter_index == 0 and f.status == "ready"
                ),
                None,
            )
            if whole_file is not None:
                pairs.append((manga, whole_file))
        return pairs

    def run(
        self,
        task_id: str,
        manga_ids: Optional[List[str]],
        context: OperationContext,
    ) -> None:
        """执行拆分后台任务：逐本校验并切分，逐本报告结果

        全部完成后把报告数组回写 detail["result"]，任务 succeed；
        单本失败跳过并继续，不中断批次。
        """
        self.operation_task_service.start(task_id, "splitting")
        pairs = self.candidates(manga_ids)
        total = len(pairs)
        reports: List[Dict[str, Any]] = []
        succeeded_count = 0
        skipped_count = 0
        failed_count = 0
        for position, (manga, whole_file) in enumerate(pairs):
            report = self._split_one(manga, whole_file)
            reports.append(report)
            if report["status"] == "succeeded":
                succeeded_count += 1
            elif report["status"] == "skipped":
                skipped_count += 1
            else:
                failed_count += 1
            percent = int(((position + 1) / total) * 100) if total else 100
            self.operation_task_service.progress(task_id, "splitting", percent)
        self.operation_task_service.update_detail(
            task_id,
            {"manga_ids": manga_ids, "result": reports},
        )
        self.operation_task_service.succeed(
            task_id,
            metadata={
                "succeeded_count": succeeded_count,
                "skipped_count": skipped_count,
                "failed_count": failed_count,
            },
            context=context,
        )

    def _split_one(self, manga: Manga, whole_file: MangaFile) -> Dict[str, Any]:
        """拆分单本漫画，返回 {"manga_id", "title", "status", "reason"}

        status: succeeded 拆分完成 / skipped 冲突跳过 / failed 校验或执行失败。
        """
        manga_id = manga.id
        report: Dict[str, Any] = {
            "manga_id": manga_id,
            "title": manga.title,
            "status": "failed",
            "reason": None,
        }
        if self.download_conflict_checker(manga_id):
            report["status"] = "skipped"
            report["reason"] = "漫画正在下载中，跳过拆分"
            return report
        try:
            whole_path = self._resolve_whole_path(whole_file.relative_path)
            local_pages = read_pdf_page_count(whole_path)
        except Exception as error:  # pylint: disable=broad-exception-caught
            report["reason"] = f"本地 PDF 读取失败: {error}"
            logger.warning(f"拆分漫画 {manga_id} 失败: {error}")
            return report

        try:
            chapters = self._fetch_remote_chapters(manga_id)
        except MissingAlbumPhotoException:
            report["reason"] = "漫画不存在或已下架，无法获取章节信息"
            logger.warning(f"拆分漫画 {manga_id} 失败: 远程已下架")
            return report
        except Exception as error:  # pylint: disable=broad-exception-caught
            report["reason"] = (
                f"远程章节信息读取失败（{type(error).__name__}），请检查网络后重试"
            )
            logger.warning(f"拆分漫画 {manga_id} 失败: {error}")
            return report
        if not chapters:
            report["reason"] = "远程未返回章节列表，无法拆分"
            return report

        missing_pages = [chapter for chapter in chapters if "page_count" not in chapter]
        if missing_pages:
            report["reason"] = (
                f"{len(missing_pages)} 个章节的远程页数查询失败，无法确定切分边界"
            )
            return report
        remote_total = sum(chapter["page_count"] for chapter in chapters)
        if remote_total != local_pages:
            report["reason"] = (
                f"站点逐章页数 {remote_total} 与本地 PDF 页数 {local_pages} 不一致，"
                "保持整本原样"
            )
            return report

        try:
            self._write_chapter_files(manga, whole_path, whole_file, chapters)
        except Exception as error:  # pylint: disable=broad-exception-caught
            report["reason"] = f"章节 PDF 切分失败: {error}"
            logger.warning(f"拆分漫画 {manga_id} 失败: {error}")
            return report

        report["status"] = "succeeded"
        report["reason"] = None
        report["chapter_count"] = len(chapters)
        return report

    def _fetch_remote_chapters(self, manga_id: str) -> List[Dict[str, Any]]:
        """拉取远程章节列表并逐章补全页数

        Raises:
            MissingAlbumPhotoException: 漫画已下架
            Exception: 远程请求失败
        """
        client = self.client_factory()
        album = client.get_album_detail(manga_id)
        chapters: List[Dict[str, Any]] = [
            {"id": str(chapter[0]), "index": int(chapter[1]), "title": str(chapter[2])}
            for chapter in album.episode_list
        ]
        errors = fetch_chapter_page_counts(client, chapters)
        if errors:
            logger.warning(f"拆分漫画 {manga_id} 的章节页数查询不完整: {errors}")
        return chapters

    def _write_chapter_files(
        self,
        manga: Manga,
        whole_path: Path,
        whole_file: MangaFile,
        chapters: List[Dict[str, Any]],
    ) -> None:
        """按连续页区间切分章节 PDF 并注册记录，成功后清理整本

        先写临时名再原子重命名，保证中途失败不留下半成品正式文件；
        切分失败时清理已写出的章节文件；全部章节注册成功后才删除
        旧合并文件与整本记录（进度随记录级联清理）。
        """
        manga_id = manga.id
        chapter_dir = Path(self.download_root) / manga_id
        chapter_dir.mkdir(parents=True, exist_ok=True)
        reader = PdfReader(str(whole_path))
        start_page = 0
        written: List[Path] = []
        try:
            for position, chapter in enumerate(chapters, start=1):
                page_count = chapter["page_count"]
                end_page = start_page + page_count
                target_path = chapter_dir / f"{manga_id}-c{position}.pdf"
                temp_path = chapter_dir / f".{manga_id}-c{position}.part"
                writer = PdfWriter()
                try:
                    for page_index in range(start_page, end_page):
                        writer.add_page(reader.pages[page_index])
                    with open(temp_path, "wb") as stream:
                        writer.write(stream)
                    temp_path.replace(target_path)
                finally:
                    writer.close()
                written.append(target_path)
                start_page = end_page
        except Exception:
            # 切分中途失败：清理已写出的章节文件与残留临时文件，不留半成品
            for target_path in written:
                target_path.unlink(missing_ok=True)
            for part_path in chapter_dir.glob(f".{manga_id}-c*.part"):
                part_path.unlink(missing_ok=True)
            raise
        finally:
            reader.close()

        # 逐章注册章节文件记录（幂等 upsert，photo_id/title 取远程信息）
        for position, target_path in enumerate(written, start=1):
            chapter = chapters[position - 1]
            self.manga_repository.add_chapter_file(
                manga_id=manga_id,
                chapter_index=position,
                file_path=str(target_path),
                page_count=chapter["page_count"],
                photo_id=chapter["id"],
                chapter_title=chapter["title"],
            )
        # 全部章节注册成功后删除旧合并文件与整本记录（进度随记录级联清理），
        # 并按章节页数重新汇总漫画总页数（注册时整本记录仍在、页数被重复计入）
        whole_path.unlink()
        self.manga_repository.delete_file(whole_file.id)
        self.manga_repository.refresh_page_count(manga_id)

    def _resolve_whole_path(self, relative_path: str) -> Path:
        """解析整本文件路径并校验位于下载根目录内。"""
        root = Path(self.download_root).resolve()
        candidate = (root / relative_path).resolve()
        if not candidate.is_relative_to(root):
            raise ValueError("文件路径超出下载根目录")
        if not candidate.is_file():
            raise FileNotFoundError(f"文件不存在: {candidate}")
        return candidate
