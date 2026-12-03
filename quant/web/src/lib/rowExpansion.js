import { ref } from 'vue'

/**
 * 结果行展开态：按代码记，展开 A 再展开 B 时 A 保持展开（互不影响）。
 *
 * 只做显隐，不发请求——明细随列表一起下发；切方案或重新筛选时由页面调 `reset()`。
 * `/screen` 与 `/ma` 两张表结构不同但展开行为一样，抽在这里免得各写一份。
 */
export function useRowExpansion() {
  const expandedCodes = ref([])

  const isOpen = (code) => expandedCodes.value.includes(code)

  function toggle(code) {
    expandedCodes.value = isOpen(code)
      ? expandedCodes.value.filter((item) => item !== code)
      : [...expandedCodes.value, code]
  }

  function reset() {
    expandedCodes.value = []
  }

  return { expandedCodes, isOpen, toggle, reset }
}
