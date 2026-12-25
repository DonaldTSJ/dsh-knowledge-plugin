import assert from 'node:assert/strict'
import test from 'node:test'
import { mountChat } from '../chat.js'

async function runTurn({ submitted = true, queued = true, latest = true } = {}) {
  const handlers = {}
  const ctx = {
    on(name, handler) { handlers[name] = handler },
    get() {},
    sessionQuery: { async observeSession() { return { events: [], [Symbol.dispose]() {} } } },
  }
  const agent = { id: 'test', session: { id: 'test', surface: { nodes: [] } } }
  const message = { id: 'q', source: { kind: 'user' }, content: [{ type: 'text', text: 'sample' }] }
  const signal = new AbortController().signal
  let reads = 0
  let searches = 0
  const chat = mountChat(ctx, async request => {
    if (request.action === 'chat_scope') {
      return { libraryIds: reads ? ['a', 'b'] : ['a'], autoRecall: reads++ ? latest : submitted }
    }
    assert.equal(request.action, 'chat_retrieve')
    assert.equal(request.automatic, true)
    assert.deepEqual(request.libraryIds, ['a'])
    searches++
    return { libraryIds: ['a'], autoRecall: queued, results: [] }
  })
  handlers['agent/inbox/inserted']({ agent, message })
  const messages = [message]
  const result = await handlers['agent/pre-step']({ agent, messages, step: 1, turn: 1, signal },
    async () => ({ kind: 'enter', messages }))
  assert.deepEqual((await chat.toolScope({ agent, signal })).libraryIds, ['a'])
  return { searches, injected: result.messages.length - messages.length }
}

test('manual-only selection preserves the submitted tool scope without automatic search', async () => {
  assert.deepEqual(await runTurn({ submitted: false }), { searches: 0, injected: 0 })
})
test('a late opt-out drops automatic results in the queue or before injection', async () => {
  for (const key of ['queued', 'latest']) {
    assert.deepEqual(await runTurn({ [key]: false }), { searches: 1, injected: 0 })
  }
})
test('automatic search runs once for the submitted selection', async () => {
  assert.deepEqual(await runTurn(), { searches: 1, injected: 1 })
})
