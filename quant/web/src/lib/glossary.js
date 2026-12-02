import { ref } from 'vue'
import { fetchGlossary } from '../api/client'

/**
 * 术语表的会话级缓存：说明面板里的「量比」「后复权价」都要链到 `/glossary` 锚点，
 * 各页各取一份不仅多打请求，还会让同一术语在不同页面的链接对不上。
 *
 * 取不到时保留上一次成功的结果；一次都没成功就按纯文本渲染（`GlossaryText` 支持空词表），
 * 说明本身仍然可读，不阻断页面。
 */
export const glossaryTerms = ref([])

let pending = null

export async function loadGlossaryTerms() {
  if (pending) return pending
  if (glossaryTerms.value.length) return glossaryTerms.value

  pending = (async () => {
    try {
      const data = await fetchGlossary()
      glossaryTerms.value = data.items ?? []
    } catch {
      // 术语只影响链接，静默降级
    } finally {
      pending = null
    }
    return glossaryTerms.value
  })()
  return pending
}
