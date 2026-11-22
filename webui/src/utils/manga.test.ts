import { describe, expect, it } from 'vitest'

import type { MangaFile } from '@/types/api'
import { pickCoverFile } from '@/utils/manga'

/** 构造指定状态与章节序号的文件记录。 */
function fileFixture(id: number, chapterIndex: number, status = 'ready'): MangaFile {
  return {
    id,
    display_name: `file-${id}.pdf`,
    file_size_bytes: 1024,
    page_count: 10,
    status,
    chapter_index: chapterIndex,
    chapter_title: null,
    photo_id: null,
  }
}

describe('pickCoverFile', () => {
  it('无 ready 文件时返回 null', () => {
    expect(pickCoverFile([])).toBeNull()
    expect(pickCoverFile([fileFixture(1, 1, 'missing')])).toBeNull()
  })

  it('整本记录 chapter_index=0 优先于正章节', () => {
    const files = [fileFixture(2, 1), fileFixture(1, 0)]
    expect(pickCoverFile(files)?.id).toBe(1)
  })

  it('章节序号相同时按文件 id 升序取第一个', () => {
    const files = [fileFixture(9, 1), fileFixture(3, 1)]
    expect(pickCoverFile(files)?.id).toBe(3)
  })

  it('忽略缺失或损坏的文件，只在 ready 文件中挑选', () => {
    const files = [
      fileFixture(1, 1, 'corrupted'),
      fileFixture(2, 2, 'ready'),
      fileFixture(3, 0, 'missing'),
    ]
    expect(pickCoverFile(files)?.id).toBe(2)
  })
})
