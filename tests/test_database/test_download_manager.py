"""src.download.manager 中下载相关纯函数与活动任务判定的测试"""

from typing import Any, Dict, Optional

from src.download.manager import (
    DownloadManager,
    build_chapter_pdf_plugin_config,
    build_pdf_filename,
    build_progress_plugin_config,
    collect_chapter_pdfs,
    inject_chapter_pdf_plugin,
)


class TestIsDownloadActive:
    """is_download_active 活动任务判定测试"""

    def test_reports_queued_and_downloading(self) -> None:
        """is_download_active 应识别排队中和下载中的漫画。"""
        manager = object.__new__(DownloadManager)
        manager.queued_tasks = {"111": ("10001", None, True)}
        manager.downloading_mangas = {"222": True}

        assert manager.is_download_active("111") is True
        assert manager.is_download_active("222") is True
        assert manager.is_download_active("333") is False


class TestBuildPdfFilename:
    """build_pdf_filename 构造合并 PDF 文件名测试"""

    def test_basic_format(self) -> None:
        assert build_pdf_filename("12345", "示例漫画", 3) == "12345-示例漫画(3章)"

    def test_no_suffix(self) -> None:
        assert build_pdf_filename("1", "abc", 1) == "1-abc(1章)"

    def test_braces_removed(self) -> None:
        # 大括号会干扰 jmcomic f-string 规则解析，应被替换为下划线
        assert build_pdf_filename("1", "标题{a}", 1) == "1-标题_a_(1章)"

    def test_chapter_count_large(self) -> None:
        assert build_pdf_filename("42", "title", 120) == "42-title(120章)"


class TestBuildChapterPdfPluginConfig:
    """build_chapter_pdf_plugin_config 构造章节级 img2pdf 插件配置测试"""

    def test_structure(self) -> None:
        config = build_chapter_pdf_plugin_config("/tmp/dl", {})
        assert config["plugin"] == "img2pdf"
        kwargs = config["kwargs"]
        assert kwargs["pdf_dir"] == "/tmp/dl"
        assert kwargs["delete_original_file"] is True
        # 固定 Pid 规则，产物 {photo_id}.pdf 可唯一映射回章节
        assert kwargs["filename_rule"] == "Pid"

    def test_user_kwargs_override_default(self) -> None:
        """用户的 delete_original_file 配置应覆盖默认值"""
        config = build_chapter_pdf_plugin_config(
            "/tmp/dl", {"delete_original_file": False}
        )
        assert config["kwargs"]["delete_original_file"] is False


class TestBuildProgressPluginConfig:
    """build_progress_plugin_config 构造 download_progress 插件配置测试"""

    def test_structure(self) -> None:
        config = build_progress_plugin_config("logs/jm.log")
        assert config["plugin"] == "download_progress"
        kwargs = config["kwargs"]
        assert kwargs["log_file"] == "logs/jm.log"
        assert kwargs["terminal_log_lines"] == 6


class _FakeOption:
    """仅暴露 plugins 字段的最小 option 替身，用于隔离测试插件注入逻辑"""

    def __init__(self, plugins: Optional[Dict[str, Any]] = None) -> None:
        self.plugins: Dict[str, Any] = plugins if plugins is not None else {}


class TestInjectChapterPdfPlugin:
    """inject_chapter_pdf_plugin 章节级注入/覆盖逻辑测试"""

    def test_inject_when_absent(self) -> None:
        """用户未配置 img2pdf 时，注入 after_photo 章节级插件配置"""
        option = _FakeOption()
        inject_chapter_pdf_plugin(option, "/dl/123")

        after_photo = option.plugins["after_photo"]
        assert len(after_photo) == 1
        kwargs = after_photo[0]["kwargs"]
        assert kwargs["pdf_dir"] == "/dl/123"
        assert kwargs["filename_rule"] == "Pid"
        assert kwargs["delete_original_file"] is True

    def test_override_user_page_based_rule(self) -> None:
        """用户已配置基于页数的 img2pdf 规则时，必须被 Pid 规则覆盖"""
        option = _FakeOption(
            {
                "after_photo": [
                    {
                        "plugin": "img2pdf",
                        "kwargs": {
                            "pdf_dir": "./downloads",
                            "filename_rule": "{Pid}-{Ptitle}",
                            "delete_original_file": False,
                        },
                    }
                ]
            }
        )
        inject_chapter_pdf_plugin(option, "/dl/350234")

        after_photo = option.plugins["after_photo"]
        assert len(after_photo) == 1  # 不重复注入
        kwargs = after_photo[0]["kwargs"]
        assert kwargs["filename_rule"] == "Pid"  # 覆盖，规则由代码固定
        assert kwargs["pdf_dir"] == "/dl/350234"
        assert kwargs["delete_original_file"] is False  # 保留用户其余配置

    def test_legacy_after_album_config_is_removed(self) -> None:
        """用户遗留的 after_album 整本合并配置应被移除并继承用户 kwargs"""
        option = _FakeOption(
            {
                "after_album": [
                    {
                        "plugin": "img2pdf",
                        "kwargs": {
                            "pdf_dir": "./downloads",
                            "filename_rule": "{Aid}",
                            "delete_original_file": False,
                        },
                    },
                    {"plugin": "download_progress", "kwargs": {}},
                ]
            }
        )
        inject_chapter_pdf_plugin(option, "/dl/123")

        # after_album 中不再有 img2pdf，其余插件保留
        assert all(p.get("plugin") != "img2pdf" for p in option.plugins["after_album"])
        assert len(option.plugins["after_album"]) == 1
        # 用户意图（delete_original_file: False）迁移到 after_photo 注入配置
        kwargs = option.plugins["after_photo"][0]["kwargs"]
        assert kwargs["delete_original_file"] is False
        assert kwargs["pdf_dir"] == "/dl/123"


class TestCollectChapterPdfs:
    """collect_chapter_pdfs 章节产物重命名与页数读取测试"""

    def test_rename_and_page_count(self, tmp_path) -> None:
        """产物按 episode_list 顺序重命名为规范名并读取实际页数"""
        from pypdf import PdfWriter

        def write_pdf(path, pages: int) -> None:
            writer = PdfWriter()
            for _ in range(pages):
                writer.add_blank_page(width=72, height=72)
            with open(path, "wb") as stream:
                writer.write(stream)
            writer.close()

        chapter_dir = tmp_path / "900001"
        chapter_dir.mkdir()
        write_pdf(chapter_dir / "p1.pdf", 3)
        write_pdf(chapter_dir / "p2.pdf", 2)

        episode_list = [("p1", "1", "第一章"), ("p2", "2", "第二章")]
        result = collect_chapter_pdfs(str(chapter_dir), "900001", episode_list)

        assert [path for path, _pages in result] == [
            str(chapter_dir / "900001-c1.pdf"),
            str(chapter_dir / "900001-c2.pdf"),
        ]
        assert [pages for _path, pages in result] == [3, 2]
        assert not (chapter_dir / "p1.pdf").exists()

    def test_missing_chapter_raises(self, tmp_path) -> None:
        """缺少任一章节产物时直接报错，不做静默跳过"""
        from pypdf import PdfWriter

        chapter_dir = tmp_path / "900001"
        chapter_dir.mkdir()
        writer = PdfWriter()
        writer.add_blank_page(width=72, height=72)
        with open(chapter_dir / "p1.pdf", "wb") as stream:
            writer.write(stream)
        writer.close()
        episode_list = [("p1", "1", "第一章"), ("p2", "2", "第二章")]

        import pytest

        with pytest.raises(RuntimeError, match="第 2 章"):
            collect_chapter_pdfs(str(chapter_dir), "900001", episode_list)
