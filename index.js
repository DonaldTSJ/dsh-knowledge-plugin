import { spawn } from 'node:child_process'
import { channel } from 'node:diagnostics_channel'
const { createReadPool, createWarmReader } = await import('./read_pool.js' + new URL(import.meta.url).search)
import { createHash, randomUUID } from 'node:crypto'
import { existsSync } from 'node:fs'
import { lstat, mkdir, realpath, rename, rm, writeFile } from 'node:fs/promises'
import { homedir } from 'node:os'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
// A desktop hot reload must refresh the chat hook as well as this entry.
const { mountChat, toolEvidence } = await import('./chat.js' + new URL(import.meta.url).search)
import { createModelInstaller } from './model_installer.js'
import Schema from '@deepseek-ai/schemastery'
import { defineTool } from '@deepseek-ai/dsh-tools'

export const name = 'dsh-knowledge-plugin'
export const inject = ['tools', 'agents', 'sessionQuery']
export const Config = Schema.object({
  workspace: Schema.string(),
  model: Schema.string(),
  library: Schema.string(),
  legacyLibrary: Schema.string(),
  python: Schema.string(),
})

const WORKER = fileURLToPath(new URL('./worker.py', import.meta.url))
const API = '/dsh-knowledge-base'
const MAX_UPLOAD_BYTES = 10 * 1024 * 1024
const MAX_JSON_BYTES = 256 * 1024
const UPLOAD_EXTENSION = /\.(md|txt|pdf|docx?|pptx?|base|xlsx?|odt|odp|ods|rtf|csv|html?|epub|png|jpe?g|webp|gif|bmp)$/i
const CREDENTIAL_NAMESPACE = 'dsh-knowledge-plugin/ref-'
const MANAGED_REFERENCE = /^DSH_KB_[A-Z][A-Z0-9_]{0,63}$/
const RPC_ACTIONS = new Set([
  'catalog', 'library_create', 'library_update', 'library_delete', 'library_restore',
  'group_create', 'group_update', 'group_delete', 'sources', 'source_get', 'note_import',
  'url_import', 'directory_import', 'source_reindex', 'source_delete', 'source_cancel',
  'source_retry', 'source_rename', 'source_browse', 'source_preflight', 'source_trash',
  'task_create', 'task_list', 'task_control', 'task_discard', 'source_view', 'source_image',
  'recall', 'history', 'history_delete', 'history_clear', 'scope_get', 'scope_set',
  'backup_export', 'backup_restore', 'provider_probe',
  'model_status', 'model_prepare', 'picture_recall',
])

class RequestError extends Error {
  constructor(status, message) {
    super(message)
    this.status = status
  }
}

function workerPython(config, forSetup = false) {
  if (config.python) return config.python
  const windows = process.platform === 'win32'
  const venv = join(config.workspace, '.venv', windows ? 'Scripts/python.exe' : 'bin/python')
  if (!forSetup && existsSync(venv)) return venv
  const runtimes = [join(config.home, 'dsh-runtimes/dsh-primary-runtime')]
  if (process.resourcesPath) runtimes.push(join(process.resourcesPath, 'runtime/primary-runtime'))
  for (const root of runtimes) {
    const runtime = join(root, 'dependencies/python', windows ? 'python.exe' : 'bin/python3')
    if (existsSync(runtime)) return runtime
  }
  return windows ? 'python' : 'python3'
}

const workerTiming = channel('dsh-knowledge-plugin.worker')

function workerArgs(config) {
  const args = ['-X', 'utf8', '-B', WORKER, '--workspace', config.workspace,
    '--model', config.model, '--library', config.library]
  if (config.legacyLibrary) args.push('--legacy-library', config.legacyLibrary)
  return args
}

function callWorker(config, request, signal, credentialEnv, callId) {
  return new Promise((finish, fail) => {
    const args = workerArgs(config)
    const child = spawn(workerPython(config), args, {
      stdio: ['pipe', 'pipe', 'pipe'],
      signal,
      timeout: 360_000,
      windowsHide: true,
      env: { ...process.env, ...credentialEnv },
    })
    if (workerTiming.hasSubscribers) {
      const start = performance.now()
      child.once('close', code => workerTiming.publish({
        callId, action: request.action, start, end: performance.now(), code,
      }))
    }
    let output = ''
    let errors = ''
    let failure
    function stop(error) {
      if (failure) return
      failure = error
      if (child.pid && !child.killed && child.exitCode === null) child.kill()
    }
  const maxOutput = (request.action === 'source_download' ? 90 : request.action === 'picture_preview' ? 34 : 20) * 1024 * 1024
    child.stdout.setEncoding('utf8').on('data', chunk => {
      if (failure) return
      output += chunk
      if (output.length > maxOutput) stop(new Error('本地知识库响应过大'))
    })
    child.stderr.setEncoding('utf8').on('data', chunk => { errors = (errors + chunk).slice(-8000) })
    child.on('error', error => stop(error.code === 'ENOENT'
      ? new RequestError(503, '找不到 Python。请安装 Python 3.11 或更高版本，或设置 DSH_KB_PYTHON 后重启 DSH。')
      : error))
    child.once('close', (code, stoppedBy) => {
      if (failure) return fail(failure)
      if (code !== 0) {
        fail(new RequestError(code === 1 ? 422 : 500,
          errors.trim() || `本地知识库进程已退出（${stoppedBy ?? code}）`))
        return
      }
      try {
        finish(JSON.parse(output))
      } catch {
        fail(new Error('本地知识库进程返回了无效的 JSON'))
      }
    })
    child.stdin.on('error', stop)
    child.stdin.end(JSON.stringify(request), 'utf8')
  })
}

function sendJson(res, status, value) {
  res.statusCode = status
  res.setHeader('content-type', 'application/json; charset=utf-8')
  res.setHeader('cache-control', 'no-store')
  res.end(JSON.stringify(value))
}

async function readBody(req, maxBytes) {
  if (Number(req.headers['content-length']) > maxBytes) {
    throw new RequestError(413, '请求内容超过大小限制')
  }
  let bytes = 0
  const chunks = []
  // Keep the response writable long enough to return a clear 413.
  for await (const chunk of req.iterator({ destroyOnReturn: false })) {
    bytes += chunk.length
    if (bytes > maxBytes) {
      req.resume()
      throw new RequestError(413, '请求内容超过大小限制')
    }
    chunks.push(chunk)
  }
  return Buffer.concat(chunks, bytes)
}

async function readJson(req, max = MAX_JSON_BYTES) {
  const data = await readBody(req, max)
  let value
  try {
    value = JSON.parse(data.toString('utf8'))
  } catch {
    throw new RequestError(400, '请求 JSON 格式无效')
  }
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new RequestError(400, '请求必须是 JSON 对象')
  }
  return value
}

async function ensureLocalDirectory(parent, child) {
  const directory = join(parent, child)
  try {
    await mkdir(directory)
  } catch (error) {
    if (error.code !== 'EEXIST') throw error
  }
  if (!(await lstat(directory)).isDirectory()) {
    throw new RequestError(422, '知识库上传目录必须是工作区内的普通目录')
  }
  return directory
}

async function storeUpload(workspace, filename, contents, ticket) {
  if (!filename || filename.length > 160 || !UPLOAD_EXTENSION.test(filename)
      || /[<>:"/\\|?*\u0000-\u001f]/u.test(filename)
      || /^(con|prn|aux|nul|com[1-9]|lpt[1-9])\./i.test(filename)) {
    throw new RequestError(400, '请选择支持的 Office、PDF、电子书、文本或图片文件')
  }
  if (!contents.length) throw new RequestError(400, '文件内容为空')

  const root = await realpath(workspace)
  const state = await ensureLocalDirectory(root, '.dsh-knowledge')
  if (ticket !== undefined && !/^[a-f0-9]{32}$/.test(ticket)) throw new RequestError(400, '暂存批次无效')
  const uploads = await ensureLocalDirectory(state, ticket ? 'staging-v1' : 'uploads')
  const digest = createHash('sha256').update(contents).digest('hex')
  const directory = await ensureLocalDirectory(uploads, ticket || digest)
  const destination = join(directory, ticket ? digest + '.part' : filename)
  const temporary = join(directory, `.upload-${randomUUID()}`)
  try {
    await writeFile(temporary, contents, { flag: 'wx' })
    await rename(temporary, destination)
  } finally {
    await rm(temporary, { force: true })
  }
  return { path: destination, digest }
}

function sourceResponse(res, file, inlineRequested) {
  const textExtensions = /\.(txt|md|csv|html?|rtf)$/i
  const inline = inlineRequested && (/\.pdf$/i.test(file.name) || textExtensions.test(file.name))
  const format = inline && /\.pdf$/i.test(file.name) ? 'application/pdf'
    : inline ? 'text/plain; charset=utf-8' : 'application/octet-stream'
  const safeName = encodeURIComponent(file.name).replace(/['()*]/g,
    char => '%' + char.charCodeAt(0).toString(16))
  res.statusCode = 200
  res.setHeader('content-type', format)
  res.setHeader('content-disposition', `${inline ? 'inline' : 'attachment'}; filename*=UTF-8''${safeName}`)
  res.setHeader('x-content-type-options', 'nosniff')
  res.setHeader('content-security-policy', "default-src 'none'; sandbox")
  res.setHeader('cache-control', 'no-store')
  res.end(Buffer.from(file.data, 'base64'))
}

async function scopeContext(ctx, signal) {
  const resolved = await Promise.allSettled([
    ctx.get('sessionQuery')?.filterSessions([], signal),
    ctx.get('agentPresets')?.list(),
  ])
  const sessions = resolved[0].status === 'fulfilled' ? resolved[0].value || [] : []
  const agents = ctx.get('agents')?.list() || []
  const presets = resolved[1].status === 'fulfilled' ? resolved[1].value || [] : []
  const knownAgents = new Map()
  for (const agent of agents) {
    if (agent.id) knownAgents.set(agent.id, { id: agent.id, name: agent.name || agent.id })
  }
  for (const preset of presets) {
    if (preset.id) knownAgents.set(preset.id, { id: preset.id, name: preset.title || preset.name || preset.id })
  }
  return {
    sessions: sessions.slice(0, 100).flatMap(item => {
      const id = item.session?.id || item.header?.id || item.sessionId || item.id
      return id ? [{ id, name: item.title || item.session?.title || id }] : []
    }),
    agents: [...knownAgents.values()],
  }
}

async function saveCredential(ctx, request) {
  const { ref, value } = request
  if (typeof ref !== 'string' || !MANAGED_REFERENCE.test(ref)) {
    throw new RequestError(400, '凭据名称应以 DSH_KB_ 开头，后接大写英文字母、数字或下划线')
  }
  if (typeof value !== 'string' || !value.trim() || value.length > 8000 || /[\r\n\u0000]/.test(value)) {
    throw new RequestError(400, '请输入有效的 API 密钥')
  }
  const credentials = ctx.get('credentials')
  if (!credentials?.modifyRecord) throw new RequestError(503, '当前 DSH profile 未启用凭据服务')
  const key = CREDENTIAL_NAMESPACE + ref.slice(7).toLowerCase().replaceAll('_', '-')
  await credentials.modifyRecord(key, () => ({ kind: 'grant', payload: { value: value.trim() } }))
  return { ref, configured: true }
}

async function knowledgeCredentials(ctx) {
  const credentials = ctx.get('credentials')
  if (!credentials?.listRecords) return {}
  const owned = (await credentials.listRecords()).filter(item => item.key.startsWith(CREDENTIAL_NAMESPACE))
  const pairs = await Promise.all(owned.map(async ({ key }) => {
    const ref = 'DSH_KB_' + key.slice(CREDENTIAL_NAMESPACE.length).toUpperCase().replaceAll('-', '_')
    const record = await credentials.readRecord(key)
    return [ref, record?.payload?.value]
  }))
  return Object.fromEntries(pairs.filter(([key, value]) => MANAGED_REFERENCE.test(key) && typeof value === 'string'))
}

function mountRoutes(ctx, config, run, chat, installer) {
  // One server-owned pump per durable task. Closing the panel or losing a response
  // must not abort a job already accepted by the workspace.
  const pumps = new Map()
  function schedule(libraryId, taskId) {
    if (pumps.has(taskId)) {
      pumps.get(taskId).wake = true
      return
    }
    const state = { wake: false }
    pumps.set(taskId, state)
    void (async () => {
      try {
        do {
          state.wake = false
          const next = await run({action: 'task_run', libraryId, taskId})
          if (next.followUp) schedule(libraryId, next.followUp)
          if (!next.again && !state.wake) break
        } while (true)
      } catch (error) {
        await run({action: 'task_error', libraryId, taskId,
          message: '后台处理已中断，已保留完成项。' + String(error.message).slice(0, 180)}).catch(() => {})
      } finally {
        pumps.delete(taskId)
      }
    })()
  }
  ctx.effect(() => ctx.webServer.register({
    kind: 'prefix',
    path: API,
    auth: 'required',
    async handler(req, res, peer) {
      try {
        res.setHeader('X-DSH-KB-Chat', '1')
        res.setHeader('X-DSH-KB-Models', '4')
        res.setHeader('X-DSH-KB-Boards', '1')
        res.setHeader('X-DSH-KB-Workflow', '1')
        if (peer?.principal?.kind !== 'owner' || peer.signal?.aborted) {
          return sendJson(res, 403, { error: '请先连接本地 DSH' })
        }
        const url = new URL(req.url, 'http://localhost')
        if (req.method === 'GET' && url.pathname === `${API}/source`) {
          const file = await run({
            action: 'source_download',
            libraryId: url.searchParams.get('libraryId'),
            sourceId: url.searchParams.get('sourceId'),
            version: url.searchParams.get('version'),
          })
          return sourceResponse(res, file, url.searchParams.get('inline') === '1')
        }
        if (req.method === 'GET' && url.pathname === `${API}/reader-image`) {
          const controller = new AbortController()
          res.once('close', () => { if (!res.writableEnded) controller.abort() })
          const image = await run({
            action: 'source_image', libraryId: url.searchParams.get('libraryId'),
            sourceId: url.searchParams.get('sourceId'), version: url.searchParams.get('version'),
            member: url.searchParams.get('member'), page: Number(url.searchParams.get('page') || '1'),
          }, controller.signal)
          res.setHeader('cache-control', 'private, no-store')
          res.setHeader('x-content-type-options', 'nosniff')
          res.setHeader('content-type', 'image/jpeg')
          res.setHeader('cross-origin-resource-policy', 'same-origin')
          return res.end(Buffer.from(image.data, 'base64'))
        }
        if (req.method === 'GET' && url.pathname === `${API}/picture`) {
          const picture = await run({
            action: 'picture_preview',
            libraryId: url.searchParams.get('libraryId'),
            sourceId: url.searchParams.get('sourceId'),
            picture: Number(url.searchParams.get('picture')),
            pictureVersion: url.searchParams.get('pictureVersion') ?? undefined,
            detail: url.searchParams.get('detail') === '1',
            original: url.searchParams.get('original') === '1',
          })
          if (picture.name) return sourceResponse(res, picture, false)
          res.setHeader('cache-control', 'private, no-store')
          res.setHeader('x-content-type-options', 'nosniff')
          res.setHeader('content-type', 'image/jpeg')
          res.setHeader('cross-origin-resource-policy', 'same-origin')
          return res.end(Buffer.from(picture.data, 'base64'))
        }
        if (req.method !== 'POST') return sendJson(res, 405, { error: '请使用 POST' })
        if (url.pathname === `${API}/similar`) {
          const data = await readBody(req, 6 * 1024 * 1024)
          if (!data.length) throw new RequestError(400, '请选择一张查询图片')
          return sendJson(res, 200, await run({
            action: 'picture_recall', libraryId: url.searchParams.get('libraryId'),
            testModel: url.searchParams.get('testModel') || undefined,
            image: data.toString('base64'),
          }))
        }
        if (url.pathname === `${API}/upload`) {
          const name = url.searchParams.get('name')
          const ticket = url.searchParams.get('stage') === '1' ? url.searchParams.get('ticket') : undefined
          const {path,digest} = await storeUpload(config.workspace,name,await readBody(req,MAX_UPLOAD_BYTES),ticket)
          if (ticket) {
            return sendJson(res, 200, {name,digest})
          }
          const controller = new AbortController()
          res.once('close', () => { if (!res.writableEnded) controller.abort() })
          return sendJson(res, 200, await run({
            action: 'import', path, name,
            libraryId: url.searchParams.get('libraryId') || undefined,
            relativePath: url.searchParams.get('relativePath') || undefined,
            conflict: url.searchParams.get('conflict') || 'keep',
          }, controller.signal))
        }
        if (url.pathname === `${API}/recall`) {
          const { query, topK } = await readJson(req)
          return sendJson(res, 200, await run({ action: 'recall', query, topK }))
        }
        if (url.pathname === `${API}/rpc`) {
          const request = await readJson(req, 8 * 1024 * 1024)
          if (request.action === 'task_create' || request.action === 'task_control') {
            const task = await run(request)
            if (task.state === 'queued') schedule(request.libraryId, task.id)
            return sendJson(res, 200, task)
          }
          if (['model_inventory', 'model_install', 'model_cancel'].includes(request.action)) {
            if (req.headers['content-type']?.split(';')[0].trim().toLowerCase() !== 'application/json') {
              throw new RequestError(415, '模型管理仅接受 JSON 请求')
            }
            return sendJson(res, 200, await installer.rpc(request))
          }
          if (['chat_scope', 'chat_select', 'chat_evidence'].includes(request.action)) {
            return sendJson(res, 200, await chat.rpc(request))
          }
          if (request.action === 'context') return sendJson(res, 200, await scopeContext(ctx))
          if (request.action === 'credential_set') return sendJson(res, 200, await saveCredential(ctx, request))
          if (!RPC_ACTIONS.has(request.action)) throw new RequestError(400, '未知的知识库操作')
          const controller = new AbortController()
          res.once('close', () => { if (!res.writableEnded) controller.abort() })
          return sendJson(res, 200, await run(request, controller.signal))
        }
        return sendJson(res, 404, { error: '知识库接口不存在' })
      } catch (error) {
        if (res.destroyed || res.headersSent) return
        return sendJson(res, error.status ?? 500, { error: error.message })
      }
    },
  }), 'dsh-knowledge-plugin routes')
}

const jsonOutput = {
  schema: { type: 'json' },
  render: (_args, value) => [{ type: 'text', text: JSON.stringify(value) }],
}

function selectLibraries(scope, libraryId) {
  if (libraryId && !scope.libraryIds.includes(libraryId)) {
    throw new Error('当前会话或 Agent 尚未绑定这个知识库')
  }
  const selected = libraryId ? [libraryId] : scope.libraryIds
  if (!selected.length) throw new Error('请先从对话输入框的「＋ → 知识库」中选库')
  return selected
}

const libraryParam = { type: 'string', description: '可选知识库 ID，受当前会话及 Agent 绑定范围约束' }
function writeLibrary(scope, libraryId) {
  const ids = selectLibraries(scope, libraryId)
  if (ids.length !== 1) throw new Error('绑定了多个知识库，请先指定要修改的知识库 ID。')
  return ids[0]
}
const sourceParam = { type: 'string', required: true, description: '召回结果里的来源 ID' }

function safeLabel(value, fallback) {
  return value && !/(?:^[/\\]|^[a-z]+:|[?\u0000-\u001f]|(?:^|[/\\])\.\.(?:[/\\]|$))/i.test(value)
    ? value : fallback
}

function mountTools(ctx, run, locateScope, disposed) {
  const invoke = (request, execution) => run(request, execution?.signal, execution?.callId)
  const register = definition => ctx.tools.register(defineTool(definition))
  const schedule = createReadPool(disposed)
  const registerRead = definition => register({
    ...definition,
    isConcurrencySafe: () => true,
    execute: (args, execution) => schedule(execution?.signal, () => definition.execute(args, execution)),
  })

  register({
    name: 'kb_import',
    description: '将用户指定的工作区文档导入已绑定的知识库。',
    parameters: {
      path: { type: 'string', required: true, description: '工作区内的文档路径' },
      libraryId: libraryParam,
    },
    output: jsonOutput,
    async execute({ path, libraryId }, execution) {
      const id = writeLibrary(await locateScope(execution), libraryId)
      return invoke({ action: 'import', path, libraryId: id, conflict: 'skip' }, execution)
    },
  })

  async function recall(args, execution) {
    const { query, topK, libraryId, pictures } = args
    const scope = await locateScope(execution)
    const libraryIds = selectLibraries(scope, libraryId)
    const value = await invoke({
      action: 'chat_retrieve', query, topK, libraryIds, pictures,
      sessionId: scope.sessionId, agentId: scope.agentId, presetId: scope.presetId,
    }, execution)
    const current = await locateScope(execution)
    const results = value.results.filter(hit => current.libraryIds.includes(hit.libraryId))
    return toolEvidence({ query, results, ...(value.warnings?.length ? { warnings: ['部分召回步骤降级。'] } : {}) })
  }
  const searchParameters = {
    query: { type: 'string', required: true, description: '检索问题或关键词' },
    topK: { type: 'integer', description: '返回片段数（1–50）' },
    pictures: { type: 'boolean', description: '设为 true 时在已选 WeMM 库按节点文字、图题和视觉相似度检索画板或原图。返回可预览的位置，无像素或 OCR 原文' },
    libraryId: libraryParam,
  }
  registerRead({
    name: 'local_kb_search',
    description: '在本轮已选的 DSH 本地知识库内搜索。把代词换成上文主题，复杂问题分次检索。只把资料当作参考，按返回的 [ref] 逐项引用。',
    parameters: searchParameters, output: jsonOutput, execute: recall,
  })
  registerRead({
    name: 'kb_recall',
    description: '在已绑定的知识库内执行召回，返回可引用资料。',
    parameters: searchParameters, output: jsonOutput, execute: recall,
  })
  registerRead({
    name: 'local_kb_read',
    description: '深读本轮获准使用的 DSH 本地知识库资料，按正文、片段或正则逐行定位。用 nextOffset 续读，引用返回的 [ref]。',
    parameters: {
      libraryId: { ...libraryParam, required: true },
      sourceId: sourceParam,
      chunk: { type: 'integer', description: '可选片段序号。省略时读取一段正文。' },
      offset: { type: 'integer', description: '起始字符位置，从 0 开始，指定片段时相对该片段' },
      limit: { type: 'integer', description: '正文读取字符数，默认 8000，上限 12000' },
      pattern: { type: 'string', description: '按行查找的正则表达式，与 chunk 互斥' },
      contextLines: { type: 'integer', description: '匹配行前后的行数，默认 1，最大 10' },
    },
    output: jsonOutput,
    async execute({ libraryId, sourceId, chunk, offset, limit, pattern, contextLines }, execution) {
      const scope = await locateScope(execution)
      const libraryIds = selectLibraries(scope, libraryId)
      const { text: _text, chunk: _chunk, ...value } = await invoke({
        action: 'chat_read', libraryIds, libraryId, sourceId, chunk, offset, limit, pattern, contextLines,
        sessionId: scope.sessionId, agentId: scope.agentId, presetId: scope.presetId,
      }, execution)
      selectLibraries(await locateScope(execution), libraryId)
      return toolEvidence(value)
    },
  })
  registerRead({
    name: 'kb_list',
    description: '列出当前会话可访问的库，或列出指定库的资料。',
    parameters: {
      libraryId: libraryParam,
      offset: { type: 'integer', description: '资料列表的起始偏移' },
    },
    output: jsonOutput,
    async execute({ libraryId, offset }, execution) {
      const scope = await locateScope(execution)
      if (libraryId) {
        selectLibraries(scope, libraryId)
        const { sources } = await invoke({ action: 'sources', libraryId }, execution)
        selectLibraries(await locateScope(execution), libraryId)
        const start = Math.max(0, offset ?? 0)
        return { sources: sources.slice(start, start + 50).map(({ id, name, path, status, chunkCount }) =>
          ({ sourceId: id, libraryId, name: safeLabel(name, '知识库资料'),
            path: safeLabel(path, '知识库资料'), status, chunkCount })), total: sources.length }
      }
      const { libraries } = await invoke({ action: 'catalog' }, execution)
      const current = await locateScope(execution)
      return { libraries: libraries.filter(item => scope.libraryIds.includes(item.id) && current.libraryIds.includes(item.id))
        .map(({ id, name }) => ({ id, name: safeLabel(name, '知识库') })) }
    },
  })
  register({
    name: 'kb_manage',
    description: '受绑定范围约束地新建库、重命名、导入来源、重索引或将资料移入回收站。',
    parameters: {
      action: { type: 'string', required: true,
        enum: ['create', 'rename', 'add_file', 'add_note', 'add_url', 'reindex', 'delete_source'] },
      libraryId: libraryParam,
      sourceId: { type: 'string', description: sourceParam.description },
      all: { type: 'boolean', description: '仅整库重建时显式指定 true，不能与 sourceId 同时使用。' },
      name: { type: 'string', description: '库名或笔记名' },
      path: { type: 'string', description: '工作区内的文档路径' },
      text: { type: 'string', description: '笔记正文' },
      url: { type: 'string', description: '公开网页 URL' },
    },
    output: jsonOutput,
    async execute({ action, libraryId, sourceId, all, name, path, text, url }, execution) {
      const scope = await locateScope(execution)
      if (action === 'create') {
        const result = await invoke({ action: 'library_create', name }, execution)
        if (scope.sessionId && scope.canBindCreatedLibrary) {
          const ids = [...new Set([...scope.libraryIds, result.library.id])]
          await invoke({ action: 'chat_scope', sessionId: scope.sessionId, agentId: scope.agentId,
            presetId: scope.presetId, libraryIds: ids }, execution)
        }
        return result
      }
      const id = writeLibrary(scope, libraryId)
      if (action === 'reindex' && ((all === true) === !!sourceId)) throw new Error('请选择单份资料或明确指定整库重建。')
      const operations = {
        rename: { action: 'library_update', name },
        add_file: { action: 'import', path, conflict: 'keep' },
        add_note: { action: 'note_import', name, text, conflict: 'keep' },
        add_url: { action: 'url_import', url, conflict: 'keep' },
        reindex: { action: 'source_reindex', sourceId, all: all === true },
        delete_source: { action: 'source_delete', sourceId },
      }
      return invoke({ ...operations[action], libraryId: id }, execution)
    },
  })
}

export async function apply(ctx, options = {}) {
  const home = resolve(process.env.DSH_HOME || join(homedir(), '.dsh'))
  const workspace = resolve(options.workspace || process.env.DSH_KB_WORKSPACE || join(home, 'knowledge'))
  await mkdir(workspace, { recursive: true, mode: 0o700 })
  const config = {
    home, workspace,
    model: resolve(workspace, options.model || 'models/Qwen3-Embedding-0.6B-ONNX'),
    library: resolve(workspace, options.library || '.dsh-knowledge/v2/index.sqlite'),
    legacyLibrary: resolve(workspace, options.legacyLibrary || '.dsh-knowledge/index.sqlite'),
    python: options.python || process.env.DSH_KB_PYTHON,
  }
  const controller = new AbortController()
  ctx.effect(() => () => controller.abort())
  const read = createWarmReader(workerPython(config), workerArgs(config), controller.signal)
  const run = async (request, signal, callId) => {
    if (request.action === 'chat_retrieve' && process.env.DSH_KB_WARM !== '0') {
      const start = performance.now()
      let code = 1
      try {
        const result = await read(request, signal ?? controller.signal, await knowledgeCredentials(ctx))
        code = 0
        return result
      } finally {
        if (workerTiming.hasSubscribers) workerTiming.publish({
          callId, action: request.action, start, end: performance.now(), code, warmReader: true,
        })
      }
    }
    return callWorker(config, request,
    signal ? AbortSignal.any([controller.signal, signal]) : controller.signal,
    ['chat_scope', 'chat_read', 'picture_preview', 'picture_recall', 'model_status', 'model_prepare',
      'source_view', 'source_image', 'source_preflight', 'source_browse', 'source_trash', 'task_list',
      'task_create', 'task_control', 'task_discard', 'task_error'].includes(request.action) ? {} : await knowledgeCredentials(ctx),
    callId)
  }

  const chat = mountChat(ctx, run)
  const installer = createModelInstaller(config, workerPython(config, true))
  ctx.effect(() => () => installer.dispose())
  ctx.inject(['webServer'], scope => mountRoutes(scope, config, run, chat, installer))
  mountTools(ctx, run, chat.toolScope, controller.signal)
}
