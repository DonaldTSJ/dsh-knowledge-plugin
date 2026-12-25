// Local-only simulated chat model, loaded exclusively by the temporary test host.
// This file is deliberately absent from the plugin package.
import { randomUUID } from 'node:crypto'

export const name = 'kb-isolated-test'
export const inject = ['llm', 'agents', 'sessions', 'webServer']

export function apply(ctx) {
  const captures = new Map()
  const handles = new Map()
  const provider = 'kb-local-test'
  const model = 'kb-test-model'
  const info = { id: model, name: '知识库离线演练', provider }
  const textOf = message => message.content.filter(b => b.type === 'text').map(b => b.text).join('')
  const isKnowledge = m => m.source.kind === 'dsh-knowledge' && m.source.active
  async function* simulated(options) {
    const { sessionId, messages } = options
    const query = messages.findLast(m => m.source.kind === 'user')
    const text = query ? textOf(query) : ''
    const records = messages.filter(isKnowledge)
    const rows = records.flatMap(m => JSON.parse(textOf(m).split('\n').at(-1)).results)
    const tools = messages.slice(messages.lastIndexOf(query) + 1).filter(m => m.role === 'tool')
    if (sessionId && handles.has(sessionId)) {
      captures.get(sessionId).push({
        text, records, toolResults: tools.map(textOf), names: (options.tools || []).map(t => t.name),
        visible: messages.filter(m => m.source.kind === 'dsh-knowledge' || m.role === 'tool').map(textOf),
      })
    }
    if (text.startsWith('DELAY') && !tools.length) await new Promise(resolve => setTimeout(resolve, 1800))
    if ((text.startsWith('TOOLS') && rows.length && tools.length < 2) ||
        (text.startsWith('WRITETEST ') && !tools.length)) {
      const row = rows[0]
      const write = text.startsWith('WRITETEST ') ? JSON.parse(text.slice(10)) : null
      const args = write ? write.args : tools.length === 0 ? { query: '白鹭设备', libraryId: row.libraryId }
        : { libraryId: row.libraryId, sourceId: row.sourceId, pattern: '校验' }
      const block = { type: 'tool-call', id: randomUUID(), name: write ? write.tool : tools.length ? 'local_kb_read' : 'local_kb_search',
        arguments: JSON.stringify(args) }
      yield { type: 'block-start', index: 0, blockType: 'tool-call' }
      yield { type: 'tool-call-delta', index: 0, id: block.id, name: block.name, argumentsDelta: block.arguments }
      yield { type: 'block-end', index: 0, block }
      yield { type: 'finish', reason: { kind: 'tool-calls' } }
      return
    }
    let reply = rows.length ? '演练回答 [K1]' : '演练回答（没有依据）'
    if (text.startsWith('MANY')) {
      const key = n => rows[n - 1] ? '[' + rows[n - 1].ref + ']' : '(missing)'
      reply = '第一步，按交接记录核对编号。' + key(9) + key(1) + key(14) +
        '\n\n第二步，逐项检查资料来源。' + key(3) + key(4) + key(5) +
        '\n\n最后，请复核变更记录后归档。' + key(6) + key(7) + key(43) + key(9)
    }
    if (text.startsWith('UNKNOWN')) reply += ' [K999]'
    for (const tool of tools) {
      try {
        const hit = JSON.parse(textOf(tool)).results?.[0]
        if (hit) reply += ' [' + hit.ref + ']'
      } catch {}
    }
    yield { type: 'block-start', index: 0, blockType: 'text' }
    yield { type: 'text-delta', index: 0, text: reply }
    yield { type: 'block-end', index: 0, block: { type: 'text', text: reply } }
    yield { type: 'finish', reason: { kind: 'stop' } }
  }
  ctx.on('llm/stream', simulated)
  ctx.llm.registerAdapter([provider], {
    providerInfo: () => ({ id: provider, name: provider }),
    providerRetryPolicy: () => undefined,
    imageRequestPricing: () => undefined,
    listModels: async () => [info],
    resolveModel: async () => info,
    prepareCall: async () => ({ model: info, stream: simulated }),
  })
  ctx.effect(() => ctx.webServer.register({
    kind: 'prefix', path: '/kb-local-test',
    auth: 'required',
    async handler(req, res, peer) {
      if (req.method !== 'POST' || peer?.principal?.kind !== 'owner' || peer.signal?.aborted) {
        res.writeHead(403).end()
        return
      }
      try {
        const bytes = []
        for await (const b of req) bytes.push(b)
        const { id, text, resume } = JSON.parse(Buffer.concat(bytes))
        if (!/^session-kb-test-[a-z0-9-]+$/.test(id)) throw new Error('Invalid test id')
        if (!handles.has(id)) {
          const agentOptions = { provider, model }
          const handle = resume
            ? await ctx.agents.resume({ resumeSessionId: id, agentOptions })
            : await ctx.agents.create({ sessionId: id, meta: { cwd: process.cwd() }, agentOptions })
          captures.set(id, [])
          handles.set(id, handle)
        }
        const { agent } = handles.get(id)
        const start = captures.get(id).length
        if (text) {
          agent.followup({ role: 'user', id: randomUUID(), source: { kind: 'user' },
            content: [{ type: 'text', text }] })
          await agent.whenIdle()
          await ctx.sessions.flush(agent.session)
        }
        const last = agent.session.snapshotEvents().findLast(e => e.type === 'turn/end')?.data
        res.end(JSON.stringify({ id, last, requests: captures.get(id).slice(start) }))
      } catch (error) {
        res.writeHead(500).end(String(error.stack))
      }
    },
  }), 'test model requests')
}
