import { spawn } from 'node:child_process'
import { createHash } from 'node:crypto'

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

// A single private pipe per workspace keeps the embedding runtime warm without
// opening a new service or caching a session's grants, query, or search results.
export function createWarmReader(python, args, disposed, idleMs = 120_000) {
  let reader, idle, tail = Promise.resolve()
  function retire(entry) {
    if (reader === entry) {
      clearTimeout(idle)
      reader = undefined
    }
    if (!entry) return
    entry.child.stdin.end()
    if (entry.pending) entry.child.kill()
  }
  disposed.addEventListener('abort', () => retire(reader), { once: true })
  function open(key, env) {
    const child = spawn(python, [...args, '--serve-reads'], {
      stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true, env: { ...process.env, ...env },
    })
    const entry = { child, key, pending: null }
    let errors = ''
    function fail(error) {
      retire(entry)
      entry.pending?.reject(error)
      entry.pending = null
    }
    child.on('error', fail)
    child.stdin.on('error', fail)
    child.stderr.setEncoding('utf8').on('data', chunk => { errors = (errors + chunk).slice(-8000) })
    child.once('close', () => fail(new Error(errors.trim() || '知识库读取进程已退出')))
    child.stdout.setEncoding('utf8').on('data', chunk => {
      const task = entry.pending
      if (!task || (task.output += chunk).length > 20 * 1024 * 1024) {
        fail(new Error('知识库响应超限或顺序错误'))
        return
      }
      if (!task.output.endsWith('\n')) return
      try {
        const { result } = JSON.parse(task.output)
        if (!Array.isArray(result?.results)) throw new Error('无效的知识库响应')
        entry.pending = null
        task.resolve(result)
        idle = setTimeout(() => retire(entry), idleMs)
        idle.unref()
      } catch (error) { fail(error) }
    })
    return entry
  }
  return (request, signal, env = {}) => {
    const stop = AbortSignal.any([disposed, signal, AbortSignal.timeout(360_000)])
    const run = tail.then(async () => {
      stop.throwIfAborted()
      if (request.action !== 'chat_retrieve') throw new Error('Invalid read action')
      const line = JSON.stringify(request)
      if (Buffer.byteLength(line) > 10 * 1024 * 1024) throw new Error('知识库请求超过 10 MiB')
      clearTimeout(idle)
      const key = createHash('sha256').update(JSON.stringify(env)).digest('hex')
      if (reader && reader.key !== key) retire(reader)
      const entry = reader ??= open(key, env)
      function abort() {
        retire(entry)
        entry.pending?.reject(stop.reason)
        entry.pending = null
      }
      try {
        return await new Promise((resolve, reject) => {
          entry.pending = { resolve, reject, output: '' }
          stop.addEventListener('abort', abort, { once: true })
          entry.child.stdin.write(line + '\n')
        })
      } finally { stop.removeEventListener('abort', abort) }
    })
    tail = run.catch(() => {})
    // Reject queued work immediately without letting later calls pass the active request.
    return new Promise((resolve, reject) => {
      const cancel = () => reject(stop.reason)
      if (stop.aborted) return cancel()
      stop.addEventListener('abort', cancel, { once: true })
      run.then(resolve, reject).finally(() => stop.removeEventListener('abort', cancel))
    })
  }
}
