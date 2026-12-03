/**
 * 库文件的替换与回滚点管理。
 *
 * 这里刻意不碰 `expo-file-system`：文件系统通过 `FileOps` 注进来，
 * 「覆盖后备份还在不在」「什么时候才敢删备份」这种真正会丢数据的行为才能被单测锁住。
 * `store.ts` 只负责接上原生实现与 SQLite 连接的开关顺序。
 */

/** 替换库文件需要的最小文件系统能力 */
export interface FileOps {
  exists(path: string): boolean
  remove(path: string): void
  move(from: string, to: string): void
}

/** 回滚点的位置：与库文件同目录、同名加 `.bak` */
export function backupPathFor(targetPath: string): string {
  return `${targetPath}.bak`
}

/**
 * 用 `sourcePath` 替换 `targetPath`，旧库改名成 `.bak` **保留**下来。
 *
 * 保留而不是删除，是因为「整库替换」是不可逆动作：用户点完确认才发现下错了设备时，
 * 唯一能救他的就是这份文件。清理交给下一次成功启动（`dropAdoptedBackup`）。
 *
 * 顺序不能变：先把旧库改名（移动新文件失败时还能换回来），再清掉旧库残留的
 * `-journal`（放着一个回滚日志在目标位置，下次打开会把它当成现行日志）。
 */
export function swapDatabaseFile(
  targetPath: string,
  sourcePath: string,
  ops: FileOps,
): string {
  const backup = backupPathFor(targetPath)
  // 上一轮那次覆盖的回滚点到这里已经过时，让位给这一次
  if (ops.exists(backup)) ops.remove(backup)
  if (ops.exists(targetPath)) ops.move(targetPath, backup)

  const journal = `${targetPath}-journal`
  if (ops.exists(journal)) ops.remove(journal)

  try {
    ops.move(sourcePath, targetPath)
  } catch (error) {
    // 两头都没有是最坏的结果，先把旧库换回来再抛
    if (ops.exists(backup)) ops.move(backup, targetPath)
    throw error
  }
  return backup
}

/**
 * 清掉覆盖留下的备份。
 *
 * 只在「库已经打开、数据已经读出来」之后调用：那一时刻才证明这份库是对的，
 * 备份可以退休了。库打不开时留着它，是用户唯一的退路。
 * 调用与否由 `shouldRetireBackup` 决定。
 */
export function dropBackup(targetPath: string, ops: FileOps): boolean {
  const backup = backupPathFor(targetPath)
  if (!ops.exists(backup)) return false
  ops.remove(backup)
  return true
}

/**
 * 启动收尾时该不该删掉那份备份。
 *
 * - `loaded`：库打开了、数据也读出来了。库打不开时备份是唯一退路，不能删。
 * - `justAdopted`：这次启动是覆盖本身触发的。它成功只证明新库是合法库，
 *   证明不了用户没点错设备——所以这一次必须留着，等下一个进程再清。
 *
 * 两个判断都很容易写反，抽成纯函数是为了让「什么时候才敢删」有测试锁住。
 */
export function shouldRetireBackup(input: { loaded: boolean; justAdopted: boolean }): boolean {
  return input.loaded && !input.justAdopted
}
