"""漫画导出 API：整本合并导出与章节 zip 打包导出集成测试。"""

from urllib.parse import unquote
from pathlib import Path
from typing import Any

from pypdf import PdfReader, PdfWriter
from starlette.testclient import TestClient

from src.database.repositories import AuditEventRepository, MangaRepository
from tests.test_web.support import create_client_for, setup_and_login


def _test_root(db_manager) -> Path:
    """与 create_client_for 相同的临时根目录（db 目录的父目录）。"""
    return Path(db_manager.db_dir).parent


def _write_pdf(path: Path, pages: int) -> None:
    """生成仅含空白页的最小合法 PDF。"""
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=72, height=72)
    with open(path, "wb") as stream:
        writer.write(stream)
    writer.close()


def _make_chapter_manga(db_manager, root: Path) -> None:
    """写入一本两章节漫画，每章一个 PDF。"""
    manga_repo = MangaRepository(db_manager, download_root=str(root))
    manga_repo.upsert("100", "章节漫画", "作者", chapter_count=2, page_count=3)
    chapter_dir = root / "100"
    chapter_dir.mkdir(exist_ok=True)
    _write_pdf(chapter_dir / "100-c1.pdf", 1)
    _write_pdf(chapter_dir / "100-c2.pdf", 2)
    manga_repo.add_chapter_file(
        "100",
        1,
        str(chapter_dir / "100-c1.pdf"),
        1,
        photo_id="111",
        chapter_title="第一章",
    )
    manga_repo.add_chapter_file(
        "100",
        2,
        str(chapter_dir / "100-c2.pdf"),
        2,
        photo_id="222",
        chapter_title="第二章",
    )


def _make_whole_manga(db_manager, root: Path) -> None:
    """写入一本整本合并记录漫画。"""
    manga_repo = MangaRepository(db_manager, download_root=str(root))
    manga_repo.upsert("200", "整本漫画", "作者", chapter_count=1, page_count=2)
    _write_pdf(root / "200-整本漫画(1章).pdf", 2)
    manga_repo.add_file("200", str(root / "200-整本漫画(1章).pdf"), 2)


def _export(client: TestClient, manga_id: str, **params: Any) -> Any:
    """登录后请求导出接口。"""
    return client.get(
        f"/api/v1/mangas/{manga_id}/export",
        params=params or None,
    )


def test_export_whole_record_returns_original_file(db_manager) -> None:
    """整本记录导出应直接返回登记的原文件且不产生临时文件。"""
    client, context = create_client_for(db_manager)
    with client:
        setup_and_login(client)
        _make_whole_manga(db_manager, _test_root(db_manager))
        response = _export(client, "200")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/pdf")
    assert "attachment" in response.headers.get("content-disposition", "")
    assert unquote(response.headers["content-disposition"]).endswith(
        "200-整本漫画(1章).pdf"
    )
    assert not (_test_root(db_manager) / "temp-merge").exists() or not any(
        (_test_root(db_manager) / "temp-merge").iterdir()
    )


def test_export_pdf_merges_chapters_and_cleans_temp(db_manager) -> None:
    """章节化布局合并导出应产出单 PDF（页数为各章之和）并清理临时文件。"""
    import io

    client, context = create_client_for(db_manager)
    with client:
        setup_and_login(client)
        _make_chapter_manga(db_manager, _test_root(db_manager))
        response = _export(client, "100")

    assert response.status_code == 200
    with PdfReader(io.BytesIO(response.content)) as reader:
        assert len(reader.pages) == 3
    merged_dir = _test_root(db_manager) / "temp-merge"
    # 响应完成后临时合并文件已删除
    assert not merged_dir.exists() or not any(merged_dir.iterdir())
    assert "100-章节漫画(2章).pdf" in unquote(response.headers["content-disposition"])


def test_export_zip_contains_selected_chapters(db_manager) -> None:
    """章节 zip 导出应包含所选章节且条目名带章节号与标题。"""
    client, context = create_client_for(db_manager)
    with client:
        setup_and_login(client)
        _make_chapter_manga(db_manager, _test_root(db_manager))
        response = _export(client, "100", format="zip", chapters="1")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/zip")
    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = archive.namelist()
    assert names == ["100-c1-第一章.pdf"]

    merged_dir = _test_root(db_manager) / "temp-merge"
    assert not merged_dir.exists() or not any(merged_dir.iterdir())


def test_export_zip_defaults_to_all_ready_chapters(db_manager) -> None:
    """zip 导出缺省应包含全部就绪章节。"""
    client, _context = create_client_for(db_manager)
    with client:
        setup_and_login(client)
        _make_chapter_manga(db_manager, _test_root(db_manager))
        response = _export(client, "100", format="zip")

    assert response.status_code == 200
    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = sorted(archive.namelist())
    assert names == ["100-c1-第一章.pdf", "100-c2-第二章.pdf"]


def test_export_zip_missing_chapter_returns_400(db_manager) -> None:
    """所选章节缺少就绪文件时返回 400 MISSING_CHAPTERS。"""
    client, _context = create_client_for(db_manager)
    with client:
        setup_and_login(client)
        _make_chapter_manga(db_manager, _test_root(db_manager))
        response = _export(client, "100", format="zip", chapters="1,5")

    assert response.status_code == 400
    assert response.json()["code"] == "MISSING_CHAPTERS"
    assert "5" in response.json()["message"]


def test_export_favorited_manga_returns_409(db_manager) -> None:
    """未下载（favorited）漫画导出直接 409。"""
    client, context = create_client_for(db_manager)
    with client:
        setup_and_login(client)
        manga_repo = MangaRepository(
            db_manager, download_root=str(_test_root(db_manager))
        )
        manga_repo.upsert("300", "收藏漫画", "作者", 2, 0, status="favorited")
        response = _export(client, "300")

    assert response.status_code == 409
    assert response.json()["code"] == "MANGA_FAVORITED"


def test_export_unknown_manga_returns_404(db_manager) -> None:
    """不存在的漫画导出返回 404。"""
    client, _context = create_client_for(db_manager)
    with client:
        setup_and_login(client)
        response = _export(client, "999")

    assert response.status_code == 404
    assert response.json()["code"] == "MANGA_NOT_FOUND"


def test_export_writes_audit_event(db_manager) -> None:
    """导出应写入 manga.exported 审计事件并记录格式与章节数。"""
    client, context = create_client_for(db_manager)
    with client:
        setup_and_login(client)
        _make_chapter_manga(db_manager, _test_root(db_manager))
        _export(client, "100", format="zip")

    events = AuditEventRepository(db_manager).list()
    exported = [event for event in events if event.event_type == "manga.exported"]
    assert len(exported) == 1
    assert exported[0].metadata_json is not None
    assert '"export_format":"zip"' in exported[0].metadata_json
    assert '"chapter_count":2' in exported[0].metadata_json
