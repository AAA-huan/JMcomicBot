"""命令执行器，负责执行命令"""

from typing import Any, Callable, Dict, List, Optional, Tuple

import os
import threading
import time

from src.database.repositories import MangaRepository, MangaTagRepository
from src.download.manager import QQDownloadNotifier
from src.logging.logger_config import logger
from src.service import (
    DownloadService,
    MangaBlacklistService,
    MangaService,
    OperationContext,
)
from src.service.manga_service import ADMIN_FAVORITE_DELETE_MESSAGE
from src.service.results import MangaDeleteOutcome
from src.utils.batch import (
    QUERY_PAGE_SEND_INTERVAL,
    format_batch_response,
    paginate_blocks,
    parse_batch_params,
    validate_manga_ids,
)
from src.utils.helpers import (
    find_manga_pdf,
    get_file_size_mb,
    list_downloaded_mangas_with_size,
)

from .parser import CommandParser


class CommandExecutor:
    """命令执行器，负责执行各种命令"""

    VERSION = "3.2.5"

    def __init__(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        message_sender: Callable[[str, str, Optional[str], bool], None],
        # 文件发送器额外接受关键字参数 source/requested_by，用于任务记录归属
        file_sender: Callable[..., None],
        download_manager: Any,
        config: Dict[str, Any],
        self_id_getter: Callable[[], Optional[str]],
        permission_manager: Any,
        download_service: DownloadService,
        manga_service: MangaService,
        resend_handler: Optional[Callable[[str, Optional[str], bool], int]] = None,
        send_status_provider: Optional[Callable[[], Dict[str, Any]]] = None,
        manga_repo: Optional[MangaRepository] = None,
        tag_repo: Optional[MangaTagRepository] = None,
        blacklist_service: Optional[MangaBlacklistService] = None,
    ) -> None:
        """
        初始化命令执行器

        Args:
            message_sender: 消息发送函数
            file_sender: 文件发送函数
            download_manager: 下载管理器实例
            config: 配置字典
            self_id_getter: 获取自身ID的函数
            permission_manager: 权限管理器实例
            download_service: 下载队列应用服务
            manga_service: 漫画元数据与删除应用服务
            resend_handler: 重发断线留存文件的处理函数，入参(user_id, group_id, private)，返回重发数量
            send_status_provider: 获取文件发送队列状态的函数，返回包含running等字段的字典
            manga_repo: 漫画元数据仓储，用于数据库查询
            tag_repo: 漫画标签仓储，用于按标签查询漫画
            blacklist_service: 漫画黑名单应用服务
        """
        self.message_sender = message_sender
        self.file_sender = file_sender
        self.download_manager = download_manager
        self.config = config
        self.self_id_getter = self_id_getter
        self.permission_manager = permission_manager
        self.download_service = download_service
        self.manga_service = manga_service
        self.resend_handler = resend_handler
        self.send_status_provider = send_status_provider
        self.manga_repo = manga_repo
        self.tag_repo = tag_repo
        self.blacklist_service = blacklist_service
        # 批量发送参数独立保存，SettingsService 通过 update_batch_settings 显式更新
        self.send_batch_size: int = int(self.config.get("FILE_SEND_BATCH_SIZE", 10))
        self.send_batch_interval: float = float(
            self.config.get("FILE_SEND_BATCH_INTERVAL", 7)
        )
        self.command_parser = CommandParser()
        self.logger = logger
        self.SELF_ID: Optional[str] = None
        # 发送取消标记：取消指定/全部发送任务（线程安全）
        self._cancelled_sends: set = set()
        self._cancel_send_all: bool = False
        self._cancel_send_lock: threading.RLock = threading.RLock()

    def update_batch_settings(
        self,
        batch_size: Optional[int] = None,
        batch_interval: Optional[float] = None,
    ) -> None:
        """由 SettingsService 调用，显式更新批量发送参数并立即生效。"""
        if batch_size is not None:
            if batch_size < 1:
                raise ValueError("每批发送数量必须至少为 1")
            self.send_batch_size = batch_size
            self.config["FILE_SEND_BATCH_SIZE"] = batch_size
        if batch_interval is not None:
            if batch_interval <= 0:
                raise ValueError("批次发送间隔必须大于 0")
            self.send_batch_interval = batch_interval
            self.config["FILE_SEND_BATCH_INTERVAL"] = batch_interval
        self.logger.info(
            "批量发送参数已更新: "
            f"每批 {self.send_batch_size} 个, "
            f"批次间隔 {self.send_batch_interval} 秒"
        )

    def execute_command(
        self,
        user_id: str,
        message: str,
        group_id: Optional[str] = None,
        private: bool = True,
    ) -> None:
        """
        执行用户命令

        Args:
            user_id: 用户ID
            message: 原始消息内容
            group_id: 群组ID（群聊时提供）
            private: 是否为私聊

        Raises:
            ValueError: 当消息为空或命令格式错误时
        """
        command_id = hash(str(time.time()) + message[:50])
        self.logger.info(
            f"[命令ID:{command_id}] 开始处理命令 - 用户{user_id}, 私聊={private}"
        )

        if message is None:
            error_msg = (
                "(｡•﹃•｡)叽里咕噜说什么呢，听不懂。\n发送漫画帮助看看我怎么用吧！"
            )
            self.message_sender(user_id, error_msg, group_id, private)
            raise ValueError("收到空消息")

        try:
            cmd, args = self.command_parser.parse(message)
        except ValueError as e:
            self.logger.warning(f"[命令ID:{command_id}] 命令解析失败: {e}")
            error_msg = self.command_parser.get_error_message("unknown")
            self.message_sender(user_id, error_msg, group_id, private)
            raise

        self.logger.info(
            f"[命令ID:{command_id}] 处理命令 - 用户{user_id}: 标准化命令='{cmd}', 参数='{args}', 私聊={private}"
        )

        if not self.command_parser.validate_params(cmd, args):
            error_msg = self.command_parser.get_error_message(cmd)
            self.logger.warning(f"[命令ID:{command_id}] 参数验证失败: {error_msg}")
            self.message_sender(user_id, error_msg, group_id, private)
            raise ValueError(f"参数验证失败: {error_msg}")

        try:
            self.permission_manager.check_user_permission(user_id, group_id, private)
        except ValueError as e:
            self.logger.warning(f"[命令ID:{command_id}] 权限检查失败: {e}")
            self.message_sender(user_id, str(e), group_id, private)
            raise

        self._dispatch_command(user_id, cmd, args, group_id, private)

    def _dispatch_command(
        self,
        user_id: str,
        cmd: str,
        args: str,
        group_id: Optional[str],
        private: bool,
    ) -> None:
        """
        分发命令到对应的处理函数

        Args:
            user_id: 用户ID
            cmd: 标准化的命令名
            args: 命令参数
            group_id: 群组ID
            private: 是否为私聊
        """
        command_handlers = {
            "help": self._send_help,
            "download": self._handle_manga_download,
            "send": self._handle_manga_send,
            "list": self._query_downloaded_manga,
            "query": self._handle_manga_query,
            "version": self._send_version_info,
            "progress": self._show_download_progress,
            "send_progress": self._show_send_progress,
            "test_id": self._test_id,
            "test_file": self._test_file,
            "welcome": self._send_welcome,
            "delete": self._handle_manga_delete,
            "blacklist": self._handle_manga_blacklist,
            "unblacklist": self._handle_manga_unblacklist,
            "resend": self._handle_manga_resend,
            "egg": self._handle_egg,
        }

        handler = command_handlers.get(cmd)
        if handler:
            handler(user_id, args, group_id, private)
        else:
            self.logger.warning(f"未知命令: {cmd}")
            error_msg = self.command_parser.get_error_message("unknown")
            self.message_sender(user_id, error_msg, group_id, private)

    def _get_chapter_count(self, manga_id: str, pdf_count: int) -> int:
        """获取漫画章节数，数据库没有有效记录时回退为 PDF 文件数"""
        if self.manga_repo is None:
            return pdf_count

        manga = self.manga_repo.get(manga_id)
        if manga is None or manga.chapter_count <= 0:
            return pdf_count
        return manga.chapter_count

    def _has_sendable_file(self, manga_id: str) -> bool:
        """判断漫画是否已有可发送的就绪文件（快速预检，不做章节合并）"""
        if self.manga_repo is None:
            return False
        return self.manga_repo.is_downloaded(manga_id)

    def _get_manga_pdf_paths(self, manga_id: str) -> List[str]:
        """获取漫画当前就绪的 PDF 文件路径列表（按章节序号升序）

        优先按数据库文件记录解析（兼容章节化子目录布局）；数据库无记录
        或记录文件全部缺失时，回退到顶层目录按文件名前缀匹配。
        """
        download_path = str(self.config["MANGA_DOWNLOAD_PATH"])
        if self.manga_repo is not None:
            paths: List[str] = []
            manga = self.manga_repo.get(manga_id)
            if manga is not None:
                for manga_file in sorted(manga.files, key=lambda f: f.chapter_index):
                    if manga_file.status != "ready" or not manga_file.relative_path:
                        continue
                    try:
                        paths.append(
                            str(
                                self.manga_repo.resolve_file_path(
                                    manga_file.id, download_path
                                )
                            )
                        )
                    except (FileNotFoundError, ValueError):
                        continue
            if paths:
                return paths
        return find_manga_pdf(download_path, manga_id) or []

    def _send_help(
        self, user_id: str, args: str, group_id: Optional[str], private: bool
    ) -> None:
        """发送帮助信息"""
        del args  # 保留命令处理器签名，此命令无需参数。
        help_text = f"📚 帮助 📚(版本{self.VERSION})\n\n"

        if not private:
            help_text += "⚠️ 在群聊中请先@我再发送命令！\n\n"

        help_text += "💡 可用命令：\n"
        help_text += "- 漫画帮助：显示此帮助信息\n"
        help_text += "- 漫画下载 <漫画ID>：下载指定ID的漫画\n"
        help_text += "- 发送漫画 <漫画ID>：发送指定ID的已下载漫画\n"
        help_text += "- 查询漫画 <漫画ID>：查询指定ID的漫画是否已下载\n"
        help_text += (
            "- 查询漫画 -t <标签>：按标签查询已下载的漫画（多标签用逗号分隔，取交集）\n"
        )
        help_text += "- 查询漫画 -z <作者>：按作者查询已下载的漫画\n"
        help_text += "- 漫画下载 -c <ID列表,可空>：取消下载（空表示取消全部）\n"
        help_text += "- 发送漫画 -c <ID列表,可空>：取消发送（空表示取消全部）\n"
        help_text += "- 漫画列表：查询已下载漫画（-a 列出全部，-2 查看第2页）\n"
        help_text += "- 下载进度：查看当前漫画下载队列的状况\n"
        help_text += "- 发送进度：查看当前漫画发送队列的状况\n"
        help_text += "- 删除漫画 <漫画ID>：删除指定ID的已下载漫画（仅限特定用户）\n"
        help_text += "- 拉黑 <漫画ID>：将漫画加入黑名单并拦截下载（仅限特定用户）\n"
        help_text += "- 解除拉黑 <漫画ID>：将漫画移出黑名单（仅限特定用户）\n"
        help_text += "\n⚠️ 注意事项：\n"
        help_text += "- 命令与漫画ID之间记得加空格\n"
        help_text += "- 对漫画ID可进行批量操作,批量操作使用逗号分隔多个ID\n"
        help_text += "- 下载过程可能需要一些时间，请耐心等待\n"
        help_text += f"🔖 当前版本: {self.VERSION}"

        self.message_sender(user_id, help_text, group_id, private)

    def _handle_manga_download(
        self, user_id: str, params: str, group_id: Optional[str], private: bool
    ) -> None:
        """处理漫画下载请求，支持批量下载；-c 参数用于取消下载"""
        try:
            # 取消下载：-c（全部）/ -c id（单个）/ -c id1,id2（批量）
            if params.strip().startswith("-c"):
                cancel_params = params.strip()[2:].strip()
                self._cancel_downloads(user_id, cancel_params, group_id, private)
                return

            manga_ids, use_all = parse_batch_params(params)

            if use_all:
                self.message_sender(
                    user_id,
                    "❌ 下载命令不支持 --all 参数\n请提供具体的漫画ID",
                    group_id,
                    private,
                )
                return

            if not manga_ids:
                self.message_sender(
                    user_id,
                    "❌ 参数错误！请提供有效的漫画ID",
                    group_id,
                    private,
                )
                return

            manga_ids = validate_manga_ids(manga_ids)

            # 统一启动异步线程处理所有下载
            threading.Thread(
                target=self._download_manga_files,
                args=(user_id, manga_ids, group_id, private),
                daemon=True,
                name="command-download",
            ).start()

        except ValueError as e:
            self.logger.warning(f"下载参数解析失败: {e}")
            self.message_sender(user_id, str(e), group_id, private)

    def _cancel_downloads(
        self, user_id: str, cancel_params: str, group_id: Optional[str], private: bool
    ) -> None:
        """取消下载任务：空参数取消全部，否则取消指定漫画ID

        Args:
            user_id: 用户ID
            cancel_params: -c 后的参数（空表示取消全部）
            group_id: 群组ID
            private: 是否为私聊
        """
        self.logger.info(f"取消下载请求 - 用户{user_id}, 参数: '{cancel_params}'")

        if not cancel_params:
            result = self.download_service.cancel_all()
            response = (
                f"🛑 已取消全部下载任务（共 {result.cancelled_count} 个）"
                if result.cancelled_count
                else "✅ 当前没有待取消的下载任务"
            )
            self.message_sender(user_id, response, group_id, private)
            return

        manga_ids = validate_manga_ids(parse_batch_params(cancel_params)[0])
        result = self.download_service.cancel(manga_ids)

        if result.cancelled_ids:
            response = (
                f"🛑 已取消 {result.cancelled_count} 个下载任务："
                f"{', '.join(result.cancelled_ids)}"
            )
        else:
            response = "❌ 未找到待取消的下载任务（可能正在下载中或不在队列中）"
        self.message_sender(user_id, response, group_id, private)

    def _download_manga_files(self, user_id, manga_ids, group_id, private):
        """漫画下载函数"""
        self.logger.info(
            f"处理漫画下载请求 - 用户{user_id}, 漫画id数量: {len(manga_ids)}"
        )

        response = f"开始下载 {len(manga_ids)} 个漫画，请稍候...\n\n"
        response += "已添加到下载队列：\n"
        for i, manga_id in enumerate(manga_ids[:10], 1):
            response += f"  {i}. {manga_id}\n"
        if len(manga_ids) > 10:
            response += f"  ... 还有 {len(manga_ids) - 10} 个\n"

        self.message_sender(user_id, response, group_id, private)

        notifier = QQDownloadNotifier(
            message_sender=self.message_sender,
            file_sender=self.file_sender,
            user_id=user_id,
            group_id=group_id,
            private=private,
        )
        operation_context = OperationContext.qq(user_id, group_id)
        manga_blocks: List[str] = []
        for manga_id in manga_ids:
            try:
                # 黑名单优先于队列与已下载检查，避免已下载漫画绕过下载拦截
                if (
                    self.blacklist_service is not None
                    and self.blacklist_service.is_blacklisted(manga_id)
                ):
                    manga_blocks.append(f"• {manga_id} — 🚫 已被拉黑，跳过下载")
                    continue

                if manga_id in self.download_manager.downloading_mangas:
                    manga_blocks.append(f"• {manga_id} — 正在下载中")
                    continue

                if manga_id in self.download_manager.queued_tasks:
                    manga_blocks.append(f"• {manga_id} — 已在下载队列中")
                    continue

                # 检查漫画是否已经下载（DB 驱动，兼容整本与章节化布局）
                if self._has_sendable_file(manga_id):
                    chapter_count = self._get_chapter_count(manga_id, 1)
                    chapter_info = f"（共 {chapter_count} 个章节）"
                    manga_blocks.append(f"• {manga_id} — ✅ 已下载{chapter_info}")
                    continue

                # 通过应用服务加入下载队列，渠道通知由 notifier 承担
                request_result = self.download_service.request(
                    [manga_id], operation_context, notifier
                )
                if request_result.skipped_blacklisted:
                    manga_blocks.append(f"• {manga_id} — 🚫 已被拉黑，跳过下载")
                elif request_result.skipped_downloaded:
                    manga_blocks.append(f"• {manga_id} — ✅ 已下载，跳过重复下载")
                elif request_result.duplicate_count:
                    manga_blocks.append(f"• {manga_id} — 已在下载队列中")

            except Exception as e:  # pylint: disable=broad-exception-caught
                self.logger.error(f"下载漫画 {manga_id} 出错: {e}")
                manga_blocks.append(f"• {manga_id} — ❌ {str(e)}")

        # 若全是未下载的漫画则不发送消息
        if manga_blocks:
            pages = paginate_blocks(manga_blocks, "📊 下载结果")
            for i, page in enumerate(pages):
                self.message_sender(user_id, page, group_id, private)
                if i < len(pages) - 1:
                    time.sleep(QUERY_PAGE_SEND_INTERVAL)

    def _handle_manga_send(
        self, user_id: str, params: str, group_id: Optional[str], private: bool
    ) -> None:
        """处理漫画发送请求，支持批量发送；-c 参数用于取消发送"""
        try:
            # 取消发送：-c（全部）/ -c id（单个）/ -c id1,id2（批量）
            if params.strip().startswith("-c"):
                cancel_params = params.strip()[2:].strip()
                self._cancel_sends(user_id, cancel_params, group_id, private)
                return

            manga_ids, use_all = parse_batch_params(params)

            if use_all:
                manga_ids = self._get_all_downloaded_manga_ids()
                if not manga_ids:
                    self.message_sender(
                        user_id,
                        "❌ 当前没有已下载的漫画",
                        group_id,
                        private,
                    )
                    return

            if not manga_ids:
                self.message_sender(
                    user_id,
                    "❌ 参数错误！请提供有效的漫画ID",
                    group_id,
                    private,
                )
                return

            manga_ids = validate_manga_ids(manga_ids)

            # 统一启动异步线程处理所有发送
            threading.Thread(
                target=self._send_manga_files,
                args=(user_id, manga_ids, group_id, private),
                daemon=True,
                name="command-send",
            ).start()

        except ValueError as e:
            self.logger.warning(f"发送参数解析失败: {e}")
            self.message_sender(user_id, str(e), group_id, private)

    def _cancel_sends(
        self, user_id: str, cancel_params: str, group_id: Optional[str], private: bool
    ) -> None:
        """取消发送任务：空参数取消全部，否则取消指定漫画ID

        Args:
            user_id: 用户ID
            cancel_params: -c 后的参数（空表示取消全部）
            group_id: 群组ID
            private: 是否为私聊
        """
        self.logger.info(f"取消发送请求 - 用户{user_id}, 参数: '{cancel_params}'")

        with self._cancel_send_lock:
            if not cancel_params:
                self._cancel_send_all = True
                self._cancelled_sends.clear()
                response = "🛑 已设置取消全部发送任务"
                self.message_sender(user_id, response, group_id, private)
                return

            manga_ids = validate_manga_ids(parse_batch_params(cancel_params)[0])
            self._cancelled_sends.update(manga_ids)
            response = (
                f"🛑 已设置取消 {len(manga_ids)} 个发送任务：{', '.join(manga_ids)}"
            )
            self.message_sender(user_id, response, group_id, private)

    def _is_send_cancelled(self, manga_id: str) -> bool:
        """检查指定漫画的发送是否被取消（线程安全）"""
        with self._cancel_send_lock:
            if self._cancel_send_all:
                return True
            return manga_id in self._cancelled_sends

    def _reset_send_cancel(self) -> None:
        """发送完成后重置取消标记（供单次发送流程复用）"""
        with self._cancel_send_lock:
            self._cancel_send_all = False
            self._cancelled_sends.clear()

    def _send_manga_files(self, user_id, manga_ids, group_id, private):
        """发送漫画函数"""
        self.logger.info(
            f"处理批量漫画发送请求 - 用户{user_id}, 漫画ID数量: {len(manga_ids)}"
        )

        # 开始新一批发送前重置取消标记，避免上一次的取消残留影响本次
        self._reset_send_cancel()

        response = f"开始发送 {len(manga_ids)} 个漫画，请稍候...\n\n"
        response += "发送队列：\n"
        for i, manga_id in enumerate(manga_ids[:10], 1):
            response += f"  {i}. {manga_id}\n"
        if len(manga_ids) > 10:
            response += f"  ... 还有 {len(manga_ids) - 10} 个\n"
        self.message_sender(user_id, response, group_id, private)

        # 发送进度按漫画文件计数（整本与章节化布局每本发送一个文件）；
        # 预检只查 DB 就绪状态，不做章节合并，合并延后到实际发送时进行
        total_files = 0
        for manga_id in manga_ids:
            if manga_id in self.download_manager.downloading_mangas:
                continue
            if self._has_sendable_file(manga_id):
                total_files += 1

        batch_size = self.send_batch_size
        results: List[Tuple[str, bool, str]] = []
        file_count = 0

        for manga_id in manga_ids:
            try:
                # 发送被取消的漫画直接跳过
                if self._is_send_cancelled(manga_id):
                    results.append((manga_id, False, "已取消发送"))
                    continue

                if manga_id in self.download_manager.downloading_mangas:
                    results.append(
                        (
                            manga_id,
                            False,
                            "正在下载中，请等待下载完成",
                        )
                    )
                    continue

                # 文件来源为 DB 解析结果：整本记录发原文件，
                # 章节化布局合并为单个临时文件发送（发送后自动删除）
                resolution = self.manga_service.resolve_send_files(manga_id)
                success_count = 0
                for pdf_path in resolution.file_paths:
                    try:
                        # QQ「发送」命令触发，来源记为 qq，请求人为发起用户；
                        # 临时合并文件发送完成后由发送队列删除
                        self.file_sender(
                            user_id,
                            str(pdf_path),
                            group_id,
                            private,
                            source="qq",
                            requested_by=user_id,
                            cleanup_after_send=resolution.cleanup_after_send,
                        )
                        success_count += 1
                        file_count += 1

                        if file_count % batch_size == 0 and file_count != total_files:
                            progress = f"⏳ 发送进度：已发送 {file_count} 个文件，继续发送中..."
                            self.message_sender(user_id, progress, group_id, private)
                            batch_interval = self.send_batch_interval
                            time.sleep(batch_interval)
                    except Exception as e:  # pylint: disable=broad-exception-caught
                        self.logger.error(f"发送漫画文件失败: {pdf_path}, {e}")

                results.append(
                    (
                        manga_id,
                        success_count > 0,
                        f"发送成功 {success_count}/{len(resolution.file_paths)} 个PDF文件"
                        f"（共 {self._get_chapter_count(manga_id, len(resolution.file_paths))} 个章节）",
                    )
                )

            except Exception as e:  # pylint: disable=broad-exception-caught
                self.logger.error(f"发送漫画 {manga_id} 出错: {e}")
                results.append((manga_id, False, str(e)))

        response = format_batch_response("发送", results)
        self.message_sender(user_id, response, group_id, private)

    def _query_downloaded_manga(
        self, user_id: str, params: str, group_id: Optional[str], private: bool
    ) -> None:
        """查询已下载的漫画"""
        self.logger.info(f"开始处理漫画列表查询 - 用户{user_id}")

        try:
            pdf_files = self._list_pdf_files()

            if not pdf_files:
                response = (
                    "📚↖(^ω^)↗ 目前没有已下载的漫画PDF文件！\n"
                    "把你们珍藏的车牌号都统统交给我吧~~~"
                )
                self.message_sender(user_id, response, group_id, private)
                return

            total_size = sum(size for _, size in pdf_files)
            pdf_count = len(pdf_files)
            manga_count = len({name.split("-", 1)[0] for name, _ in pdf_files})
            params = params.strip()

            # 模式 1：无参数 → 概览信息
            if not params:
                response = (
                    f"📊 总计：{manga_count} 个漫画，{pdf_count} 个PDF文件，"
                    f"总大小 {total_size} MB"
                )
                self.message_sender(user_id, response, group_id, private)
                return

            # 模式 2：-a / --all → 发送全部条目
            manga_blocks = [
                f"  {i + 1}. {name} ({size} MB)"
                for i, (name, size) in enumerate(pdf_files)
            ]

            if params in ("-a", "--all"):
                pages = paginate_blocks(manga_blocks, "📚 已下载的漫画列表")
                for i, page in enumerate(pages):
                    if i == len(pages) - 1:
                        page += (
                            f"\n\n总计：{manga_count} 个漫画，"
                            f"{pdf_count} 个PDF文件，总大小：{total_size} MB"
                        )
                    self.message_sender(user_id, page, group_id, private)
                    if i < len(pages) - 1:
                        time.sleep(QUERY_PAGE_SEND_INTERVAL)
                return

            # 模式 3：-<页码> → 发送指定页
            page_num = int(params[1:])
            page_size = 50
            total_pages = (pdf_count + page_size - 1) // page_size

            if page_num < 1 or page_num > total_pages:
                response = (
                    f"❌ 页码无效！共有 {total_pages} 页，"
                    f"当前页码应在 1~{total_pages} 之间"
                )
                self.message_sender(user_id, response, group_id, private)
                return

            start = (page_num - 1) * page_size
            end = min(start + page_size, pdf_count)
            page_content = "\n".join(manga_blocks[start:end])
            response = (
                f"📚 已下载的漫画列表（第{page_num}/{total_pages}页）\n\n"
                f"{page_content}\n\n"
                f"总计：{manga_count} 个漫画，{pdf_count} 个PDF文件，"
                f"总大小：{total_size} MB"
            )
            self.message_sender(user_id, response, group_id, private)

        except FileNotFoundError as e:
            self.logger.error(f"查询已下载漫画出错: {e}")
            error_msg = "❌ 下载目录不存在！\n快让主人帮我检查一下ヽ(ﾟДﾟ)ﾉ"
            self.message_sender(user_id, error_msg, group_id, private)

    def _get_all_downloaded_manga_ids(self) -> List[str]:
        """获取所有已下载的漫画ID列表"""
        try:
            pdf_files = self._list_pdf_files()
            return [name.split("-")[0] for name, _ in pdf_files]
        except FileNotFoundError as e:
            self.logger.error(f"查询已下载漫画出错: {e}")
            return []

    def _list_pdf_files(self) -> List[Tuple[str, float]]:
        """获取已下载漫画PDF文件列表

        优先从数据库读取漫画元数据及文件记录，并校验文件真实存在于磁盘；
        数据库无记录（首次迁移前）或未接入数据库时，回退到扫描下载目录。
        返回格式与 list_downloaded_mangas_with_size 一致。
        """
        download_path = str(self.config["MANGA_DOWNLOAD_PATH"])

        if self.manga_repo is not None:
            db_files: List[Tuple[str, float]] = []
            for manga in self.manga_repo.get_all():
                for manga_file in manga.files:
                    try:
                        resolved_path = self.manga_repo.resolve_file_path(
                            manga_file.id, download_path
                        )
                    except (FileNotFoundError, ValueError):
                        continue
                    name_without_ext = os.path.splitext(
                        manga_file.display_name or resolved_path.name
                    )[0]
                    size_mb = manga_file.file_size_bytes / (1024 * 1024)
                    db_files.append((name_without_ext, round(size_mb, 2)))
            if db_files:
                db_files.sort(key=lambda x: x[0])
                return db_files

        return list_downloaded_mangas_with_size(download_path)

    def _handle_manga_query(
        self, user_id: str, params: str, group_id: Optional[str], private: bool
    ) -> None:
        """查询指定漫画ID是否已下载，或按标签/作者查询，支持批量查询"""
        try:
            # 按标签查询（多标签用逗号分隔）
            if params.strip().startswith("-t"):
                tag_params = params.strip()[2:].strip()
                tags = [
                    tag.strip()
                    for tag in tag_params.replace("，", ",")
                    .replace(" ", ",")
                    .split(",")
                    if tag.strip()
                ]
                if not tags:
                    self.message_sender(
                        user_id,
                        "❌ 请提供要查询的标签，如：查询漫画 -t 萌系",
                        group_id,
                        private,
                    )
                    return
                if self.tag_repo is None:
                    self.message_sender(
                        user_id,
                        "❌ 标签查询功能未启用（未配置标签仓储）",
                        group_id,
                        private,
                    )
                    return
                self._handle_manga_tag_query(user_id, tags, group_id, private)
                return

            # 按作者查询
            if params.strip().startswith("-z"):
                author = params.strip()[2:].strip()
                if not author:
                    self.message_sender(
                        user_id,
                        "❌ 请提供要查询的作者名，如：查询漫画 -z 作者名",
                        group_id,
                        private,
                    )
                    return
                if self.manga_repo is None:
                    self.message_sender(
                        user_id,
                        "❌ 作者查询功能未启用（未配置漫画仓储）",
                        group_id,
                        private,
                    )
                    return
                self._handle_manga_author_query(user_id, author, group_id, private)
                return

            manga_ids, use_all = parse_batch_params(params)

            if use_all:
                manga_ids = self._get_all_downloaded_manga_ids()
                if not manga_ids:
                    self.message_sender(
                        user_id,
                        "❌ 当前没有已下载的漫画",
                        group_id,
                        private,
                    )
                    return

            if not manga_ids:
                self.message_sender(
                    user_id,
                    "❌ 参数错误！请提供有效的漫画ID",
                    group_id,
                    private,
                )
                return

            manga_ids = validate_manga_ids(manga_ids)

            # 统一启动异步线程处理所有查询
            threading.Thread(
                target=self._query_manga_files,
                args=(user_id, manga_ids, group_id, private),
                daemon=True,
                name="command-query",
            ).start()

        except ValueError as e:
            self.logger.warning(f"批量查询参数解析失败: {e}")
            self.message_sender(user_id, str(e), group_id, private)

    def _query_manga_files(self, user_id, manga_ids, group_id, private):
        """查询漫画函数"""
        self.logger.info(
            f"处理漫画查询请求 - 用户{user_id}, 漫画ID数量: {len(manga_ids)}"
        )

        manga_blocks: List[str] = []
        for manga_id in manga_ids:
            try:
                if manga_id in self.download_manager.downloading_mangas:
                    manga_blocks.append(f"• {manga_id} — ⏳ 正在下载中")
                    continue

                pdf_paths = self._get_manga_pdf_paths(manga_id)
                if pdf_paths:
                    total_size_mb = sum(get_file_size_mb(p) for p in pdf_paths)
                    chapter_count = self._get_chapter_count(manga_id, len(pdf_paths))
                    block = (
                        f"• {manga_id} — ✅ 已下载"
                        f"（{chapter_count} 个章节，共 {total_size_mb} MB）"
                    )
                    for pdf_path in pdf_paths:
                        file_size = get_file_size_mb(pdf_path)
                        block += f"\n  - {os.path.basename(pdf_path)}（{file_size} MB）"
                    manga_blocks.append(block)
                else:
                    manga_blocks.append(f"• {manga_id} — ❌ 未下载")

            except FileNotFoundError:
                manga_blocks.append(f"• {manga_id} — ❌ 查询失败")
            except Exception as e:  # pylint: disable=broad-exception-caught
                self.logger.error(f"查询漫画 {manga_id} 出错: {e}")
                manga_blocks.append(f"• {manga_id} — ❌ {str(e)}")

        pages = paginate_blocks(manga_blocks, "📊 查询结果")
        for i, page in enumerate(pages):
            self.message_sender(user_id, page, group_id, private)
            if i < len(pages) - 1:
                time.sleep(QUERY_PAGE_SEND_INTERVAL)

    def _handle_manga_tag_query(
        self, user_id: str, tags: List[str], group_id: Optional[str], private: bool
    ) -> None:
        """按标签查询已下载的漫画，支持多标签联合查询（取交集）"""
        self.logger.info(f"按标签查询漫画 - 用户{user_id}, 标签: {tags}")

        if not tags:
            self.message_sender(
                user_id,
                "❌ 参数错误！请提供要查询的标签，如：查询漫画 -t 萌系",
                group_id,
                private,
            )
            return

        if self.tag_repo is None:
            self.message_sender(
                user_id,
                "❌ 标签查询功能未启用（未配置标签仓储）",
                group_id,
                private,
            )
            return

        try:
            manga_ids = self.tag_repo.get_manga_ids_by_tags(tags)
        except Exception as e:  # pylint: disable=broad-exception-caught
            self.logger.error(f"按标签查询漫画出错: {e}")
            error_msg = f"❌ 标签查询失败：{str(e)}\n快让主人帮我检查一下ヽ(ﾟДﾟ)ﾉ"
            self.message_sender(user_id, error_msg, group_id, private)
            return

        tag_desc = "、".join(tags)
        if not manga_ids:
            response = (
                f"🏷️ 标签「{tag_desc}」下暂无已下载的漫画\n\n"
                f"💡 提示：下载漫画时会自动记录其标签"
            )
            self.message_sender(user_id, response, group_id, private)
            return

        # 过滤数据库标签记录对应且真实存在于磁盘的 PDF
        blocks: List[str] = []
        for manga_id in sorted(manga_ids):
            pdf_paths = self._get_manga_pdf_paths(manga_id)
            pdf_block = []
            if pdf_paths:
                for pdf_path in pdf_paths:
                    file_size = get_file_size_mb(pdf_path)
                    pdf_block.append(
                        f"  - {os.path.basename(pdf_path)}（{file_size} MB）"
                    )
            else:
                pdf_block.append("  - ❌ PDF文件不存在")

            blocks.append(f"• {manga_id}\n" + "\n".join(pdf_block))

        pages = paginate_blocks(blocks, f"🏷️ 标签「{tag_desc}」下的漫画")
        for i, page in enumerate(pages):
            self.message_sender(user_id, page, group_id, private)
            if i < len(pages) - 1:
                time.sleep(QUERY_PAGE_SEND_INTERVAL)

    def _handle_manga_author_query(
        self, user_id: str, author: str, group_id: Optional[str], private: bool
    ) -> None:
        """按作者名查询已下载的漫画（作者字段为逗号分隔的多作者，模糊匹配）"""
        self.logger.info(f"按作者查询漫画 - 用户{user_id}, 作者: {author}")

        if self.manga_repo is None:
            self.message_sender(
                user_id,
                "❌ 作者查询功能未启用（未配置漫画仓储）",
                group_id,
                private,
            )
            return

        try:
            mangas = self.manga_repo.find_by_author(author)
        except Exception as e:  # pylint: disable=broad-exception-caught
            self.logger.error(f"按作者查询漫画出错: {e}")
            error_msg = f"❌ 作者查询失败：{str(e)}\n快让主人帮我检查一下ヽ(ﾟДﾟ)ﾉ"
            self.message_sender(user_id, error_msg, group_id, private)
            return

        if not mangas:
            response = (
                f"👤 作者「{author}」暂无已下载的漫画\n\n"
                f"💡 提示：下载漫画时会自动记录其作者"
            )
            self.message_sender(user_id, response, group_id, private)
            return

        # 过滤数据库中记录对应且真实存在于磁盘的 PDF
        blocks: List[str] = []
        for manga in mangas:
            pdf_paths = self._get_manga_pdf_paths(manga.id)
            pdf_block = []
            if pdf_paths:
                for pdf_path in pdf_paths:
                    file_size = get_file_size_mb(pdf_path)
                    pdf_block.append(
                        f"  - {os.path.basename(pdf_path)}（{file_size} MB）"
                    )
            else:
                pdf_block.append("  - ❌ PDF文件不存在")

            title_part = f" {manga.title}" if manga.title else ""
            blocks.append(f"• {manga.id}{title_part}\n" + "\n".join(pdf_block))

        pages = paginate_blocks(blocks, f"👤 作者「{author}」的作品")
        for i, page in enumerate(pages):
            self.message_sender(user_id, page, group_id, private)
            if i < len(pages) - 1:
                time.sleep(QUERY_PAGE_SEND_INTERVAL)

    def _send_version_info(
        self, user_id: str, args: str, group_id: Optional[str], private: bool
    ) -> None:
        """发送版本信息"""
        del args  # 保留命令处理器签名，此命令无需参数。
        version_text = (
            f"🔖 JMComic QQ机器人\n"
            f"📌 当前版本: {self.VERSION}\n"
            f"✨ 感谢使用JMComic QQ机器人！\n"
            f"📚 输入'漫画帮助'查看所有可用命令"
        )
        self.message_sender(user_id, version_text, group_id, private)

    def _show_download_progress(
        self, user_id: str, args: str, group_id: Optional[str], private: bool
    ) -> None:
        """显示当前下载队列的进度信息"""
        del args  # 保留命令处理器签名，此命令无需参数。
        self.logger.info(f"显示下载进度请求 - 用户{user_id}")

        downloading_mangas = list(self.download_manager.downloading_mangas.keys())
        queued_mangas = list(self.download_manager.queued_tasks.keys())

        response = "📊 当前下载队列状态 📊\n\n"

        if downloading_mangas:
            response += f"⏳ 正在下载: {len(downloading_mangas)} 个漫画\n"
            for manga_id in downloading_mangas:
                response += f"  • {manga_id}\n"
        else:
            response += "✅ 当前没有正在下载的漫画\n"

        response += "\n"

        if queued_mangas:
            response += f"📋 队列等待: {len(queued_mangas)} 个漫画\n"
            for manga_id in queued_mangas:
                response += f"  • {manga_id}\n"
        else:
            response += "✅ 下载队列为空\n"

        response += "\n"
        response += f"📝 总任务数: {len(downloading_mangas) + len(queued_mangas)}\n"
        response += "\n💡 提示: 下载任务将按顺序执行，请耐心等待"

        self.message_sender(user_id, response, group_id, private)

    def _show_send_progress(
        self, user_id: str, args: str, group_id: Optional[str], private: bool
    ) -> None:
        """显示当前文件发送队列的进度信息"""
        del args  # 保留命令处理器签名，此命令无需参数。
        self.logger.info(f"显示发送进度请求 - 用户{user_id}")

        if self.send_status_provider is None:
            self.message_sender(
                user_id,
                "❌ 发送进度不可用：未配置发送队列状态提供器",
                group_id,
                private,
            )
            return

        status = self.send_status_provider()
        running = bool(status.get("running", False))
        total = int(status.get("queue_size", 0))
        current_file = status.get("current_file")
        pending = total - 1 if current_file else total

        response = "📊 当前发送队列状态 📊\n\n"

        if current_file:
            response += f"⏳ 正在发送: {current_file}\n"
        else:
            response += "✅ 当前没有正在发送的文件\n"

        response += "\n"

        if pending > 0:
            response += f"📋 队列等待: {pending} 个文件\n"
        else:
            response += "✅ 当前没有待发送的文件\n"

        response += "\n"
        response += f"📝 总任务数: {total}\n"
        response += f"📌 队列状态: {'运行中' if running else '已停止'}\n"
        response += "\n💡 提示: 发送任务将按顺序执行，请耐心等待"

        self.message_sender(user_id, response, group_id, private)

    def _test_id(
        self, user_id: str, args: str, group_id: Optional[str], private: bool
    ) -> None:
        """测试命令，显示当前SELF_ID状态"""
        del args  # 保留命令处理器签名，此命令无需参数。
        self_id = self.self_id_getter()
        if self_id:
            self.message_sender(user_id, f"✅ 机器人ID: {self_id}", group_id, private)
        else:
            self.message_sender(user_id, "❌ 机器人ID未获取", group_id, private)

    def _test_file(
        self, user_id: str, args: str, group_id: Optional[str], private: bool
    ) -> None:
        """测试文件发送功能"""
        del args  # 保留命令处理器签名，此命令无需参数。
        self.message_sender(user_id, "🔍 开始测试文件发送功能...", group_id, private)

        test_file_path = os.path.join(os.getcwd(), "test_file.txt")
        try:
            with open(test_file_path, "w", encoding="utf-8") as f:
                f.write("这是一个测试文件，用于验证机器人的文件发送功能。\n")
                f.write(f"测试时间: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
                f.write(f"机器人ID: {self.self_id_getter() or '未获取'}\n")

            self.message_sender(
                user_id, f"📄 已创建测试文件: {test_file_path}", group_id, private
            )
            self.message_sender(user_id, "🚀 开始发送测试文件...", group_id, private)

            self.file_sender(
                user_id,
                test_file_path,
                group_id,
                private,
                source="qq",
                requested_by=user_id,
            )

            if os.path.exists(test_file_path):
                os.remove(test_file_path)
                self.logger.debug(f"已清理测试文件: {test_file_path}")

        except Exception as e:  # pylint: disable=broad-exception-caught
            self.logger.error(f"创建测试文件失败: {e}")
            self.message_sender(
                user_id, f"❌ 创建测试文件失败: {str(e)}", group_id, private
            )

    def _send_welcome(
        self, user_id: str, args: str, group_id: Optional[str], private: bool
    ) -> None:
        """发送欢迎消息"""
        del args  # 保留命令处理器签名，此命令无需参数。
        response = (
            "你好！我是高性能JM机器人૮₍♡>𖥦<₎ა，"
            "可以帮你下载JMComic的漫画哦~~~\n"
            "输入 '漫画帮助' 就可以查看我的使用方法~"
        )
        self.message_sender(user_id, response, group_id, private)

    def _handle_manga_resend(
        self, user_id: str, args: str, group_id: Optional[str], private: bool
    ) -> None:
        """处理断线留存文件的确认重发请求"""
        del args  # 保留命令处理器签名，此命令无需参数。
        self.logger.info(f"处理重发请求 - 用户{user_id}")

        if self.resend_handler is None:
            self.message_sender(
                user_id,
                "❌ 重发功能不可用：未配置重发处理器",
                group_id,
                private,
            )
            return

        resend_count = self.resend_handler(user_id, group_id, private)

        if resend_count <= 0:
            self.message_sender(user_id, "📭 当前没有待重发的文件", group_id, private)
            return

        self.message_sender(
            user_id,
            f"📬 已将 {resend_count} 个文件重新加入发送队列",
            group_id,
            private,
        )

    def _handle_manga_blacklist(
        self, user_id: str, params: str, group_id: Optional[str], private: bool
    ) -> None:
        """处理漫画拉黑请求，支持批量。"""
        self._handle_blacklist_change(user_id, params, group_id, private, add=True)

    def _handle_manga_unblacklist(
        self, user_id: str, params: str, group_id: Optional[str], private: bool
    ) -> None:
        """处理漫画解除拉黑请求，支持批量。"""
        self._handle_blacklist_change(user_id, params, group_id, private, add=False)

    def _handle_blacklist_change(
        self,
        user_id: str,
        params: str,
        group_id: Optional[str],
        private: bool,
        add: bool,
    ) -> None:
        """拉黑与解除拉黑共用的权限校验、参数解析与结果回复。"""
        action = "拉黑" if add else "解除拉黑"
        self.logger.info(f"处理漫画{action}请求 - 用户{user_id}")

        try:
            self.permission_manager.check_blacklist_permission(user_id)
        except ValueError as e:
            if "未配置删除权限用户" in str(e):
                response = "❌ 黑名单功能不可用：未配置删除权限用户"
            else:
                response = f"❌ 权限检查失败：{str(e)}"
            self.message_sender(user_id, response, group_id, private)
            return

        if self.blacklist_service is None:
            self.message_sender(
                user_id,
                "❌ 黑名单功能不可用：服务未配置",
                group_id,
                private,
            )
            return

        try:
            manga_ids, use_all = parse_batch_params(params)
            if use_all:
                self.message_sender(
                    user_id,
                    f"❌ {action}命令不支持 --all 参数\n请提供具体的漫画ID",
                    group_id,
                    private,
                )
                return
            if not manga_ids:
                self.message_sender(
                    user_id, "❌ 参数错误！请提供有效的漫画ID", group_id, private
                )
                return
            manga_ids = validate_manga_ids(manga_ids)
            context = OperationContext.qq(user_id, group_id)
            if add:
                result = self.blacklist_service.add_batch(manga_ids, None, context)
                response = f"✅ 已拉黑 {result.changed_count} 条漫画"
                if result.unchanged_count:
                    response += f"，其中 {result.unchanged_count} 条已在黑名单"
                deleted_count = sum(1 for item in result.outcomes if item.deleted)
                if deleted_count:
                    response += f"，并同步删除 {deleted_count} 条本地漫画"
            else:
                result = self.blacklist_service.remove_batch(manga_ids, context)
                response = f"✅ 已解除 {result.changed_count} 条漫画的黑名单"
                if result.unchanged_count:
                    response += f"，其中 {result.unchanged_count} 条不在黑名单"
            self.message_sender(user_id, response, group_id, private)
        except ValueError as e:
            self.logger.warning(f"漫画{action}参数解析失败: {e}")
            self.message_sender(user_id, str(e), group_id, private)

    def _handle_manga_delete(
        self, user_id: str, params: str, group_id: Optional[str], private: bool
    ) -> None:
        """处理漫画删除请求，支持批量删除"""
        self.logger.info(f"处理漫画删除请求 - 用户{user_id}")

        try:
            self.permission_manager.check_delete_permission(user_id)
        except ValueError as e:
            if "未配置删除权限用户" in str(e):
                response = "❌ 删除功能不可用：未配置删除权限用户"
                self.message_sender(user_id, response, group_id, private)
                return
            error_msg = f"❌ 权限检查失败：{str(e)}"
            self.message_sender(user_id, error_msg, group_id, private)
            return

        try:
            manga_ids, use_all = parse_batch_params(params)

            if use_all:
                manga_ids = self._get_all_downloaded_manga_ids()
                if not manga_ids:
                    self.message_sender(
                        user_id,
                        "❌ 当前没有已下载的漫画",
                        group_id,
                        private,
                    )
                    return

            if not manga_ids:
                self.message_sender(
                    user_id,
                    "❌ 参数错误！请提供有效的漫画ID",
                    group_id,
                    private,
                )
                return

            manga_ids = validate_manga_ids(manga_ids)

            if len(manga_ids) == 1:
                self._delete_single_manga(user_id, manga_ids[0], group_id, private)
            else:
                self._delete_batch_mangas(user_id, manga_ids, group_id, private)
        except ValueError as e:
            self.logger.warning(f"批量删除参数解析失败: {e}")
            self.message_sender(user_id, str(e), group_id, private)

    def _delete_single_manga(
        self, user_id: str, manga_id: str, group_id: Optional[str], private: bool
    ) -> None:
        """删除单个漫画"""
        self.logger.info(f"处理漫画删除请求 - 用户{user_id}, 漫画ID: {manga_id}")

        response = f"ฅ( ̳• ·̫ • ̳ฅ)正在删除漫画ID：{manga_id}，请稍候..."
        self.message_sender(user_id, response, group_id, private)

        delete_result = self.manga_service.delete(
            [manga_id], OperationContext.qq(user_id, group_id)
        )
        outcome = delete_result.outcomes[0]
        if outcome.succeeded:
            message = (
                f"✅ദ്ദി˶>ω<)✧ 漫画ID {manga_id} 的"
                f"{outcome.deleted_file_count}个PDF文件已成功删除！"
            )
        else:
            message = self._format_single_delete_failure(manga_id, outcome)
        self.message_sender(user_id, message, group_id, private)

    def _delete_batch_mangas(
        self, user_id: str, manga_ids: List[str], group_id: Optional[str], private: bool
    ) -> None:
        """批量删除漫画"""
        self.logger.info(
            f"处理批量漫画删除请求 - 用户{user_id}, 漫画ID数量: {len(manga_ids)}"
        )

        response = f"开始批量删除 {len(manga_ids)} 个漫画，请稍候...\n\n"
        response += "删除队列：\n"
        for i, manga_id in enumerate(manga_ids[:10], 1):
            response += f"  {i}. {manga_id}\n"
        if len(manga_ids) > 10:
            response += f"  ... 还有 {len(manga_ids) - 10} 个\n"

        self.message_sender(user_id, response, group_id, private)

        # 删除流程收敛到应用服务：任务、审计与部分失败判定由服务统一处理
        delete_result = self.manga_service.delete(
            manga_ids, OperationContext.qq(user_id, group_id)
        )
        results: List[Tuple[str, bool, str]] = []
        for outcome in delete_result.outcomes:
            if outcome.succeeded:
                results.append(
                    (
                        outcome.manga_id,
                        True,
                        f"删除成功（{outcome.deleted_file_count}个文件）",
                    )
                )
            else:
                results.append(
                    (
                        outcome.manga_id,
                        False,
                        self._format_batch_delete_failure(outcome),
                    )
                )

        batch_response = format_batch_response("删除", results)
        self.message_sender(user_id, batch_response, group_id, private)

    @staticmethod
    def _format_single_delete_failure(
        manga_id: str, outcome: MangaDeleteOutcome
    ) -> str:
        """单个删除失败的 QQ 回复，保持既有文案。"""
        error_code = outcome.error_code or "delete_failed"
        if error_code == "admin_favorite":
            return f"❌ 漫画ID {manga_id} {ADMIN_FAVORITE_DELETE_MESSAGE}"
        if error_code == "download_conflict":
            return f"❌ 漫画ID {manga_id} 正在下载中，无法删除"
        if error_code == "send_conflict":
            return f"❌ 漫画ID {manga_id} 的文件正在发送中，无法删除"
        if error_code == "delete_directory_missing":
            return "❌ 下载目录不存在！\n快让主人帮我检查一下ヽ(ﾟДﾟ)ﾉ"
        if error_code == "file_not_found":
            return f"❌（｀Δ´）！ 未找到漫画ID {manga_id} 的PDF文件"
        return (
            f"❌ 删除失败：{outcome.error_message or '未知错误'}\n"
            f"快让主人帮我检查一下ヽ(ﾟДﾟ)ﾉ"
        )

    @staticmethod
    def _format_batch_delete_failure(outcome: MangaDeleteOutcome) -> str:
        """批量删除失败的详情文案，保持既有提示。"""
        error_code = outcome.error_code or "delete_failed"
        if error_code == "admin_favorite":
            return ADMIN_FAVORITE_DELETE_MESSAGE
        if error_code == "download_conflict":
            return "正在下载中，已跳过"
        if error_code == "send_conflict":
            return "正在发送中，已跳过"
        if error_code == "delete_directory_missing":
            return "下载目录不存在"
        if error_code == "file_not_found":
            return "未找到PDF文件"
        return f"删除失败：{outcome.error_message or '未知错误'}"

    def _handle_egg(self, user_id, args, group_id, private):
        """这才是真正的新宿之战，五条老师没有输！！！！！"""
        del args  # 保留命令处理器统一参数签名，此命令无需参数。
        # 彩蛋原文保留完整字符串，局部放宽行长检查。
        # pylint: disable=line-too-long
        responses = [
            "真拿你没办法，坐好喽~",
            "「苍」和「赫」互相碰撞就是能产生假想质量爆发的「虚式·茈」",
            "但此时空中的「赫」与当时绕场一圈击中宿傩的那次一样，在爆炸之前速度并不算快。魔虚罗只要比「赫」先一步接触到「苍」完成适应的它就可以轻松的将这个术式消除，成功阻止「苍」和「赫」碰撞",
            "此时已经十分接近「苍」的魔虚罗脑海中已经开始浮现「任务完成」的想法，没想到五条悟居然凭借「苍」的引力直接出现在他和「仓」之间！",
            "五条悟甚至都不需要选择木式对象，因为魔虚罗对于「苍」的适应让他完全不受引力的影响，这个千年来近乎无解的能力居然在这个时候成为五条悟逆转战局的关键！",
            "魔虚罗将退魔之剑横在面前却依然无法阻挡五条悟充满咒力的重拳，宿傩也终于在此时回到战场并摆出了「穿血」的起式，他想要在他们碰撞之前用手中射出的水流将「赫」提前引爆",
            "五条物瞬间出现在宿傩面前，但他的拳头却无法阻止已经射出的「穿血」！",
            "宿傩看着即将命中「赫」的水柱不忘嘲讽自己的对手「动作太慢」五条悟却在这个时候再次开始吟唱咒词！",
            "「位相」 「黄昏」 「智慧之瞳」！急促且简短的咒词瞬间恢复了「苍」的输出，巨大的引力让原本射向「赫」的水流方向直接偏转并在片刻之后就被全力输出的「苍」直接吸收！战场中也响起了对于宿来说有些陌生的咒词",
            "「九钢」「偏光」「乌与声明」「表里之间」此时战场中再也没有任何人可以阻止「苍」和「赫」互相靠近了…",
            "「虚式·茈」",
            "充斥天地的紫色光辉仿佛利剑一般刺入了所有人的双眼，当其中蕴含的可怕力量开始喷涌时这座城市便在假想质量中的爆发渐渐粉碎，曾经代表着浮世繁华的高楼与街区此刻都无法阻挡来自「最强」的无差别攻击",
            "原本能适应一切的法阵也在紫色光芒吞噬下彻底化为齑粉",
            "当一切归于寂静他们所处的街区也成为一片废墟，自烟尘中踉踉跄跄走出的是已经失去了左手同时身体各处都破败不堪的宿傩，似乎是来自战场的嘲讽就连他倚靠的半堵围墙也在此刻直接倒塌",
            "而作为他对手的五条悟也开始了颇具嘲讽意味的「战斗复盘」    ",
            "五条悟：「不指定对象，连我自己都会被卷进去的无限制的「茈」……」「但是…好像受伤的程度不太一样呢」「看来是不是自己的咒力影响很大啊」「不过…结果好就行了吧」「急性创作的远距离操作「茈」」「好像完成的还不错？」「这还是我第一次自爆呢」",
            "「也就是说……」\n「没错 是五条悟赢了！」",
        ]
        # pylint: enable=line-too-long
        count = 0
        for response in responses:
            count += 1
            self.message_sender(user_id, response, group_id, private)
            if count == 11:
                time.sleep(3.25)
            else:
                time.sleep(1.2)
