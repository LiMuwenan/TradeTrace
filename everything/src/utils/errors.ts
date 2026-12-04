/** 异常 → 可展示文案：`Error` 取 message，其余（字符串、对象）直接转字符串 */
export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

/**
 * 识别失败的原因 → 用户看得懂的一句话。
 *
 * 原生模块抛错时 Hermes 只给「Exception in hostfunction: Attempt to invoke … on a
 * null object reference」这种给开发者看的东西：整句照抄进提示里，用户既看不懂
 * 也不知道该做什么。这类异常统一换成可行动的文案，原文留给控制台排查。
 */
export function ocrErrorMessage(error: unknown): string {
  const raw = errorMessage(error)
  if (/Exception in hostfunction|on a null object reference|NativeModule|JSI/i.test(raw)) {
    console.warn('[ocr] 原生异常：', raw)
    return '读取这张图时原生模块报错，换一张图或重开应用再试'
  }
  return raw
}
