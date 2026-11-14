"""只请求 jmcomic 详情数据，不下载漫画图片。"""

from typing import Any, Dict, List, Optional, TYPE_CHECKING

from src.database.models import utc_now
from src.logging.logger_config import logger

if TYPE_CHECKING:
    from .manga_scanner import MangaScanEntry


def build_remote_metadata(album: Any) -> Dict[str, Any]:
    """从 jmcomic album 详情构造站点快照，供扫描与未下载收藏共用。

    album 为 jmcomic 的漫画详情对象，字段映射保持扫描脚本既有格式；
    章节列表只记录站点提供的编号、序号和标题，不下载图片。
    """
    chapters: List[Dict[str, Any]] = [
        {"id": chapter[0], "index": int(chapter[1]), "title": chapter[2]}
        for chapter in album.episode_list
    ]
    return {
        "source": "jmcomic",
        "fetched_at": utc_now().isoformat(),
        "title": album.name,
        "authors": album.authors,
        "tags": album.tags,
        "description": album.description,
        "chapter_count": len(album.episode_list),
        "page_count": album.page_count if album.page_count > 0 else None,
        "pub_date": album.pub_date if album.pub_date not in ("", "0") else None,
        "update_date": (
            album.update_date if album.update_date not in ("", "0") else None
        ),
        "works": album.works,
        "actors": album.actors,
        "chapters": chapters,
    }


def fetch_chapter_page_counts(client: Any, chapters: List[Dict[str, Any]]) -> List[str]:
    """逐章查询远程页数，写入各章节的 page_count 字段

    Args:
        client: jmcomic 客户端（可复用扫描或拆分服务的连接）
        chapters: 站点快照的章节列表（含 id 字段），就地补充 page_count

    Returns:
        List[str]: 查询失败的章节错误描述；空列表表示全部成功
    """
    import jmcomic  # pylint: disable=import-outside-toplevel

    errors: List[str] = []
    for chapter in chapters:
        try:
            photo = client.get_photo_detail(
                chapter["id"], fetch_album=False, fetch_scramble_id=False
            )
            chapter["page_count"] = len(photo)
        except jmcomic.JmcomicException as error:
            errors.append(f"章节 {chapter['id']} 查询失败: {error}")
    return errors


def enrich_entries(
    entries: List["MangaScanEntry"],
    option: Optional[Any],
    only_missing: bool,
    check_chapters: bool,
) -> int:
    """补充在线快照，章节检查失败独立报告，不掩盖缺失或请求失败。"""
    import jmcomic  # pylint: disable=import-outside-toplevel

    if option is None:
        # 复用机器人配置；配置缺失或无效直接暴露，不使用默认配置掩盖错误。
        option = jmcomic.create_option_by_file("option.yml")
    client = option.new_jm_client()
    succeeded = 0
    for entry in entries:
        if only_missing and entry.remote_metadata is not None:
            continue
        try:
            album = client.get_album_detail(entry.manga_id)
        except jmcomic.JmcomicException as error:
            entry.enrich_error = str(error)
            logger.warning(f"漫画 {entry.manga_id} 联网补全失败: {error}")
            continue
        entry.remote_metadata = build_remote_metadata(album)
        chapters: List[Dict[str, Any]] = entry.remote_metadata["chapters"]
        if album.name:
            entry.title = album.name
        entry.author = ",".join(album.authors)
        entry.tags = ",".join(album.tags)
        succeeded += 1
        if not check_chapters:
            continue
        chapter_errors = fetch_chapter_page_counts(client, chapters)
        entry.chapter_errors += len(chapter_errors)
        entry.warnings.extend(chapter_errors)
        if entry.chapter_errors == 0:
            total = sum(chapter["page_count"] for chapter in chapters)
            entry.remote_metadata["chapter_page_count"] = total
            if album.page_count > 0 and album.page_count != total:
                entry.warnings.append(
                    f"站点总页数 {album.page_count} 与逐章图片数 {total} 不一致"
                )
    return succeeded
