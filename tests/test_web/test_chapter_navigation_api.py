"""跨章节阅读序列与标记未读 API 集成测试。"""

import io
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from starlette.testclient import TestClient

from src.database.repositories import AuditEventRepository, MangaRepository
from tests.test_web.support import (
    build_web_context,
    create_test_client,
    csrf_headers,
    setup_and_login,
)
from tests.test_web.test_manga_export_api import _test_root  # 复用根目录工具


def _write_pdf(path: Path, pages: int) -> None:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=72, height=72)
    with open(path, "wb") as stream:
        writer.write(stream)
    writer.close()


def _make_chapter_manga(db_manager, root: Path) -> tuple[int, int]:
    """写入两章节漫画，返回两章的文件记录 ID。"""
    manga_repo = MangaRepository(db_manager, download_root=str(root))
    manga_repo.upsert("100", "章节漫画", "作者", chapter_count=2, page_count=3)
    chapter_dir = root / "100"
    chapter_dir.mkdir(exist_ok=True)
    _write_pdf(chapter_dir / "100-c1.pdf", 1)
    _write_pdf(chapter_dir / "100-c2.pdf", 2)
    first = manga_repo.add_chapter_file(
        "100",
        1,
        str(chapter_dir / "100-c1.pdf"),
        1,
        photo_id="111",
        chapter_title="第一章",
    )
    second = manga_repo.add_chapter_file(
        "100",
        2,
        str(chapter_dir / "100-c2.pdf"),
        2,
        photo_id="222",
        chapter_title="第二章",
    )
    return first.id, second.id


def test_chapter_sequence_orders_ready_chapters(db_manager) -> None:
    """章节序列按章节序号升序返回，current_index 指向当前文件。"""
    root = _test_root(db_manager)
    first_id, second_id = _make_chapter_manga(db_manager, root)
    context = build_web_context(db_manager, root)
    client = create_test_client(context.dependencies)
    with client:
        setup_and_login(client)
        response = client.get(f"/api/v1/files/{second_id}/chapter-sequence")

    assert response.status_code == 200
    payload = response.json()
    assert payload["manga_id"] == "100"
    assert payload["manga_title"] == "章节漫画"
    assert payload["current_index"] == 1
    assert payload["chapters"] == [
        {"file_id": first_id, "chapter_index": 1, "chapter_title": "第一章"},
        {"file_id": second_id, "chapter_index": 2, "chapter_title": "第二章"},
    ]


def test_chapter_sequence_whole_record_contains_self_only(db_manager) -> None:
    """整本记录的序列仅含自身，无上一章/下一章。"""
    root = _test_root(db_manager)
    manga_repo = MangaRepository(db_manager, download_root=str(root))
    manga_repo.upsert("200", "整本漫画", "作者", chapter_count=1, page_count=2)
    _write_pdf(root / "200-整本漫画(1章).pdf", 2)
    file_id = manga_repo.add_file("200", str(root / "200-整本漫画(1章).pdf"), 2).id
    context = build_web_context(db_manager, root)
    client = create_test_client(context.dependencies)
    with client:
        setup_and_login(client)
        response = client.get(f"/api/v1/files/{file_id}/chapter-sequence")

    assert response.status_code == 200
    payload = response.json()
    assert payload["current_index"] == 0
    assert payload["chapters"] == [
        {"file_id": file_id, "chapter_index": 0, "chapter_title": None}
    ]


def test_chapter_sequence_unknown_file_returns_404(db_manager) -> None:
    """文件记录不存在时返回 404。"""
    root = _test_root(db_manager)
    context = build_web_context(db_manager, root)
    client = create_test_client(context.dependencies)
    with client:
        setup_and_login(client)
        response = client.get("/api/v1/files/999999/chapter-sequence")

    assert response.status_code == 404
    assert response.json()["code"] == "FILE_NOT_FOUND"


def test_reset_progress_deletes_record_and_writes_audit(db_manager) -> None:
    """标记未读应删除进度记录并写审计；文件不存在返回 404。"""
    root = _test_root(db_manager)
    first_id, _second_id = _make_chapter_manga(db_manager, root)
    context = build_web_context(db_manager, root)
    client = create_test_client(context.dependencies)
    with client:
        setup_and_login(client)
        headers = csrf_headers(client)
        # 先写入进度（标记已读）
        written = client.put(
            f"/api/v1/files/{first_id}/progress",
            json={"page_number": 1, "page_count": 1},
            headers=headers,
        )
        assert written.status_code == 200
        # 标记未读
        reset = client.delete(f"/api/v1/files/{first_id}/progress", headers=headers)
        assert reset.status_code == 200
        assert reset.json() == {"file_id": first_id, "reset": True}
        # 进度已回到默认视图
        progress = client.get(f"/api/v1/files/{first_id}/progress")
        assert progress.json()["page_number"] == 1
        assert progress.json()["updated_at"] is None
        # 审计事件
        events = AuditEventRepository(db_manager).list()
        assert any(event.event_type == "reading.progress_reset" for event in events)
        # 文件不存在 → 404
        missing = client.delete("/api/v1/files/999999/progress", headers=headers)
        assert missing.status_code == 404
        assert missing.json()["code"] == "FILE_NOT_FOUND"


def test_mark_read_writes_last_page(db_manager) -> None:
    """复用进度上报接口标记已读：进度写入最后一页。"""
    root = _test_root(db_manager)
    _first_id, second_id = _make_chapter_manga(db_manager, root)
    context = build_web_context(db_manager, root)
    client = create_test_client(context.dependencies)
    with client:
        setup_and_login(client)
        response = client.put(
            f"/api/v1/files/{second_id}/progress",
            json={"page_number": 2, "page_count": 2},
            headers=csrf_headers(client),
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["page_number"] == 2
    assert payload["percent"] == 1.0
    with open(root / "100" / "100-c2.pdf", "rb") as stream:
        assert len(PdfReader(io.BytesIO(stream.read())).pages) == 2
