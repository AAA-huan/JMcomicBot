"""文件名处理、下载目录清理与漫画文件查找工具"""

from typing import List, Tuple

import os
import re
import shutil

from src.logging.logger_config import logger

# 文件名字段中不允许出现的非法字符（兼容Windows与Linux）
_INVALID_FILENAME_CHARS = '\\/:*?"<>|\n\t\r'

# 文件名安全长度下限（字节），主用于标题截断以避免文件名超长
_FILENAME_BYTE_LIMIT = 200


def sanitize_filename(title: str, max_bytes: int = _FILENAME_BYTE_LIMIT) -> str:
    """
    清洗漫画标题用于生成文件名的合法且不超长的字符串

    将路径分隔符与非法字符替换为下划线，并按 UTF-8 字节数截断，
    防止最终文件名因标题过长（errno 36）或含路径分隔符（errno 2）导致写入失败。
    截断时会避免切断多字节的UTF-8字符边界。

    Args:
        title: 原始标题
        max_bytes: 标题允许的最大字节数

    Returns:
        str: 清洗后的安全标题
    """
    sanitized = "".join(
        "_" if char in _INVALID_FILENAME_CHARS else char for char in title
    ).strip(".")

    # 按字节数截断，保证不切断多字节UTF-8字符
    while len(sanitized.encode("utf-8")) > max_bytes and sanitized:
        sanitized = sanitized[:-1]

    return sanitized


def build_pdf_filename(manga_id: str, safe_title: str, chapter_count: int) -> str:
    """
    构造漫画合并 PDF 文件名（不含后缀），标题使用已清洗的安全标题，
    规避文件名超长/非法字符问题

    Args:
        manga_id: 漫画ID
        safe_title: 已清洗的安全标题（sanitize_filename 的返回值）
        chapter_count: 章节数

    Returns:
        str: 规范合并 PDF 文件名，如 "350234-标题(3章)"
    """
    filename = f"{manga_id}-{safe_title}({chapter_count}章)"
    # 大括号会干扰 jmcomic f-string 规则解析，替换为下划线
    return filename.replace("{", "_").replace("}", "_")


def parse_id_list(id_string: str) -> List[str]:
    """
    解析ID列表字符串，将逗号分隔的ID转换为列表

    Args:
        id_string: 逗号分隔的ID字符串

    Returns:
        清理后的ID列表
    """
    if not id_string or not id_string.strip():
        return []

    ids = [id.strip() for id in id_string.split(",") if id.strip()]
    return ids


def cleanup_failed_downloads(download_path: str) -> int:
    """
    清理下载目录中下载失败的文件和文件夹
    - 删除未转换为PDF的漫画文件夹
    - 删除临时文件

    Args:
        download_path: 下载目录路径

    Returns:
        清理的项目数量

    Raises:
        FileNotFoundError: 当下载目录不存在时
    """
    logger.info(f"开始清理下载目录: {download_path}")

    if not os.path.exists(download_path):
        logger.warning("下载目录不存在，无法执行清理")
        raise FileNotFoundError(f"下载目录不存在: {download_path}")

    cleaned_count = 0

    for item in os.listdir(download_path):
        item_path = os.path.join(download_path, item)

        if os.path.isdir(item_path):
            if item == "temp":
                # 中断时下载线程的 finally 不会执行，启动时整体清理图片临时目录
                logger.info("清理中断下载遗留的临时目录: temp")
                shutil.rmtree(item_path, ignore_errors=True)
                cleaned_count += 1
            elif item == "temp-merge":
                # 发送用临时合并 PDF 可随时再生成，启动时整体清理残留文件
                logger.info("清理中断发送遗留的临时合并目录: temp-merge")
                shutil.rmtree(item_path, ignore_errors=True)
                cleaned_count += 1
            elif re.match(r"^\d+", item):
                # 章节化布局下成功的下载以 downloads/{漫画ID}/ 目录存放章节 PDF；
                # 仅当目录内完全没有 PDF 文件时才视为下载失败残留并清理
                has_pdf = any(
                    nested.endswith(".pdf")
                    for _root, _dirs, files in os.walk(item_path)
                    for nested in files
                )
                if not has_pdf:
                    logger.info(f"清理下载失败的漫画文件夹: {item}")
                    shutil.rmtree(item_path)
                    cleaned_count += 1

        elif os.path.isfile(item_path):
            if item.endswith(".tmp") or item.endswith(".temp"):
                logger.info(f"清理临时文件: {item}")
                os.remove(item_path)
                cleaned_count += 1
            elif re.match(r"^\d+", item) and not item.endswith(".pdf"):
                logger.info(f"清理下载失败的文件: {item}")
                os.remove(item_path)
                cleaned_count += 1

    logger.info(f"下载目录清理完成，共清理 {cleaned_count} 个项目")
    return cleaned_count


def find_manga_pdf(download_path: str, manga_id: str) -> list[str] | None:
    """
    在下载目录中查找指定漫画ID的PDF文件

    Args:
        download_path: 下载目录路径
        manga_id: 漫画ID

    Returns:
        PDF文件路径，如果未找到则返回None
    """
    if not os.path.exists(download_path):
        return None

    pdf_files = []
    for file_name in os.listdir(download_path):
        if file_name.endswith(".pdf") and (
            file_name.startswith(f"{manga_id}-") or file_name == f"{manga_id}.pdf"
        ):
            pdf_files.append(os.path.join(download_path, file_name))

    pdf_files.sort()
    return pdf_files


def list_downloaded_mangas(download_path: str) -> List[str]:
    """
    列出已下载的漫画PDF文件

    Args:
        download_path: 下载目录路径

    Returns:
        漫画PDF文件名列表（不含扩展名）

    Raises:
        FileNotFoundError: 当下载目录不存在时
    """
    if not os.path.exists(download_path):
        raise FileNotFoundError(f"下载目录不存在: {download_path}")

    pdf_files = []
    for file_name in os.listdir(download_path):
        if file_name.endswith(".pdf"):
            name_without_ext = os.path.splitext(file_name)[0]
            pdf_files.append(name_without_ext)

    pdf_files.sort()
    return pdf_files


def get_file_size_mb(file_path: str) -> float:
    """
    获取文件大小（以MB为单位）

    Args:
        file_path: 文件路径

    Returns:
        文件大小（MB），保留两位小数

    Raises:
        FileNotFoundError: 当文件不存在时
    """
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"文件不存在: {file_path}")

    file_size_bytes = os.path.getsize(file_path)
    file_size_mb = file_size_bytes / (1024 * 1024)
    return round(file_size_mb, 2)


def list_downloaded_mangas_with_size(download_path: str) -> List[Tuple[str, float]]:
    """
    列出已下载的漫画PDF文件及其大小

    Args:
        download_path: 下载目录路径

    Returns:
        漫画PDF文件名列表（不含扩展名）和文件大小（MB）的元组列表

    Raises:
        FileNotFoundError: 当下载目录不存在时
    """
    if not os.path.exists(download_path):
        raise FileNotFoundError(f"下载目录不存在: {download_path}")

    pdf_files = []
    try:
        file_names = os.listdir(download_path)
    except OSError:
        file_names = []

    for file_name in file_names:
        if file_name.endswith(".pdf"):
            name_without_ext = os.path.splitext(file_name)[0]
            file_path = os.path.join(download_path, file_name)
            file_size_mb = get_file_size_mb(file_path)
            pdf_files.append((name_without_ext, file_size_mb))

    pdf_files.sort(key=lambda x: x[0])
    return pdf_files
