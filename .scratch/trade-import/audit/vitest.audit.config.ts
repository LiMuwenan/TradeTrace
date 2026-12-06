import { resolve } from 'node:path'

/**
 * 审计跑批用的 vitest 配置。
 *
 * root 指向 `everything/`，这样跑批能直接用它的依赖与 TS 解析；用例只认本目录的
 * `audit.test.ts`。不 import `vitest/config`：本文件在 everything 之外，解析不到它的
 * node_modules。路径按本文件位置推算，换机器/换目录都不用改。
 *
 * include 必须是正斜杠：Windows 下 resolve() 给的是反斜杠，glob 匹配不上会报
 * 「No test files found」。
 */
const auditDir = typeof __dirname === 'string' ? __dirname : process.env.AUDIT_DIR ?? process.cwd()
const repo = resolve(auditDir, '../../..')
const posix = (value: string) => value.replace(/\\/g, '/')

export default {
  root: resolve(repo, 'everything'),
  server: {
    host: '127.0.0.1',
    fs: { allow: [repo] },
  },
  test: {
    environment: 'node',
    include: [posix(resolve(auditDir, 'audit.test.ts'))],
  },
}
