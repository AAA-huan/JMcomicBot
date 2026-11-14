"""章节 PDF 合并与页数读取工具

供低占用模式 QQ 自动发送、WebUI 整本导出等场景把多个章节 PDF
顺序合并为单个 PDF 使用。合并基于 pypdf 流式写盘，不把整本页面对象
同时驻留内存以外的额外副本。
"""

from pathlib import Path
from typing import List

from pypdf import PdfReader, PdfWriter


def merge_chapter_pdfs(chapter_paths: List[Path], output_path: Path) -> None:
    """按给定顺序把章节 PDF 流式合并写入输出文件

    Args:
        chapter_paths: 按章节顺序排列的章节 PDF 文件路径
        output_path: 输出文件路径，已存在时覆盖；父目录需已存在

    Raises:
        FileNotFoundError: 任一章节文件不存在
        PyPdfError: 章节 PDF 损坏或无法解析
    """
    writer = PdfWriter()
    try:
        for chapter_path in chapter_paths:
            resolved_path = chapter_path.resolve()
            if not resolved_path.is_file():
                raise FileNotFoundError(f"章节PDF不存在: {resolved_path}")
            writer.append(str(resolved_path))
        with open(output_path, "wb") as stream:
            writer.write(stream)
    finally:
        writer.close()


def read_pdf_page_count(pdf_path: Path) -> int:
    """读取 PDF 实际页数，文件损坏时原样抛出异常不兜底。

    Args:
        pdf_path: PDF 文件路径

    Returns:
        int: 页数（至少为 1）

    Raises:
        FileNotFoundError: 文件不存在
        PyPdfError: PDF 无法解析
        ValueError: PDF 加密或没有页面
    """
    resolved_path = pdf_path.resolve()
    if not resolved_path.is_file():
        raise FileNotFoundError(f"PDF文件不存在: {resolved_path}")
    with open(resolved_path, "rb") as stream:
        reader = PdfReader(stream, strict=True)
        if reader.is_encrypted:
            raise ValueError("PDF 已加密，无法确定实际页数")
        count = len(reader.pages)
    if count <= 0:
        raise ValueError("PDF 没有页面")
    return count
