<script setup>
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { RefreshCw } from 'lucide-vue-next'
import { fetchGlossary } from '../api/client'
import { cn } from '../lib/utils'
import AppShell from './AppShell.vue'
import Button from './ui/Button.vue'
import Card from './ui/Card.vue'
import CardContent from './ui/CardContent.vue'

/**
 * 术语表页（01 号票）：规则、筛选、均线说明里的词最终都链到这里的锚点。
 *
 * 分组与顺序都来自接口（`groups` + 条目顺序），前端不写死组名与归属；
 * 页面只做两件额外的事：按 hash 定位高亮、锚点不存在时回到顶部并提示。
 */
const route = useRoute()
const router = useRouter()

const items = ref([])
const groups = ref([])
const loading = ref(false)
const error = ref('')
// 当前定位到的锚点；只用于高亮，不改变任何数据
const activeAnchor = ref('')
// 锚点不存在时记住原始 hash，用于给出一句可读的提示
const missingAnchor = ref('')

const anchorByTerm = computed(() =>
  Object.fromEntries(items.value.map((item) => [item.term, item.anchor]))
)
// 以接口给的组顺序分区；接口没给 groups 时退回条目首次出现顺序，仍不在前端写死组名
const sections = computed(() => {
  const order = groups.value.length ? groups.value : [...new Set(items.value.map((item) => item.group))]
  return order
    .map((label) => ({ label, items: items.value.filter((item) => item.group === label) }))
    .filter((section) => section.items.length > 0)
})

async function load() {
  loading.value = true
  error.value = ''
  try {
    const data = await fetchGlossary()
    items.value = data.items ?? []
    groups.value = data.groups ?? []
    await focusHash('auto')
  } catch (err) {
    error.value = err.message || '术语表加载失败'
  } finally {
    loading.value = false
  }
}

/** 滚到某个锚点并高亮；找不到就回顶部并提示，不白屏也不抛错。 */
function scrollToAnchor(anchor, behavior = 'smooth') {
  const element = anchor ? document.getElementById(anchor) : null
  if (!element) {
    activeAnchor.value = ''
    if (anchor) {
      missingAnchor.value = anchor
      window.scrollTo({ top: 0, behavior })
    }
    return
  }
  missingAnchor.value = ''
  activeAnchor.value = anchor
  element.scrollIntoView({ behavior, block: 'start' })
}

function hashOfRoute() {
  return decodeURIComponent(route.hash.replace(/^#/, ''))
}

/** 数据到齐后再定位：直链进来时元素还不存在，不能靠路由的 scrollBehavior。 */
async function focusHash(behavior = 'auto') {
  await nextTick()
  const hash = hashOfRoute()
  if (!hash) {
    activeAnchor.value = ''
    missingAnchor.value = ''
    // 浏览器返回时路由会把位置滚在「列表还没渲染、页面还很矮」的那一刻，结果被夹到 0；
    // 等条目渲染完再补一次，回到离开时的位置。
    restoreSavedScroll()
    return
  }
  scrollToAnchor(hash, behavior)
}

/** vue-router 把来源页的滚动位置存在 history.state.scroll，返回时据此补偿。 */
function restoreSavedScroll() {
  const saved = window.history.state?.scroll
  if (saved && Number.isFinite(saved.top) && saved.top > 0) {
    window.scrollTo({ top: saved.top, behavior: 'auto' })
  }
}

/** 词条互跳：同一个锚点重复点击也要重新定位，否则「点了没反应」。 */
async function goAnchor(anchor) {
  if (!anchor) return
  if (route.hash === `#${anchor}`) {
    scrollToAnchor(anchor)
    return
  }
  await router.push({ path: '/glossary', hash: `#${anchor}` })
}

// 跨页跳进来、页内互跳、浏览器前进后退都走同一条：等渲染完再定位
watch(
  () => route.hash,
  async () => {
    if (route.path !== '/glossary') return
    await focusHash('smooth')
  }
)

onMounted(load)
</script>

<template>
  <AppShell>
    <div class="mb-6 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 class="text-xl font-semibold tracking-tight">术语表</h1>
        <p class="mt-1 text-sm text-muted-foreground">
          规则与筛选说明里出现的词，都在这里说明同一份口径
        </p>
      </div>
      <Button variant="outline" size="sm" :disabled="loading" @click="load">
        <RefreshCw :class="cn('h-3.5 w-3.5', loading && 'animate-spin')" /> 刷新
      </Button>
    </div>

    <p
      v-if="error"
      class="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive bg-background px-3 py-2 text-sm text-destructive"
    >
      <span>{{ error }}</span>
      <button type="button" class="text-xs underline underline-offset-2" @click="load">重试</button>
    </p>

    <p
      v-if="missingAnchor"
      class="mb-4 rounded-lg border bg-background px-3 py-2 text-sm text-muted-foreground"
    >
      未找到该术语（#{{ missingAnchor }}），已回到页面顶部；可以从下面的分组里查找。
    </p>

    <div v-if="loading && !items.length" class="grid grid-cols-1 gap-3 lg:grid-cols-2">
      <Card v-for="index in 4" :key="index">
        <CardContent class="space-y-2 p-5">
          <div class="h-4 w-20 animate-pulse rounded bg-secondary" />
          <div class="h-3 w-full animate-pulse rounded bg-secondary" />
          <div class="h-3 w-2/3 animate-pulse rounded bg-secondary" />
        </CardContent>
      </Card>
    </div>

    <div v-else class="space-y-8">
      <section v-for="section in sections" :key="section.label">
        <h2 class="mb-2 text-xs font-medium uppercase tracking-wide text-muted-foreground">
          {{ section.label }}
        </h2>
        <div class="grid grid-cols-1 gap-3 lg:grid-cols-2">
          <Card
            v-for="item in section.items"
            :id="item.anchor"
            :key="item.anchor"
            class="scroll-mt-20 border transition-shadow"
            :class="activeAnchor === item.anchor ? 'border-primary/50 ring-2 ring-primary/30' : ''"
          >
            <CardContent class="p-5">
              <h3 class="text-sm font-semibold">{{ item.term }}</h3>
              <p class="mt-2 text-sm leading-6 text-muted-foreground">{{ item.definition }}</p>
              <div v-if="item.related.length" class="mt-3 flex flex-wrap items-center gap-1.5">
                <span class="text-[11px] text-muted-foreground">相关</span>
                <button
                  v-for="term in item.related"
                  :key="term"
                  type="button"
                  class="rounded-full border px-2 py-0.5 text-[11px] transition-colors hover:bg-accent hover:text-accent-foreground"
                  @click="goAnchor(anchorByTerm[term])"
                >
                  {{ term }}
                </button>
              </div>
            </CardContent>
          </Card>
        </div>
      </section>

      <p v-if="!items.length && !loading" class="text-sm text-muted-foreground">
        术语表暂时没有内容。
      </p>
    </div>
  </AppShell>
</template>
