/**
 * 均线位置的展示词表：`/ma` 表、个股详情卡片、日报详情页共用一份，不各写一套。
 *
 * 方向词必须与后端 `notify.TOUCH_LABELS` / `screening.TOUCH_LABELS` 逐字一致：四态带方向，
 * 不写笼统的「触及」，也不暗示能还原盘中先后顺序（ADR 0014）。前端没有构建期共享 Python
 * 常量的通道，改文案时两侧要一起改；本文件是前端唯一的落点。
 */

/** 触及四态的方向词（`none` 不在此表内：没到线不叫一个方向）。 */
export const TOUCH_LABELS = {
  cross_up: '上穿',
  cross_down: '下穿',
  touch_up: '上探未过',
  touch_down: '下探回升',
}

/** 触及的颜色语义：向上用 `--up`、向下用 `--down`（A 股口径，不用 ok/bad）。 */
export const TOUCH_TONE = {
  cross_up: 'text-up',
  touch_up: 'text-up',
  cross_down: 'text-down',
  touch_down: 'text-down',
}

// 表格里的短标记：实心三角 = 穿（失守/拿下），空心三角 = 探（碰到又回去了）
const TOUCH_MARK_TEXT = {
  cross_up: '▲穿',
  touch_up: '△探',
  cross_down: '▼穿',
  touch_down: '▽探',
}

// 底色跟随语义色，写成字面量，Tailwind 才扫得到（不能拼 `bg-${tone}/10`）
const TOUCH_CHIP = {
  'text-up': 'bg-up/10',
  'text-down': 'bg-down/10',
}

/** `/ma` 表格用的标记：一行同时给出短标记、完整方向词与配色。 */
export const TOUCH_MARKS = Object.fromEntries(
  Object.keys(TOUCH_LABELS).map((type) => [
    type,
    {
      text: TOUCH_MARK_TEXT[type],
      label: TOUCH_LABELS[type],
      tone: TOUCH_TONE[type],
      chip: TOUCH_CHIP[TOUCH_TONE[type]],
    },
  ])
)

/** 三条均线的排列状态。 */
export const ALIGN_LABELS = {
  bull: '多头排列',
  bear: '空头排列',
  mixed: '纠缠',
}

export const ALIGN_TONE = {
  bull: 'text-up',
  bear: 'text-down',
  mixed: 'text-muted-foreground',
}
