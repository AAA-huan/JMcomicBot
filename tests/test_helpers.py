"""utils.helpers 工具函数的测试"""

import os

import pytest

from src.utils.helpers import cleanup_failed_downloads, sanitize_filename


class TestSanitizeFilename:
    """sanitize_filename 清洗函数测试"""

    def test_normal_title_unchanged(self) -> None:
        """常规标题应保持原样。"""
        assert sanitize_filename("示例漫画") == "示例漫画"
        assert sanitize_filename("COMIC 2024") == "COMIC 2024"

    def test_path_separators_replaced(self) -> None:
        """路径分隔符应替换为下划线。"""
        assert sanitize_filename("标题/子标题") == "标题_子标题"
        assert sanitize_filename("标题\\子标题") == "标题_子标题"

    def test_invalid_chars_replaced(self) -> None:
        """文件系统非法字符应替换为下划线。"""
        assert sanitize_filename('标题:*?"<>|') == "标题_______"

    def test_trailing_dots_removed(self) -> None:
        """结尾的连续句点应被移除。"""
        assert sanitize_filename("标题.....") == "标题"
        assert sanitize_filename("标题...") == "标题"

    def test_long_title_truncated(self) -> None:
        """超长标题应按字节上限截断。"""
        # 100 个中文字节 = 300 字节，超过默认 200 字节限制，应被截断
        long_title = "仮" * 100
        result = sanitize_filename(long_title)
        assert len(result.encode("utf-8")) <= 200

    def test_long_title_not_cut_multibyte(self) -> None:
        """截断后不应出现残缺的多字节字符。"""
        # 截断后不应出现残缺的多字节字符（每个“仮”为3字节）
        long_title = "仮" * 70  # 210 字节
        result = sanitize_filename(long_title, max_bytes=200)
        assert result.isspace() is False or result == ""
        # 只能包含完整的"仮"
        assert all(char == "仮" for char in result)
        assert len(result.encode("utf-8")) <= 200

    def test_custom_max_bytes(self) -> None:
        """自定义字节上限应生效。"""
        title = "abcdefghij"
        assert sanitize_filename(title, max_bytes=5) == "abcde"

    def test_no_cut_partial_utf8_without_limit(self) -> None:
        """小字节上限下截断不产生残缺多字节字符。"""
        # 限制要比省略号/边界安全：确保截断最后没有半个字符
        result = sanitize_filename("仮仮仮仮", max_bytes=10)
        assert len(result.encode("utf-8")) <= 10

    def test_safe_for_fs(self, tmp_path) -> None:
        """清洗后的标题可直接用于创建文件名。"""
        # 与文件系统集成：清洗后的标题可直接用于创建文件名
        actual = sanitize_filename("超长标题" + "/" * 60 + "结尾")
        name = "350234-" + actual + "(3章).pdf"
        # 在 pytest 提供的临时目录中创建文件，避免污染工作目录
        target = os.path.join(str(tmp_path), name)
        with open(target, "w", encoding="utf-8"):
            pass
        assert os.path.exists(target)
        os.remove(target)


class TestCleanupFailedDownloads:
    """cleanup_failed_downloads 清理函数测试"""

    def test_missing_directory_raises_precisely(self, tmp_path) -> None:
        """工具函数遇到缺失目录时应明确抛错，不再声称已跳过。"""
        missing_path = tmp_path / "missing"
        with pytest.raises(FileNotFoundError, match="下载目录不存在"):
            cleanup_failed_downloads(str(missing_path))
