import { TEMPLATE_THS_STATEMENT } from '../types'
import type { Db } from './types'

/**
 * 把历史模板标识归一到 ADR 0021 的口径（`来源_版式_版本`）。
 *
 * 旧的两个值指向的是**同一种版式**：`ths_zheshang_v1` 是读到表头时的标识，
 * `ths_generic_v1` 是同一张对账单没读到表头时的退化解析。版式既然按来源划分，
 * 两者就都该记成 `ths_statement_v1`，所以这不需要按券商猜——猜不出，也没必要猜。
 *
 * 幂等：只改认得出的两个旧值，改过的行不再命中。
 * 坏 JSON 与陌生值一律原样留着：溯源字段读不懂时，保留原文比替它编一个更诚实。
 *
 * 只动 `source_ref`，不碰 `updated_at`——这是显示口径的归一，不是用户改了这笔流水；
 * 跟着改时间戳会让整库看起来刚被编辑过，同步端也会当成一次真实变更推来推去。
 *
 * @returns 实际改动的行数（0 表示库里已无旧值）
 */

const LEGACY_TEMPLATE_IDS = new Set(['ths_zheshang_v1', 'ths_generic_v1'])

export async function migrateTemplateIds(db: Db): Promise<number> {
  const rows = await db.getAllAsync<{ id: string; source_ref: string }>(
    'SELECT id, source_ref FROM transactions WHERE source_ref IS NOT NULL',
  )

  const changed: { id: string; ref: string }[] = []
  for (const row of rows) {
    let parsed: unknown
    try {
      parsed = JSON.parse(row.source_ref)
    } catch {
      continue
    }
    if (typeof parsed !== 'object' || parsed === null) continue

    const record = parsed as Record<string, unknown>
    const templateId = record.templateId
    if (typeof templateId !== 'string' || !LEGACY_TEMPLATE_IDS.has(templateId)) continue

    changed.push({
      id: row.id,
      ref: JSON.stringify({ ...record, templateId: TEMPLATE_THS_STATEMENT }),
    })
  }
  if (changed.length === 0) return 0

  await db.withTransactionAsync(async () => {
    for (const item of changed) {
      await db.runAsync('UPDATE transactions SET source_ref = ? WHERE id = ?', [item.ref, item.id])
    }
  })
  return changed.length
}
