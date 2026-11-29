"""命令执行器 QQ 回归测试：未知命令、取消、文案与删除冲突提示。

删除冲突/收藏保护的业务规则由 tests/test_service/test_manga_service.py
覆盖，这里只验证 QQ 侧文案与执行链路。
"""

# 测试对象为 executor 内部命令处理方法，访问受保护成员是本文件的测试目标
# pylint: disable=protected-access

from types import SimpleNamespace
from typing import List

import pytest

from src.command.parser import CommandParser
from src.database.repositories import (
    AuditEventRepository,
    FavoriteRepository,
    OperationTaskRepository,
    TaskEventRepository,
)
from src.service import OperationTaskService

from tests.test_command.support import (
    FakeDownloadManager,
    add_manga_with_pdf,
    build_executor,
    build_manga_service,
)


@pytest.fixture()
def operation_task_service(db_manager) -> OperationTaskService:
    """构造持久化操作任务服务。"""
    return OperationTaskService(
        OperationTaskRepository(db_manager),
        TaskEventRepository(db_manager),
        AuditEventRepository(db_manager),
    )


def test_unknown_command_replies(tmp_path) -> None:
    """未知命令应明确回复用户，而不是只写日志"""
    messages: List[str] = []
    executor = build_executor(str(tmp_path), messages)

    executor.execute_command("10001", "哈哈哈")

    assert messages == ["❓ 未知命令，请输入'漫画帮助'查看所有可用命令"]


def test_cancel_downloads_keeps_qq_messages(tmp_path) -> None:
    """取消下载迁入应用服务后应保持既有 QQ 回复。"""
    messages: List[str] = []
    download_manager = FakeDownloadManager()
    download_manager.queued_tasks = {
        "100": ("user", None, True),
        "101": ("user", None, True),
    }
    executor = build_executor(str(tmp_path), messages, download_manager)

    executor._cancel_downloads("10001", "100,999", None, True)
    executor._cancel_downloads("10001", "", None, True)

    assert messages == [
        "🛑 已取消 1 个下载任务：100",
        "🛑 已取消全部下载任务（共 1 个）",
    ]


def test_tag_query_splits_spaces_like_parser(tmp_path) -> None:
    """executor 应与 parser 一致，将空格视为多标签分隔符"""
    messages: List[str] = []
    received_tags: List[List[str]] = []
    tag_repo = SimpleNamespace(
        get_manga_ids_by_tags=lambda tags: received_tags.append(tags) or set()
    )
    executor = build_executor(str(tmp_path), messages, tag_repo=tag_repo)

    executor._handle_manga_query("10001", "-t 纯爱 后宫", None, True)

    assert received_tags == [["纯爱", "后宫"]]
    assert "标签「纯爱、后宫」" in messages[-1]


def test_chapter_count_messages_prefer_database(
    tmp_path,
    db_manager,
    manga_repo,
    tag_repo,
    operation_task_service,
    monkeypatch,
) -> None:
    """下载、发送、查询文案应展示 DB 章节数，而不是 PDF 文件数"""
    manga_id = "350234"
    pdf_path = tmp_path / f"{manga_id}-标题(25章).pdf"
    pdf_path.write_bytes(b"%PDF")
    add_manga_with_pdf(manga_repo, tmp_path, manga_id, chapter_count=25)

    messages: List[str] = []
    sent_files: List[str] = []

    def file_sender(
        user_id: str,
        file_path: str,
        group_id,
        private: bool,
        *,
        source: str,
        requested_by,
        **_kwargs,
    ) -> None:
        del user_id, group_id, private, source, requested_by
        sent_files.append(file_path)

    executor = build_executor(
        str(tmp_path),
        messages,
        manga_repo=manga_repo,
        tag_repo=tag_repo,
        file_sender=file_sender,
        manga_service=build_manga_service(
            str(tmp_path),
            manga_repo,
            tag_repo,
            operation_task_service,
            AuditEventRepository(db_manager),
            FakeDownloadManager(),
        ),
    )

    # 批量响应默认只展示失败详情，此处直接展开结果明细以验证发送文案。
    monkeypatch.setattr(
        "src.command.executor.format_batch_response",
        lambda _command, results: "\n".join(message for _, _, message in results),
    )

    executor._download_manga_files("10001", [manga_id], None, True)
    executor._send_manga_files("10001", [manga_id], None, True)
    executor._query_manga_files("10001", [manga_id], None, True)

    combined_messages = "\n".join(messages)
    assert "共 25 个章节" in combined_messages
    assert "发送成功 1/1 个PDF文件（共 25 个章节）" in combined_messages
    assert "（25 个章节，共" in combined_messages
    assert sent_files == [str(pdf_path)]


def test_chapter_count_falls_back_to_pdf_count(tmp_path) -> None:
    """数据库没有漫画记录时，章节数回退为 PDF 文件数"""
    manga_id = "350235"
    (tmp_path / f"{manga_id}-第一章.pdf").write_bytes(b"%PDF")
    (tmp_path / f"{manga_id}-第二章.pdf").write_bytes(b"%PDF")
    messages: List[str] = []
    executor = build_executor(str(tmp_path), messages)

    executor._query_manga_files("10001", [manga_id], None, True)

    assert "（2 个章节，共" in messages[-1]


def test_batch_delete_cleans_database(
    tmp_path,
    db_manager,
    manga_repo,
    tag_repo,
    operation_task_service,
) -> None:
    """批量删除磁盘 PDF 后应同步清理漫画、文件和标签记录"""
    manga_ids = ["350236", "350237"]
    for manga_id in manga_ids:
        add_manga_with_pdf(manga_repo, tmp_path, manga_id, chapter_count=3)
        tag_repo.add("纯爱", manga_id)

    messages: List[str] = []
    executor = build_executor(
        str(tmp_path),
        messages,
        manga_repo=manga_repo,
        tag_repo=tag_repo,
        manga_service=build_manga_service(
            str(tmp_path),
            manga_repo,
            tag_repo,
            operation_task_service,
            AuditEventRepository(db_manager),
            FakeDownloadManager(),
        ),
    )

    executor._delete_batch_mangas("10001", manga_ids, None, True)

    for manga_id in manga_ids:
        assert manga_repo.get(manga_id) is None
    assert tag_repo.get_by_tag("纯爱") == []
    assert list(tmp_path.glob("*.pdf")) == []
    assert "成功：2" in messages[-1]


@pytest.mark.parametrize("batch", [False, True])
def test_delete_reports_download_conflict(
    tmp_path,
    db_manager,
    manga_repo,
    tag_repo,
    operation_task_service,
    batch,
) -> None:
    """正在下载中的漫画删除应得到冲突提示，文件与记录保留。"""
    manga_id = "350238"
    add_manga_with_pdf(manga_repo, tmp_path, manga_id, chapter_count=1)

    download_manager = FakeDownloadManager()
    download_manager.downloading_mangas = {manga_id: True}

    messages: List[str] = []
    executor = build_executor(
        str(tmp_path),
        messages,
        download_manager=download_manager,
        manga_repo=manga_repo,
        tag_repo=tag_repo,
        manga_service=build_manga_service(
            str(tmp_path),
            manga_repo,
            tag_repo,
            operation_task_service,
            AuditEventRepository(db_manager),
            download_manager,
        ),
    )

    if batch:
        executor._delete_batch_mangas("10001", [manga_id], None, True)
    else:
        executor._delete_single_manga("10001", manga_id, None, True)

    assert "正在下载中" in messages[-1]
    assert manga_repo.get(manga_id) is not None


@pytest.mark.parametrize("batch", [False, True])
def test_delete_reports_send_conflict(
    tmp_path,
    db_manager,
    manga_repo,
    tag_repo,
    operation_task_service,
    batch,
) -> None:
    """文件正在发送中的漫画删除应得到冲突提示，文件与记录保留。"""
    manga_id = "350239"
    add_manga_with_pdf(manga_repo, tmp_path, manga_id, chapter_count=1)

    messages: List[str] = []
    executor = build_executor(
        str(tmp_path),
        messages,
        manga_repo=manga_repo,
        tag_repo=tag_repo,
        manga_service=build_manga_service(
            str(tmp_path),
            manga_repo,
            tag_repo,
            operation_task_service,
            AuditEventRepository(db_manager),
            FakeDownloadManager(),
            send_conflict_checker=lambda _manga_id: True,
        ),
    )

    if batch:
        executor._delete_batch_mangas("10001", [manga_id], None, True)
    else:
        executor._delete_single_manga("10001", manga_id, None, True)

    assert "正在发送中" in messages[-1]
    assert manga_repo.get(manga_id) is not None


@pytest.mark.parametrize("batch", [False, True])
def test_qq_delete_reports_admin_favorite_protection(
    tmp_path, db_manager, manga_repo, tag_repo, operation_task_service, batch
):
    """已拥有删除权限的 QQ 用户也必须得到“不能删除”，不能移除管理员收藏。"""
    for manga_id in ["350240", "350241"]:
        pdf = tmp_path / f"{manga_id}.pdf"
        pdf.write_bytes(b"%PDF")
        manga_repo.upsert(
            manga_id=manga_id,
            title=f"标题{manga_id}",
            author="作者",
            chapter_count=1,
            page_count=100,
        )
        manga_repo.add_file(manga_id, str(pdf))
    favorites = FavoriteRepository(db_manager)
    favorites.set_favorite("web_admin", "1", "350240", True)

    messages: List[str] = []
    executor = build_executor(
        str(tmp_path),
        messages,
        manga_repo=manga_repo,
        tag_repo=tag_repo,
        manga_service=build_manga_service(
            str(tmp_path),
            manga_repo,
            tag_repo,
            operation_task_service,
            AuditEventRepository(db_manager),
            FakeDownloadManager(),
        ),
    )
    executor._handle_manga_delete(
        "10001", "350240,350241" if batch else "350240", None, True
    )

    assert "不能删除" in messages[-1]
    assert "管理员先取消收藏" in messages[-1]
    assert (tmp_path / "350240.pdf").exists()
    assert favorites.get("web_admin", "1", "350240") is not None
    if batch:
        assert not (tmp_path / "350241.pdf").exists()


def test_help_mentions_list_examples_and_blacklist_once(tmp_path) -> None:
    """帮助文案应使用可执行的 -2 示例并准确描述 -a，拉黑命令只出现一次。"""
    messages: List[str] = []
    executor = build_executor(str(tmp_path), messages)

    executor._send_help("10001", "", None, True)
    list_error = CommandParser().get_error_message("list")

    assert "-2 查看第2页" in messages[-1]
    assert "-a 列出全部" in messages[-1]
    assert "漫画列表 -2" in list_error
    assert "查看详情" not in list_error
    assert "漫画列表 -n" not in list_error
    assert messages[-1].count("- 拉黑 <漫画ID>") == 1
    assert messages[-1].count("- 解除拉黑 <漫画ID>") == 1
