import assert from 'node:assert/strict'
import test from 'node:test'
import { setTimeout as wait, setImmediate as tick } from 'node:timers/promises'
import { createWarmReader } from '../read_pool.js'

// Run a tiny NDJSON peer under Node. No models, Python, workspace or index.
function peer() {
  if (process.argv.at(-1) !== '--serve-reads') process.exit(9)
  const instance = require('node:crypto').randomUUID()
  const lines = require('node:readline').createInterface({ input: process.stdin })
  let sequence = 0
  let busy = false
  lines.on('line', line => {
    if (busy) throw Error('overlapping requests')
    busy = true
    const { query, sessionId, behavior } = JSON.parse(line)
    if (behavior === 'crash') {
      process.stderr.write('fixture worker failed\n', () => process.exit(3))
      return
    }
    if (behavior === 'malformed') return process.stdout.write('{"result":{}}\n')
    if (behavior === 'hang') return
    const result = {
      instance, sequence: ++sequence, token: process.env.FIXTURE_TOKEN,
      results: [{ query, sessionId }],
    }
    const bytes = Buffer.from(JSON.stringify({ result }) + '\n')
    // Force two chunks, including a split UTF-8 codepoint when present.
    const boundary = Math.max(1, bytes.findIndex(b => b > 127) + 1)
    process.stdout.write(bytes.subarray(0, boundary))
    setTimeout(() => {
      busy = false
      process.stdout.write(bytes.subarray(boundary))
    }, behavior === 'slow' ? 75 : 2)
  })
}

function fixture(t, idleMs) {
  const owner = new AbortController()
  t.after(() => owner.abort())
  const run = createWarmReader(process.execPath, ['-e', '(' + peer.toString() + ')()', '--'], owner.signal, idleMs)
  const read = (query, behavior, signal = owner.signal, token = 'one') =>
    run({ action: 'chat_retrieve', query, sessionId: 'session-' + query, behavior }, signal, { FIXTURE_TOKEN: token })
  return { owner, read, run }
}

test('concurrent calls are FIFO and fragmented unicode replies stay with their session', async t => {
  const { read } = fixture(t)
  const queries = ['初始保证金\n多行', '风险比率', '追保', '📷']
  const replies = await Promise.all(queries.map((q, i) => read(q, i ? undefined : 'slow')))
  assert.equal(new Set(replies.map(r => r.instance)).size, 1)
  assert.deepEqual(replies.map(r => r.sequence), [1, 2, 3, 4])
  assert.deepEqual(replies.map(r => r.results), queries.map(query => [{ query, sessionId: 'session-' + query }]))
})

test('cancellation settles even while an earlier request is blocked', {timeout: 3000}, async t => {
  const { read, owner } = fixture(t)
  const first = assert.rejects(read('first', 'hang'), {name:'AbortError'})
  await tick()
  const controller = new AbortController()
  const queued = assert.rejects(read('second', undefined, controller.signal), {name:'AbortError'})
  controller.abort()
  await queued
  owner.abort()
  await first
})

test('cancelling a queued request does not send it or retire the active reader', async t => {
  const { read } = fixture(t)
  const controller = new AbortController()
  const first = read('first', 'slow')
  const skipped = assert.rejects(read('cancelled', undefined, controller.signal), { name: 'AbortError' })
  const last = read('last')
  controller.abort()
  const [a, , b] = await Promise.all([first, skipped, last])
  assert.equal(a.instance, b.instance)
  assert.equal(b.sequence, 2)
  assert.equal(b.results[0].query, 'last')
})

test('in-flight cancellation discards the worker and the following call starts clean', async t => {
  const { read } = fixture(t)
  const first = await read('warm')
  const controller = new AbortController()
  const current = assert.rejects(read('aborted', 'hang', controller.signal), { name: 'AbortError' })
  const next = read('next')
  await tick()
  controller.abort()
  await current
  const reply = await next
  assert.notEqual(reply.instance, first.instance)
  assert.equal(reply.sequence, 1)
  assert.equal(reply.results[0].query, 'next')
})

for (const [behavior, pattern] of [['crash', /fixture worker failed/], ['malformed', /无效的知识库响应/]]) {
  test('worker ' + behavior + ' rejects just the pending request and recovers', async t => {
    const { read } = fixture(t)
    const first = await read('warm')
    const failed = assert.rejects(read('bad', behavior), pattern)
    const next = read('after error')
    await failed
    const reply = await next
    assert.notEqual(reply.instance, first.instance)
    assert.equal(reply.sequence, 1)
    assert.equal(reply.results[0].query, 'after error')
  })
}

test('disposing the plugin rejects active, queued and future work', async t => {
  const { owner, read } = fixture(t)
  const independent = new AbortController().signal
  await read('warm')
  const active = assert.rejects(read('active', 'hang', independent), { name: 'AbortError' })
  const queued = assert.rejects(read('queued', undefined, independent), { name: 'AbortError' })
  await tick()
  owner.abort()
  await Promise.all([active, queued])
  await assert.rejects(read('late', undefined, independent), { name: 'AbortError' })
})

test('a credential change retires the old worker before processing the next session', async t => {
  const { read } = fixture(t)
  const [a, b, c] = await Promise.all(['one', 'two', 'two'].map(token => read('foo', undefined, undefined, token)))
  assert.deepEqual([a.token, b.token, c.token], ['one', 'two', 'two'])
  assert.notEqual(a.instance, b.instance)
  assert.equal(b.instance, c.instance)
  assert.deepEqual([a.sequence, b.sequence, c.sequence], [1, 1, 2])
})

test('idle expiry retires the process without interrupting a slow active request', async t => {
  const { read } = fixture(t, 25)
  const first = await read('first')
  const slow = await read('second', 'slow')
  assert.equal(first.instance, slow.instance)
  await wait(90)
  const next = await read('after idle')
  assert.notEqual(slow.instance, next.instance)
  assert.equal(next.sequence, 1)
})

test('non-retrieval actions cannot be sent down the warm read channel', async t => {
  const { run, read, owner } = fixture(t)
  await assert.rejects(run({ action: 'scope_set' }, owner.signal), /Invalid read action/)
  assert.equal((await read('valid')).sequence, 1)
})
