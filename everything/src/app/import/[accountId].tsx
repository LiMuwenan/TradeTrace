import { useLocalSearchParams } from 'expo-router'

import { ImportFlow } from '@/components/import-flow'

/**
 * 从账户详情页进入的导入：账户已经定了，跳过「选择账户」这一屏。
 * 流程本身在 `components/import-flow.tsx`，路由只负责把参数递进去。
 */
export default function ImportScreen() {
  const { accountId } = useLocalSearchParams<{ accountId: string }>()
  return <ImportFlow initialAccountId={accountId} />
}
