import assert from 'node:assert/strict'
import test from 'node:test'
import { mountChat } from '../chat.js'

function fixture(projections) {
  const calls = []
  const ctx = {
    on() {},
    agents: { get: () => undefined },
    get: name => name === 'agentPresets' ? {} : undefined,
    sessionQuery: {
      async observeSession(id, options) {
        assert.equal(id, 'saved')
        assert.equal(options.projectionMode, 'all')
        return { projections, [Symbol.dispose]() { calls.push('disposed') } }
      },
    },
  }
  const chat = mountChat(ctx, request => calls.push(request))
  return { calls, rpc: action => chat.rpc({ action, sessionId: 'saved', agentPreset: 'forged', libraryIds: [] }) }
}

test('cold read and selection honor the observed preset and release the observation before I/O', async () => {
  for (const agentPreset of ['restricted', null]) {
    for (const action of ['chat_scope', 'chat_select']) {
      const { calls, rpc } = fixture({ values: { agentPreset } })
      await rpc(action)
      assert.deepEqual(calls, ['disposed', {
        action: 'chat_scope', sessionId: 'saved', agentId: 'saved',
        presetId: agentPreset ?? undefined, catalog: true,
        ...(action === 'chat_select' ? { libraryIds: [] } : {}),
      }])
    }
  }
})

test('missing projection cannot bypass preset restrictions or persist a selection', async () => {
  for (const projections of [undefined, { values: {} }]) {
    const { calls, rpc } = fixture(projections)
    await assert.rejects(rpc('chat_select'), /预设/)
    assert.deepEqual(calls, ['disposed'])
  }
})
