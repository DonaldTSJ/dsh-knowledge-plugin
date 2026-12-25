// Model management belongs to the authenticated settings panel, never to an agent tool.
import { execFile, spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'

const run = promisify(execFile)
const script = fileURLToPath(new URL('./setup_kb.py', import.meta.url))
const models = new Set(['local', 'qwen4', 'wemm', 'gemma2'])
const active = job => job?.state === 'running' || job?.state === 'cancelling'

function reject(status, message) {
  throw Object.assign(new Error(message), { status })
}

// Do not forward DSH credentials or provider keys to the installer or pip.
function setupEnv() {
  const keep = new Set([
    'PATH', 'HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'PROGRAMDATA', 'PROGRAMFILES',
    'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR', 'COMSPEC', 'PATHEXT', 'LANG', 'LC_ALL',
    'PROCESSOR_ARCHITECTURE', 'NUMBER_OF_PROCESSORS', 'DSH_KB_CPU_ONLY',
    'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY', 'SSL_CERT_FILE', 'SSL_CERT_DIR', 'REQUESTS_CA_BUNDLE',
  ])
  return Object.fromEntries(Object.entries(process.env).filter(([key]) => keep.has(key.toUpperCase())))
}

export function createModelInstaller(config, python) {
  const args = ['-X', 'utf8', '-B', '-u', script, '--workspace', config.workspace, '--model-path', config.model]
  if (config.python) args.push('--external-python')
  const options = { windowsHide: true, env: setupEnv() }
  const lifetime = new AbortController()
  let job = null
  let checking
  let snapshot
  let cancelFile

  async function inspect() {
    try {
      const { stdout } = await run(python, [...args, '--inventory'], {
        ...options, signal: lifetime.signal, timeout: 30_000, maxBuffer: 64 * 1024,
      })
      const result = JSON.parse(stdout)
      if (!Array.isArray(result.models) || result.models.length !== models.size ||
          !result.models.every(row => models.has(row.kind))) throw new Error()
      return result.models
    } catch (error) {
      reject(503, error.code === 'ENOENT' ? '找不到 Python 3.11+，请检查 DSH 的 Python 配置。'
        : '无法读取模型状态，请检查 Python 版本与知识库工作区。')
    }
  }

  function inventory() {
    // Keep polling inexpensive, especially while the virtual environment is being built.
    checking ??= inspect().finally(() => { checking = null })
    return checking
  }

  function start(request, entries) {
    if (lifetime.signal.aborted) reject(503, '知识库正在关闭。')
    if (active(job)) reject(409, '已有模型任务正在进行，请等待完成或取消。')
    const { kind, vulkan = false, check = false } = request
    const row = entries.find(item => item.kind === kind)
    if (!row?.supported) reject(422, row?.reason || '当前环境不支持此模型。')
    const id = randomUUID()
    const marker = join(tmpdir(), 'dsh-kb-cancel-' + id)
    const command = [...args, '--events', '--models', kind, '--cancel-file', marker]
    if (vulkan) command.push('--vulkan')
    if (check) command.push('--check')
    const child = spawn(python, command, { ...options, stdio: ['ignore', 'pipe', 'ignore'] })
    const task = {
      id, kind, vulkan, check, state: 'running', percent: null,
      message: check ? '正在校验本地文件…' : '正在检查安装环境…',
    }
    job = task
    snapshot = entries
    cancelFile = marker
    let last
    // Only parse the installer's event protocol. Never display subprocess logs in the UI.
    const lines = createInterface({ input: child.stdout, crlfDelay: Infinity })
    lines.on('line', line => {
      if (line.length > 4096) return
      let event
      try { event = JSON.parse(line) } catch { return }
      if (typeof event?.message !== 'string') return
      last = event.message.slice(0, 500)
      if (task.state === 'running') {
        task.message = last
        task.percent = Number.isFinite(event.percent) ? Math.max(0, Math.min(100, event.percent)) : null
      }
    })
    child.once('error', () => { last = '无法启动安装进程，请检查 Python 配置。' })
    child.once('close', code => {
      if (task.state === 'cancelling') {
        try { rmSync(marker, { force: true }) } catch {}
      }
      if (code === 0) {
        task.state = 'done'
        task.message = check ? '本地文件校验通过。' : '模型已准备就绪，当前库设置未改变。'
        task.percent = 100
      } else if (code === 130 || task.state === 'cancelling') {
        task.state = 'cancelled'
        task.message = '已取消。完成校验的文件可在下次安装时复用。'
        task.percent = null
      } else {
        task.state = 'failed'
        task.message = code === 1 && last ? last : '模型任务未完成，请检查 Python 环境和网络后重试。'
        task.percent = null
      }
    })
    return { job: task }
  }

  function cancel(id) {
    if (!active(job) || job.id !== id) reject(409, '此模型任务已结束或不存在。')
    if (job.state === 'running') {
      try { writeFileSync(cancelFile, '', { flag: 'wx', mode: 0o600 }) }
      catch (error) {
        if (error.code !== 'EEXIST') reject(500, '取消请求失败，请检查临时目录权限。')
      }
      job.state = 'cancelling'
      job.message = '正在取消，等待当前步骤安全结束…'
    }
    return { job }
  }

  async function rpc(request) {
    if (request.action === 'model_inventory') {
      return { models: active(job) ? snapshot : await inventory(), job }
    }
    if (request.action === 'model_cancel') return cancel(request.id)
    if (request.action !== 'model_install' || !models.has(request.kind) || request.confirm !== true
        || (request.vulkan !== undefined && typeof request.vulkan !== 'boolean')
        || (request.check !== undefined && typeof request.check !== 'boolean')
        || (request.vulkan && !['wemm', 'qwen4'].includes(request.kind))
        || Object.keys(request).some(key => !['action', 'kind', 'confirm', 'vulkan', 'check'].includes(key))) {
      reject(400, '请选择内置模型并确认操作。')
    }
    if (active(job)) reject(409, '已有模型任务正在进行，请等待完成或取消。')
    return start(request, await inventory())
  }

  function dispose() {
    lifetime.abort()
    if (active(job)) cancel(job.id)
  }
  return { rpc, dispose }
}
