// One FIFO per plugin instance. Acquire before resolving scope, so a queued
// tool sees revocations. Keep the slot until its result has been checked.
export function createReadPool(disposed) {
  const queue = new Set()
  let active = 0

  function drain() {
    for (const start of queue) {
      if (active >= 2) break
      queue.delete(start)
      start()
    }
  }

  return function schedule(signal, task) {
    const stop = signal ? AbortSignal.any([disposed, signal]) : disposed
    return new Promise((resolve, reject) => {
      stop.throwIfAborted()
      function cancel() {
        queue.delete(start)
        reject(stop.reason)
      }
      function start() {
        stop.removeEventListener('abort', cancel)
        active++
        Promise.resolve().then(() => {
          stop.throwIfAborted()
          return task()
        }).then(resolve, reject).finally(() => {
          active--
          drain()
        })
      }
      queue.add(start)
      stop.addEventListener('abort', cancel, { once: true })
      drain()
    })
  }
}
