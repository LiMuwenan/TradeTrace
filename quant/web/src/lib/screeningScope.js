/**
 * 「筛选 ≠ 预警」的句式只写这一份。
 *
 * `/screen` 与 `/ma` 都要在页面里固定展示这句（PRD FR-07），两处各写一遍的话，
 * 改口径时必有一边忘了改；所以句式放常量里，页面只决定主语用哪个词。
 * `/ma` 接页时在这里补主语常量（05 号票），句式不必再改。
 */
export const SCOPE_SUBJECT_SCREEN = '筛选'

export function scopeNote(subject) {
  return `${subject}只做当日条件过滤，不推送、不保存历史；加入自选后，由「全部自选」规则持续跟踪并在触发时推送预警。`
}
