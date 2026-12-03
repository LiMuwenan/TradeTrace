/**
 * 「筛选 ≠ 预警」的句式只写这一份。
 *
 * `/screen` 与 `/ma` 都要在页面里固定展示这句（PRD FR-07），两处各写一遍的话，
 * 改口径时必有一边忘了改；所以句式放这里，页面只选是哪一页。
 *
 * 为何没做成「只替换主语」：`/ma` 是状态读数、不产生预警（05 号票备注），
 * 照搬「只做当日条件过滤」会把页面说成一次筛选，并暗示它会推送。
 * 所以谓词也按页给——筛选「只做当日条件过滤」，均线位置「是当日读数」，
 * 后半句（不推送、由「全部自选」规则跟踪并推送）完全共用。
 */
const NOTES = {
  screening: { subject: '筛选', predicate: '只做当日条件过滤' },
  ma: { subject: '均线位置', predicate: '是当日读数' },
}

export const SCOPE_PAGE_SCREEN = 'screening'
export const SCOPE_PAGE_MA = 'ma'

export function scopeNote(page = SCOPE_PAGE_SCREEN) {
  const { subject, predicate } = NOTES[page] ?? NOTES.screening
  return `${subject}${predicate}，不推送、不保存历史；加入自选后，由「全部自选」规则持续跟踪并在触发时推送预警。`
}
