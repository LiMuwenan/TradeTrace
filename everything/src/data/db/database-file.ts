/**
 * 覆盖之后回滚点的寿命判断。
 *
 * 「整库替换」的实现已经换了：以前靠文件改名把旧库挪成 `.bak`，现在走 SQLite 自己的
 * 备份接口（`backupDatabaseAsync`），编排在 `store.ts` 的 `adoptDatabaseBytes` 里。
 * 但「什么时候才敢删回滚点」与实现无关，仍然值得单独抽出来锁住。
 */

/**
 * 启动收尾时该不该删掉那份回滚点。
 *
 * - `loaded`：库打开了、数据也读出来了。库打不开时回滚点是唯一退路，不能删。
 * - `justAdopted`：这次启动是覆盖本身触发的。它成功只证明新库是合法库，
 *   证明不了用户没点错设备——所以这一次必须留着，等下一个进程再清。
 *
 * 两个判断都很容易写反，抽成纯函数是为了让「什么时候才敢删」有测试锁住。
 */
export function shouldRetireBackup(input: { loaded: boolean; justAdopted: boolean }): boolean {
  return input.loaded && !input.justAdopted
}
