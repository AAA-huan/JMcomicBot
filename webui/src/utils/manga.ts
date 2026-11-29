/** 漫画数据的前端通用处理逻辑。 */

import type { MangaFile } from '@/types/api'

/**
 * 挑选封面文件：ready 文件按 chapter_index 升序、id 升序取第一个。
 * 整本记录 chapter_index=0 排最前，封面即整本 PDF 首页；无 ready 文件返回 null。
 */
export function pickCoverFile(files: MangaFile[]): MangaFile | null {
  const readyFiles = files.filter((file) => file.status === 'ready')
  if (readyFiles.length === 0) return null
  return [...readyFiles].sort(
    (left, right) => left.chapter_index - right.chapter_index || left.id - right.id,
  )[0]
}
