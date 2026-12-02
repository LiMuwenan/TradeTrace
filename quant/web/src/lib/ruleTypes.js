import { computed, ref } from 'vue'
import { fetchRuleTypes } from '../api/client'

/**
 * 规则类型说明的会话级共享缓存。
 *
 * 规则页、预警列表、预警详情都要显示类型标签；各页各取一份不仅多打请求，
 * 还会让同一类型在不同页面出现两套文案。这里只取一次，失败时保留上一次成功的结果。
 */
export const ruleTypes = ref([])
export const ruleTypesLoading = ref(false)
export const ruleTypesError = ref('')

let pending = null

export async function loadRuleTypes(force = false) {
  if (pending) return pending
  if (ruleTypes.value.length && !force) return ruleTypes.value

  ruleTypesLoading.value = true
  ruleTypesError.value = ''
  pending = (async () => {
    try {
      const data = await fetchRuleTypes()
      ruleTypes.value = data.items ?? []
      return ruleTypes.value
    } catch (err) {
      ruleTypesError.value = err.message || '说明加载失败'
      return ruleTypes.value
    } finally {
      ruleTypesLoading.value = false
      pending = null
    }
  })()
  return pending
}

export const ruleTypeByType = computed(() =>
  Object.fromEntries(ruleTypes.value.map((item) => [item.type, item]))
)

/** 标签只认接口；拿不到说明时退回类型原始值，不留空白也不编造中文名。 */
export function ruleTypeLabel(type) {
  return ruleTypeByType.value[type]?.label || type || '—'
}

/**
 * 某条规则的实际参数取值，按接口 `params` 的顺序与单位拼成一行。
 * 没有值的参数（如无阈值类型的 threshold）不出现，不显示「—」占位。
 */
export function ruleParamLines(rule) {
  const meta = ruleTypeByType.value[rule?.type]
  return (meta?.params ?? [])
    .map((param) => {
      const value = rule[param.name]
      if (value === null || value === undefined) return ''
      const shown = param.unit === '%' ? `${value}%` : `${value} ${param.unit}`
      return `${param.label} ${shown}`
    })
    .filter(Boolean)
}
