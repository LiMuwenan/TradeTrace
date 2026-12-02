<script setup>
import { computed } from 'vue'

/**
 * 把说明文本里出现的术语渲染成链到术语表锚点的链接。
 *
 * 词表由调用方从 `/api/v1/glossary` 取，不在前端写死锚点：术语改了中文名或新增条目，
 * 这里不用跟着改；拿不到词表时整段按纯文本渲染，说明仍然可读。
 */
const props = defineProps({
  text: { type: String, default: '' },
  terms: { type: Array, default: () => [] },
})

const pieces = computed(() => {
  if (!props.text) return []
  const terms = props.terms
    .filter((item) => item && item.term && item.anchor)
    .sort((left, right) => right.term.length - left.term.length)
  const output = []
  let rest = props.text
  while (rest) {
    let hit = null
    for (const term of terms) {
      const index = rest.indexOf(term.term)
      if (index === -1) continue
      // 同一位置命中多个词时取更长的那个，避免短词把长词切碎
      if (!hit || index < hit.index || (index === hit.index && term.term.length > hit.term.length)) {
        hit = { index, term }
      }
    }
    if (!hit) {
      output.push({ text: rest })
      break
    }
    if (hit.index > 0) output.push({ text: rest.slice(0, hit.index) })
    output.push({ text: hit.term.term, anchor: hit.term.anchor })
    rest = rest.slice(hit.index + hit.term.term.length)
  }
  return output
})
</script>

<template>
  <template v-for="(piece, index) in pieces" :key="index">
    <router-link
      v-if="piece.anchor"
      :to="`/glossary#${piece.anchor}`"
      class="underline decoration-dotted underline-offset-2 hover:text-foreground"
    >{{ piece.text }}</router-link>
    <span v-else>{{ piece.text }}</span>
  </template>
</template>
