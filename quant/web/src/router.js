import { createRouter, createWebHistory } from 'vue-router'
import LandingPage from './components/LandingPage.vue'
import Dashboard from './components/Dashboard.vue'
import AlertsPage from './components/AlertsPage.vue'
import AlertDetailPage from './components/AlertDetailPage.vue'
import NotificationSettingsPage from './components/NotificationSettingsPage.vue'
import RulesPage from './components/RulesPage.vue'
import ScreeningPage from './components/ScreeningPage.vue'
import MaPositionsPage from './components/MaPositionsPage.vue'
import IndustryHeatPage from './components/IndustryHeatPage.vue'
import GlossaryPage from './components/GlossaryPage.vue'
import ReportsPage from './components/ReportsPage.vue'
import ReportDetailPage from './components/ReportDetailPage.vue'
import PipelineRunsPage from './components/PipelineRunsPage.vue'
import PlansPage from './components/PlansPage.vue'
import PlanDetailPage from './components/PlanDetailPage.vue'

// 图表库体积大，详情页按需加载，不拖慢首屏
const StockDetailPage = () => import('./components/StockDetailPage.vue')

/**
 * 路由而不是 ref 切 view：预警详情需要能刷新保持、能直接开链接（07 票备注）。
 */
const routes = [
  { path: '/', name: 'landing', component: LandingPage },
  { path: '/dashboard', name: 'dashboard', component: Dashboard },
  { path: '/alerts', name: 'alerts', component: AlertsPage },
  { path: '/alerts/:id(\\d+)', name: 'alert-detail', component: AlertDetailPage, props: true },
  { path: '/rules', name: 'rules', component: RulesPage },
  { path: '/screen', name: 'screen', component: ScreeningPage },
  { path: '/plans', name: 'plans', component: PlansPage },
  { path: '/plans/:id(\\d+)', name: 'plan-detail', component: PlanDetailPage, props: true },
  { path: '/ma', name: 'ma-positions', component: MaPositionsPage },
  { path: '/industry', name: 'industry-heat', component: IndustryHeatPage },
  // 二级下钻（03 号票）：独立路由而不是就地展开，这样「半导体今天怎么样」能刷新、能分享
  { path: '/industry/:code', name: 'industry-detail', component: IndustryHeatPage, props: true },
  { path: '/glossary', name: 'glossary', component: GlossaryPage },
  { path: '/stocks/:code', name: 'stock-detail', component: StockDetailPage, props: true },
  { path: '/reports', name: 'reports', component: ReportsPage },
  { path: '/reports/:date(\\d{4}-\\d{2}-\\d{2})', name: 'report-detail', component: ReportDetailPage, props: true },
  { path: '/pipeline', name: 'pipeline', component: PipelineRunsPage },
  { path: '/settings/notification', name: 'notification-settings', component: NotificationSettingsPage },
  { path: '/:pathMatch(.*)*', redirect: '/' },
]

/**
 * 恢复滚动位置时等页面长够。
 *
 * 返回规则、筛选、术语表这类异步取数的页面时，路由执行 savedPosition 的那一刻
 * 列表还只有骨架，滚到目标位置会被页面高度夹到 0；这里等高度够了（或超时）再滚，
 * 因此不必每个页面各写一份「加载完再滚」。
 */
function scrollWhenTallEnough(position, timeout = 1500) {
  const startedAt = Date.now()
  return new Promise((resolve) => {
    const check = () => {
      const maxScroll = document.documentElement.scrollHeight - window.innerHeight
      if (maxScroll >= position.top || Date.now() - startedAt > timeout) {
        resolve(position)
        return
      }
      requestAnimationFrame(check)
    }
    check()
  })
}

export default createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior(to, _from, savedPosition) {
    if (savedPosition) return scrollWhenTallEnough(savedPosition)
    // 术语表条目是异步加载的，hash 定位交给页面在数据到齐后做，路由不抢（元素这时还不存在）
    if (to.name === 'glossary') return to.hash ? false : { top: 0 }
    // 控制台内的分区锚点（#health / #watchlist / #data-status）：滚到对应卡片，留出 sticky 顶栏
    if (to.hash) return { el: to.hash, top: 72, behavior: 'smooth' }
    return { top: 0 }
  },
})
