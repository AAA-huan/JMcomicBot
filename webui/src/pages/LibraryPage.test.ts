import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createVuetify } from 'vuetify'

vi.mock('@/api/mangas', () => ({
  listMangas: vi.fn(),
  deleteManga: vi.fn(),
  batchDeleteMangas: vi.fn(),
  blacklistManga: vi.fn(),
  unblacklistManga: vi.fn(),
  batchBlacklistMangas: vi.fn(),
  batchUnblacklistMangas: vi.fn(),
}))
vi.mock('@/api/favorites', () => ({ setFavorite: vi.fn() }))
vi.mock('@/api/folders', () => ({
  listFolders: vi.fn(),
  createFolder: vi.fn(),
  renameFolder: vi.fn(),
  deleteFolder: vi.fn(),
  addFolderMangas: vi.fn(),
  removeFolderMangas: vi.fn(),
}))
vi.mock('@/api/tasks', () => ({
  requestDownloads: vi.fn(),
}))

import {
  batchBlacklistMangas,
  batchUnblacklistMangas,
  blacklistManga,
  listMangas,
  unblacklistManga,
} from '@/api/mangas'
import { setFavorite } from '@/api/favorites'
import {
  addFolderMangas,
  createFolder,
  deleteFolder,
  listFolders,
  removeFolderMangas,
  renameFolder,
} from '@/api/folders'
import { requestDownloads } from '@/api/tasks'
import { ApiError } from '@/api/client'
import LibraryPage from '@/pages/LibraryPage.vue'
import { useToast } from '@/stores/toast'
import type { Folder, Manga, MangaFile } from '@/types/api'

function folderFixture(id: number, name: string, mangaCount: number): Folder {
  return {
    id,
    name,
    sort_order: 0,
    manga_count: mangaCount,
    created_at: '2026-10-01T00:00:00',
    updated_at: '2026-10-02T00:00:00',
  }
}

const toast = useToast()

/** 当前展示中的 toast 文案列表。 */
function toastMessages(): string[] {
  return toast.visible.value.map((item) => item.message)
}

function mangaFixture(id: string, title: string): Manga {
  return {
    id,
    title,
    is_favorite: false,
    is_blacklisted: false,
    author: '作者',
    description: null,
    chapter_count: 3,
    page_count: 60,
    status: 'downloaded',
    downloaded_at: '2026-10-01T00:00:00',
    updated_at: '2026-10-01T00:00:00',
    tags: ['标签'],
    files: [
      {
        id: Number(id),
        display_name: `${title}.pdf`,
        file_size_bytes: 1024,
        page_count: 10,
        status: 'ready',
        chapter_index: 0,
        chapter_title: null,
        photo_id: null,
      },
    ],
  }
}

/** 构造章节化布局的 ready 章节文件：chapter_index 从 1 开始。 */
function chapterFileFixture(id: number, chapterIndex: number): MangaFile {
  return {
    id,
    display_name: `第${chapterIndex}章.pdf`,
    file_size_bytes: 1024,
    page_count: 10,
    status: 'ready',
    chapter_index: chapterIndex,
    chapter_title: null,
    photo_id: null,
  }
}

async function mountPage(initialPath = '/library') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/library', name: 'library', component: LibraryPage },
      {
        path: '/library/:mangaId',
        name: 'manga-detail',
        component: { template: '<div />' },
      },
      { path: '/tasks', name: 'tasks', component: { template: '<div />' } },
    ],
  })
  await router.push(initialPath)
  await router.isReady()
  const wrapper = mount(LibraryPage, {
    global: {
      plugins: [createPinia(), router, createVuetify()],
    },
  })
  await flushPromises()
  return { wrapper, router }
}

describe('LibraryPage', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    toast.clear()
    document.body.innerHTML = ''
  })

  it('渲染分页结果与总数', async () => {
    vi.mocked(listMangas).mockResolvedValue({
      items: [mangaFixture('100', '测试漫画'), mangaFixture('200', '第二本')],
      page: 1,
      page_size: 20,
      total: 2,
      pages: 1,
    })

    const { wrapper } = await mountPage()

    expect(listMangas).toHaveBeenCalledWith(
      expect.objectContaining({
        page: 1,
        page_size: 20,
        sort: 'downloaded_at',
        order: 'desc',
      }),
    )
    expect(wrapper.text()).toContain('测试漫画')
    expect(wrapper.text()).toContain('共 2 条')
    // 行内下载按钮指向整本导出接口（合并 PDF），而不是重新创建下载任务
    expect(
      wrapper.find('a[href="/api/v1/mangas/100/export?format=pdf"]').exists(),
    ).toBe(true)
    expect(
      wrapper.find('a[href="/api/v1/mangas/200/export?format=pdf"]').exists(),
    ).toBe(true)
  })

  it('已收藏未下载漫画显示下载入口并提交下载任务', async () => {
    vi.mocked(listMangas).mockResolvedValue({
      items: [{
        ...mangaFixture('300', '已收藏未下载'),
        status: 'favorited',
        chapter_count: 0,
        page_count: 0,
        files: [],
      }],
      page: 1,
      page_size: 20,
      total: 1,
      pages: 1,
    })
    vi.mocked(requestDownloads).mockResolvedValue({
      items: [], queued_count: 1, duplicate_count: 0, skipped_blacklisted: [], skipped_downloaded: [],
    })

    const { wrapper } = await mountPage('/library?status=favorited')

    expect(listMangas).toHaveBeenCalledWith(
      expect.objectContaining({ status: 'favorited' }),
    )
    expect(wrapper.text()).toContain('已收藏未下载')
    const download = wrapper.find('[aria-label="下载漫画"]')
    expect(download.exists()).toBe(true)
    await download.trigger('click')
    await flushPromises()
    expect(requestDownloads).toHaveBeenCalledWith(['300'])
    expect(toastMessages()).toContain('已提交 1 个，正在加入队列')
    wrapper.unmount()
  })

  it('全选与取消全选仅作用于当前页', async () => {
    vi.mocked(listMangas).mockResolvedValue({
      items: [mangaFixture('100', '测试漫画'), mangaFixture('200', '第二本')],
      page: 1,
      page_size: 20,
      total: 2,
      pages: 1,
    })

    const { wrapper } = await mountPage()
    const selectAll = () =>
      wrapper
        .findAll('button')
        .find((button) => ['全选', '取消全选'].includes(button.text()))!

    expect(selectAll().text()).toBe('全选')
    await selectAll().trigger('click')
    expect(wrapper.text()).toContain('已选 2 条')
    expect(selectAll().text()).toBe('取消全选')

    await selectAll().trigger('click')
    expect(wrapper.text()).not.toContain('已选 2 条')
    expect(selectAll().text()).toBe('全选')
    wrapper.unmount()
  })

  it('加载失败展示中文错误与重试入口', async () => {
    vi.mocked(listMangas).mockRejectedValue(new Error('Failed to fetch'))

    const { wrapper } = await mountPage()

    expect(wrapper.text()).toContain('网络请求失败')
    expect(wrapper.text()).toContain('重试')
  })

  it('空结果显示空状态', async () => {
    vi.mocked(listMangas).mockResolvedValue({
      items: [],
      page: 1,
      page_size: 20,
      total: 0,
      pages: 0,
    })

    const { wrapper } = await mountPage()

    expect(wrapper.text()).toContain('没有找到漫画')
  })

  it('按标签范围搜索时以 tag 参数请求', async () => {
    vi.mocked(listMangas).mockResolvedValue({
      items: [],
      page: 1,
      page_size: 20,
      total: 0,
      pages: 0,
    })

    await mountPage('/library?tag=恋爱&scope=tag')

    expect(listMangas).toHaveBeenCalledWith(
      expect.objectContaining({ tag: '恋爱', search: undefined }),
    )
  })

  it('详情链接保留当前筛选参数', async () => {
    vi.mocked(listMangas).mockResolvedValue({
      items: [mangaFixture('100', '测试漫画')],
      page: 1,
      page_size: 20,
      total: 1,
      pages: 1,
    })

    const { wrapper } = await mountPage('/library?status=downloaded&sort=id&order=asc')
    const detailLink = wrapper.find('a[href*="/library/100"]')

    expect(detailLink.exists()).toBe(true)
    expect(detailLink.attributes('href')).toContain('status=downloaded')
    expect(detailLink.attributes('href')).toContain('sort=id')
  })

  it('收藏成功切换按钮，失败保留原状态，取消后切回收藏', async () => {
    vi.mocked(listMangas).mockResolvedValue({
      items: [mangaFixture('100', '测试漫画')], page: 1, page_size: 20, total: 1, pages: 1,
    })
    vi.mocked(setFavorite).mockRejectedValueOnce(new ApiError(500, 'SAVE_FAILED', '收藏保存失败'))
    const { wrapper } = await mountPage()
    await wrapper.find('[aria-label="收藏"]').trigger('click')
    await flushPromises()
    expect(toastMessages()).toContain('收藏保存失败')
    expect(wrapper.find('[aria-label="收藏"]').exists()).toBe(true)
    vi.mocked(setFavorite).mockResolvedValueOnce({ manga_id: '100', is_favorite: true, changed: true })
    await wrapper.find('[aria-label="收藏"]').trigger('click')
    await flushPromises()
    expect(setFavorite).toHaveBeenLastCalledWith('100', true)
    expect(wrapper.find('[aria-label="取消收藏"]').attributes('aria-pressed')).toBe('true')
    vi.mocked(setFavorite).mockResolvedValueOnce({ manga_id: '100', is_favorite: false, changed: true })
    await wrapper.find('[aria-label="取消收藏"]').trigger('click')
    await flushPromises()
    expect(setFavorite).toHaveBeenLastCalledWith('100', false)
    expect(wrapper.find('[aria-label="收藏"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('恢复收藏筛选并在取消收藏后重新请求当前列表', async () => {
    const manga = { ...mangaFixture('100', '测试漫画'), is_favorite: true }
    vi.mocked(listMangas).mockResolvedValueOnce({ items: [manga], page: 1, page_size: 20, total: 1, pages: 1 })
    vi.mocked(listMangas).mockResolvedValue({ items: [], page: 1, page_size: 20, total: 0, pages: 0 })
    vi.mocked(setFavorite).mockResolvedValue({ manga_id: '100', is_favorite: false, changed: true })
    const { wrapper } = await mountPage('/library?favorite_only=true&sort=id&order=asc')
    expect(listMangas).toHaveBeenCalledWith(expect.objectContaining({ favorite_only: true, sort: 'id', order: 'asc' }))
    await wrapper.find('[aria-label="取消收藏"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('没有找到漫画')
    expect(listMangas).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('旧版组合排序值自动规范化为字段加方向并更新 URL', async () => {
    vi.mocked(listMangas).mockResolvedValue({ items: [], page: 1, page_size: 20, total: 0, pages: 0 })

    const { wrapper, router } = await mountPage('/library?sort=downloaded_at_desc&page=2')
    await vi.waitFor(() => expect(listMangas).toHaveBeenCalledTimes(1))

    expect(listMangas).toHaveBeenCalledWith(
      expect.objectContaining({ sort: 'downloaded_at', order: 'desc', page: 2 }),
    )
    // 旧值不向后端透传，URL 被改写为新格式
    expect(router.currentRoute.value.query).toMatchObject({ sort: 'downloaded_at', order: 'desc', page: '2' })
    wrapper.unmount()
  })

  it('已下载未收藏伪状态直接透传给后端', async () => {
    vi.mocked(listMangas).mockResolvedValue({ items: [], page: 1, page_size: 20, total: 0, pages: 0 })

    const { wrapper, router } = await mountPage('/library?status=downloaded_unfavorited')

    expect(listMangas).toHaveBeenCalledWith(
      expect.objectContaining({ status: 'downloaded_unfavorited', favorite_only: undefined }),
    )
    // 正常组合下 URL 保持不变，伪状态可收藏页签之外的分组自由组合
    expect(router.currentRoute.value.query.status).toBe('downloaded_unfavorited')
    wrapper.unmount()
  })

  it('收藏分组下的互斥伪状态链接回落全部状态并改写 URL', async () => {
    vi.mocked(listMangas).mockResolvedValue({ items: [], page: 1, page_size: 20, total: 0, pages: 0 })

    const { wrapper, router } = await mountPage(
      '/library?collection=favorites&status=downloaded_unfavorited',
    )
    await vi.waitFor(() => expect(listMangas).toHaveBeenCalledTimes(1))

    // 互斥组合不向后端透传：状态清空、保留收藏筛选，URL 移除 status
    expect(listMangas).toHaveBeenCalledWith(
      expect.objectContaining({ favorite_only: true, status: undefined }),
    )
    expect(router.currentRoute.value.query.status).toBeUndefined()
    wrapper.unmount()
  })

  it('切换收藏、历史和本地时更新请求并重置分页排序', async () => {
    vi.mocked(listMangas).mockResolvedValue({ items: [], page: 1, page_size: 20, total: 0, pages: 0 })
    const { wrapper, router } = await mountPage('/library?page=3&sort=id&order=desc')
    const tab = (text: string) => wrapper.findAll('[role="tab"]').find((item) => item.text().includes(text))!
    expect(wrapper.text()).toContain('封面预览')
    expect(wrapper.text()).not.toContain('仅看收藏')
    await tab('收藏').trigger('click')
    await vi.waitFor(() => expect(listMangas).toHaveBeenLastCalledWith(expect.objectContaining({ favorite_only: true, page: 1 })))
    await tab('历史').trigger('click')
    await vi.waitFor(() => expect(listMangas).toHaveBeenLastCalledWith(expect.objectContaining({ history_only: true, favorite_only: undefined, sort: 'read_at', order: 'desc', page: 1 })))
    expect(router.currentRoute.value.query.collection).toBe('history')
    await tab('本地').trigger('click')
    await vi.waitFor(() => expect(listMangas).toHaveBeenLastCalledWith(expect.objectContaining({ history_only: undefined, favorite_only: undefined, sort: 'downloaded_at', order: 'desc' })))
    wrapper.unmount()
  })

  it('黑名单筛选从 URL 恢复并通过 blacklist_only 查询', async () => {
    vi.mocked(listMangas).mockResolvedValue({ items: [], page: 1, page_size: 20, total: 0, pages: 0 })

    const { wrapper } = await mountPage('/library?collection=blacklist_only')

    expect(listMangas).toHaveBeenCalledWith(
      expect.objectContaining({ blacklist_only: true, favorite_only: undefined, history_only: undefined }),
    )
    expect(wrapper.text()).toContain('黑名单')
    wrapper.unmount()
  })

  it('已拉黑状态优先展示并切换为解除拉黑操作', async () => {
    const manga = { ...mangaFixture('100', '测试漫画'), is_blacklisted: true }
    vi.mocked(listMangas).mockResolvedValue({ items: [manga], page: 1, page_size: 20, total: 1, pages: 1 })

    const { wrapper } = await mountPage()

    expect(wrapper.text()).toContain('已拉黑')
    expect(wrapper.find('[aria-label="解除拉黑"]').attributes('aria-pressed')).toBe('true')
    expect(wrapper.find('[aria-label="加入黑名单"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('单个拉黑经确认后调用 API 并刷新列表', async () => {
    vi.mocked(listMangas).mockResolvedValue({
      items: [mangaFixture('100', '测试漫画')], page: 1, page_size: 20, total: 1, pages: 1,
    })
    vi.mocked(blacklistManga).mockResolvedValue({
      manga_id: '100', changed: true, status: 'blacklisted', task_id: 'task', deleted: false, delete_error_code: null,
    })
    const { wrapper } = await mountPage()

    await wrapper.find('[aria-label="加入黑名单"]').trigger('click')
    await flushPromises()
    const confirm = Array.from(document.querySelectorAll('button'))
      .find((button) => button.textContent?.trim() === '确认拉黑')
    expect(confirm).toBeTruthy()
    confirm!.click()
    await flushPromises()

    expect(blacklistManga).toHaveBeenCalledWith('100')
    expect(listMangas).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('批量拉黑选中项，批量解除仅提交已拉黑项', async () => {
    const normal = mangaFixture('100', '正常漫画')
    const blocked = { ...mangaFixture('200', '已拉黑漫画'), is_blacklisted: true }
    vi.mocked(listMangas).mockResolvedValue({
      items: [normal, blocked], page: 1, page_size: 20, total: 2, pages: 1,
    })
    vi.mocked(batchBlacklistMangas).mockResolvedValue({
      items: [], changed_count: 2, unchanged_count: 0,
    })
    vi.mocked(batchUnblacklistMangas).mockResolvedValue({
      items: [], changed_count: 1, unchanged_count: 0,
    })
    const { wrapper } = await mountPage()

    await wrapper.find('[aria-label="选择 正常漫画"]').setValue(true)
    await wrapper.find('[aria-label="选择 已拉黑漫画"]').setValue(true)
    await flushPromises()

    const batchBlacklist = wrapper.findAll('button').find((button) => button.text() === '批量拉黑')
    expect(batchBlacklist).toBeTruthy()
    await batchBlacklist!.trigger('click')
    await flushPromises()
    const confirmBatch = Array.from(document.querySelectorAll('button'))
      .find((button) => button.textContent?.trim() === '确认批量拉黑')
    expect(confirmBatch).toBeTruthy()
    confirmBatch!.click()
    await flushPromises()
    expect(batchBlacklistMangas).toHaveBeenCalledWith(['100', '200'])

    await wrapper.find('[aria-label="选择 正常漫画"]').setValue(true)
    await wrapper.find('[aria-label="选择 已拉黑漫画"]').setValue(true)
    await flushPromises()
    const batchUnblacklist = wrapper.findAll('button').find((button) => button.text() === '批量解除')
    expect(batchUnblacklist?.attributes('disabled')).toBeUndefined()
    await batchUnblacklist!.trigger('click')
    await flushPromises()
    const confirmUnblacklist = Array.from(document.querySelectorAll('button'))
      .find((button) => button.textContent?.trim() === '确认批量解除')
    expect(confirmUnblacklist).toBeTruthy()
    confirmUnblacklist!.click()
    await flushPromises()
    expect(batchUnblacklistMangas).toHaveBeenCalledWith(['200'])
    wrapper.unmount()
  })

  it('单个解除拉黑经确认后调用 API', async () => {
    const manga = { ...mangaFixture('100', '测试漫画'), is_blacklisted: true }
    vi.mocked(listMangas).mockResolvedValue({
      items: [manga], page: 1, page_size: 20, total: 1, pages: 1,
    })
    vi.mocked(unblacklistManga).mockResolvedValue({
      manga_id: '100', changed: true, status: 'unblacklisted', task_id: 'task', deleted: false, delete_error_code: null,
    })
    const { wrapper } = await mountPage()

    await wrapper.find('[aria-label="解除拉黑"]').trigger('click')
    await flushPromises()
    const confirm = Array.from(document.querySelectorAll('button'))
      .find((button) => button.textContent?.trim() === '确认解除')
    expect(confirm).toBeTruthy()
    confirm!.click()
    await flushPromises()

    expect(unblacklistManga).toHaveBeenCalledWith('100')
    wrapper.unmount()
  })

  it('文件夹页签显示卡片网格，点击卡片进入 folder_id 筛选列表并可移出', async () => {
    vi.mocked(listFolders).mockResolvedValue([folderFixture(7, '追更', 1)])
    vi.mocked(listMangas).mockResolvedValue({
      items: [mangaFixture('100', '测试漫画')],
      page: 1,
      page_size: 20,
      total: 1,
      pages: 1,
    })
    vi.mocked(removeFolderMangas).mockResolvedValue({ folder_id: 7, removed_count: 1 })

    const { wrapper, router } = await mountPage('/library?collection=folder')
    // 网格视图不请求漫画列表
    expect(listMangas).not.toHaveBeenCalled()
    expect(listFolders).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('追更')
    expect(wrapper.text()).toContain('共 1 本')

    const link = wrapper
      .findAll('button')
      .find((item) => item.attributes('aria-label') === '打开文件夹 追更')
    expect(link).toBeTruthy()
    await link!.trigger('click')
    await vi.waitFor(() =>
      expect(router.currentRoute.value.query.folder_id).toBe('7'),
    )
    expect(listMangas).toHaveBeenCalledWith(
      expect.objectContaining({ folder_id: 7 }),
    )
    expect(wrapper.text()).toContain('文件夹「追更」')

    await wrapper.find('[aria-label="选择 测试漫画"]').setValue(true)
    const removeButton = wrapper
      .findAll('button')
      .find((button) => button.text() === '移出文件夹')
    expect(removeButton).toBeTruthy()
    await removeButton!.trigger('click')
    await flushPromises()
    expect(removeFolderMangas).toHaveBeenCalledWith(7, ['100'])
    expect(toastMessages()).toContain('已移出 1 个漫画')
    wrapper.unmount()
  })

  it('文件夹网格支持新建与重命名', async () => {
    vi.mocked(listFolders).mockResolvedValue([folderFixture(7, '追更', 1)])
    vi.mocked(createFolder).mockResolvedValue(folderFixture(8, '新分组', 0))
    vi.mocked(renameFolder).mockResolvedValue({ ...folderFixture(7, '改名后', 1) })

    const { wrapper } = await mountPage('/library?collection=folder')

    const createButton = wrapper
      .findAll('button')
      .find((button) => button.text() === '新建文件夹')
    await createButton!.trigger('click')
    await flushPromises()

    const input = document.querySelector('.v-dialog input') as HTMLInputElement
    expect(input).toBeTruthy()
    input.value = '新分组'
    input.dispatchEvent(new Event('input'))
    await flushPromises()
    const save = Array.from(
      document.querySelectorAll<HTMLButtonElement>('.v-dialog button'),
    ).find((button) => button.textContent?.trim() === '保存')
    expect(save).toBeTruthy()
    save!.click()
    await flushPromises()
    expect(createFolder).toHaveBeenCalledWith('新分组')
    expect(toastMessages()).toContain('已新建文件夹「新分组」')

    await wrapper
      .findAll('button')
      .find((button) => button.attributes('aria-label') === '重命名文件夹')!
      .trigger('click')
    await flushPromises()
    const renameInput = document.querySelector('.v-dialog input') as HTMLInputElement
    expect(renameInput.value).toBe('追更')
    renameInput.value = '改名后'
    renameInput.dispatchEvent(new Event('input'))
    await flushPromises()
    const renameSave = Array.from(
      document.querySelectorAll<HTMLButtonElement>('.v-dialog button'),
    ).find((button) => button.textContent?.trim() === '保存')
    renameSave!.click()
    await flushPromises()
    expect(renameFolder).toHaveBeenCalledWith(7, '改名后')
    expect(toastMessages()).toContain('已重命名为「改名后」')
    wrapper.unmount()
  })

  it('删除文件夹经确认，只解除分组不删除漫画', async () => {
    vi.mocked(listFolders).mockResolvedValue([folderFixture(7, '追更', 1)])
    vi.mocked(deleteFolder).mockResolvedValue({ folder_id: 7, deleted: true })

    const { wrapper } = await mountPage('/library?collection=folder')

    const deleteButton = wrapper
      .findAll('button')
      .find((button) => button.attributes('aria-label') === '删除文件夹')
    await deleteButton!.trigger('click')
    await flushPromises()
    const confirm = Array.from(document.querySelectorAll('button')).find(
      (button) => button.textContent?.trim() === '确认删除',
    )
    expect(confirm).toBeTruthy()
    confirm!.click()
    await flushPromises()

    expect(deleteFolder).toHaveBeenCalledWith(7)
    expect(toastMessages()).toContain('已删除文件夹「追更」，漫画未删除')
    wrapper.unmount()
  })

  it('批量加入文件夹弹窗提交所选文件夹', async () => {
    vi.mocked(listMangas).mockResolvedValue({
      items: [mangaFixture('100', '测试漫画')],
      page: 1,
      page_size: 20,
      total: 1,
      pages: 1,
    })
    vi.mocked(listFolders).mockResolvedValue([folderFixture(7, '追更', 1)])
    vi.mocked(addFolderMangas).mockResolvedValue({
      folder_id: 7,
      added: ['100'],
      unchanged_count: 0,
    })

    const { wrapper } = await mountPage()

    await wrapper.find('[aria-label="选择 测试漫画"]').setValue(true)
    const addButton = wrapper
      .findAll('button')
      .find((button) => button.text() === '加入文件夹')
    await addButton!.trigger('click')
    await flushPromises()
    expect(listFolders).toHaveBeenCalled()

    // 弹窗中勾选「追更」
    await vi.waitFor(() =>
      expect(document.querySelector('.v-dialog input[type="checkbox"]')).toBeTruthy(),
    )
    ;(document.querySelector('.v-dialog input[type="checkbox"]') as HTMLInputElement).click()
    await flushPromises()

    const confirm = Array.from(
      document.querySelectorAll<HTMLButtonElement>('.v-dialog button'),
    ).find((button) => button.textContent?.trim() === '确认加入')
    expect(confirm).toBeTruthy()
    confirm!.click()
    await flushPromises()
    expect(addFolderMangas).toHaveBeenCalledWith(7, ['100'])
    expect(toastMessages()).toContain('已将 1 个漫画加入文件夹')
    wrapper.unmount()
  })

  it('默认渲染列表视图且 URL 不携带 view 参数', async () => {
    vi.mocked(listMangas).mockResolvedValue({
      items: [mangaFixture('100', '测试漫画')],
      page: 1,
      page_size: 20,
      total: 1,
      pages: 1,
    })

    const { wrapper, router } = await mountPage()

    expect(wrapper.find('.library-grid').exists()).toBe(false)
    expect(wrapper.find('a[href*="/library/100"]').exists()).toBe(true)
    expect(router.currentRoute.value.query.view).toBeUndefined()
    wrapper.unmount()
  })

  it('点击网格开关渲染网格卡片并把 view=grid 写入地址', async () => {
    vi.mocked(listMangas).mockResolvedValue({
      items: [mangaFixture('100', '测试漫画'), mangaFixture('200', '第二本')],
      page: 1,
      page_size: 20,
      total: 2,
      pages: 1,
    })

    const { wrapper, router } = await mountPage()

    await wrapper.find('[aria-label="网格视图"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('.library-grid').exists()).toBe(true)
    expect(wrapper.findAll('.library-grid-card')).toHaveLength(2)
    expect(wrapper.find('table').exists()).toBe(false)
    // 地址更新比 flushPromises 晚一个宏任务（既有页签切换同样如此），用 waitFor 等待
    await vi.waitFor(() => expect(router.currentRoute.value.query.view).toBe('grid'))
    // 仅 view 变化不重新加载列表
    expect(listMangas).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('刷新后从 view=grid 恢复网格视图', async () => {
    vi.mocked(listMangas).mockResolvedValue({
      items: [mangaFixture('100', '测试漫画')],
      page: 1,
      page_size: 20,
      total: 1,
      pages: 1,
    })

    const { wrapper, router } = await mountPage('/library?view=grid&tag=网格')

    expect(wrapper.find('.library-grid').exists()).toBe(true)
    expect(wrapper.findAll('.library-grid-card')).toHaveLength(1)
    expect(router.currentRoute.value.query.view).toBe('grid')
    wrapper.unmount()
  })

  it('网格卡片展示标题、meta 与徽标（缺章/整本/未下载）', async () => {
    const missingManga: Manga = {
      ...mangaFixture('100', '缺章漫画'),
      chapter_count: 5,
      ready_chapter_count: 3,
      chapters_read: 1,
      files: [
        chapterFileFixture(101, 1),
        chapterFileFixture(102, 2),
        chapterFileFixture(103, 3),
      ],
    }
    // mangaFixture 自带 chapter_index=0 的整本 ready 文件
    const wholeManga: Manga = {
      ...mangaFixture('200', '整本漫画'),
      ready_chapter_count: 1,
      chapters_read: 1,
    }
    const favoritedManga: Manga = {
      ...mangaFixture('300', '收藏漫画'),
      status: 'favorited',
      chapter_count: 8,
      page_count: 0,
      files: [],
      ready_chapter_count: 0,
      chapters_read: 0,
    }
    vi.mocked(listMangas).mockResolvedValue({
      items: [missingManga, wholeManga, favoritedManga],
      page: 1,
      page_size: 20,
      total: 3,
      pages: 1,
    })

    const { wrapper } = await mountPage('/library?view=grid&search=徽标')
    const cards = wrapper.findAll('.library-grid-card')

    expect(cards).toHaveLength(3)
    // 缺章漫画：meta 显示作者与章数，徽标为缺章数与已读进度，封面右上角有缺章角标
    expect(cards[0].text()).toContain('缺章漫画')
    expect(cards[0].text()).toContain('作者 · 5 章')
    expect(cards[0].text()).toContain('缺 2 章')
    expect(cards[0].text()).toContain('已读 1/3 章')
    expect(cards[0].text()).toContain('缺章')
    expect(cards[0].find('img').exists()).toBe(true)
    // 整本漫画：整本徽标 + 已读进度
    expect(cards[1].text()).toContain('整本')
    expect(cards[1].text()).toContain('已读 1/1 章')
    expect(cards[1].text()).toContain('作者 · 3 章')
    // 收藏未下载：未下载徽标与 meta，封面渲染占位块
    expect(cards[2].text()).toContain('未下载 · 0/8 章')
    expect(cards[2].text()).toContain('未下载')
    expect(cards[2].find('img').exists()).toBe(false)
    expect(cards[2].find('.library-grid-card__cover-placeholder').exists()).toBe(true)
    wrapper.unmount()
  })

  it('点击网格卡片携带当前筛选参数进入详情', async () => {
    vi.mocked(listMangas).mockResolvedValue({
      items: [mangaFixture('100', '测试漫画')],
      page: 1,
      page_size: 20,
      total: 1,
      pages: 1,
    })

    const { wrapper, router } = await mountPage('/library?view=grid&status=downloaded')

    await wrapper.findAll('.library-grid-card')[0].trigger('click')
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('manga-detail'))

    expect(router.currentRoute.value.params.mangaId).toBe('100')
    expect(router.currentRoute.value.query).toMatchObject({
      view: 'grid',
      status: 'downloaded',
    })
    wrapper.unmount()
  })

  it('网格勾选框更新选中且不触发卡片跳转', async () => {
    vi.mocked(listMangas).mockResolvedValue({
      items: [mangaFixture('100', '测试漫画')],
      page: 1,
      page_size: 20,
      total: 1,
      pages: 1,
    })

    const { wrapper, router } = await mountPage('/library?view=grid&search=勾选')

    await wrapper.find('[aria-label="选择 测试漫画"]').setValue(true)
    await flushPromises()
    expect(wrapper.text()).toContain('已选 1 条')
    expect(router.currentRoute.value.name).toBe('library')

    // 点击勾选框本体不触发卡片导航
    await wrapper.find('[aria-label="选择 测试漫画"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.name).toBe('library')
    wrapper.unmount()
  })

  it('切换视图保留筛选与已勾选项', async () => {
    vi.mocked(listMangas).mockResolvedValue({
      items: [mangaFixture('100', '测试漫画'), mangaFixture('200', '第二本')],
      page: 1,
      page_size: 20,
      total: 2,
      pages: 1,
    })

    const { wrapper, router } = await mountPage('/library?sort=id&order=asc')
    await wrapper.find('[aria-label="选择 测试漫画"]').setValue(true)
    expect(wrapper.text()).toContain('已选 1 条')

    await wrapper.find('[aria-label="网格视图"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('.library-grid').exists()).toBe(true)
    await vi.waitFor(() => expect(router.currentRoute.value.query.view).toBe('grid'))
    expect(router.currentRoute.value.query.sort).toBe('id')
    expect(wrapper.text()).toContain('已选 1 条')
    expect(
      (wrapper.find('[aria-label="选择 测试漫画"]').element as HTMLInputElement).checked,
    ).toBe(true)
    expect(listMangas).toHaveBeenCalledTimes(1)

    await wrapper.find('[aria-label="列表视图"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('.library-grid').exists()).toBe(false)
    await vi.waitFor(() => expect(router.currentRoute.value.query.view).toBeUndefined())
    expect(wrapper.text()).toContain('已选 1 条')
    wrapper.unmount()
  })

  it('网格封面懒加载且加载失败后渲染占位块', async () => {
    vi.mocked(listMangas).mockResolvedValue({
      items: [mangaFixture('100', '测试漫画')],
      page: 1,
      page_size: 20,
      total: 1,
      pages: 1,
    })

    const { wrapper } = await mountPage('/library?view=grid&search=封面')
    const img = wrapper.find('.library-grid-card__cover img')

    expect(img.exists()).toBe(true)
    expect(img.attributes('loading')).toBe('lazy')
    expect(img.attributes('decoding')).toBe('async')
    expect(img.attributes('src')).toBe('/api/v1/files/100/cover')

    // 封面 404 后整块替换为占位，不再重试
    await img.trigger('error')
    await flushPromises()
    expect(wrapper.find('.library-grid-card__cover img').exists()).toBe(false)
    expect(wrapper.find('.library-grid-card__cover-placeholder').exists()).toBe(true)
    wrapper.unmount()
  })
})
