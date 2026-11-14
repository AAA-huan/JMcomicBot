/** 后端 API 的 TypeScript 类型定义，与 FastAPI 返回结构保持一致。 */

export interface PageResult<T> {
  items: T[]
  page: number
  page_size: number
  total: number
  pages: number
}

export interface MangaFile {
  id: number
  display_name: string
  file_size_bytes: number
  page_count: number
  status: string
  /** 章节序号：0 表示旧整本合并文件，章节从 1 开始。 */
  chapter_index: number
  chapter_title: string | null
  photo_id: string | null
}

export interface Manga {
  is_favorite: boolean
  is_blacklisted: boolean
  id: string
  title: string
  author: string
  remote_metadata?: { chapter_count: number; page_count: number | null; fetched_at: string } | null
  description: string | null
  chapter_count: number
  page_count: number
  status: string
  downloaded_at: string
  updated_at: string
  tags: string[]
  files: MangaFile[]
  /** 详情接口返回：漫画所在的本地自定义文件夹 ID 列表。 */
  folder_ids?: number[]
  /** 整本汇总进度：就绪章节数（整本记录计为 1）与已读完章节数。 */
  ready_chapter_count?: number
  chapters_read?: number
}

export interface Folder {
  id: number
  name: string
  sort_order: number
  manga_count: number
  created_at: string
  updated_at: string
}

export interface OperationTask {
  id: string
  task_type: string
  source: string
  status: string
  stage: string
  progress: number | null
  manga_id: string | null
  summary: string
  error_code: string | null
  error_message: string | null
  created_at: string
  started_at: string | null
  updated_at: string
  finished_at: string | null
  /** 任务执行参数（如批量检查更新报告），无参数任务为 null。 */
  detail?: {
    manga_ids?: string[] | null
    result?: {
      manga_id: string
      title: string
      remote_count: number
      local_count: number
      missing_count: number
      error: string | null
    }[]
  } | null
}

export interface QueueStatus {
  running: boolean
  paused?: boolean
  queue_size: number
  pending_count?: number
  current_file?: string | null
  current_manga_id?: string | null
}

export interface SystemStatus {
  version: string
  uptime_seconds: number
  napcat_connected: boolean
  manga_count: number
  total_size_bytes: number
  download_queue: QueueStatus
  send_queue: QueueStatus
}

export interface AuthStatus {
  initialized: boolean
  authenticated: boolean
}

export interface AdminInfo {
  id: number
  created_at: string
  updated_at: string
  last_login_at: string | null
  session_expires_at: string
}

export interface CachedUser {
  id: string
  nickname: string
  last_seen_at: string
}

export interface CachedGroup {
  id: string
  group_name: string
  last_seen_at: string
}

export interface PermissionData {
  scopes: Record<string, string[]>
  cached_users: CachedUser[]
  cached_groups: CachedGroup[]
}

export type SettingValue = string | number | boolean | null

export interface SettingView {
  restart_required?: boolean
  overridden_by_env?: boolean
  key: string
  title: string
  value_type: string
  group: string
  editable: boolean
  sensitive: boolean
  effect: string
  apply_target: string
  value: SettingValue
  is_set: boolean
}

export interface DownloadRequestItem {
  manga_id: string
  /** accepted 表示已接收等待后台入队；queued 为同步入队结果。 */
  status: 'accepted' | 'queued' | 'duplicate' | 'already_downloaded'
  task_id: string | null
}

export interface DownloadRequestResult {
  items: DownloadRequestItem[]
  queued_count: number
  duplicate_count: number
  skipped_blacklisted: string[]
  skipped_downloaded: string[]
}

export interface MangaBlacklistItem {
  manga_id: string
  title: string | null
  reason: string | null
  requested_by: string | null
  source: string
  blacklisted_at: string
  operation_task_id: string | null
}

export interface BlacklistOutcome {
  manga_id: string
  changed: boolean
  status: 'blacklisted' | 'already_blacklisted' | 'unblacklisted' | 'not_blacklisted'
  task_id: string | null
  deleted: boolean
  delete_error_code: string | null
}

export interface BlacklistBatchResult {
  items: BlacklistOutcome[]
  changed_count: number
  unchanged_count: number
}

export interface DownloadChapterProgress {
  photo_id: string
  done: number
  total: number
  finished: boolean
}

export interface DownloadProgressSnapshot {
  manga_id: string
  task_id: string | null
  album_id: string
  album_total: number
  album_done: number
  chapters: DownloadChapterProgress[]
  started_at: string
  updated_at: string
  finished: boolean
  succeeded: boolean
}

export type DownloadProgressPhase = 'started' | 'progress' | 'finished'

export interface DownloadProgressEventData extends DownloadProgressSnapshot {
  phase: DownloadProgressPhase
}

export interface ReadingProgress {
  file_id: number
  page_number: number
  page_count: number
  percent: number
  updated_at: string | null
}

export interface ScanResultView {
  dry_run: boolean
  pending_cleanup_count: number
  task_id: string | null
  scanned_files: number
  manga_count: number
  new_count: number
  updated_count: number
  unchanged_count: number
  skipped_count: number
  duplicate_count: number
  enrich_succeeded: number
  enrich_failed: number
  chapter_errors: number
  page_read_failed: number
  details: { manga_id: string; file: string | null; error: string | null; warnings: string[]; changes: { field: string; label: string; old: unknown; new: unknown; source: string }[] }[]
  marked_missing_count: number
}

export interface EventEnvelope<T = unknown> {
  type: string
  occurred_at: string
  data: T
}

export interface AuditEvent {
  id: number
  event_type: string
  source: string
  result: string
  actor_user_id: string | null
  actor_group_id: string | null
  client_ip: string | null
  target_type: string | null
  target_id: string | null
  error_code: string | null
  created_at: string
}

export interface VerifyResult {
  task_id: string
  file_count: number
  ready_count: number
  missing_count: number
  corrupted_count: number
  invalid_path_count: number
  error_count: number
}
