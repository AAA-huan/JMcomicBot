/** 漫画查询、元数据修改与删除接口。 */

import { apiRequest } from './client'
import type {
  BlacklistBatchResult,
  BlacklistOutcome,
  Manga,
  MangaBlacklistItem,
  MangaFile,
  PageResult,
} from '@/types/api'

export interface MangaListQuery {
  blacklist_only?: boolean
  favorite_only?: boolean
  history_only?: boolean
  page?: number
  page_size?: number
  search?: string
  status?: string
  tag?: string
  /** 排序字段名：downloaded_at / read_at / title / id / author。 */
  sort?: string
  /** 排序方向，与字段分离；默认 desc（倒序）。 */
  order?: 'asc' | 'desc'
  /** 按本地自定义文件夹筛选。 */
  folder_id?: number
}

export function listMangas(query: MangaListQuery = {}): Promise<PageResult<Manga>> {
  return apiRequest<PageResult<Manga>>('/mangas', { query: { ...query } })
}

export function getManga(mangaId: string): Promise<Manga> {
  return apiRequest<Manga>(`/mangas/${encodeURIComponent(mangaId)}`)
}

export function listMangaFiles(mangaId: string): Promise<MangaFile[]> {
  return apiRequest<MangaFile[]>(`/mangas/${encodeURIComponent(mangaId)}/files`)
}

export interface MangaMetadataPatch {
  title?: string
  author?: string
  tags?: string[]
}

export function patchManga(mangaId: string, fields: MangaMetadataPatch): Promise<Manga> {
  return apiRequest<Manga>(`/mangas/${encodeURIComponent(mangaId)}`, {
    method: 'PATCH',
    body: fields,
  })
}

export interface MangaDeleteResult {
  task_id: string
  manga_id: string
  deleted: boolean
  deleted_file_count: number
}

export function deleteManga(mangaId: string): Promise<MangaDeleteResult> {
  return apiRequest(`/mangas/${encodeURIComponent(mangaId)}`, { method: 'DELETE' })
}

export interface BatchDeleteResult {
  task_id: string
  items: {
    manga_id: string
    succeeded: boolean
    error_code: string | null
    error_message?: string | null
    deleted_file_count: number
  }[]
  succeeded_count: number
  failed_count: number
}

export function batchDeleteMangas(mangaIds: string[]): Promise<BatchDeleteResult> {
  return apiRequest<BatchDeleteResult>('/mangas/batch-delete', {
    method: 'POST',
    body: { manga_ids: mangaIds },
  })
}

export function blacklistManga(
  mangaId: string,
  reason?: string,
): Promise<BlacklistOutcome> {
  return apiRequest<BlacklistOutcome>(
    `/mangas/${encodeURIComponent(mangaId)}/blacklist`,
    { method: 'POST', body: { reason: reason || null } },
  )
}

export function unblacklistManga(mangaId: string): Promise<BlacklistOutcome> {
  return apiRequest<BlacklistOutcome>(
    `/mangas/${encodeURIComponent(mangaId)}/blacklist`,
    { method: 'DELETE' },
  )
}

export function batchBlacklistMangas(
  mangaIds: string[],
  reason?: string,
): Promise<BlacklistBatchResult> {
  return apiRequest<BlacklistBatchResult>('/mangas/blacklist:batch', {
    method: 'POST',
    body: { manga_ids: mangaIds, reason: reason || null },
  })
}

export function batchUnblacklistMangas(
  mangaIds: string[],
): Promise<BlacklistBatchResult> {
  return apiRequest<BlacklistBatchResult>('/mangas/blacklist:batch', {
    method: 'DELETE',
    body: { manga_ids: mangaIds },
  })
}

export interface BlacklistListQuery {
  page?: number
  page_size?: number
  search?: string
}

export function listBlacklisted(
  query: BlacklistListQuery = {},
): Promise<PageResult<MangaBlacklistItem>> {
  return apiRequest<PageResult<MangaBlacklistItem>>('/mangas/blacklist', {
    query: { ...query },
  })
}

/** 远程章节快照中的单个章节，downloaded 表示本地已有同 photo_id 章节。 */
export interface RemoteChapter {
  photo_id: string
  index: number
  title: string
  downloaded: boolean
}

/** 检查更新结果：远程/本地章数与缺失清单。 */
export interface UpdateCheckResult {
  manga_id: string
  title: string
  remote_chapters: RemoteChapter[]
  missing_chapters: RemoteChapter[]
  local_count: number
  remote_count: number
  /** 旧整本记录无法按章节比对，缺失清单为远程全部章节。 */
  cannot_compare: boolean
}

/** 检查单本漫画的远程章节更新。 */
export function checkMangaUpdate(mangaId: string): Promise<UpdateCheckResult> {
  return apiRequest<UpdateCheckResult>(
    `/mangas/${encodeURIComponent(mangaId)}/check-update`,
    { method: 'POST' },
  )
}

/** 同步更新：把远程缺失章节加入下载队列（只下载缺失章节）。 */
export function syncMangaUpdate(
  mangaId: string,
): Promise<{ task_id: string; status: string }> {
  return apiRequest<{ task_id: string; status: string }>(
    `/mangas/${encodeURIComponent(mangaId)}/sync-update`,
    { method: 'POST' },
  )
}

/** 批量检查更新报告的单本结果。 */
export interface BatchCheckReportItem {
  manga_id: string
  title: string
  remote_count: number
  local_count: number
  missing_count: number
  error: string | null
}

/** 批量检查更新创建的后台任务。 */
export function batchCheckUpdates(
  mangaIds?: string[],
): Promise<{ task_id: string; status: string }> {
  return apiRequest<{ task_id: string; status: string }>(
    '/mangas/check-updates',
    { method: 'POST', body: { manga_ids: mangaIds ?? null } },
  )
}

/** 批量同步更新：对确认缺失的漫画逐本发起同步，单本失败不中断。 */
export interface BatchSyncUpdateItem {
  manga_id: string
  task_id: string | null
  status: string
  error: string | null
}

export function batchSyncUpdates(
  mangaIds: string[],
): Promise<{ items: BatchSyncUpdateItem[] }> {
  return apiRequest<{ items: BatchSyncUpdateItem[] }>('/mangas/sync-updates', {
    method: 'POST',
    body: { manga_ids: mangaIds },
  })
}
