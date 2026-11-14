/** PDF 文件流与阅读进度接口。 */

import { apiRequest } from './client'
import type { ReadingProgress } from '@/types/api'

/** 在线阅读的 PDF 流地址：同源、inline，由浏览器与 PDF.js 按 Range 拉取。 */
export function fileContentUrl(fileId: number): string {
  return `/api/v1/files/${fileId}/content?disposition=inline`
}

/** PDF 附件下载地址。 */
export function fileDownloadUrl(fileId: number): string {
  return `/api/v1/files/${fileId}/content`
}

/** 整本导出地址：默认合并 PDF；zip=true 时导出全部章节 PDF 压缩包。 */
export function mangaExportUrl(mangaId: string, format: 'pdf' | 'zip' = 'pdf', chapters?: number[]): string {
  const params = new URLSearchParams({ format })
  if (chapters && chapters.length > 0) {
    params.set('chapters', chapters.join(','))
  }
  return `/api/v1/mangas/${mangaId}/export?${params.toString()}`
}

/** 漫画首页缩略图地址；非图片型 PDF 返回 404。 */
export function fileCoverUrl(fileId: number): string {
  return `/api/v1/files/${fileId}/cover`
}

/** 阅读器按页获取嵌入原图的地址，页码从 1 开始。 */
export function filePageImageUrl(fileId: number, pageNumber: number): string {
  return `/api/v1/files/${fileId}/page/${pageNumber}`
}

/** 阅读器按页获取嵌入图原始尺寸的地址；只返回宽高 JSON，不含图字节。 */
export function filePageImageSizeUrl(fileId: number, pageNumber: number): string {
  return `/api/v1/files/${fileId}/page/${pageNumber}/size`
}

export function getReadingProgress(fileId: number): Promise<ReadingProgress> {
  return apiRequest<ReadingProgress>(`/files/${fileId}/progress`)
}

/** 标记未读：删除该文件的阅读进度记录。 */
export function resetReadingProgress(fileId: number): Promise<void> {
  return apiRequest(`/files/${fileId}/progress`, { method: 'DELETE' })
}

/** 跨章节阅读序列中的单个章节。 */
export interface ChapterSequenceItem {
  file_id: number
  chapter_index: number
  chapter_title: string | null
}

/** 同漫画的就绪章节阅读序列；整本记录时序列仅含自身。 */
export interface ChapterSequence {
  manga_id: string
  manga_title: string
  current_index: number
  chapters: ChapterSequenceItem[]
}

/** 获取当前文件的跨章节阅读序列（上一章/下一章导航）。 */
export function getChapterSequence(fileId: number): Promise<ChapterSequence> {
  return apiRequest<ChapterSequence>(`/files/${fileId}/chapter-sequence`)
}

export function updateReadingProgress(
  fileId: number,
  pageNumber: number,
  pageCount: number,
): Promise<ReadingProgress> {
  return apiRequest<ReadingProgress>(`/files/${fileId}/progress`, {
    method: 'PUT',
    body: { page_number: pageNumber, page_count: pageCount },
  })
}

/** 单独同步实际页数，打开首页时也能更新，且不覆盖阅读位置。 */
export function updateFilePageCount(fileId: number, pageCount: number): Promise<void> {
  return apiRequest(`/files/${fileId}/page-count`, {
    method: 'PUT', body: { page_count: pageCount },
  })
}
