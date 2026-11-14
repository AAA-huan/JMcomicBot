<script setup lang="ts">
import { reactive, ref } from 'vue'

import { errorMessage } from '@/api/client'
import { useEventSubscription } from '@/api/eventStream'
import {
  applyDataImport,
  chapterizeLibrary,
  exportData,
  repairLibrary,
  scanLibrary,
  validateDataImport,
  verifyLibrary,
} from '@/api/maintenance'
import { getTask } from '@/api/tasks'
import type { ImportPreview, RepairResult } from '@/api/maintenance'
import type { BatchCheckReportItem } from '@/api/mangas'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import IdScrollWindow from '@/components/IdScrollWindow.vue'
import { useToast } from '@/stores/toast'
import type { OperationTask, ScanResultView, VerifyResult } from '@/types/api'
import { formatDateTime, parseMangaIds } from '@/utils/format'

const TABLE_LABELS: Record<string, string> = {
  manga: '漫画',
  manga_file: '漫画文件',
  manga_favorite: '收藏',
  reading_progress: '阅读进度',
  reading_setting: '阅读设置',
  manga_blacklist: '黑名单',
  operation_task: '操作任务',
  audit_event: '审计事件',
}

const toast = useToast()
const scanOptions = reactive({ dry_run: false, enrich: false, read_pages: false, check_chapters: false })
const repairPreview = ref(false)
const repairResult = ref<RepairResult | null>(null)
const verifyScope = ref('selected')
const scanResult = ref<ScanResultView | null>(null)
const scanLoading = ref(false)
const verifyInput = ref('')
const verifyLoading = ref(false)
const verifyProgress = ref<number | null>(null)
const verifyResult = ref<VerifyResult | null>(null)

useEventSubscription((event) => {
  if (event.type !== 'task.updated' || !verifyLoading.value) return
  const task = event.data as OperationTask
  if (task.task_type === 'verify') verifyProgress.value = task.progress
})

async function runVerify(): Promise<void> {
  if (verifyLoading.value) return
  const ids = parseMangaIds(verifyInput.value)
  if (verifyScope.value === 'selected' && (!ids.length || ids.length > 100)) {
    toast.error('请输入 1 到 100 个漫画 ID')
    return
  }
  verifyLoading.value = true
  verifyProgress.value = null
  verifyResult.value = null
  try {
    verifyResult.value = await verifyLibrary(verifyScope.value === 'all' ? null : ids)
  } catch (err) {
    toast.error(errorMessage(err))
  } finally {
    verifyLoading.value = false
  }
}

// 章节化拆分：后台任务逐本切分，完成后弹报告对话框
const chapterizeInput = ref('')
const chapterizeLoading = ref(false)
const chapterizeDialog = ref(false)
const chapterizeConfirm = ref(false)
const chapterizeTaskId = ref<string | null>(null)
const chapterizeReport = ref<BatchCheckReportItem[]>([])

async function runChapterize(): Promise<void> {
  if (chapterizeLoading.value) return
  const ids = parseMangaIds(chapterizeInput.value)
  if (ids.length > 100) {
    toast.error('单次最多拆分 100 个漫画')
    return
  }
  chapterizeLoading.value = true
  try {
    const result = await chapterizeLibrary(ids.length > 0 ? ids : null)
    chapterizeTaskId.value = result.task_id
    chapterizeConfirm.value = false
    toast.success('章节化拆分任务已创建，可在任务页查看进度')
  } catch (err) {
    toast.error(errorMessage(err))
    chapterizeConfirm.value = false
  } finally {
    chapterizeLoading.value = false
  }
}

// 拆分任务成功后拉取报告并弹出结果滚动框
useEventSubscription((event) => {
  if (event.type !== 'task.updated') return
  const task = event.data as OperationTask
  if (
    chapterizeTaskId.value === null ||
    task.id !== chapterizeTaskId.value ||
    task.status !== 'succeeded'
  ) {
    return
  }
  void openChapterizeReport(chapterizeTaskId.value)
})

async function openChapterizeReport(taskId: string): Promise<void> {
  try {
    const task = await getTask(taskId)
    chapterizeReport.value = task.detail?.result ?? []
    chapterizeDialog.value = true
    chapterizeTaskId.value = null
  } catch (err) {
    toast.error(errorMessage(err))
  }
}

const repairDialog = ref(false)
const repairLoading = ref(false)

async function runScan(): Promise<void> {
  scanLoading.value = true
  try {
    scanResult.value = await scanLibrary({ ...scanOptions, check_chapters: scanOptions.enrich && scanOptions.check_chapters })
  } catch (err) {
    toast.error(errorMessage(err))
  } finally {
    scanLoading.value = false
  }
}

async function confirmRepair(): Promise<void> {
  repairLoading.value = true
  try {
    const result = await repairLibrary(repairPreview.value)
    repairResult.value = result
    repairDialog.value = false
  } catch (err) {
    toast.error(errorMessage(err))
    repairDialog.value = false
  } finally {
    repairLoading.value = false
  }
}

const exportLoading = ref(false)
const importFileInput = ref<HTMLInputElement | null>(null)
const importFile = ref<File | null>(null)
const importPreview = ref<ImportPreview | null>(null)
const importValidating = ref(false)
const importDialog = ref(false)
const importLoading = ref(false)
const importRestarting = ref(false)

async function runExport(): Promise<void> {
  if (exportLoading.value || importRestarting.value) return
  exportLoading.value = true
  try {
    const { blob, filename } = await exportData()
    const downloadName = filename ?? 'data-export.zip'
    const objectUrl = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = objectUrl
    anchor.download = downloadName
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
    URL.revokeObjectURL(objectUrl)
    toast.success(`数据已导出：${downloadName}`)
  } catch (err) {
    toast.error(errorMessage(err))
  } finally {
    exportLoading.value = false
  }
}

function pickImportFile(): void {
  if (importValidating.value || importLoading.value || importRestarting.value) return
  importFileInput.value?.click()
}

async function handleImportFile(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0] ?? null
  // 清空原生输入，允许用户重新选择同一个文件
  input.value = ''
  importPreview.value = null
  importFile.value = null
  if (!file) return
  if (!file.name.toLowerCase().endsWith('.zip')) {
    toast.error('请选择导出生成的 .zip 数据包')
    return
  }
  importFile.value = file
  importValidating.value = true
  try {
    importPreview.value = await validateDataImport(file)
  } catch (err) {
    importFile.value = null
    toast.error(errorMessage(err))
  } finally {
    importValidating.value = false
  }
}

async function confirmImport(): Promise<void> {
  if (!importFile.value || importLoading.value || importRestarting.value) return
  importLoading.value = true
  try {
    // 使用与校验时相同的 File 对象再次上传，后端会重新校验后替换整库
    await applyDataImport(importFile.value)
    importDialog.value = false
    importPreview.value = null
    importRestarting.value = true
    toast.info('数据库导入完成，服务正在重启，请稍后刷新页面。', { persistent: true })
  } catch (err) {
    toast.error(errorMessage(err))
    importDialog.value = false
  } finally {
    importLoading.value = false
  }
}
</script>

<template>
  <div>
    <v-row dense>
      <v-col cols="12" md="6">
        <v-card class="pa-4 h-100 d-flex flex-column">
          <div class="d-flex align-center mb-2">
            <v-icon class="mr-2">mdi-file-search-outline</v-icon>
            <span class="text-subtitle-2">扫描漫画目录</span>
          </div>
          <p class="text-body-2 text-medium-emphasis flex-grow-1">
            对比磁盘上的漫画文件与数据库记录，补录新文件并标记缺失记录。适合在手动增删文件后运行。
          </p>
          <v-checkbox v-model="scanOptions.dry_run" label="仅预览，不写入数据库" hide-details :disabled="scanLoading" />
          <v-checkbox v-model="scanOptions.enrich" label="联网补全漫画详情与站点章节/页数" hide-details :disabled="scanLoading" />
          <v-checkbox v-model="scanOptions.read_pages" label="读取本地 PDF 实际页数" hide-details :disabled="scanLoading" />
          <v-checkbox v-model="scanOptions.check_chapters" label="逐章查询在线图片数量（增加网络请求）" hide-details :disabled="scanLoading || !scanOptions.enrich" />
          <p v-if="scanOptions.enrich" class="text-caption text-medium-emphasis mb-3">联网补全会访问漫画站点，预览模式下也会读取网络元数据。</p>
          <div>
            <v-btn
              color="primary"
              prepend-icon="mdi-radar"
              :loading="scanLoading"
              @click="runScan"
            >
              {{ scanOptions.dry_run ? '预览扫描' : '开始扫描' }}
            </v-btn>
          </div>
          <v-expand-transition>
            <v-sheet
              v-if="scanResult"
              class="mt-3 pa-3 rounded"
              color="surface-variant"
            >
              <div class="text-body-2">扫描文件：{{ scanResult.scanned_files }}</div>
              <div class="text-body-2">识别漫画：{{ scanResult.manga_count }}</div>
              <div class="text-body-2">新增：{{ scanResult.new_count }}，更新：{{ scanResult.updated_count }}</div>
              <div class="text-body-2">无需更新：{{ scanResult.unchanged_count }}，跳过：{{ scanResult.skipped_count }}，重复文件漫画：{{ scanResult.duplicate_count }}</div>
              <div class="text-body-2">在线详情成功/失败：{{ scanResult.enrich_succeeded }}/{{ scanResult.enrich_failed }}，PDF 读取失败：{{ scanResult.page_read_failed }}，章节查询失败：{{ scanResult.chapter_errors }}</div>
              <div class="scan-details-scroll">
                <details v-for="item in scanResult.details" :key="item.manga_id" class="mt-2">
                  <summary>漫画 {{ item.manga_id }} · {{ item.file ?? '未选择文件' }} · {{ item.changes.length }} 项变化</summary>
                  <p v-if="item.error">处理失败：{{ item.error }}</p>
                  <p v-for="warning in item.warnings" :key="warning">{{ warning }}</p>
                  <p v-for="change in item.changes" :key="change.field">{{ change.label }}：{{ JSON.stringify(change.old) }} → {{ JSON.stringify(change.new) }}（{{ change.source }}）</p>
                </details>
              </div>
              <div v-if="scanResult.dry_run" class="text-body-2">预览完成，待标记缺失：{{ scanResult.pending_cleanup_count }}（未写入数据库）</div>
              <div v-else class="text-body-2">标记缺失：{{ scanResult.marked_missing_count }}</div>
            </v-sheet>
          </v-expand-transition>
        </v-card>
      </v-col>

      <v-col cols="12" md="6">
        <v-card class="pa-4 h-100 d-flex flex-column">
          <div class="d-flex align-center mb-2">
            <v-icon class="mr-2">mdi-wrench-outline</v-icon>
            <span class="text-subtitle-2">修复资料库</span>
          </div>
          <p class="text-body-2 text-medium-emphasis flex-grow-1">
            将文件已丢失的漫画标记为缺失，并清理无关联的孤儿标签。
          </p>
          <v-checkbox v-model="repairPreview" label="仅预览修复差异，不写入数据库" hide-details :disabled="repairLoading" />
          <div>
            <v-btn
              variant="tonal"
              color="warning"
              prepend-icon="mdi-broom"
              :loading="repairLoading"
              @click="repairPreview ? confirmRepair() : repairDialog = true"
            >
              {{ repairPreview ? '预览修复差异' : '开始修复' }}
            </v-btn>
          </div>
          <v-alert v-if="repairResult?.dry_run" type="info" variant="tonal" class="mt-3">
            预览完成，未写入数据库。待标记缺失漫画：{{ repairResult.orphan_manga_ids.length }}，孤儿标签：{{ repairResult.orphan_tag_names.length }}。
          </v-alert>
          <template v-if="repairResult?.dry_run">
            <IdScrollWindow title="待标记缺失" :items="repairResult.orphan_manga_ids" />
            <IdScrollWindow title="待清理标签" :items="repairResult.orphan_tag_names" />
          </template>
          <v-expand-transition>
            <div v-if="repairResult && !repairResult.dry_run" class="mt-3">
              <v-alert type="success" variant="tonal">
                已清理 {{ repairResult.cleaned_count }} 条孤儿记录
              </v-alert>
              <IdScrollWindow title="已标记缺失" :items="repairResult.processed_manga_ids" />
              <IdScrollWindow title="已清理标签" :items="repairResult.removed_tag_names" />
            </div>
          </v-expand-transition>
        </v-card>
      </v-col>
    </v-row>

    <v-card class="mt-4 pa-4">
      <div class="text-subtitle-2 mb-2">校验 PDF 文件</div>
      <p class="text-body-2 mb-3">检查登记文件的路径、存在性、大小、修改时间和 SHA-256。指定漫画单次最多 100 个，也可选择校验全部漫画。进度和结果会保存到任务列表。</p>
      <v-radio-group v-model="verifyScope" inline label="校验范围" :disabled="verifyLoading">
        <v-radio label="指定漫画" value="selected" />
        <v-radio label="全部漫画" value="all" />
      </v-radio-group>
      <v-textarea v-if="verifyScope === 'selected'" v-model="verifyInput" label="待校验漫画 ID" rows="2" placeholder="例如：900001, 900002" :disabled="verifyLoading" />
      <v-btn color="primary" :loading="verifyLoading" @click="runVerify">开始校验</v-btn>
      <v-progress-linear v-if="verifyLoading" class="mt-3" :model-value="verifyProgress ?? 0" :indeterminate="verifyProgress === null" />
      <p v-if="verifyLoading" class="mt-2">正在校验{{ verifyProgress === null ? '' : `：${verifyProgress}%` }}，离开页面后可在任务列表查看结果。</p>
      <v-alert v-if="verifyResult" :type="verifyResult.error_count || verifyResult.invalid_path_count || verifyResult.missing_count || verifyResult.corrupted_count ? 'warning' : 'success'" variant="tonal" class="mt-3">
        校验完成：{{ verifyResult.file_count }} 个文件，就绪 {{ verifyResult.ready_count }}，缺失 {{ verifyResult.missing_count }}，摘要不符 {{ verifyResult.corrupted_count }}，非法路径 {{ verifyResult.invalid_path_count }}，读取错误 {{ verifyResult.error_count }}。
        <v-btn class="mt-2" variant="text" to="/tasks?task_type=verify">查看校验任务</v-btn>
      </v-alert>
    </v-card>

    <v-card class="mt-4 pa-4">
      <div class="d-flex align-center mb-2">
        <v-icon class="mr-2">mdi-file-tree-outline</v-icon>
        <span class="text-subtitle-2">章节化拆分</span>
      </div>
      <p class="text-body-2 text-medium-emphasis">
        把旧版「一本一个合并 PDF」按远程章节页数切分为每章一个 PDF（拆分会删除原合并
        PDF，旧整本阅读进度按章节重新开始）。页数校验失败的漫画保持整本原样并在报告中说明。
      </p>
      <v-textarea
        v-model="chapterizeInput"
        label="待拆分漫画 ID（留空 = 全部整本候选）"
        rows="2"
        placeholder="例如：900001, 900002"
        :disabled="chapterizeLoading"
      />
      <v-btn
        color="primary"
        prepend-icon="mdi-file-split"
        :loading="chapterizeLoading"
        @click="chapterizeConfirm = true"
      >
        开始拆分
      </v-btn>
      <p class="text-caption text-medium-emphasis mt-2">
        拆分以后台任务执行，完成后此处弹出逐本结果；也可在任务页查看进度。
      </p>
    </v-card>

    <v-card class="mt-4 pa-4">
      <div class="d-flex align-center mb-2">
        <v-icon class="mr-2">mdi-database-sync-outline</v-icon>
        <span class="text-subtitle-2">数据导出与导入</span>
      </div>
      <p class="text-body-2 text-medium-emphasis">
        导出当前数据库为 zip（含一致性记录），或上传导出包替换整库。PDF 文件需手动拷贝；
        <code>.env</code> 启动配置不随数据库迁移。
      </p>
      <div class="d-flex flex-wrap ga-2">
        <v-btn
          color="primary"
          variant="tonal"
          prepend-icon="mdi-download"
          :loading="exportLoading"
          :disabled="importValidating || importLoading || importRestarting"
          @click="runExport"
        >
          导出数据
        </v-btn>
        <v-btn
          color="warning"
          variant="tonal"
          prepend-icon="mdi-upload"
          :disabled="importValidating || importLoading || importRestarting"
          @click="pickImportFile"
        >
          导入数据
        </v-btn>
        <input
          ref="importFileInput"
          type="file"
          accept=".zip,application/zip"
          class="d-none"
          aria-label="选择导入数据包"
          @change="handleImportFile"
        >
      </div>
      <p v-if="importValidating" class="mt-3 text-body-2">正在校验数据包…</p>
      <v-expand-transition>
        <v-sheet
          v-if="importPreview"
          class="mt-3 pa-3 rounded"
          color="surface-variant"
        >
          <div class="text-body-2">
            导出 schema：{{ importPreview.schema_revision }}，当前 schema：{{ importPreview.current_schema_revision }}
          </div>
          <div class="text-body-2">
            导出时间：{{ formatDateTime(importPreview.exported_at) }} · 数据库文件：{{ importPreview.db_filename }}
          </div>
          <div class="text-caption text-medium-emphasis text-break mb-2">
            SHA-256：{{ importPreview.db_sha256 }}
          </div>
          <v-table density="compact" class="bg-transparent">
            <tbody>
              <tr v-for="(count, table) in importPreview.table_counts" :key="table">
                <td>{{ TABLE_LABELS[table] ?? table }}</td>
                <td class="text-right">{{ count }}</td>
              </tr>
            </tbody>
          </v-table>
          <v-alert
            v-for="(warning, index) in importPreview.path_warnings"
            :key="index"
            type="warning"
            variant="tonal"
            density="comfortable"
            class="mt-2"
          >
            {{ warning }}
          </v-alert>
          <v-btn
            color="error"
            class="mt-3"
            prepend-icon="mdi-database-import-outline"
            :disabled="importLoading || importRestarting"
            @click="importDialog = true"
          >
            确认导入
          </v-btn>
        </v-sheet>
      </v-expand-transition>
      <v-alert
        v-if="importRestarting"
        type="info"
        variant="tonal"
        density="comfortable"
        class="mt-3"
      >
        导入已提交，机器人正在重启。重启完成后请刷新页面，必要时重新登录。
      </v-alert>
    </v-card>

    <ConfirmDialog
      v-model="chapterizeConfirm"
      title="确认执行章节化拆分？"
      text="拆分会把整本合并 PDF 按远程章节页数切分为每章一个 PDF，并删除原合并 PDF；旧整本阅读进度随记录删除，章节进度重新开始。页数校验失败的漫画保持整本原样。是否继续？"
      confirm-text="确认拆分"
      confirm-color="warning"
      :loading="chapterizeLoading"
      @confirm="runChapterize"
    />

    <ConfirmDialog
      v-model="repairDialog"
      title="确认修复资料库？"
      text="将文件已丢失的漫画标记为缺失，并删除无关联的孤儿标签。"
      confirm-text="确认修复"
      confirm-color="warning"
      :loading="repairLoading"
      @confirm="confirmRepair"
    />

    <ConfirmDialog
      v-model="importDialog"
      title="确认导入全部数据？"
      confirm-text="确认导入并重启"
      confirm-color="error"
      :loading="importLoading"
      @confirm="confirmImport"
    >
      <p>此操作将用上传的数据包替换当前全部数据库，并立即重启机器人。</p>
      <p class="mt-2">
        操作不可在线撤销。如需回滚，请手动恢复数据库目录下的
        <code>main.db.pre-import-*.bak</code>。
      </p>
      <p class="mt-2">
        PDF 文件不会随数据包迁移，请确保已拷贝到当前下载目录；<code>.env</code>
        中的启动配置不会迁移。
      </p>
    </ConfirmDialog>

    <v-dialog v-model="chapterizeDialog" max-width="640">
      <v-card>
        <v-card-title class="text-subtitle-1">章节化拆分结果</v-card-title>
        <v-card-text>
          <div
            v-if="chapterizeReport.length === 0"
            class="text-body-2 text-medium-emphasis"
          >
            没有可拆分的整本漫画。
          </div>
          <div
            v-else
            class="d-flex flex-column"
            style="max-height: 380px; overflow-y: auto"
          >
            <div
              v-for="item in chapterizeReport"
              :key="item.manga_id"
              class="d-flex align-center ga-2 py-1"
            >
              <span class="text-body-2">{{ item.title || item.manga_id }}</span>
              <v-chip
                size="x-small"
                variant="tonal"
                :color="item.error ? 'error' : 'success'"
              >
                {{ item.error ? '失败' : `已拆分 ${item.missing_count} 章` }}
              </v-chip>
              <span
                v-if="item.error"
                class="text-caption text-medium-emphasis text-wrap"
              >
                {{ item.error }}
              </span>
            </div>
          </div>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="chapterizeDialog = false">关闭</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<style scoped>
/* 扫描明细较多时在固定区域内滚动，避免把页面无限撑长；用 max-height 让漫画少时不留空白 */
.scan-details-scroll {
  max-height: 320px;
  overflow-y: auto;
}
</style>
