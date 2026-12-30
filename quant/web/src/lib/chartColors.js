/**
 * ECharts 画布不认 CSS 变量：把 style.css :root 里的 token 值读出来再拼成 hsl 颜色。
 * 只从 CSS 变量读色值，不在组件里写死颜色（quant/AGENTS.md「新增颜色先加 token」）。
 */
export function cssColor(name) {
  const raw = getComputedStyle(document.documentElement).getPropertyValue(name).trim()
  return raw ? `hsl(${raw.replace(/\s+/g, ', ')})` : ''
}
