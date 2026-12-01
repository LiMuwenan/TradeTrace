import AsyncStorage from '@react-native-async-storage/async-storage'

/**
 * 旧版 JSON 存储的**只读**入口。
 *
 * 自 ticket 02 起 SQLite 是唯一真相源；本文件只负责「把升级前的数据读出来交给迁移」
 * 和「迁移成功后给旧键改名留档」。日常读写都不再经过这里，不要往里加写路径。
 */

/** v2 键：UUID 主键的数据模型 */
const STORAGE_KEY_V2 = 'tradetrace/state/v2'
/** v1 旧键：只读回退 */
const STORAGE_KEY_V1 = 'tradetrace/state/v1'
/** 迁移完成后旧键的归宿，永不删除，给「迁移脚本本身有 bug」留退路 */
const MIGRATED_SUFFIX = '.migrated'

/**
 * 读取结果区分「没有数据」与「数据损坏」：
 * 损坏时必须由上层禁止写库，否则空状态会覆盖掉仍可人工恢复的原始数据。
 * `key` 记录数据来自哪个键，迁移成功后据此改名。
 */
export type RawStateResult =
  | { status: 'ok'; data: unknown; key: string }
  | { status: 'empty' }
  | { status: 'corrupt'; error: unknown }

async function readJson(key: string): Promise<RawStateResult> {
  let text: string | null
  try {
    text = await AsyncStorage.getItem(key)
  } catch (error) {
    console.warn('[TradeTrace] 读取旧数据失败', error)
    return { status: 'corrupt', error }
  }
  if (!text) return { status: 'empty' }
  try {
    return { status: 'ok', data: JSON.parse(text), key }
  } catch (error) {
    console.warn('[TradeTrace] 旧数据不是合法 JSON', error)
    return { status: 'corrupt', error }
  }
}

/** 读取旧 JSON（v2 优先，v1 兜底）；v2 损坏时不再回退，避免掩盖问题 */
export async function loadLegacyRaw(): Promise<RawStateResult> {
  const current = await readJson(STORAGE_KEY_V2)
  if (current.status !== 'empty') return current
  return readJson(STORAGE_KEY_V1)
}

/**
 * 给旧键改名留档。AsyncStorage 没有 rename，用「写新键 + 删旧键」实现。
 * 只在导入确实成功之后调用。
 */
export async function markLegacyMigrated(key: string): Promise<void> {
  try {
    const text = await AsyncStorage.getItem(key)
    if (text === null) return
    await AsyncStorage.setItem(`${key}${MIGRATED_SUFFIX}`, text)
    await AsyncStorage.removeItem(key)
  } catch (error) {
    // 改名失败不影响已写进库的数据：下次启动会因为 meta 存在而直接跳过导入
    console.warn('[TradeTrace] 旧数据改名失败', error)
  }
}
