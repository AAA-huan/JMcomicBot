"""漫画黑名单 QQ 命令与下载拦截测试。"""

# 测试对象为 executor 的黑名单命令处理，访问受保护成员是测试目标
# pylint: disable=protected-access

from typing import List, Optional, Tuple

from src.command.parser import CommandParser
from src.service.operation_context import OperationContext
from src.service.results import (
    BlacklistBatchResult,
    BlacklistOutcome,
)

from tests.test_command.support import (
    AllowAllPermissionManager,
    FakeDownloadManager,
    build_executor,
)


class BlacklistServiceStub:
    """记录批量调用的黑名单服务替身。"""

    def __init__(
        self,
        blacklisted_ids: Optional[List[str]] = None,
        deleted_ids: Optional[List[str]] = None,
    ) -> None:
        self.blacklisted_ids = set(blacklisted_ids or [])
        self.deleted_ids = set(deleted_ids or [])
        self.add_calls: List[Tuple[List[str], Optional[str], OperationContext]] = []
        self.remove_calls: List[Tuple[List[str], OperationContext]] = []

    def add_batch(
        self,
        manga_ids: List[str],
        reason: Optional[str],
        context: OperationContext,
    ) -> BlacklistBatchResult:
        """记录调用并按已收藏集合生成逐项结果。"""
        self.add_calls.append((manga_ids, reason, context))
        outcomes = []
        for manga_id in manga_ids:
            changed = manga_id not in self.blacklisted_ids
            self.blacklisted_ids.add(manga_id)
            outcomes.append(
                BlacklistOutcome(
                    manga_id=manga_id,
                    changed=changed,
                    status="blacklisted" if changed else "already_blacklisted",
                    task_id="task" if changed else None,
                    deleted=manga_id in self.deleted_ids,
                )
            )
        return BlacklistBatchResult(outcomes=tuple(outcomes))

    def remove_batch(
        self, manga_ids: List[str], context: OperationContext
    ) -> BlacklistBatchResult:
        """记录调用并按已收藏集合生成逐项结果。"""
        self.remove_calls.append((manga_ids, context))
        outcomes = []
        for manga_id in manga_ids:
            changed = manga_id in self.blacklisted_ids
            self.blacklisted_ids.discard(manga_id)
            outcomes.append(
                BlacklistOutcome(
                    manga_id=manga_id,
                    changed=changed,
                    status="unblacklisted" if changed else "not_blacklisted",
                    task_id="task" if changed else None,
                )
            )
        return BlacklistBatchResult(outcomes=tuple(outcomes))

    def is_blacklisted(self, manga_id: str) -> bool:
        """返回指定漫画是否已在黑名单。"""
        return manga_id in self.blacklisted_ids


def test_parser_supports_chinese_and_english_aliases() -> None:
    """拉黑与解除拉黑的中英文别名应归一化到标准命令。"""
    parser = CommandParser()
    for alias in ("拉黑", "加入黑名单", "blacklist"):
        assert parser.parse(f"{alias} 100") == ("blacklist", "100")
    for alias in ("解除拉黑", "移出黑名单", "unblacklist"):
        assert parser.parse(f"{alias} 100") == ("unblacklist", "100")


def test_parser_validates_blacklist_ids() -> None:
    """黑名单命令接受单个数字与逗号句号分隔批量 ID。"""
    parser = CommandParser()
    assert parser.validate_params("blacklist", "100") is True
    assert parser.validate_params("blacklist", "100,101。102，103") is True
    assert parser.validate_params("unblacklist", "100") is True
    assert parser.validate_params("blacklist", "abc") is False
    assert parser.validate_params("blacklist", "") is False
    assert parser.validate_params("blacklist", "100 abc") is False
    assert "拉黑 350234" in parser.get_error_message("blacklist")


def test_execute_blacklist_command_reports_counts() -> None:
    """执行拉黑命令应检查权限、调用批量服务并返回中文汇总。"""
    messages: List[str] = []
    blacklist = BlacklistServiceStub(blacklisted_ids=["101"], deleted_ids=["100"])
    permission = AllowAllPermissionManager()
    executor = build_executor(
        "/tmp",
        messages,
        blacklist_service=blacklist,
        permission_manager=permission,
    )

    executor.execute_command("10001", "拉黑 100,101", private=True)

    assert permission.blacklist_checks == ["10001"]
    assert blacklist.add_calls[0][0] == ["100", "101"]
    assert blacklist.add_calls[0][1] is None
    assert blacklist.add_calls[0][2] == OperationContext.qq("10001")
    assert messages == [
        "✅ 已拉黑 1 条漫画，其中 1 条已在黑名单，并同步删除 1 条本地漫画"
    ]


def test_execute_unblacklist_command_reports_counts() -> None:
    """解除拉黑命令应调用解除批量服务并报告未命中数量。"""
    messages: List[str] = []
    blacklist = BlacklistServiceStub(blacklisted_ids=["100"])
    executor = build_executor("/tmp", messages, blacklist_service=blacklist)

    executor.execute_command("10001", "解除拉黑 100,101", private=True)

    assert blacklist.remove_calls[0][0] == ["100", "101"]
    assert blacklist.remove_calls[0][1] == OperationContext.qq("10001")
    assert messages == ["✅ 已解除 1 条漫画的黑名单，其中 1 条不在黑名单"]


def test_blacklist_permission_denied_does_not_call_service() -> None:
    """无删除权限的用户命令被拒，且不接触黑名单服务。"""
    messages: List[str] = []
    blacklist = BlacklistServiceStub()
    executor = build_executor(
        "/tmp",
        messages,
        blacklist_service=blacklist,
        permission_manager=AllowAllPermissionManager(blacklist_allowed=False),
    )

    executor.execute_command("10001", "拉黑 100", private=True)

    assert blacklist.add_calls == []
    assert messages == ["❌ 权限检查失败：用户 10001 没有拉黑漫画的权限"]


def test_blacklist_all_parameter_is_rejected() -> None:
    """--all 在拉黑命令中不执行，明确提示提供具体 ID。"""
    messages: List[str] = []
    blacklist = BlacklistServiceStub()
    executor = build_executor("/tmp", messages, blacklist_service=blacklist)

    executor.execute_command("10001", "拉黑 --all", private=True)

    assert blacklist.add_calls == []
    assert messages == ["❌ 拉黑命令不支持 --all 参数\n请提供具体的漫画ID"]


def test_blacklisted_downloaded_manga_is_skipped_before_pdf_check(
    tmp_path, monkeypatch
) -> None:
    """已下载的拉黑漫画也应优先跳过，不再走 PDF 已存在分支。"""
    manga_id = "100"
    (tmp_path / f"{manga_id}-标题.pdf").write_bytes(b"%PDF")
    messages: List[str] = []
    download_manager = FakeDownloadManager()
    executor = build_executor(
        str(tmp_path),
        messages,
        download_manager=download_manager,
        blacklist_service=BlacklistServiceStub(blacklisted_ids=[manga_id]),
    )
    monkeypatch.setattr(
        "src.command.executor.find_manga_pdf",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("拉黑漫画不应检查 PDF")
        ),
    )

    executor._download_manga_files("10001", [manga_id], None, True)

    assert download_manager.requested == []
    assert "🚫 已被拉黑，跳过下载" in "\n".join(messages)
    assert "已下载" not in "\n".join(messages)
