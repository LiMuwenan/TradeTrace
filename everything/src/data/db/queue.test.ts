import { describe, expect, it } from 'vitest'

import { createWriteQueue } from './queue'

const tick = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms))

describe('createWriteQueue', () => {
  it('串行执行：前一个结束前不会启动下一个', async () => {
    const enqueue = createWriteQueue()
    const log: string[] = []

    const task = (name: string, delay: number) => async () => {
      log.push(`${name}:start`)
      await tick(delay)
      log.push(`${name}:end`)
    }

    // 后一个刻意更短，若不是串行就会先结束
    await Promise.all([enqueue(task('a', 20)), enqueue(task('b', 1))])

    expect(log).toEqual(['a:start', 'a:end', 'b:start', 'b:end'])
  })

  it('一个任务失败不会阻断后面排队的任务', async () => {
    const enqueue = createWriteQueue()
    const done: string[] = []

    const failing = enqueue(async () => {
      throw new Error('boom')
    })
    const following = enqueue(async () => {
      done.push('following')
    })

    await expect(failing).rejects.toThrow('boom')
    await following
    expect(done).toEqual(['following'])
  })

  it('返回的 promise 只在该任务真正完成后才 resolve', async () => {
    const enqueue = createWriteQueue()
    let finished = false

    const run = enqueue(async () => {
      await tick(10)
      finished = true
    })

    expect(finished).toBe(false)
    await run
    expect(finished).toBe(true)
  })
})
