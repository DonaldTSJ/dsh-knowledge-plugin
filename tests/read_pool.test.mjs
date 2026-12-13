import test from 'node:test'
import assert from 'node:assert/strict'
import { setImmediate as tick } from 'node:timers/promises'
import { createReadPool } from '../read_pool.js'

test('two active readers, FIFO handoff and recovery after failure', async () => {
  const schedule = createReadPool(new AbortController().signal)
  const jobs = Array.from({ length: 4 }, () => Promise.withResolvers())
  const order = []
  const results = jobs.map(({ promise }, i) => schedule(null, () => {
    order.push(i)
    return promise
  }))
  await tick()
  assert.deepEqual(order, [0, 1])
  jobs[1].reject(new Error('read failed'))
  await assert.rejects(results[1], /read failed/)
  await tick()
  assert.deepEqual(order, [0, 1, 2])
  jobs[0].resolve()
  await tick()
  assert.deepEqual(order, [0, 1, 2, 3])
  jobs[2].resolve(2)
  jobs[3].resolve(3)
  assert.deepEqual(await Promise.all(results.slice(2)), [2, 3])
})

test('queued cancellation and disposal never run stale work', async () => {
  const disposed = new AbortController()
  const schedule = createReadPool(disposed.signal)
  const busy = Promise.withResolvers()
  const active = [schedule(null, () => busy.promise), schedule(null, () => busy.promise)]
  await tick()
  let calls = 0
  const controller = new AbortController()
  const stale = () => ++calls
  const pending = schedule(controller.signal, stale)
  controller.abort()
  await assert.rejects(pending, { name: 'AbortError' })
  const next = schedule(null, stale)
  disposed.abort()
  busy.resolve()
  await assert.rejects(next, { name: 'AbortError' })
  await Promise.all(active)
  await assert.rejects(schedule(null, stale), { name: 'AbortError' })
  assert.equal(calls, 0)
})
