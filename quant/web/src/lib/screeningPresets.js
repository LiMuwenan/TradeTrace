import { computed, ref } from 'vue'
import { fetchScreenings } from '../api/client'

/**
 * 筛选方案元数据的会话级共享缓存。
 *
 * 与 `lib/ruleTypes.js` 同一做法：只取一次 `/screenings`，失败时保留上一次成功的结果。
 * `/screen` 与 `/ma` 都要读同一份方案说明（均线到线那套尤其不能各写一份），
 * 所以缓存放模块级而不是页面里。
 *
 * 降级口径：请求失败只记 `presetsError`，不清空已拿到的方案——参数控件与筛选按钮
 * 依赖的是这份元数据，清空会让「说明加载失败」变成「整页不能用」。
 */
export const screeningPresets = ref([])
export const presetsLoading = ref(false)
export const presetsError = ref('')

let pending = null

export async function loadScreeningPresets(force = false) {
  if (pending) return pending
  if (screeningPresets.value.length && !force) return true

  presetsLoading.value = true
  presetsError.value = ''
  pending = (async () => {
    try {
      const data = await fetchScreenings()
      const items = data.items ?? []
      if (!items.length) throw new Error('筛选方案为空')
      screeningPresets.value = items
      return true
    } catch (err) {
      presetsError.value = err.message || '说明加载失败'
      return false
    } finally {
      presetsLoading.value = false
      pending = null
    }
  })()
  return pending
}

export const presetsById = computed(() =>
  Object.fromEntries(screeningPresets.value.map((item) => [item.id, item]))
)

/**
 * 说明面板要的三件东西：方案本身、加载中、失败。
 *
 * `/screen` 与 `/ma` 都用它，两页的降级口径才不会分叉：
 * 只在「确实还没有可渲染的说明」时报失败/加载中，拿到过一次后刷新失败保留旧内容。
 * `presetId` 可以是 ref，也可以直接给字符串。
 */
export function presetExplainState(presetId) {
  const current = computed(() => {
    const id = typeof presetId === 'string' ? presetId : presetId.value
    return presetsById.value[id] || null
  })
  const failed = computed(() => Boolean(presetsError.value) && !current.value?.explain)
  const loading = computed(() => presetsLoading.value && !current.value)

  return { preset: current, failed, loading }
}
