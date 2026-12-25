import test from 'node:test'
import assert from 'node:assert/strict'
import { setImmediate as tick } from 'node:timers/promises'
import { createReadPool } from '../read_pool.js'
import { mountChat } from '../chat.js'

test('disabled automatic retrieval admits only the prompt and preserves the live tool cap', async () => {
  const hooks = {}
  const ctx = {
    get: () => ({ composedPreset: () => 'fixture' }),
    on: (event, fn) => { hooks[event] = fn },
    sessionQuery: { observeSession: () => ({ events: [], [Symbol.dispose]() {} }) },
  }
  const agent = { id: 'one', session: { id: 'one', surface: { nodes: [] } } }
  const message = { id: 'prompt', source: { kind: 'user' }, content: [{ type: 'text', text: 'Explain the rule' }] }
  const signal = new AbortController().signal
  const shape = { kind: 'enter', messages: [message] }
  let selected = ['first']
  let automatic = false
  const requests = []
  const chat = mountChat(ctx, async ({ action, presetId }) => {
    requests.push(action)
    assert.equal(presetId, 'fixture')
    return { libraryIds: selected, autoRecall: automatic, results: [] }
  })
  const submit = async () => {
    hooks['agent/inbox/inserted']({ agent, message })
    return hooks['agent/pre-step']({ agent, messages: [message], signal, step: 1, turn: 1 }, () => shape)
  }
  assert.equal(await submit(), shape)
  assert.deepEqual(requests, ['chat_scope'])
  selected = ['first', 'second']
  assert.deepEqual((await chat.toolScope({ agent, signal })).libraryIds, ['first'])
  selected = ['second']
  assert.deepEqual((await chat.toolScope({ agent, signal })).libraryIds, [])
  automatic = true
  assert.equal((await submit()).messages.length, 2)
  assert.equal(requests.filter(action => action === 'chat_retrieve').length, 1)
})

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
