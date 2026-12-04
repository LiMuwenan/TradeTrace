/** 异常 → 可展示文案：`Error` 取 message，其余（字符串、对象）直接转字符串 */
export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}
