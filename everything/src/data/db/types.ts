/**
 * 存储层最小接口。
 *
 * 存在的唯一理由：让业务代码不直接依赖 `expo-sqlite`，从而能在 node 环境用
 * `node:sqlite` 跑真 SQL 的单测（`expo-sqlite` 是原生模块，vitest 里加载不了）。
 * 只暴露本项目实际用到的四个能力，不做通用 ORM。
 */

export type SqlParam = string | number | null

export interface Db {
  /** 执行不必读取结果的 SQL（DDL、PRAGMA） */
  execAsync(sql: string): Promise<void>
  /** 执行一条带参数的写语句 */
  runAsync(sql: string, params?: SqlParam[]): Promise<void>
  getAllAsync<T>(sql: string, params?: SqlParam[]): Promise<T[]>
  /** 事务内执行；回调抛错则整批回滚 */
  withTransactionAsync(work: () => Promise<void>): Promise<void>
}
