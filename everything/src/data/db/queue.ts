/**
 * 串行执行异步任务：同一时刻只允许一个在跑，前一个结束才启动下一个。
 *
 * 存在的理由：`withTransactionAsync` **不是独占的**（Expo 文档原话
 * "This transaction is not exclusive and can be interrupted by other async queries"）。
 * 而页面动作发出的写盘是不 `await` 的，用户连点两次就会产生两个交织的事务，
 * 结果可能是「一半变更落在前一个事务、一半落在后一个」，甚至 `database is locked`。
 *
 * 一个任务失败不影响后面排队的那几个——失败通过返回的 promise 交给调用方处理。
 */
export function createWriteQueue(): (task: () => Promise<void>) => Promise<void> {
  let tail: Promise<void> = Promise.resolve()

  return (task) => {
    const run = tail.then(task)
    tail = run.catch(() => {})
    return run
  }
}
