<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useDisplay } from 'vuetify'

import { errorMessage } from '@/api/client'
import { setFavorite } from '@/api/favorites'
import {
  fileDownloadUrl,
  getReadingProgress,
  mangaExportUrl,
  resetReadingProgress,
  updateReadingProgress,
} from '@/api/files'
import {
  addFolderMangas,
  createFolder,
  listFolders,
  removeFolderMangas,
} from '@/api/folders'
import {
  blacklistManga,
  checkMangaUpdate,
  deleteManga,
  getManga,
  patchManga,
  syncMangaUpdate,
  unblacklistManga,
  type UpdateCheckResult,
} from '@/api/mangas'
import { requestDownloads } from '@/api/tasks'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import EmptyState from '@/components/EmptyState.vue'
import MangaCover from '@/components/MangaCover.vue'
import { useCoverPreview } from '@/stores/coverPreview'
import { useToast } from '@/stores/toast'
import type { Folder, Manga, MangaFile, ReadingProgress } from '@/types/api'
import { formatBytes, formatDateTime, parseTags } from '@/utils/format'
import {
  colorOf,
  labelOf,
  FILE_STATUS_COLORS,
  FILE_STATUS_LABELS,
  MANGA_STATUS_COLORS,
  MANGA_STATUS_LABELS,
} from '@/utils/labels'

const { coverPreview } = useCoverPreview()
const route = useRoute()
const router = useRouter()
const { mobile } = useDisplay()
const toast = useToast()

const mangaId = String(route.params.mangaId ?? '')

const manga = ref<Manga | null>(null)
// 章节序号最小的可阅读章节用于展示漫画第一页（整本记录优先正章节）。
const coverFile = computed(() => manga.value?.files
  .filter((file) => file.status === 'ready')
  .slice()
  .sort((left, right) =>
    left.chapter_index - right.chapter_index || left.id - right.id)[0])
const loading = ref(false)
const error = ref('')
const actionLoading = ref(false)

/** 章节文件按章节序号升序（整本记录 chapter_index=0 排最前）。 */
const sortedFiles = computed(() =>
  (manga.value?.files ?? [])
    .slice()
    .sort((left, right) => left.chapter_index - right.chapter_index || left.id - right.id))

/** 可勾选导出的正章节（ready 且 chapter_index > 0）。 */
const readyChapterFiles = computed(() =>
  sortedFiles.value.filter(
    (file) => file.status === 'ready' && file.chapter_index > 0,
  ))

const hasReadyFiles = computed(() =>
  (manga.value?.files ?? []).some((file) => file.status === 'ready'))

/** 本地缺失章节数：远程章节数与就绪章节数之差（下限 0）。 */
const missingChapterCount = computed(() => {
  const current = manga.value
  if (!current) return 0
  const readyCount = current.ready_chapter_count
    ?? readyChapterFiles.value.length
  return Math.max(0, current.chapter_count - readyCount)
})

// 章节勾选导出：记录选中的章节序号
const selectedChapterIndexes = ref<number[]>([])
const selectableChapterIndexes = computed(() =>
  readyChapterFiles.value.map((file) => file.chapter_index))
const selectionState = computed<'none' | 'all' | 'partial'>(() => {
  const selected = selectedChapterIndexes.value.length
  const total = selectableChapterIndexes.value.length
  if (selected === 0) return 'none'
  if (selected === total) return 'all'
  return 'partial'
})

function toggleSelectAll(): void {
  if (selectionState.value === 'all') {
    selectedChapterIndexes.value = []
  } else {
    selectedChapterIndexes.value = [...selectableChapterIndexes.value]
  }
}

function isSelected(chapterIndex: number): boolean {
  return selectedChapterIndexes.value.includes(chapterIndex)
}

function toggleSelected(chapterIndex: number): void {
  const selected = selectedChapterIndexes.value
  if (selected.includes(chapterIndex)) {
    selectedChapterIndexes.value = selected.filter((i) => i !== chapterIndex)
  } else {
    selectedChapterIndexes.value = [...selected, chapterIndex].sort(
      (left, right) => left - right,
    )
  }
}

/** 导出所选章节 zip：浏览器直接下载，不新增入库。 */
function exportSelectedChapters(): void {
  if (selectedChapterIndexes.value.length === 0) return
  window.location.href = mangaExportUrl(
    mangaId,
    'zip',
    selectedChapterIndexes.value,
  )
}

// 导出前预检确认：本地章节不全时提示可先同步更新
const exportConfirm = ref(false)
const exportPendingFormat = ref<'pdf' | 'zip'>('pdf')

function askExport(format: 'pdf' | 'zip'): void {
  if (!hasReadyFiles.value) return
  exportPendingFormat.value = format
  if (missingChapterCount.value > 0) {
    exportConfirm.value = true
    return
  }
  window.location.href = mangaExportUrl(mangaId, format)
}

function confirmExport(): void {
  exportConfirm.value = false
  window.location.href = mangaExportUrl(mangaId, exportPendingFormat.value)
}

const editDialog = ref(false)
const editForm = reactive({ title: '', author: '', tags: '' })
const editError = ref('')
const editLoading = ref(false)

const deleteDialog = ref(false)
const deleteLoading = ref(false)

const favoriteBusy = ref(false)

const blacklistDialog = ref(false)
const blacklistLoading = ref(false)
const blacklistMode = ref<'add' | 'remove'>('add')

// 加入文件夹菜单：菜单打开时按需加载文件夹清单
const folderMenu = ref(false)
const folderOptions = ref<Folder[]>([])
const folderBusy = ref(false)
const folderCreateDialog = ref(false)
const folderNameInput = ref('')
const folderCreateLoading = ref(false)

/** 漫画是否已在指定文件夹内。 */
function inFolder(folderId: number): boolean {
  return (manga.value?.folder_ids ?? []).includes(folderId)
}

async function loadFolderOptions(): Promise<void> {
  folderBusy.value = true
  try {
    folderOptions.value = await listFolders()
  } catch (err) {
    toast.error(errorMessage(err))
  } finally {
    folderBusy.value = false
  }
}

watch(folderMenu, (open) => {
  if (open) void loadFolderOptions()
})

/** 勾选切换加入/移出，直接提交并更新本地 folder_ids，操作可逆无需确认框。 */
async function toggleInFolder(folder: Folder): Promise<void> {
  const current = manga.value
  if (!current || folderBusy.value) return
  const joined = inFolder(folder.id)
  folderBusy.value = true
  try {
    if (joined) {
      await removeFolderMangas(folder.id, [mangaId])
      current.folder_ids = (current.folder_ids ?? []).filter((id) => id !== folder.id)
      toast.success(`已移出文件夹「${folder.name}」`)
    } else {
      await addFolderMangas(folder.id, [mangaId])
      current.folder_ids = [...(current.folder_ids ?? []), folder.id].sort(
        (left, right) => left - right,
      )
      toast.success(`已加入文件夹「${folder.name}」`)
    }
  } catch (err) {
    toast.error(errorMessage(err))
  } finally {
    folderBusy.value = false
  }
}

function openFolderCreate(): void {
  // 弹窗打开前先收起菜单，避免对话框与菜单叠层
  folderMenu.value = false
  folderNameInput.value = ''
  folderCreateDialog.value = true
}

/** 新建文件夹并立即把当前漫画加入。 */
async function confirmFolderCreateAndAdd(): Promise<void> {
  const name = folderNameInput.value.trim()
  if (!name) {
    toast.error('请输入文件夹名称')
    return
  }
  if (name.length > 64) {
    toast.error('文件夹名称不能超过 64 个字符')
    return
  }
  folderCreateLoading.value = true
  try {
    const created = await createFolder(name)
    await addFolderMangas(created.id, [mangaId])
    const current = manga.value
    if (current) {
      current.folder_ids = [...(current.folder_ids ?? []), created.id].sort(
        (left, right) => left - right,
      )
    }
    // 清单在菜单下次打开时重新拉取，这里不手动插入避免重复
    folderCreateDialog.value = false
    toast.success(`已新建并加入文件夹「${created.name}」`)
  } catch (err) {
    toast.error(errorMessage(err))
  } finally {
    folderCreateLoading.value = false
  }
}

/** 每个可阅读文件的阅读进度，用于展示「继续阅读 n/N」。 */
const progressByFile = reactive<Record<number, ReadingProgress>>({})

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    manga.value = await getManga(mangaId)
    await loadProgresses(manga.value.files)
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    loading.value = false
  }
}

/** 读取可阅读文件的进度；失败不阻塞页面，阅读器内会重新获取并提示。 */
async function loadProgresses(files: MangaFile[]): Promise<void> {
  await Promise.all(
    files
      .filter((file) => file.status === 'ready')
      .map(async (file) => {
        try {
          progressByFile[file.id] = await getReadingProgress(file.id)
        } catch (err) {
          console.warn(`读取文件 ${file.id} 的阅读进度失败`, err)
        }
      }),
  )
}

/** 章节序号最小的就绪文件（重新阅读入口）。 */
const firstReadyFile = computed(() =>
  sortedFiles.value.find((file) => file.status === 'ready'))

/** 整本汇总进度：第一个未读章节（无进度或未读完的最小章节序号）。 */
const firstUnreadFile = computed(() => {
  const files = readyChapterFiles.value.length > 0
    ? readyChapterFiles.value
    : sortedFiles.value.filter((file) => file.status === 'ready')
  for (const file of files) {
    const progress = progressByFile[file.id]
    if (!progress || progress.updated_at === null || progress.page_count <= 0) {
      return file
    }
    if (progress.page_number < progress.page_count) return file
  }
  return null
})

const summaryReadLabel = computed(() => {
  const current = manga.value
  if (!current) return ''
  const ready = current.ready_chapter_count ?? 0
  return `已读 ${current.chapters_read ?? 0}/${ready} 章`
})

function openReader(file: MangaFile): void {
  void router.push({
    name: 'reader',
    params: { fileId: file.id },
    query: { from: route.fullPath },
  })
}

/** 阅读按钮文案：无进度显示「阅读」，未读完显示进度，已读完可重新阅读。 */
function readerLabel(file: MangaFile): string {
  const progress = progressByFile[file.id]
  if (!progress || progress.updated_at === null || progress.page_count <= 0) {
    return '阅读'
  }
  if (progress.page_number >= progress.page_count) return '重新阅读'
  return `继续阅读 ${progress.page_number}/${progress.page_count}`
}

/** 章节是否已读完（进度到达最后一页）。 */
function isFileRead(file: MangaFile): boolean {
  const progress = progressByFile[file.id]
  return Boolean(
    progress &&
      progress.updated_at !== null &&
      progress.page_count > 0 &&
      progress.page_number >= progress.page_count,
  )
}

/** 标记按钮文案：未读显示标记已读，已读显示标记未读。 */
function readStatusLabel(file: MangaFile): string {
  return isFileRead(file) ? '标记未读' : '标记已读'
}

const markBusy = ref(false)

/** 标记已读（进度写最后一页）/标记未读（删除进度记录），操作后刷新汇总。 */
async function toggleReadStatus(file: MangaFile): Promise<void> {
  if (markBusy.value) return
  markBusy.value = true
  try {
    if (isFileRead(file)) {
      await resetReadingProgress(file.id)
      toast.success('已标记为未读')
    } else if (file.page_count > 0) {
      await updateReadingProgress(file.id, file.page_count, file.page_count)
      toast.success('已标记为已读')
    } else {
      toast.error('该文件页数未知，无法标记已读')
      return
    }
    await load()
  } catch (err) {
    toast.error(errorMessage(err))
  } finally {
    markBusy.value = false
  }
}

function openEdit(): void {
  if (!manga.value) return
  editForm.title = manga.value.title
  editForm.author = manga.value.author
  editForm.tags = manga.value.tags.join('，')
  editError.value = ''
  editDialog.value = true
}

async function submitEdit(): Promise<void> {
  const title = editForm.title.trim()
  if (!title) {
    editError.value = '标题不能为空'
    return
  }
  editLoading.value = true
  editError.value = ''
  try {
    manga.value = await patchManga(mangaId, {
      title,
      author: editForm.author.trim(),
      tags: parseTags(editForm.tags),
    })
    editDialog.value = false
    toast.success('元数据已更新')
  } catch (err) {
    editError.value = errorMessage(err)
  } finally {
    editLoading.value = false
  }
}

/** 跳转到同作者搜索页，并携带来源漫画 ID 便于返回定位。 */
function searchSameAuthor(): void {
  const current = manga.value
  if (!current || !current.author) return
  void router.push({
    name: 'author-search',
    query: { author: current.author, from: String(current.id) },
  })
}

async function handleDownload(): Promise<void> {
  actionLoading.value = true
  try {
    const result = await requestDownloads([mangaId])
    if (result.skipped_blacklisted.length > 0) {
      toast.success('该漫画已被拉黑，下载请求已跳过')
    } else if (result.skipped_downloaded.length > 0) {
      toast.success('该漫画已下载，本次请求已跳过')
    } else if (result.duplicate_count > 0) {
      toast.success('该漫画已有进行中的下载任务')
    } else {
      toast.success('已加入下载队列')
    }
  } catch (err) {
    toast.error(errorMessage(err))
  } finally {
    actionLoading.value = false
  }
}

// 检查更新：拉取远程章节列表并与本地对比，结果展示在章节卡片内
const checkingUpdate = ref(false)
const checkResult = ref<UpdateCheckResult | null>(null)

async function runCheckUpdate(): Promise<void> {
  if (checkingUpdate.value) return
  checkingUpdate.value = true
  try {
    checkResult.value = await checkMangaUpdate(mangaId)
    // 检查更新会刷新 remote_metadata，重新拉取详情保持页面一致
    if (manga.value) {
      manga.value = await getManga(mangaId)
      await loadProgresses(manga.value.files)
    }
    toast.success('检查更新完成')
  } catch (err) {
    toast.error(errorMessage(err))
  } finally {
    checkingUpdate.value = false
  }
}

// 同步更新：把缺失章节加入下载队列（仅 WebUI 入口）
const syncConfirm = ref(false)
const syncLoading = ref(false)

const missingChapterCountFromCheck = computed(
  () => checkResult.value?.missing_chapters.length ?? 0,
)

function askSyncUpdate(): void {
  if (!checkResult.value || missingChapterCountFromCheck.value === 0) return
  syncConfirm.value = true
}

async function confirmSyncUpdate(): Promise<void> {
  if (syncLoading.value) return
  syncLoading.value = true
  try {
    const result = await syncMangaUpdate(mangaId)
    syncConfirm.value = false
    if (result.status === 'duplicate') {
      toast.success('该漫画已有进行中的下载任务')
    } else {
      toast.success('同步更新任务已加入队列，可在任务页查看进度')
    }
    await load()
  } catch (err) {
    toast.error(errorMessage(err))
    syncConfirm.value = false
  } finally {
    syncLoading.value = false
  }
}

async function confirmDelete(): Promise<void> {
  deleteLoading.value = true
  try {
    await deleteManga(mangaId)
    await router.replace({ name: 'library', query: route.query })
  } catch (err) {
    toast.error(errorMessage(err))
    deleteDialog.value = false
  } finally {
    deleteLoading.value = false
  }
}

/** 收藏/取消收藏；与漫画库行为一致，操作可逆故无需确认对话框。 */
async function toggleFavorite(): Promise<void> {
  if (!manga.value || favoriteBusy.value) return
  favoriteBusy.value = true
  const title = manga.value.title
  try {
    const result = await setFavorite(manga.value.id, !manga.value.is_favorite)
    if (manga.value) manga.value.is_favorite = result.is_favorite
    toast.success(result.is_favorite ? `已收藏《${title}》` : `已取消收藏《${title}》`)
  } catch (err) {
    toast.error(errorMessage(err))
  } finally {
    favoriteBusy.value = false
  }
}

function askBlacklist(): void {
  if (!manga.value) return
  blacklistMode.value = manga.value.is_blacklisted ? 'remove' : 'add'
  blacklistDialog.value = true
}

/** 拉黑/解除提交；拉黑在删除绑定模式下可能改变文件状态，成功后重新加载详情。 */
async function confirmBlacklist(): Promise<void> {
  if (!manga.value || blacklistLoading.value) return
  blacklistLoading.value = true
  const title = manga.value.title
  try {
    const result = blacklistMode.value === 'add'
      ? await blacklistManga(manga.value.id)
      : await unblacklistManga(manga.value.id)
    toast.success(blacklistMode.value === 'add'
      ? (result.changed ? `已将《${title}》加入黑名单` : `《${title}》已在黑名单中`)
      : (result.changed ? `已将《${title}》移出黑名单` : `《${title}》不在黑名单中`))
    blacklistDialog.value = false
    await load()
  } catch (err) {
    toast.error(errorMessage(err))
    blacklistDialog.value = false
  } finally {
    blacklistLoading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div>
    <div class="d-flex align-center mb-4 ga-2">
      <v-btn
        icon="mdi-arrow-left"
        variant="text"
        aria-label="返回漫画库"
        @click="router.push({ name: 'library', query: route.query })"
      />
      <h1 class="text-h6 text-truncate">{{ manga?.title ?? '漫画详情' }}</h1>
      <v-spacer />
      <v-switch v-model="coverPreview" label="封面预览" color="primary" hide-details density="compact" />
    </div>

    <v-alert v-if="error" type="error" variant="tonal" density="comfortable" class="mb-4">
      {{ error }}
      <template #append>
        <v-btn size="small" variant="text" @click="load">重试</v-btn>
      </template>
    </v-alert>

    <v-progress-linear v-if="loading" indeterminate class="mb-4" />

    <template v-if="manga">
      <v-card class="mb-4">
        <v-card-text>
          <template v-if="coverPreview">
            <MangaCover v-if="coverFile" :key="coverFile.id" :file-id="coverFile.id" />
            <v-alert
              v-else-if="manga.status === 'favorited'"
              type="info"
              variant="tonal"
              class="mb-4"
            >
              该漫画已收藏但尚未下载，下载完成并生成 PDF 后可预览封面。
            </v-alert>
            <p v-else class="text-body-2 text-medium-emphasis mb-4">暂无可预览的章节文件</p>
          </template>
          <div class="d-flex flex-wrap align-center ga-2 mb-3">
            <v-chip
              variant="tonal"
              size="small"
              :color="colorOf(MANGA_STATUS_COLORS, manga.status)"
            >
              {{ labelOf(MANGA_STATUS_LABELS, manga.status) }}
            </v-chip>
            <v-chip
              v-if="manga.is_blacklisted"
              variant="tonal"
              size="small"
              :color="colorOf(MANGA_STATUS_COLORS, 'blacklisted')"
            >
              {{ labelOf(MANGA_STATUS_LABELS, 'blacklisted') }}
            </v-chip>
            <v-chip size="small" variant="outlined">ID: {{ manga.id }}</v-chip>
          </div>

          <v-row dense>
            <v-col cols="12" sm="6">
              <div class="text-caption text-medium-emphasis">标题</div>
              <div class="text-body-1">{{ manga.title }}</div>
            </v-col>
            <v-col cols="12" sm="6">
              <div class="text-caption text-medium-emphasis">作者</div>
              <div class="text-body-1">{{ manga.author || '—' }}</div>
            </v-col>
            <v-col cols="12" sm="6">
              <div class="text-caption text-medium-emphasis">章节 / 页数</div>
              <div class="text-body-1">{{ manga.chapter_count }} 章 / {{ manga.page_count }} 页</div>
              <div v-if="manga.remote_metadata" class="text-caption text-medium-emphasis">
                站点当前：{{ manga.remote_metadata.chapter_count }} 章 / {{ manga.remote_metadata.page_count ?? '未知' }} 页（与本地文件分别记录）
              </div>
              <div v-if="manga.ready_chapter_count" class="text-caption text-medium-emphasis">
                {{ summaryReadLabel }}
                <v-chip
                  v-if="missingChapterCount > 0"
                  size="x-small"
                  variant="tonal"
                  color="warning"
                  class="ml-1"
                >
                  本地缺 {{ missingChapterCount }} 章，可同步更新
                </v-chip>
              </div>
            </v-col>
            <v-col cols="12" sm="6">
              <div class="text-caption text-medium-emphasis">
                {{ manga.status === 'favorited' ? '入库时间' : '下载时间' }}
              </div>
              <div class="text-body-1">{{ formatDateTime(manga.downloaded_at) }}</div>
            </v-col>
            <v-col cols="12" sm="6">
              <div class="text-caption text-medium-emphasis">更新时间</div>
              <div class="text-body-1">{{ formatDateTime(manga.updated_at) }}</div>
            </v-col>
            <v-col cols="12" sm="6">
              <div class="text-caption text-medium-emphasis">标签</div>
              <div>
                <v-chip
                  v-for="tag in manga.tags"
                  :key="tag"
                  size="x-small"
                  variant="tonal"
                  class="mr-1"
                >
                  {{ tag }}
                </v-chip>
                <span v-if="manga.tags.length === 0">—</span>
              </div>
            </v-col>
            <v-col v-if="manga.description" cols="12">
              <div class="text-caption text-medium-emphasis">简介</div>
              <div class="text-body-2 text-pre-wrap">{{ manga.description }}</div>
            </v-col>
          </v-row>
        </v-card-text>
        <v-divider />
        <v-card-actions class="d-flex flex-wrap ga-2">
          <v-btn
            variant="tonal"
            size="small"
            density="comfortable"
            prepend-icon="mdi-pencil"
            @click="openEdit"
          >
            编辑元数据
          </v-btn>
          <v-btn
            variant="tonal"
            size="small"
            density="comfortable"
            prepend-icon="mdi-account-search"
            :disabled="!manga.author"
            @click="searchSameAuthor"
          >
            查询同作者
          </v-btn>
          <v-btn
            v-if="firstUnreadFile"
            variant="tonal"
            size="small"
            density="comfortable"
            prepend-icon="mdi-book-open-outline"
            @click="openReader(firstUnreadFile)"
          >
            继续阅读
          </v-btn>
          <v-btn
            v-else-if="firstReadyFile"
            variant="tonal"
            size="small"
            density="comfortable"
            prepend-icon="mdi-refresh"
            @click="openReader(firstReadyFile)"
          >
            重新阅读
          </v-btn>
          <v-btn
            variant="tonal"
            size="small"
            density="comfortable"
            prepend-icon="mdi-download"
            :disabled="!hasReadyFiles"
            @click="askExport('pdf')"
          >
            下载合并PDF
          </v-btn>
          <v-btn
            variant="tonal"
            size="small"
            density="comfortable"
            prepend-icon="mdi-folder-zip-outline"
            :disabled="!hasReadyFiles"
            @click="askExport('zip')"
          >
            章节zip
          </v-btn>
          <v-btn
            variant="tonal"
            size="small"
            density="comfortable"
            prepend-icon="mdi-cloud-check-outline"
            :loading="checkingUpdate"
            :disabled="manga.status === 'deleted'"
            @click="runCheckUpdate"
          >
            检查更新
          </v-btn>
          <v-btn
            v-if="manga.status !== 'favorited' && missingChapterCountFromCheck > 0"
            variant="tonal"
            color="warning"
            size="small"
            density="comfortable"
            prepend-icon="mdi-cloud-download-outline"
            @click="askSyncUpdate"
          >
            同步更新（缺 {{ missingChapterCountFromCheck }} 章）
          </v-btn>
          <v-btn
            variant="tonal"
            size="small"
            density="comfortable"
            prepend-icon="mdi-download"
            :loading="actionLoading"
            @click="handleDownload"
          >
            {{ manga.status === 'favorited' ? '下载漫画' : '请求下载' }}
          </v-btn>
          <v-btn
            variant="tonal"
            size="small"
            density="comfortable"
            :color="manga.is_favorite ? 'warning' : undefined"
            :prepend-icon="manga.is_favorite ? 'mdi-star' : 'mdi-star-outline'"
            :loading="favoriteBusy"
            :disabled="favoriteBusy || manga.status === 'deleted'"
            @click="toggleFavorite"
          >
            {{ manga.is_favorite ? '取消收藏' : '收藏' }}
          </v-btn>
          <v-btn
            variant="tonal"
            size="small"
            density="comfortable"
            :color="manga.is_blacklisted ? 'warning' : undefined"
            :prepend-icon="manga.is_blacklisted ? 'mdi-lock-off' : 'mdi-lock'"
            :disabled="manga.status === 'deleted'"
            @click="askBlacklist"
          >
            {{ manga.is_blacklisted ? '解除拉黑' : '拉黑' }}
          </v-btn>
          <v-menu
            v-model="folderMenu"
            :close-on-content-click="false"
            location="bottom"
          >
            <template #activator="{ props: menuProps }">
              <v-btn
                variant="tonal"
                size="small"
                density="comfortable"
                prepend-icon="mdi-folder-outline"
                :disabled="manga.status === 'deleted'"
                v-bind="menuProps"
              >
                加入文件夹
              </v-btn>
            </template>
            <v-card min-width="260">
              <v-list density="compact" max-height="320" class="overflow-y-auto">
                <v-list-item
                  prepend-icon="mdi-folder-plus-outline"
                  title="新建文件夹并加入"
                  @click="openFolderCreate"
                />
                <v-divider />
                <v-list-item
                  v-if="!folderBusy && folderOptions.length === 0"
                  title="还没有文件夹"
                  disabled
                />
                <v-list-item
                  v-for="folder in folderOptions"
                  :key="folder.id"
                  :prepend-icon="inFolder(folder.id) ? 'mdi-check-circle' : 'mdi-circle-outline'"
                  :title="folder.name"
                  :disabled="folderBusy"
                  @click="toggleInFolder(folder)"
                />
              </v-list>
            </v-card>
          </v-menu>
          <v-btn
            variant="tonal"
            color="error"
            size="small"
            density="comfortable"
            prepend-icon="mdi-delete"
            :disabled="manga.status === 'deleted'"
            @click="deleteDialog = true"
          >
            删除漫画
          </v-btn>
        </v-card-actions>
      </v-card>

      <v-card>
        <v-card-title class="text-subtitle-1">章节文件</v-card-title>
        <v-progress-linear v-if="loading" indeterminate />

        <v-alert
          v-if="checkResult"
          variant="tonal"
          density="compact"
          class="mx-4 mt-3"
          :type="checkResult.cannot_compare
            ? 'warning'
            : missingChapterCountFromCheck > 0 ? 'info' : 'success'"
        >
          <div class="text-body-2">
            远程 {{ checkResult.remote_count }} 章 / 本地
            {{ checkResult.local_count }} 章
            <template v-if="checkResult.cannot_compare">
              · 本地为整本合并文件，无法按章节比对，请先在维护页执行章节化拆分或重新下载
            </template>
            <template v-else-if="missingChapterCountFromCheck > 0">
              · 缺 {{ missingChapterCountFromCheck }} 章
            </template>
            <template v-else>· 章节已齐全</template>
            <template v-if="manga.status === 'favorited'">
              · 该漫画尚未下载，请使用「请求下载」入库
            </template>
          </div>
          <div
            v-if="!checkResult.cannot_compare && checkResult.remote_chapters.length > 0"
            class="d-flex flex-wrap ga-1 mt-2"
          >
            <v-chip
              v-for="chapter in checkResult.remote_chapters"
              :key="chapter.photo_id"
              size="x-small"
              variant="tonal"
              :color="chapter.downloaded ? 'success' : 'warning'"
            >
              第{{ chapter.index }}章
              {{ chapter.title || chapter.photo_id }}
              {{ chapter.downloaded ? '· 已有' : '· 未下载' }}
            </v-chip>
          </div>
        </v-alert>

        <EmptyState
          v-if="manga.files.length === 0"
          icon="mdi-file-pdf-box"
          :title="manga.status === 'favorited' ? '尚未下载' : '没有章节文件'"
          :description="manga.status === 'favorited'
            ? '该漫画已收藏但尚未下载，下载完成并生成 PDF 后可在此阅读。'
            : '该漫画的记录存在，但尚未关联 PDF 文件。'"
        />

        <template v-else-if="!mobile">
          <div
            v-if="selectedChapterIndexes.length > 0"
            class="d-flex align-center ga-2 px-4 pt-3"
          >
            <span class="text-body-2 text-medium-emphasis">
              已选 {{ selectedChapterIndexes.length }} 章
            </span>
            <v-btn
              variant="tonal"
              size="small"
              prepend-icon="mdi-folder-zip-outline"
              @click="exportSelectedChapters"
            >
              导出所选章节
            </v-btn>
          </div>
          <v-table>
            <thead>
              <tr>
                <th v-if="readyChapterFiles.length > 0" class="px-2">
                  <v-checkbox-btn
                    :model-value="selectionState === 'all'"
                    :indeterminate="selectionState === 'partial'"
                    aria-label="全选章节"
                    hide-details
                    @update:model-value="toggleSelectAll"
                  />
                </th>
                <th>章节</th>
                <th>文件名</th>
                <th>页数</th>
                <th>大小</th>
                <th>状态</th>
                <th class="text-no-wrap">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="file in sortedFiles" :key="file.id">
                <td v-if="readyChapterFiles.length > 0" class="px-2">
                  <v-checkbox-btn
                    v-if="file.status === 'ready' && file.chapter_index > 0"
                    :model-value="isSelected(file.chapter_index)"
                    :aria-label="`选择第${file.chapter_index}章`"
                    hide-details
                    @update:model-value="toggleSelected(file.chapter_index)"
                  />
                </td>
                <td>
                  <v-chip v-if="file.chapter_index === 0" size="small" variant="tonal">
                    整本
                  </v-chip>
                  <span v-else class="text-no-wrap">
                    第{{ file.chapter_index }}章
                    <span v-if="file.chapter_title || file.photo_id" class="text-medium-emphasis">
                      {{ file.chapter_title || file.photo_id }}
                    </span>
                  </span>
                </td>
                <td>{{ file.display_name }}</td>
                <td>{{ file.page_count }}</td>
                <td>{{ formatBytes(file.file_size_bytes) }}</td>
                <td>
                  <v-chip
                    size="small"
                    variant="tonal"
                    :color="colorOf(FILE_STATUS_COLORS, file.status)"
                  >
                    {{ labelOf(FILE_STATUS_LABELS, file.status) }}
                  </v-chip>
                </td>
                <td class="text-no-wrap">
                  <template v-if="file.status === 'ready'">
                    <v-btn
                      variant="tonal"
                      size="small"
                      prepend-icon="mdi-book-open-page-variant-outline"
                      class="mr-1"
                      @click="openReader(file)"
                    >
                      {{ readerLabel(file) }}
                    </v-btn>
                    <v-btn
                      variant="text"
                      size="small"
                      :prepend-icon="isFileRead(file) ? 'mdi-book-remove-outline' : 'mdi-book-check-outline'"
                      :loading="markBusy"
                      :aria-label="readStatusLabel(file)"
                      @click="toggleReadStatus(file)"
                    >
                      {{ readStatusLabel(file) }}
                    </v-btn>
                    <v-btn
                      icon="mdi-file-download-outline"
                      size="small"
                      variant="text"
                      :href="fileDownloadUrl(file.id)"
                      aria-label="下载 PDF"
                    />
                  </template>
                  <v-btn
                    v-else
                    icon="mdi-file-download-outline"
                    size="small"
                    variant="text"
                    disabled
                    aria-label="文件不可下载"
                  />
                </td>
              </tr>
            </tbody>
          </v-table>
        </template>

        <v-list v-else lines="two">
          <v-list-item v-for="file in sortedFiles" :key="file.id">
            <v-list-item-title class="text-wrap">
              <template v-if="file.chapter_index > 0">
                第{{ file.chapter_index }}章 {{ file.chapter_title || file.photo_id || '' }}
              </template>
              <template v-else>整本</template>
              · {{ file.display_name }}
            </v-list-item-title>
            <v-list-item-subtitle>
              {{ file.page_count }} 页 · {{ formatBytes(file.file_size_bytes) }}
              <template
                v-if="
                  file.status === 'ready' &&
                    progressByFile[file.id] &&
                    progressByFile[file.id].updated_at !== null
                "
              >
                · 已读 {{ progressByFile[file.id].page_number }}/{{ progressByFile[file.id].page_count }}
              </template>
            </v-list-item-subtitle>
            <template #prepend>
              <v-checkbox-btn
                v-if="file.status === 'ready' && file.chapter_index > 0"
                :model-value="isSelected(file.chapter_index)"
                :aria-label="`选择第${file.chapter_index}章`"
                hide-details
                @update:model-value="toggleSelected(file.chapter_index)"
              />
            </template>
            <template #append>
              <div class="d-flex align-center ga-1">
                <v-chip
                  size="small"
                  variant="tonal"
                  :color="colorOf(FILE_STATUS_COLORS, file.status)"
                >
                  {{ labelOf(FILE_STATUS_LABELS, file.status) }}
                </v-chip>
                <template v-if="file.status === 'ready'">
                  <v-btn
                    icon="mdi-book-open-page-variant-outline"
                    size="small"
                    variant="text"
                    :aria-label="readerLabel(file)"
                    @click="openReader(file)"
                  />
                  <v-btn
                    :icon="isFileRead(file) ? 'mdi-book-remove-outline' : 'mdi-book-check-outline'"
                    size="small"
                    variant="text"
                    :loading="markBusy"
                    :aria-label="readStatusLabel(file)"
                    @click="toggleReadStatus(file)"
                  />
                  <v-btn
                    icon="mdi-file-download-outline"
                    size="small"
                    variant="text"
                    :href="fileDownloadUrl(file.id)"
                    aria-label="下载 PDF"
                  />
                </template>
                <v-btn
                  v-else
                  icon="mdi-file-download-outline"
                  size="small"
                  variant="text"
                  disabled
                  aria-label="文件不可下载"
                />
              </div>
            </template>
          </v-list-item>
          <div v-if="selectedChapterIndexes.length > 0" class="px-4 pb-3">
            <v-btn
              block
              variant="tonal"
              prepend-icon="mdi-folder-zip-outline"
              @click="exportSelectedChapters"
            >
              导出所选章节（{{ selectedChapterIndexes.length }} 章）
            </v-btn>
          </div>
        </v-list>

        <v-divider />
        <v-card-text class="text-caption text-medium-emphasis">
          可在线阅读 PDF（自动同步进度）或下载到本地；进度保存在服务器，跨设备可继续阅读。
        </v-card-text>
      </v-card>
    </template>

    <v-dialog v-model="editDialog" max-width="520">
      <v-card>
        <v-card-title>编辑元数据</v-card-title>
        <v-card-text>
          <v-alert
            v-if="editError"
            type="error"
            variant="tonal"
            density="comfortable"
            class="mb-3"
          >
            {{ editError }}
          </v-alert>
          <v-text-field v-model="editForm.title" label="标题" maxlength="255" counter />
          <v-text-field v-model="editForm.author" label="作者" maxlength="255" />
          <v-text-field
            v-model="editForm.tags"
            label="标签（逗号分隔）"
            hint="例如：恋爱, 校园"
            persistent-hint
          />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="editDialog = false">取消</v-btn>
          <v-btn color="primary" :loading="editLoading" @click="submitEdit">保存</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <ConfirmDialog
      v-model="deleteDialog"
      :title="`删除《${manga?.title ?? ''}》？`"
      text="将删除全部章节文件和关联记录，保留已删除漫画的元数据供查询，此操作不可撤销。"
      confirm-text="确认删除"
      :loading="deleteLoading"
      @confirm="confirmDelete"
    />

    <ConfirmDialog
      v-model="exportConfirm"
      title="本地章节不全"
      :text="`本地缺少 ${missingChapterCount} 章，导出仅包含已有 ${manga?.ready_chapter_count ?? 0} 章；可先「检查更新」并同步缺失章节补全。是否继续导出？`"
      confirm-text="继续导出"
      @confirm="confirmExport"
    />

    <ConfirmDialog
      v-model="syncConfirm"
      title="同步更新缺失章节？"
      :text="`远程检查发现本地缺少 ${missingChapterCountFromCheck} 章，将创建同步更新任务逐章下载入库（不影响已有章节）。`"
      confirm-text="开始同步"
      :loading="syncLoading"
      @confirm="confirmSyncUpdate"
    />

    <ConfirmDialog
      v-model="blacklistDialog"
      :title="blacklistMode === 'add'
        ? `拉黑《${manga?.title ?? ''}》？`
        : `解除拉黑《${manga?.title ?? ''}》？`"
      :text="blacklistMode === 'add'
        ? '加入黑名单后，该漫画的下载请求将被跳过。默认不删除本地 PDF；若开启删除绑定则会同时执行删除。'
        : '移出黑名单后，该漫画可重新下载。已经删除的漫画和 PDF 不会恢复。'"
      :confirm-text="blacklistMode === 'add' ? '确认拉黑' : '确认解除'"
      :loading="blacklistLoading"
      @confirm="confirmBlacklist"
    />

    <v-dialog v-model="folderCreateDialog" max-width="440">
      <v-card>
        <v-card-title>新建文件夹并加入</v-card-title>
        <v-card-text>
          <v-text-field
            v-model="folderNameInput"
            label="文件夹名称"
            :counter="64"
            @keyup.enter="confirmFolderCreateAndAdd"
          />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="folderCreateDialog = false">取消</v-btn>
          <v-btn color="primary" :loading="folderCreateLoading" @click="confirmFolderCreateAndAdd">
            创建并加入
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>
