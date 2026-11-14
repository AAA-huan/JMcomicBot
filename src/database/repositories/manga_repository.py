"""漫画与漫画文件仓储，负责已下载漫画元数据及 PDF 文件记录的读写"""

# pylint: disable=arguments-differ, too-many-positional-arguments

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import Integer, Select, cast, delete, func, or_, select
from sqlalchemy.orm import selectinload

import os  # pylint: disable=wrong-import-order  # 项目规范要求直接 import 位于 from 导入之后

from src.database.database import DatabaseManager
from src.database.models import (
    Manga,
    MangaBlacklist,
    MangaFavorite,
    MangaFile,
    MangaFolderMember,
    MangaTag,
    ReadingProgress,
    Tag,
    utc_now,
)

from ._base import BaseRepository
from .jm_favorite_repository import link_imported_favorites

_VALID_MANGA_STATUSES = {
    "downloaded",
    "missing_file",
    "invalid",
    "deleted",
    "favorited",
}
_VALID_FILE_STATUSES = {
    "ready",
    "missing",
    "corrupted",
    "deleting",
    "deleted",
    "invalid_path",
}


class MangaRepository(BaseRepository):  # pylint: disable=too-many-public-methods
    """漫画元数据仓储，提供已下载漫画及相关 PDF 文件的增删改查"""

    def __init__(
        self, db_manager: DatabaseManager, download_root: Optional[str] = None
    ) -> None:
        super().__init__(db_manager)
        self.download_root = Path(download_root).resolve() if download_root else None

    def get(self, manga_id: str, include_deleted: bool = False) -> Optional[Manga]:
        """按漫画ID查询漫画记录

        Args:
            manga_id: 漫画ID
            include_deleted: 显式读取保留的已删除元数据，默认只查询有效记录

        Returns:
            Optional[Manga]: 漫画记录，不存在时返回 None
        """
        with self._get_session() as session:
            stmt = (
                select(Manga)
                .where(Manga.id == manga_id)
                .options(selectinload(Manga.files))
            )
            if not include_deleted:
                stmt = stmt.where(Manga.status != "deleted")
            return session.scalar(stmt)

    def list(self, page: int = 1, page_size: int = 50) -> List[Manga]:
        """分页查询漫画记录

        Args:
            page: 页码，从1开始
            page_size: 每页数量

        Returns:
            List[Manga]: 漫画记录列表
        """
        with self._get_session() as session:
            stmt = (
                select(Manga)
                .where(Manga.status != "deleted")
                .options(selectinload(Manga.files))
                .order_by(Manga.downloaded_at.desc(), cast(Manga.id, Integer), Manga.id)
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            return list(session.scalars(stmt).all())

    def get_all(self) -> List[Manga]:
        """查询全部漫画记录"""
        with self._get_session() as session:
            stmt = (
                select(Manga)
                .where(Manga.status != "deleted")
                .options(selectinload(Manga.files))
                .order_by(Manga.downloaded_at.desc(), cast(Manga.id, Integer), Manga.id)
            )
            return list(session.scalars(stmt).all())

    def list_with_expected_files(self) -> List[Manga]:
        """查询预期应有本地 PDF 的漫画，排除未下载收藏与已删除记录。"""
        with self._get_session() as session:
            stmt = (
                select(Manga)
                .where(Manga.status.not_in(("favorited", "deleted")))
                .options(selectinload(Manga.files))
                .order_by(Manga.downloaded_at.desc(), cast(Manga.id, Integer), Manga.id)
            )
            return list(session.scalars(stmt).all())

    @staticmethod
    def _build_query(
        search: Optional[str],
        status: Optional[str],
        tag: Optional[str],
        blacklist_only: bool = False,
    ) -> Select[tuple[Manga]]:
        """构造仅使用固定字段的漫画筛选语句。"""
        statement = select(Manga)
        if blacklist_only:
            # 黑名单标签展示全部拉黑记录，包括绑定模式下已标记 deleted 的漫画
            statement = statement.join(
                MangaBlacklist, MangaBlacklist.manga_id == Manga.id
            )
        if search:
            pattern = f"%{search}%"
            statement = statement.where(
                or_(
                    Manga.id.like(pattern),
                    Manga.title.like(pattern),
                    Manga.author.like(pattern),
                )
            )
        if status:
            if status not in _VALID_MANGA_STATUSES:
                raise ValueError(f"不支持的漫画状态: {status}")
            statement = statement.where(Manga.status == status)
        elif not blacklist_only:
            statement = statement.where(Manga.status != "deleted")
        if tag:
            normalized_tag = " ".join(tag.split()).casefold()
            tagged_mangas = (
                select(MangaTag.manga_id)
                .join(Tag, MangaTag.tag_id == Tag.id)
                .where(Tag.normalized_name == normalized_tag)
            )
            statement = statement.where(Manga.id.in_(tagged_mangas))
        return statement

    def search(  # pylint: disable=too-many-arguments
        self,
        page: int,
        page_size: int,
        search: Optional[str] = None,
        status: Optional[str] = None,
        tag: Optional[str] = None,
        sort: str = "downloaded_at",
        order: str = "desc",
        favorite_owner_id: Optional[str] = None,
        unfavorite_owner_id: Optional[str] = None,
        folder_id: Optional[int] = None,
        history_only: bool = False,
        blacklist_only: bool = False,
    ) -> tuple[List[Manga], int]:
        """按白名单条件分页查询漫画并返回总数。"""
        # 漫画 ID 是数字字符串，排序必须按数值比较，避免 "101051" 排在 "2556" 之前；
        # 数值 ID 同时作为其他排序方式的稳定第二排序键。
        numeric_id = cast(Manga.id, Integer)
        # 聚合所有章节的最近阅读时间，保证漫画去重和分页顺序正确。
        last_read = (
            select(func.max(ReadingProgress.updated_at))
            .join(MangaFile, ReadingProgress.manga_file_id == MangaFile.id)
            .where(MangaFile.manga_id == Manga.id)
            .correlate(Manga)
            .scalar_subquery()
        )
        # 排序字段与方向分离：字段决定主排序列，方向统一控制主、次排序键升降。
        # 作者按整串比较（作者字段是逗号分隔多作者串，不拆分单个作者）。
        sort_fields = {
            "read_at": last_read,
            "downloaded_at": Manga.downloaded_at,
            "title": Manga.title,
            "id": numeric_id,
            "author": Manga.author,
        }
        if sort not in sort_fields:
            raise ValueError(f"不支持的漫画排序字段: {sort}")
        if order not in {"asc", "desc"}:
            raise ValueError(f"不支持的漫画排序方向: {order}")
        primary = sort_fields[sort]
        if order == "desc":
            sort_columns = (primary.desc(), numeric_id.desc())
        else:
            sort_columns = (primary, numeric_id)
        # 「已收藏」与「未收藏」两个方向互斥，同时传入视为非法组合，不做兜底。
        if favorite_owner_id is not None and unfavorite_owner_id is not None:
            raise ValueError("收藏筛选与未收藏筛选不能同时使用")
        base_statement = self._build_query(search, status, tag, blacklist_only)
        if history_only:
            base_statement = base_statement.where(last_read.is_not(None))
        if favorite_owner_id is not None:
            base_statement = base_statement.where(
                select(MangaFavorite.manga_id)
                .where(
                    MangaFavorite.manga_id == Manga.id,
                    MangaFavorite.owner_type == "web_admin",
                    MangaFavorite.owner_id == favorite_owner_id,
                )
                .exists()
            )
        if unfavorite_owner_id is not None:
            # 未收藏判定同样按管理员隔离，与上面的 EXISTS 写法对称取反。
            base_statement = base_statement.where(
                ~select(MangaFavorite.manga_id)
                .where(
                    MangaFavorite.manga_id == Manga.id,
                    MangaFavorite.owner_type == "web_admin",
                    MangaFavorite.owner_id == unfavorite_owner_id,
                )
                .exists()
            )
        if folder_id is not None:
            # 文件夹筛选与收藏维度正交，EXISTS 写法与收藏筛选对称。
            base_statement = base_statement.where(
                select(MangaFolderMember.manga_id)
                .where(
                    MangaFolderMember.manga_id == Manga.id,
                    MangaFolderMember.folder_id == folder_id,
                )
                .exists()
            )
        with self._get_session() as session:
            total = session.scalar(
                select(func.count()).select_from(  # pylint: disable=not-callable
                    base_statement.subquery()
                )
            )
            statement = (
                base_statement.options(selectinload(Manga.files))
                .order_by(*sort_columns)
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            return list(session.scalars(statement).all()), int(total or 0)

    def find_by_author(self, author: str) -> List[Manga]:
        """按作者名模糊查询漫画（作者字段为逗号分隔的多作者）

        Args:
            author: 作者名

        Returns:
            List[Manga]: 该作者参与创作的漫画记录列表
        """
        with self._get_session() as session:
            stmt = (
                select(Manga)
                .where(Manga.author.like(f"%{author}%"), Manga.status != "deleted")
                .options(selectinload(Manga.files))
                .order_by(Manga.downloaded_at.desc(), cast(Manga.id, Integer), Manga.id)
            )
            return list(session.scalars(stmt).all())

    def upsert(  # pylint: disable=too-many-arguments
        self,
        manga_id: str,
        title: str,
        author: str,
        chapter_count: int,
        page_count: int,
        status: str = "downloaded",
        refresh_downloaded_at: bool = False,
    ) -> Manga:
        """插入或更新漫画元数据

        Args:
            manga_id: 漫画ID
            title: 漫画标题
            author: 漫画作者
            chapter_count: 章节数
            page_count: 总页数
            status: 下载状态
            refresh_downloaded_at: 真实重新下载时刷新下载完成时间；
                扫描目录等仅同步元数据的场景保持默认 False

        Returns:
            Manga: 已保存的漫画记录
        """
        if status not in _VALID_MANGA_STATUSES:
            raise ValueError(f"不支持的漫画状态: {status}")

        with self._get_session() as session:
            manga = session.get(Manga, manga_id)
            previous_status = manga.status if manga is not None else None
            if manga is None:
                manga = Manga(id=manga_id)
                session.add(manga)
                manga.created_at = utc_now()
            manga.title = title
            manga.author = author
            manga.chapter_count = chapter_count
            manga.page_count = page_count
            manga.status = status
            if status == "downloaded" and (
                refresh_downloaded_at or previous_status == "favorited"
            ):
                # 收藏导入时还没有真实下载，完成下载后以本次完成时间替换入库时间；
                # 已下载漫画本体丢失后重新下载同样属于真实下载，需要刷新下载时间
                manga.downloaded_at = utc_now()
            manga.updated_at = utc_now()
            session.commit()
            session.refresh(manga)
            return manga

    def update_scan_metadata(self, manga_id: str, metadata: Dict[str, Any]) -> None:
        """保存成功获取的站点快照，简介为空时保留既有简介。"""
        with self._get_session() as session:
            manga = session.get(Manga, manga_id)
            if manga is None:
                raise ValueError(f"漫画记录不存在: {manga_id}")
            manga.remote_metadata = metadata
            if metadata["description"]:
                manga.description = metadata["description"]
            session.commit()

    def delete(self, manga_id: str) -> bool:
        """按漫画ID删除漫画记录及其关联文件记录

        Args:
            manga_id: 漫画ID

        Returns:
            bool: 是否删除了记录
        """
        with self._get_session() as session:
            manga = session.get(Manga, manga_id)
            if manga is None:
                return False
            session.delete(manga)
            session.commit()
            return True

    def mark_manga_deleted(self, manga_id: str) -> bool:
        """保留漫画元数据供删除筛选查询，清除文件、进度、标签、收藏及文件夹关联。"""
        with self._get_session() as session:
            manga = session.get(Manga, manga_id)
            if manga is None or manga.status == "deleted":
                return False
            # 清空文件关系由 ORM 级联删除文件，数据库外键级联清理阅读进度。
            manga.files.clear()
            session.execute(
                delete(MangaFavorite).where(MangaFavorite.manga_id == manga_id)
            )
            session.execute(delete(MangaTag).where(MangaTag.manga_id == manga_id))
            # 文件夹是本地分组，已删除漫画不应继续出现在文件夹成员里
            session.execute(
                delete(MangaFolderMember).where(MangaFolderMember.manga_id == manga_id)
            )
            manga.status = "deleted"
            manga.updated_at = utc_now()
            session.commit()
            return True

    def update_metadata(
        self,
        manga_id: str,
        title: Optional[str] = None,
        author: Optional[str] = None,
    ) -> bool:
        """更新漫画允许编辑的元数据字段

        Args:
            manga_id: 漫画ID
            title: 新标题，None 表示不修改
            author: 新作者，None 表示不修改

        Returns:
            bool: 是否找到并更新了漫画记录
        """
        with self._get_session() as session:
            manga = session.get(Manga, manga_id)
            if manga is None:
                return False
            if title is not None:
                manga.title = title
            if author is not None:
                manga.author = author
            manga.updated_at = utc_now()
            session.commit()
            return True

    def add_file(
        self,
        manga_id: str,
        file_path: str,
        page_count: Optional[int] = None,
        sha256: Optional[str] = None,
    ) -> MangaFile:
        """为指定漫画添加或更新整本合并 PDF 文件记录（chapter_index=0）

        Args:
            manga_id: 漫画ID
            file_path: PDF 文件绝对路径
            page_count: PDF页数，未知时使用0
            sha256: 已验证的文件摘要，未提供时清空旧摘要

        Returns:
            MangaFile: 已保存的文件记录
        """
        with self._get_session() as session:
            if self.download_root is None:
                raise ValueError("写入PDF文件前必须配置下载根目录")
            if session.get(Manga, manga_id) is None:
                raise ValueError(f"漫画记录不存在，无法写入文件: {manga_id}")
            resolved_path = Path(file_path).resolve()
            try:
                relative_path = str(resolved_path.relative_to(self.download_root))
            except ValueError as error:
                raise ValueError("PDF文件路径必须位于下载根目录内") from error
            if not resolved_path.is_file():
                raise FileNotFoundError(f"PDF文件不存在: {resolved_path}")
            file_size_bytes = resolved_path.stat().st_size
            existing = session.scalars(
                select(MangaFile).where(MangaFile.relative_path == relative_path)
            ).first()
            if existing is not None:
                if existing.manga_id != manga_id:
                    raise ValueError(
                        f"PDF相对路径已属于漫画 {existing.manga_id}: {relative_path}"
                    )
                existing.file_size_bytes = file_size_bytes
                existing.display_name = os.path.basename(file_path)
                existing.status = "ready"
                existing.updated_at = utc_now()
                existing.last_verified_at = None
                existing.sha256 = sha256
                if page_count is not None:
                    existing.page_count = page_count
                existing.relative_path = relative_path
                link_imported_favorites(session, manga_id)
                session.commit()
                session.refresh(existing)
                return existing
            existing_for_manga = session.scalars(
                select(MangaFile).where(
                    MangaFile.manga_id == manga_id,
                    MangaFile.chapter_index == 0,
                )
            ).first()
            if existing_for_manga is not None:
                existing_for_manga.display_name = os.path.basename(file_path)
                existing_for_manga.file_type = "pdf"
                existing_for_manga.mime_type = "application/pdf"
                existing_for_manga.file_size_bytes = file_size_bytes
                existing_for_manga.status = "ready"
                existing_for_manga.updated_at = utc_now()
                existing_for_manga.last_verified_at = None
                existing_for_manga.sha256 = sha256
                if page_count is not None:
                    existing_for_manga.page_count = page_count
                existing_for_manga.relative_path = relative_path
                link_imported_favorites(session, manga_id)
                session.commit()
                session.refresh(existing_for_manga)
                return existing_for_manga
            manga_file = MangaFile(
                manga_id=manga_id,
                chapter_index=0,
                display_name=os.path.basename(file_path),
                file_type="pdf",
                mime_type="application/pdf",
                file_size_bytes=file_size_bytes,
                page_count=page_count or 0,
                sha256=sha256,
                status="ready",
                updated_at=utc_now(),
                relative_path=relative_path,
            )
            session.add(manga_file)
            link_imported_favorites(session, manga_id)
            session.commit()
            session.refresh(manga_file)
            return manga_file

    def add_chapter_file(  # pylint: disable=too-many-arguments
        self,
        manga_id: str,
        chapter_index: int,
        file_path: str,
        page_count: Optional[int] = None,
        photo_id: Optional[str] = None,
        chapter_title: Optional[str] = None,
    ) -> MangaFile:
        """为指定漫画添加或更新一条章节 PDF 文件记录

        按 (manga_id, chapter_index) 幂等 upsert：重复下载同一章节时更新既有
        记录的路径与元数据，不产生重复行。保存成功后把漫画总页数同步为
        全部就绪文件页数之和（即各章节 PDF 页数合计）。

        Args:
            manga_id: 漫画ID
            chapter_index: 章节序号，从 1 开始；0 保留给整本合并文件
            file_path: 章节 PDF 文件绝对路径
            page_count: 章节 PDF 页数，未知时使用 0
            photo_id: JM 章节照片 ID
            chapter_title: 远程章节标题

        Returns:
            MangaFile: 已保存的章节文件记录
        """
        if chapter_index < 1:
            raise ValueError(f"章节序号必须从 1 开始: {chapter_index}")
        with self._get_session() as session:
            if self.download_root is None:
                raise ValueError("写入PDF文件前必须配置下载根目录")
            manga = session.get(Manga, manga_id)
            if manga is None:
                raise ValueError(f"漫画记录不存在，无法写入文件: {manga_id}")
            resolved_path = Path(file_path).resolve()
            try:
                relative_path = str(resolved_path.relative_to(self.download_root))
            except ValueError as error:
                raise ValueError("PDF文件路径必须位于下载根目录内") from error
            if not resolved_path.is_file():
                raise FileNotFoundError(f"PDF文件不存在: {resolved_path}")
            file_size_bytes = resolved_path.stat().st_size

            existing = session.scalars(
                select(MangaFile).where(
                    MangaFile.manga_id == manga_id,
                    MangaFile.chapter_index == chapter_index,
                )
            ).first()
            if existing is None:
                # 同一路径可能登记在其他章节序号下（重下时章节顺序变化），一并归位
                existing = session.scalars(
                    select(MangaFile).where(MangaFile.relative_path == relative_path)
                ).first()
                if existing is not None and existing.manga_id != manga_id:
                    raise ValueError(
                        f"PDF相对路径已属于漫画 {existing.manga_id}: {relative_path}"
                    )
            if existing is None:
                existing = MangaFile(
                    manga_id=manga_id,
                    chapter_index=chapter_index,
                    display_name=os.path.basename(file_path),
                    file_type="pdf",
                    mime_type="application/pdf",
                    file_size_bytes=file_size_bytes,
                    page_count=page_count or 0,
                    status="ready",
                    updated_at=utc_now(),
                    relative_path=relative_path,
                )
                session.add(existing)
            else:
                existing.chapter_index = chapter_index
                existing.display_name = os.path.basename(file_path)
                existing.file_type = "pdf"
                existing.mime_type = "application/pdf"
                existing.file_size_bytes = file_size_bytes
                existing.status = "ready"
                existing.updated_at = utc_now()
                existing.last_verified_at = None
                existing.sha256 = None
                if page_count is not None:
                    existing.page_count = page_count
                existing.relative_path = relative_path
            if photo_id is not None:
                existing.photo_id = photo_id
            if chapter_title is not None:
                existing.chapter_title = chapter_title
            # 章节化后漫画总页数 = 各就绪章节 PDF 页数之和
            session.flush()
            manga.page_count = self._sum_ready_page_counts(session, manga_id)
            manga.updated_at = utc_now()
            link_imported_favorites(session, manga_id)
            session.commit()
            session.refresh(existing)
            return existing

    @staticmethod
    def _sum_ready_page_counts(session: Any, manga_id: str) -> int:
        """汇总指定漫画全部就绪文件记录的页数（整本记录即其自身页数）。

        调用方需先 session.flush()，确保本次事务内的页数变更参与汇总
        （仓储会话关闭 autoflush）。
        """
        return int(
            session.scalar(
                select(func.coalesce(func.sum(MangaFile.page_count), 0)).where(
                    MangaFile.manga_id == manga_id,
                    MangaFile.status == "ready",
                )
            )
            or 0
        )

    def get_file(self, file_id: int) -> Optional[MangaFile]:
        """按主键查询 PDF 文件记录

        Args:
            file_id: 文件记录ID

        Returns:
            Optional[MangaFile]: 文件记录，不存在时返回 None
        """
        with self._get_session() as session:
            return session.get(MangaFile, file_id)

    def update_page_count(self, file_id: int, page_count: int) -> bool:
        """按阅读器解析的实际页数同步文件和漫画，在一个事务内完成。

        章节化布局下漫画总页数为各就绪文件页数之和；整本记录（单文件）
        汇总结果即该文件自身页数，语义不变。
        """
        if page_count <= 0:
            raise ValueError("PDF页数必须大于 0")
        with self._get_session() as session:
            manga_file = session.get(MangaFile, file_id)
            if manga_file is None:
                return False
            manga = session.get(Manga, manga_file.manga_id)
            if manga is None:
                raise RuntimeError("PDF关联的漫画记录不存在")
            if manga_file.page_count != page_count:
                now = utc_now()
                manga_file.page_count = page_count
                manga_file.updated_at = now
                # 先 flush 使本次页数变更参与汇总（会话关闭 autoflush）
                session.flush()
                manga.page_count = self._sum_ready_page_counts(
                    session, manga_file.manga_id
                )
                manga.updated_at = now
                session.commit()
            return True

    def list_files(self, manga_id: str) -> List[MangaFile]:
        """查询指定漫画的 PDF 文件记录列表

        Args:
            manga_id: 漫画ID

        Returns:
            List[MangaFile]: 文件记录列表
        """
        with self._get_session() as session:
            stmt = (
                select(MangaFile)
                .where(MangaFile.manga_id == manga_id)
                .order_by(MangaFile.created_at)
            )
            return list(session.scalars(stmt).all())

    def is_downloaded(self, manga_id: str) -> bool:
        """判断漫画是否已下载且本地 PDF 文件实际存在。"""
        return self.are_downloaded([manga_id]).get(manga_id, False)

    def reading_summary_for_mangas(self, manga_ids: List[str]) -> Dict[str, int]:
        """按漫画统计已读完章节数（一次 JOIN 查询，供列表页聚合）

        已读完判定：文件就绪、页数大于 0 且阅读进度页码达到文件总页数。
        整本记录（chapter_index=0）按其自身进度计入 0 或 1。

        Returns:
            Dict[str, int]: 漫画ID → 已读完章节数；无进度的漫画不在结果中
        """
        if not manga_ids:
            return {}
        with self._get_session() as session:
            rows = session.execute(
                select(
                    MangaFile.manga_id,
                    func.count(),  # pylint: disable=not-callable
                )
                .join(
                    ReadingProgress,
                    ReadingProgress.manga_file_id == MangaFile.id,
                )
                .where(
                    MangaFile.manga_id.in_(manga_ids),
                    MangaFile.status == "ready",
                    MangaFile.page_count > 0,
                    ReadingProgress.page_number >= MangaFile.page_count,
                )
                .group_by(MangaFile.manga_id)
            ).all()
        return {manga_id: int(count) for manga_id, count in rows}

    def are_downloaded(self, manga_ids: List[str]) -> Dict[str, bool]:
        """批量判断漫画是否已下载，文件记录必须为 ready 且路径实际存在。

        本体丢失（文件不存在或漫画状态非 downloaded）返回 False，调用方
        据此允许重新下载，不会被误判为已完成。
        """
        if not manga_ids:
            return {}
        if self.download_root is None:
            raise ValueError("判断漫画是否已下载前必须配置下载根目录")
        unique_ids = list(dict.fromkeys(manga_ids))
        with self._get_session() as session:
            mangas = session.scalars(
                select(Manga)
                .where(Manga.id.in_(unique_ids))
                .options(selectinload(Manga.files))
            ).all()
        states = {manga_id: False for manga_id in unique_ids}
        root = self.download_root
        for manga in mangas:
            if manga.status != "downloaded":
                continue
            for manga_file in manga.files:
                if manga_file.status != "ready" or not manga_file.relative_path:
                    continue
                file_path = (root / manga_file.relative_path).resolve()
                try:
                    file_path.relative_to(root)
                except ValueError:
                    # 登记路径越界时按文件不可用处理，避免误判为已下载
                    continue
                if file_path.is_file():
                    states[manga.id] = True
                    break
        return states

    def list_verifiable_files(self) -> List[MangaFile]:
        """查询参与校验的 PDF 文件记录（排除正在删除或已删除）。"""
        statuses = ("ready", "missing", "corrupted", "invalid_path")
        with self._get_session() as session:
            stmt = (
                select(MangaFile)
                .where(MangaFile.status.in_(statuses))
                .order_by(MangaFile.id)
            )
            return list(session.scalars(stmt).all())

    def update_file_status(self, file_id: int, status: str) -> bool:
        """更新 PDF 文件状态并返回是否找到目标文件。"""
        if status not in _VALID_FILE_STATUSES:
            raise ValueError(f"不支持的文件状态: {status}")

        with self._get_session() as session:
            manga_file = session.get(MangaFile, file_id)
            if manga_file is None:
                return False
            manga_file.status = status
            manga_file.updated_at = utc_now()
            session.commit()
            return True

    def apply_file_verification(  # pylint: disable=too-many-arguments
        self,
        file_id: int,
        status: str,
        file_size_bytes: int,
        file_mtime: Optional[datetime],
        sha256: Optional[str],
        verified_at: Optional[datetime],
    ) -> bool:
        """写入单次文件校验结果，返回是否找到目标文件。

        文件读取与哈希必须在调用本方法前完成，事务内不做文件 I/O。
        """
        if status not in _VALID_FILE_STATUSES:
            raise ValueError(f"不支持的文件状态: {status}")

        with self._get_session() as session:
            manga_file = session.get(MangaFile, file_id)
            if manga_file is None:
                return False
            manga_file.status = status
            manga_file.file_size_bytes = file_size_bytes
            manga_file.file_mtime = file_mtime
            manga_file.sha256 = sha256
            manga_file.last_verified_at = verified_at
            manga_file.updated_at = utc_now()
            # 校验通过且文件恢复时同步恢复漫画状态，避免文件正常但漫画仍标记缺失
            if status == "ready":
                manga = session.get(Manga, manga_file.manga_id)
                if manga is not None and manga.status in ("missing_file", "favorited"):
                    manga.status = "downloaded"
                    manga.updated_at = utc_now()
            session.commit()
            return True

    def mark_manga_missing(self, manga_id: str) -> bool:
        """将漫画及其文件标记为缺失，不删除数据库记录。"""
        with self._get_session() as session:
            manga = session.get(Manga, manga_id)
            # favorited 表示尚未下载，预期没有文件，不能按缺失文件处理
            if manga is None or manga.status in ("deleted", "favorited"):
                return False
            manga.status = "missing_file"
            manga.updated_at = utc_now()
            for manga_file in manga.files:
                manga_file.status = "missing"
                manga_file.updated_at = utc_now()
            session.commit()
            return True

    def mark_manga_deleting(self, manga_id: str) -> bool:
        """将漫画关联文件标记为删除中，表示删除流程已开始。

        删除流程先标记 deleting 再执行磁盘删除，便于并发方识别
        正在被删除的文件；标记不删除任何数据库记录。
        """
        with self._get_session() as session:
            manga = session.get(Manga, manga_id)
            if manga is None:
                return False
            for manga_file in manga.files:
                manga_file.status = "deleting"
                manga_file.updated_at = utc_now()
            session.commit()
            return True

    def resolve_file_path(self, file_id: int, download_root: str) -> Path:
        """解析登记文件路径并校验其位于下载根目录内。"""
        root = Path(download_root).resolve()
        with self._get_session() as session:
            manga_file = session.get(MangaFile, file_id)
            if manga_file is None or not manga_file.relative_path:
                raise ValueError("文件未登记相对路径")
            resolved_path = (root / manga_file.relative_path).resolve()
            try:
                resolved_path.relative_to(root)
            except ValueError as error:
                raise ValueError("文件路径超出下载根目录") from error
            if not resolved_path.is_file():
                raise FileNotFoundError(f"文件不存在: {resolved_path}")
            return resolved_path

    def delete_files(self, manga_id: str) -> int:
        """删除指定漫画的全部 PDF 文件记录

        Args:
            manga_id: 漫画ID

        Returns:
            int: 删除的记录数量
        """
        with self._get_session() as session:
            result = session.execute(
                delete(MangaFile).where(MangaFile.manga_id == manga_id)
            )
            session.commit()
            return result.rowcount or 0

    def list_whole_ready_files(self) -> List[Tuple[Manga, MangaFile]]:
        """查询全部整本合并记录（chapter_index=0 且 ready）及其漫画

        供章节化拆分工具枚举候选；排除已删除漫画。

        Returns:
            List[Tuple[Manga, MangaFile]]: (漫画, 整本文件记录) 列表，按漫画ID升序
        """
        with self._get_session() as session:
            rows = session.execute(
                select(Manga, MangaFile)
                .join(MangaFile, MangaFile.manga_id == Manga.id)
                .where(
                    MangaFile.chapter_index == 0,
                    MangaFile.status == "ready",
                    Manga.status != "deleted",
                )
                .order_by(Manga.id)
            ).all()
        return list(rows)

    def delete_file(self, file_id: int) -> bool:
        """删除单条文件记录（阅读进度由数据库外键级联清理）

        Args:
            file_id: 文件记录ID

        Returns:
            bool: 是否删除了记录
        """
        with self._get_session() as session:
            manga_file = session.get(MangaFile, file_id)
            if manga_file is None:
                return False
            session.delete(manga_file)
            session.commit()
            return True

    def refresh_page_count(self, manga_id: str) -> None:
        """把漫画总页数同步为全部就绪文件页数之和

        章节化拆分删除整本记录后调用，剔除整本页数的重复计入。

        Raises:
            ValueError: 漫画记录不存在
        """
        with self._get_session() as session:
            manga = session.get(Manga, manga_id)
            if manga is None:
                raise ValueError(f"漫画记录不存在: {manga_id}")
            manga.page_count = self._sum_ready_page_counts(session, manga_id)
            manga.updated_at = utc_now()
            session.commit()

    def count(self) -> int:
        """统计有效漫画记录总数，不包含仅供查询的已删除元数据。"""
        with self._get_session() as session:
            return len(
                list(
                    session.scalars(
                        select(Manga).where(Manga.status != "deleted")
                    ).all()
                )
            )

    def total_file_size_bytes(self) -> int:
        """统计全部就绪 PDF 的总字节数，无文件时返回 0。

        只累加 manga_file.status='ready' 的记录，missing/invalid 不计入，
        与仪表盘"漫画数量"卡片语义一致（仅展示有效库存）。
        """
        with self._get_session() as session:
            total = session.scalar(
                select(func.coalesce(func.sum(MangaFile.file_size_bytes), 0)).where(
                    MangaFile.status == "ready"
                )
            )
            return int(total or 0)
