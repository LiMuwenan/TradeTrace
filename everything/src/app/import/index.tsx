import { ImportFlow } from '@/components/import-flow'

/**
 * 从首页或账户管理页进入的导入：还没有账户目标，先在第一屏选一个。
 * 与 `/import/[accountId]` 是同一个流程组件，区别只在账户是「带进来」还是「现场选」。
 */
export default function ImportEntryScreen() {
  return <ImportFlow />
}
