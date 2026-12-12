window.__ModuleLoader__.load({
  id: 'dsh-knowledge-plugin',
  factory(require) {
    const { createElement: h, Fragment, useEffect, useId, useLayoutEffect, useRef, useState } = require('react')
    const { createPortal } = require('react-dom')
    const panelId = 'local-knowledge-base'
    const title = '本地知识库'
    const endpoint = '/dsh-knowledge-base/'
    const imageTypes = '.png,.jpg,.jpeg,.webp,.gif,.bmp'
    const fileTypes = imageTypes + ',.pdf,.docx,.doc,.pptx,.xlsx,.xls,.odt,.odp,.ods,.rtf,.md,.txt,.csv,.html,.htm,.epub'
    const extensions = new Set(fileTypes.split(','))
    const fileLimit = 10 * 1024 * 1024

    const processors = [
      ['none', '默认读取'], ['local-doc', '本地文档解析（PaddleOCR）'],
      ['open-mineru', 'Open MinerU（自托管）'], ['paddleocr-vl', 'PaddleOCR-VL API'],
      ['mineru', 'MinerU 云服务'], ['doc2x', 'Doc2X'], ['mistral-ocr', 'Mistral OCR'],
    ]
    const localModels = new Map([
      ['local', 'Qwen3-Embedding-0.6B · ONNX Q8'],
      ['qwen4', 'Qwen3-Embedding-4B · GGUF Q4_K_M'],
      ['wemm', 'WeMM-Embedding-Omni-0.9B · GGUF Q6_K'],
    ])
    const embeddingModels = [...localModels, ['none', '停用'], ['custom', '自定义模型']]
    const rerankModels = [['none', '停用'], ['custom', '自定义重排模型']]
    const statusNames = {
      ready: '就绪', completed: '就绪', failed: '失败', error: '失败',
      queued: '排队中', pending: '待处理', processing: '处理中', indexing: '索引中',
      reading: '解析中', embedding: '索引中', canceled: '已取消', cancelled: '已取消',
    }
    const sourceKinds = { file: '文件', note: '笔记', url: '网页', directory: '目录' }
    const labels = {
      'library-create': '新建知识库', 'library-edit': '管理知识库', 'library-restore': '恢复为新库',
      'group-create': '新建分组', 'group-edit': '管理分组',
    }
    const defaultSettings = () => ({
      processor: { kind: 'none' },
      embedding: { kind: 'local' },
      rerank: { kind: 'none' },
      topK: 10,
      threshold: 0,
      chunkStrategy: 'structured',
      separator: '\\n\\n',
      chunkSize: 1024,
      chunkOverlap: 200,
    })

    function settingsOf(library) {
      return { ...defaultSettings(), ...library?.settings }
    }

    async function request(route, options) {
      const response = await fetch(endpoint + route, {
        ...options, method: 'POST', credentials: 'same-origin',
      })
      const value = await response.json().catch(() => null)
      if (!response.ok) throw new Error(value?.error || '请求失败（HTTP ' + response.status + '）')
      if (value === null) throw new Error('无法读取知识库返回的数据。')
      return value
    }

    function rpc(action, args = {}, signal) {
      return request('rpc', {
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action, ...args }), signal,
      })
    }

    function sourceURL(libraryId, sourceId, inline = false) {
      const params = new URLSearchParams({ libraryId, sourceId })
      if (inline) params.set('inline', '1')
      return endpoint + 'source?' + params
    }

    function Button({ children, kind = 'secondary', ...props }) {
      return h('button', { type: 'button', ...props, 'data-kind': kind }, children)
    }

    function Field({ label, description, children }) {
      return h('label', { className: 'kb-field' },
        h('span', { className: 'kb-field-title' }, label), children,
        description && h('small', { className: 'kb-meta' }, description),
      )
    }

    function TextField({ label, description, ...props }) {
      return h(Field, { label, description }, h('input', props))
    }

    function SelectField({ label, description, options, ...props }) {
      return h(Field, { label, description },
        h('select', props, options.map(([value, name]) => h('option', { key: value, value }, name))),
      )
    }

    function Feedback({ error, message }) {
      return h('div', { className: 'kb-feedback' },
        error && h('p', { className: 'kb-error', role: 'alert' }, error),
        message && h('p', { className: 'kb-meta', role: 'status' }, message),
      )
    }

    function BookIcon({ size = 18 } = {}) {
      return h('svg', {
        width: size, height: size, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor',
        strokeWidth: 1.65, strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': 'true',
      },
      h('path', { d: 'M3.5 5.2c3.4-1 6.2-.6 8.5 1.1 2.3-1.7 5.1-2.1 8.5-1.1v13c-3.4-1-6.2-.6-8.5 1.1-2.3-1.7-5.1-2.1-8.5-1.1z' }),
      h('path', { d: 'M12 6.5v12.7' }))
    }

    function Modal({ title: heading, onClose, children }) {
      const ref = useRef(null)
      useEffect(() => {
        const dialog = ref.current
        if (dialog && !dialog.open) dialog.showModal()
        return () => { if (dialog?.open) dialog.close() }
      }, [])
      return h('dialog', {
        ref, className: 'kb-modal', 'aria-label': heading,
        onCancel: event => { event.preventDefault(); onClose() },
      }, h('div', { className: 'kb-modal-head' },
        h('h2', null, heading), h(Button, { onClick: onClose, 'aria-label': '关闭' }, '关闭')),
      children,
      )
    }

    function CatalogNav({ catalog, activeId, onSelect, onEdit }) {
      const groups = [...catalog.groups, { id: null, name: '未分组' }]
      const groupIds = new Set(catalog.groups.map(group => group.id))
      return h('aside', { className: 'kb-catalog', 'aria-label': '知识库列表' },
        h('div', { className: 'kb-catalog-title' },
          h('h2', null, '知识库'),
          h(Button, { kind: 'primary', onClick: () => onEdit('library-create') }, '新建知识库'),
        ),
        groups.map(group => {
          const libraries = catalog.libraries.filter(library =>
            group.id === null ? !groupIds.has(library.groupId) : library.groupId === group.id)
          if (!group.id && !libraries.length && catalog.groups.length) return null
          return h('section', { className: 'kb-catalog-group', key: group.id ?? 'ungrouped' },
            h('div', { className: 'kb-split kb-group-head' },
              h('span', null, group.name),
              group.id != null && h(Button, {
                kind: 'quiet', onClick: () => onEdit('group-edit', group), 'aria-label': '管理分组 ' + group.name,
              }, '管理'),
            ),
            h('ul', null, libraries.map(library => h('li', { key: library.id },
              h(Button, {
                kind: 'library', onClick: () => onSelect(library.id),
                'aria-current': library.id === activeId ? 'true' : undefined,
              }, h(BookIcon, { size: 15 }), h('span', null, library.name)),
            ))),
          )
        }),
        h(Button, { onClick: () => onEdit('group-create') }, '新建分组'),
      )
    }

    function CatalogEditor({ mode, item, catalog, onClose, onChange }) {
      const group = mode.startsWith('group')
      const editing = mode.endsWith('edit')
      const restoring = mode === 'library-restore'
      const [name, setName] = useState(restoring ? item.name + '（恢复）' : item?.name ?? '')
      const [groupId, setGroupId] = useState(item?.groupId ?? '')
      const orderedItems = group ? catalog.groups : catalog.libraries
      const initialPosition = editing ? orderedItems.findIndex(row => row.id === item.id) + 1 : ''
      const [position, setPosition] = useState(initialPosition)
      const [restoreEmbedding, setRestoreEmbedding] = useState(() => ({ ...item?.settings?.embedding, kind: 'current' }))
      const [confirm, setConfirm] = useState(false)
      const [error, setError] = useState('')
      const [busy, setBusy] = useState(false)
      const section = group ? 'group' : 'library'

      async function mutate(deleting) {
        setBusy(true)
        setError('')
        try {
          let result
          if (deleting) {
            result = await rpc(section + '_delete', { [section + 'Id']: item.id })
          } else {
            const fields = { name: name.trim() }
            if (!group && !restoring) fields.groupId = groupId || null
            if (!restoring && position !== '') fields.position = Number(position) - 1
            if (editing || restoring) fields[section + 'Id'] = item.id
            if (restoring && restoreEmbedding.kind !== 'current') {
              fields.settings = { ...settingsOf(item), embedding: preparedProvider(restoreEmbedding) }
            }
            result = await rpc(section + (restoring ? '_restore' : editing ? '_update' : '_create'), fields)
          }
          const chosen = group ? undefined : result?.library?.id ?? result?.libraryId ?? result?.id
          await onChange(chosen, deleting && !group ? item.id : undefined)
          onClose()
        } catch (failure) {
          setError(failure.message)
        } finally {
          setBusy(false)
        }
      }

      return h(Modal, { title: labels[mode], onClose: () => { if (!busy) onClose() } },
        h('form', { className: 'kb-form', onSubmit: event => { event.preventDefault(); void mutate(false) } },
          h(TextField, {
            label: group ? '分组名称' : '库名称', required: true, maxLength: 120, value: name,
            onChange: e => setName(e.target.value), autoFocus: true,
          }),
          !group && !restoring && h(SelectField, {
            label: '分组', value: groupId, onChange: e => setGroupId(e.target.value),
            options: [['', '未分组'], ...catalog.groups.map(row => [row.id, row.name])],
          }),
          editing && h(TextField, {
            label: '排序位置', type: 'number', min: 1, max: orderedItems.length,
            description: '1 为第一项。',
            value: position, onChange: e => setPosition(e.target.value),
          }),
          restoring && h(ProviderFields, {
            type: 'embedding', label: '恢复时的嵌入模型', value: restoreEmbedding, onChange: setRestoreEmbedding,
            libraryId: item.id, choices: [['current', '沿用原库设置'], ...embeddingModels],
          }),
          h(Feedback, { error }),
          confirm && h('p', { className: 'kb-meta' }, group
            ? '删除该分组？其中的知识库将移至未分组。'
            : '永久删除此库的索引和资料记录？原文件不会被删除。'),
          h('div', { className: 'kb-row' },
            h(Button, { kind: 'primary', type: 'submit', disabled: busy || !name.trim() },
              busy ? '处理中…' : restoring ? '恢复' : editing ? '保存' : '新建'),
            editing && h(Button, {
              kind: 'danger', disabled: busy, onClick: () => confirm ? void mutate(true) : setConfirm(true),
            }, confirm ? '确认删除' : group ? '删除分组' : '删除知识库'),
          ),
        ),
      )
    }

    function preparedProvider(provider) {
      const { dimensions, ...values } = provider
      return dimensions ? { ...values, dimensions: Number(dimensions) } : values
    }

    const modelDescriptions = {
      local: '轻量文本检索 · CPU',
      qwen4: '高精度文本检索 · Windows x64',
      wemm: '文本检索、文字搜图和以图搜图 · Windows x64',
    }
    const modelSize = bytes => bytes >= 1e9 ? (bytes / 1e9).toFixed(2) + ' GB' : Math.ceil(bytes / 1e6) + ' MB'
    const jobActive = job => job?.state === 'running' || job?.state === 'cancelling'
    const failedCheck = (job, kind) => job?.kind === kind && job.check && job.state === 'failed'

    function useModelInventory() {
      const [models, setModels] = useState(null)
      const [job, setJob] = useState(null)
      const [error, setError] = useState('')
      const [pending, setPending] = useState(false)
      const [epoch, setEpoch] = useState(0)
      const refresh = () => setEpoch(n => n + 1)
      const active = jobActive(job)

      // Only the status request belongs to this page. Closing the manager or
      // changing libraries must not stop an installation running on the host.
      useEffect(() => {
        if (pending) return
        const ctrl = new AbortController()
        let timer
        async function poll() {
          try {
            const data = await rpc('model_inventory', {}, ctrl.signal)
            if (ctrl.signal.aborted) return
            setModels(data.models)
            setJob(data.job)
            setError('')
            if (jobActive(data.job)) timer = setTimeout(poll, 1200)
          } catch (failure) {
            if (ctrl.signal.aborted) return
            setError(failure.message)
            if (active) timer = setTimeout(poll, 4000)
          }
        }
        void poll()
        return () => { ctrl.abort(); clearTimeout(timer) }
      }, [epoch, pending, active])

      async function command(action, args) {
        setPending(true)
        try {
          const value = await rpc(action, args)
          setJob(value.job)
        } finally {
          setPending(false)
          refresh()
        }
      }
      return { models, job, active, error, pending, refresh, command }
    }

    function ModelProgress({ job }) {
      const percent = Number.isFinite(job.percent) ? Math.min(100, Math.max(0, job.percent)) : undefined
      return h('div', { className: 'kb-install-progress' },
        h('div', { className: 'kb-split kb-meta' },
          h('span', null, job.state === 'cancelling' ? '正在取消…' : job.message || '正在准备…'),
          percent != null && h('strong', null, Math.floor(percent) + '%')),
        h('progress', { value: percent, max: 100, 'aria-label': '模型准备进度' }))
    }

    function ModelManager({ inventory, target, onSelect }) {
      const { models, job, active, pending, refresh, command } = inventory
      const [open, setOpen] = useState(false)
      const [confirm, setConfirm] = useState(null)
      const [vulkan, setVulkan] = useState(false)
      const [error, setError] = useState('')
      const selected = models?.find(row => row.kind === target)
      const status = selected ? failedCheck(job, target) ? '校验失败'
        : !selected.supported ? '暂不支持' : selected.installed ? '已安装' : '待安装'
        : models && '已安装 ' + models.filter(row => row.installed && !failedCheck(job, row.kind)).length + ' / ' + models.length

      async function submit(action, args) {
        setError('')
        try {
          await command(action, args)
          setConfirm(null)
        } catch (failure) {
          setError(failure.message)
        }
      }
      function close() {
        setOpen(false)
        setConfirm(null)
        setError('')
      }
      function renderModel(model) {
        const { kind, installed, supported, remaining, runtimeReady, depsReady, vulkanReady } = model
        const name = localModels.get(kind)
        const own = job?.kind === kind ? job : null
        const running = jobActive(own)
        const invalid = failedCheck(job, kind)
        const needsVulkan = kind !== 'local' && !vulkanReady
        const review = !active && confirm === kind
        const locked = pending || active
        const install = () => {
          setConfirm(kind)
          setVulkan(installed && needsVulkan)
          setError('')
        }
        const start = check => submit('model_install', { kind, confirm: true, check,
          vulkan: kind !== 'local' && (check ? vulkanReady : vulkan) })
        const state = running ? '处理中' : invalid ? '校验失败' : !supported ? '暂不支持' : installed ? '已安装'
          : remaining ? '待下载' : '待安装依赖'
        return h('li', { key: kind, role: 'group', 'aria-label': name, className: 'kb-model-item' },
          h('div', { className: 'kb-split' },
            h('strong', null, name),
            h('span', { className: 'kb-state', 'data-ready': supported && installed && !invalid }, state)),
          h('p', { className: 'kb-meta' }, modelSize(model.size), ' · ', modelDescriptions[kind],
            kind !== 'local' && vulkanReady && ' · Vulkan 已安装'),
          model.reason && h('p', { className: 'kb-meta' }, model.reason),
          running && h(Fragment, null,
            h(ModelProgress, { job: own }),
            h(Button, { disabled: pending || own.state === 'cancelling',
              onClick: () => void submit('model_cancel', { id: own.id }) }, own.check ? '取消校验' : '取消下载')),
          !running && own && h(Feedback, own.state === 'failed'
            ? { error: own.message || '模型准备失败，请重试。' }
            : { message: own.message || (own.state === 'done' ? '准备完成' : '已取消') }),
          supported && !running && !review && h('div', { className: 'kb-row' },
            installed && !invalid && h(Button, { kind: 'primary', disabled: target === kind || pending,
              onClick: () => { onSelect(kind); close() } }, target === kind ? '已选中' : '选用'),
            installed && h(Button, { disabled: locked, onClick: () => void start(true) }, invalid ? '重新校验' : '校验文件'),
            (!installed || needsVulkan && !invalid) && h(Button, {
              kind: installed ? 'text' : 'primary', disabled: locked, onClick: install,
            }, installed ? '添加 Vulkan' : own?.state === 'failed' ? '重试' : remaining ? '下载模型' : '安装依赖')),
          supported && review && h('div', { className: 'kb-model-review' },
            h('p', { className: 'kb-meta' }, [
              remaining > 0 ? '待下载权重约 ' + modelSize(remaining) : '复用已有权重',
              !depsReady && '安装 Python 依赖',
              kind !== 'local' && !runtimeReady && '安装 CPU 运行时',
              installed && needsVulkan && '安装 Vulkan 加速组件',
            ].filter(Boolean).join('，'), '。下载后校验权重和运行时的 SHA-256。'),
            needsVulkan && !installed && h('label', { className: 'kb-row' },
              h('input', { type: 'checkbox', checked: vulkan, disabled: pending,
                onChange: event => setVulkan(event.target.checked) }), '同时安装 Vulkan 加速组件'),
            h('div', { className: 'kb-row' },
              h(Button, { kind: 'primary', disabled: pending, onClick: () => void start(false) },
                pending ? '正在启动…' : '确认下载'),
              h(Button, { disabled: pending, onClick: () => setConfirm(null) }, '返回'))))
      }

      return h(Fragment, null,
        h('div', { className: 'kb-split' },
          h(Button, { onClick: () => { refresh(); setOpen(true) } }, '模型下载与管理'),
          h('span', { className: 'kb-meta' }, status || (inventory.error ? '检查失败' : '正在检查…'))),
        !open && active && h(Fragment, null,
          h('p', { className: 'kb-meta' }, localModels.get(job.kind)), h(ModelProgress, { job })),
        !open && job?.state === 'failed' && h('p', { className: 'kb-error', role: 'alert' },
          '上次任务失败，请在「模型下载与管理」中查看详情。'),
        open && h(Modal, { title: '模型下载与管理', onClose: close },
          h('div', { className: 'kb-stack' },
            h('p', { className: 'kb-meta' },
              '同一工作区的知识库共享模型。下载可在后台继续。选用模型后，点击「保存设置」才会为当前库建立索引并切换。'),
            h('p', { className: 'kb-meta' },
              '权重来自 Hugging Face。标注的大小仅含模型文件，首次安装可能还需从 PyPI 下载依赖、从 GitHub 下载运行时。'),
            (error || inventory.error) && h('div', { className: 'kb-row' },
              h(Feedback, { error: error || inventory.error }),
              h(Button, { disabled: pending, onClick: () => { setError(''); refresh() } }, '刷新状态')),
            models ? h('ul', { className: 'kb-model-list' }, models.map(renderModel))
              : !inventory.error && h('p', { className: 'kb-meta', role: 'status' }, '正在检查模型…'))))
    }


    function useIndexInfo(libraryId, kind) {
      const [info, setInfo] = useState(null)
      const [problem, setProblem] = useState('')
      const [epoch, setEpoch] = useState(0)
      useEffect(() => {
        setInfo(null)
        setProblem('')
        if (!localModels.has(kind)) return
        const ctrl = new AbortController()
        rpc('model_status', { libraryId, kind }, ctrl.signal)
          .then(data => { if (!ctrl.signal.aborted) setInfo(data) })
          .catch(error => { if (!ctrl.signal.aborted) setProblem(error.message) })
        return () => ctrl.abort()
      }, [libraryId, kind, epoch])
      return { info: info?.kind === kind ? info : null, problem, setInfo, refresh: () => setEpoch(n => n + 1) }
    }

    function IndexInfo({ state, kind }) {
      if (!localModels.has(kind)) return null
      const { info, problem, refresh } = state
      if (problem) return h('div', { className: 'kb-row' },
        h('span', { className: 'kb-error', role: 'alert' }, problem),
        h(Button, { onClick: refresh }, '重新检查'))
      if (!info) return h('p', { className: 'kb-meta', role: 'status' }, '正在检查本地索引…')
      const count = n => n.toLocaleString('zh-CN')
      const stats = [
        info.dimensions + ' 维',
        '文本 ' + count(info.embedded) + (info.embedded < info.chunks ? ' / ' + count(info.chunks) : '') + ' 段',
        kind === 'wemm' && '图片 ' + count(info.pictures) + ' 张',
        kind === 'wemm' && info.placements > 0 && (info.ocrPending
          ? '图片文字已处理 ' + count(info.ocrScanned) + ' / ' + count(info.placements) + ' 处' : '图中文字已索引'),
        info.scanned < info.scanTotal && '检查原件 ' + info.scanned + ' / ' + info.scanTotal,
        info.skipped > 0 && '跳过 ' + info.skipped + ' 处无法解码的图片',
      ].filter(Boolean)
      return h('div', { className: 'kb-index-info', role: 'status' },
        h('p', { className: 'kb-meta' }, h('strong', { 'data-ready': info.ready },
          info.ready ? '索引就绪' : info.active ? '资料处理中' : '待准备'), ' · ', stats.join(' · ')),
        !info.ready && info.chunks + info.scanTotal > 0 && h('progress', {
          value: info.embedded + info.scanned, max: info.chunks + info.scanTotal, 'aria-label': '准备索引进度',
        }),
        !!info.ocrPending && info.ready && (info.ocrAvailable
          ? h('progress', { value: info.ocrScanned, max: info.placements, 'aria-label': '图片文字识别进度' })
          : h('p', { className: 'kb-meta' }, '本机缺少 RapidOCR，未识别的图仍可按画面检索。')),
        info.active > 0 && h(Button, { onClick: refresh }, '刷新进度'),
      )
    }

    function ProviderFields({ type, label, value, choices, onChange, onProbe, probe, libraryId, children }) {
      const [secret, setSecret] = useState('')
      const [credentialStatus, setCredentialStatus] = useState(null)
      const [saving, setSaving] = useState(false)
      const configured = !['none', ...localModels.keys(), 'local-doc', 'current'].includes(value.kind)
      const alias = ['DSH_KB', type, libraryId?.slice(0, 8), value.kind]
        .filter(Boolean).join('_').toUpperCase().replace(/[^A-Z0-9_]/g, '_')
      function field(key, next) { onChange({ ...value, [key]: next }) }
      useEffect(() => { setSecret(''); setCredentialStatus(null) }, [value.kind, value.baseUrl])

      async function saveCredential() {
        const ref = (value.apiKeyEnv || alias).trim()
        if (!/^DSH_KB_[A-Z][A-Z0-9_]{0,63}$/.test(ref)) {
          setCredentialStatus({ error: '请使用以 DSH_KB_ 开头的凭据引用。不同服务请使用独立引用。' })
          return
        }
        setCredentialStatus(null)
        setSaving(true)
        try {
          await rpc('credential_set', { ref, value: secret })
          field('apiKeyEnv', ref)
          setSecret('')
          setCredentialStatus({ message: '凭据已保存到 DSH。请保存库设置以启用引用。' })
        } catch (failure) {
          setCredentialStatus({ error: failure.message })
        } finally {
          setSaving(false)
        }
      }

      return h('fieldset', { className: 'kb-provider' },
        h('legend', null, label),
        h(SelectField, {
          label, options: choices, value: value.kind, disabled: saving,
          onChange: e => onChange({ kind: e.target.value }),
        }),
        children,
        configured && h('div', { className: 'kb-fields' },
          h(TextField, {
            label: label + '服务地址', type: 'url', placeholder: 'https://…', disabled: saving,
            value: value.baseUrl ?? '', onChange: e => field('baseUrl', e.target.value),
          }),
          h(TextField, {
            label: label + '凭据引用', value: value.apiKeyEnv ?? '', disabled: saving,
            onChange: e => field('apiKeyEnv', e.target.value), placeholder: alias,
            description: '支持已有环境变量或 DSH 凭据。同一引用会共享凭据。',
          }),
          h(TextField, {
            label: label + '服务模型', value: value.model ?? '', onChange: e => field('model', e.target.value),
          }),
          type === 'embedding' && h(TextField, {
            label: '嵌入维度', type: 'number', min: 1, value: value.dimensions ?? '',
            onChange: e => field('dimensions', e.target.value), description: '留空时使用服务返回的维度。',
          }),
        ),
        configured && h('div', { className: 'kb-stack' },
          h('div', { className: 'kb-row kb-import-bar' },
            h(TextField, {
              label: label + 'API 密钥', type: 'password', value: secret, disabled: saving, autoComplete: 'new-password',
              onChange: e => setSecret(e.target.value),
            }),
            h(Button, { disabled: saving || !secret.trim(), onClick: () => void saveCredential() },
              saving ? '正在保存凭据…' : '保存凭据'),
          ),
          h(Feedback, credentialStatus ?? {}),
        ),
        value.kind !== 'none' && onProbe && h('div', { className: 'kb-row' },
          h(Button, { disabled: probe?.busy, onClick: onProbe }, probe?.busy ? '检测中…' : '检测' + label),
          probe?.message && h('span', { className: probe.error ? 'kb-error' : 'kb-meta', role: 'status' }, probe.message),
        ),
      )
    }

    async function completeImageText(libraryId, info, signal, onProgress) {
      while (info.ready && info.ocrAvailable && info.ocrPending > 0) {
        signal.throwIfAborted()
        onProgress(info)
        const next = await rpc('model_prepare', { libraryId, kind: 'wemm' }, signal)
        if (next.ocrPending >= info.ocrPending) throw new Error('部分图片文字识别失败。原图仍可检索，可在设置中重试。')
        info = next
      }
      onProgress(info)
    }

    function LibrarySettings({ library, defaultEmbedding, onSave }) {
      const [settings, setSettings] = useState(() => settingsOf(library))
      const [busy, setBusy] = useState(false)
      const [error, setError] = useState('')
      const [message, setMessage] = useState('')
      const [probes, setProbes] = useState({})
      const probeEpoch = useRef({})

      const target = settings.embedding.kind
      const inventory = useModelInventory()
      const candidate = inventory.models?.find(model => model.kind === target)
      const invalid = failedCheck(inventory.job, target)
      const missing = candidate && (invalid || !candidate.supported || !candidate.installed)
      const checking = localModels.has(target) && !inventory.models && !inventory.error
      const state = useIndexInfo(library.id, missing || checking ? null : target)
      const operation = useRef(null)
      const [building, setBuilding] = useState(false)
      useEffect(() => () => operation.current?.abort(), [])

      async function prepareIndex(signal, includeText) {
        if (!localModels.has(target)) return
        const args = { libraryId: library.id, kind: target }
        let info = await rpc('model_status', args, signal)
        state.setInfo(info)
        if (info.active) throw new Error('还有资料正在入库，请在完成后重试。')
        while (!info.ready) {
          signal.throwIfAborted()
          setBuilding(true)
          const next = await rpc('model_prepare', args, signal)
          state.setInfo(next)
          if (!next.ready && next.embedded === info.embedded && next.scanned === info.scanned) {
            throw new Error('未能继续准备索引，请检查模型及资料状态。')
          }
          info = next
        }
        if (target === 'wemm' && includeText && info.ocrPending) {
          setBuilding(true)
          await completeImageText(library.id, info, signal, state.setInfo)
        }
        signal.throwIfAborted()
        setBuilding(false)
      }


      useEffect(() => { setSettings(settingsOf(library)) }, [library])
      function change(key, value) {
        if (['processor', 'embedding', 'rerank'].includes(key)) {
          probeEpoch.current[key] = (probeEpoch.current[key] ?? 0) + 1
          setProbes(old => ({ ...old, [key]: null }))
        }
        setSettings(old => ({ ...old, [key]: value }))
        setMessage('')
      }
      async function probe(key) {
        const tag = (probeEpoch.current[key] ?? 0) + 1
        probeEpoch.current[key] = tag
        setProbes(old => ({ ...old, [key]: { busy: true } }))
        let value
        try {
          const result = await rpc('provider_probe', { type: key, provider: preparedProvider(settings[key]) })
          const available = result.available !== false && result.ok !== false
          value = { message: result.message ?? (available ? ['连接可用', result.device, result.dimensions && result.dimensions + ' 维'].filter(Boolean).join(' · ') : '服务不可用'), error: !available }
        } catch (failure) {
          value = { message: failure.message, error: true }
        }
        if (probeEpoch.current[key] === tag) setProbes(old => ({ ...old, [key]: value }))
      }

      async function save(event, prepareOnly = false) {
        event.preventDefault()
        if (operation.current || missing || checking) return
        setError('')
        setMessage('')
        const values = {
          ...settings, processor: preparedProvider(settings.processor), embedding: preparedProvider(settings.embedding),
          rerank: preparedProvider(settings.rerank), topK: Number(settings.topK), threshold: Number(settings.threshold),
          chunkSize: Number(settings.chunkSize), chunkOverlap: Number(settings.chunkOverlap),
        }
        if (values.chunkOverlap >= values.chunkSize) {
          setError('分块重叠须小于分块大小。')
          return
        }
        const controller = new AbortController()
        operation.current = controller
        setBusy(true)
        try {
          const previous = settingsOf(library)
          const switching = target !== previous.embedding.kind && localModels.has(target)
          const indexingFields = ['processor', 'chunkStrategy', 'separator', 'chunkSize', 'chunkOverlap']
          if (!switching) indexingFields.push('embedding')
          const needsReindex = indexingFields.some(key => JSON.stringify(previous[key]) !== JSON.stringify(values[key]))
          if (prepareOnly || switching || (state.info && !state.info.ready && !state.info.active)) {
            await prepareIndex(controller.signal, prepareOnly)
          }
          if (prepareOnly) {
            setMessage('索引已就绪，当前库的模型保持不变。可在召回测试中试用，或保存设置来切换。')
            return
          }
          controller.signal.throwIfAborted()
          await rpc('library_update', { libraryId: library.id, settings: values }, controller.signal)
          await onSave()
          setMessage(needsReindex ? '已保存 · 分块或解析设置变更后，已有资料需要重新索引。'
            : switching ? '已切换到 ' + localModels.get(target) + '，原索引已保留。' : '已保存设置')
        } catch (failure) {
          if (controller.signal.aborted) {
            setMessage('已暂停准备，已完成的批次会保留，原模型仍然可用。')
            state.refresh()
          } else setError(failure.message)
        } finally {
          operation.current = null
          setBuilding(false)
          setBusy(false)
        }
      }
      function number(key, label, min, max, step = 1) {
        return h(TextField, { key, label, type: 'number', required: true, value: settings[key], min, max, step,
          onChange: e => change(key, e.target.value) })
      }

      return h('form', { className: 'kb-stack', onSubmit: save },
        h('div', { className: 'kb-settings-grid', 'aria-busy': busy, inert: busy ? true : undefined },
          [['processor', '文档处理', processors], ['embedding', '嵌入模型', embeddingModels], ['rerank', '重排模型', rerankModels]]
            .map(([key, label, choices]) => h(ProviderFields, {
              key, type: key, label, choices, value: settings[key], libraryId: library.id,
              onChange: value => change(key, value), probe: probes[key],
              onProbe: key === 'embedding' && (missing || checking) ? null : () => void probe(key),
            }, key === 'embedding' && h(ModelManager, {
              inventory, target, onSelect: kind => change('embedding', { kind }),
            }),
            key === 'embedding' && missing && h('p', { className: 'kb-meta' },
              invalid && candidate.installed ? '模型校验失败，请检查文件后在「模型下载与管理」中重新校验。'
                : candidate.supported ? '请先在「模型下载与管理」中安装此模型，再保存设置。'
                : candidate.reason || '此设备暂不支持该模型。'),
            key === 'embedding' && localModels.has(target) && !missing && !checking && h(Fragment, null,
              h(IndexInfo, { state, kind: target }),
              h('p', { className: 'kb-meta' }, target === 'wemm'
                ? '支持文本和以图搜图。文字搜图会检索 Office 内嵌图片、画板节点文字和附近图题。'
                : '仅检索文本。搜图请使用 WeMM。'),
              h('p', { className: 'kb-meta' }, '本地模型独立建索引，切换时保留原有向量。'),
              state.info && (!state.info.ready || (state.info.ocrAvailable && !!state.info.ocrPending)) && !state.info.active && h(Button, {
                disabled: busy, onClick: e => void save(e, true),
              }, state.info.ready ? '补齐图片文字' : '准备索引'),
            ))),
          h('fieldset', { className: 'kb-provider' }, h('legend', null, '召回与分块'),
            h('div', { className: 'kb-fields' },
              number('topK', 'Top K', 1, 50),
              settings.rerank.kind !== 'none' && number('threshold', '相似度阈值', 0, 1, 0.01),
              h(SelectField, {
                label: '分块策略', value: settings.chunkStrategy, onChange: e => change('chunkStrategy', e.target.value),
                options: [['structured', '智能结构分块'], ['separator', '分隔符分块']],
              }),
              settings.chunkStrategy === 'separator' && h(TextField, {
                label: '自定义分隔符', value: settings.separator, required: true,
                onChange: e => change('separator', e.target.value), description: '可输入 \\n 表示换行。',
              }),
              number('chunkSize', '分块大小（token）', 1, 4096),
              number('chunkOverlap', '分块重叠（token）', 0, 4095),
            ),
          ),
        ),
        h(Feedback, { error, message }),
        building && h('div', { className: 'kb-row' },
          h('span', { className: 'kb-meta' }, '正在本机准备索引，请保留此页面。'),
          h(Button, { onClick: () => operation.current?.abort() }, '暂停准备')),
        h('div', { className: 'kb-row' },
          h(Button, { kind: 'primary', type: 'submit', disabled: busy || !!missing || checking }, busy ? '保存中…' : '保存设置'),
          h(Button, {
            disabled: busy, onClick: () => {
              const model = inventory.models?.find(item => item.kind === 'local')
              setSettings({ ...defaultSettings(), embedding: { kind: model ? model.installed ? 'local' : 'none' : defaultEmbedding } })
              setProbes({})
              setMessage('已恢复默认值，保存后生效。')
            },
          }, '恢复默认'),
        ),
      )
    }


    function selectedFiles(files) {
      return [...files].map(file => ({ file, relativePath: file.webkitRelativePath || file.name }))
    }

    // Chromium reads directories in pages, so a single readEntries call can drop files.
    async function droppedFiles(transfer) {
      const entries = [...transfer.items].map(item => item.webkitGetAsEntry?.()).filter(Boolean)
      if (!entries.length) return selectedFiles(transfer.files)
      async function collect(entry, parents, results) {
        const relativePath = parents ? parents + '/' + entry.name : entry.name
        if (entry.isFile) {
          const file = await new Promise((resolve, reject) => entry.file(resolve, reject))
          results.push({ file, relativePath })
        } else if (entry.isDirectory) {
          const reader = entry.createReader()
          for (;;) {
            const page = await new Promise((resolve, reject) => reader.readEntries(resolve, reject))
            if (!page.length) break
            for (const child of page) await collect(child, relativePath, results)
          }
        }
      }
      const results = []
      for (const entry of entries) await collect(entry, '', results)
      return results
    }

    function StateBadge({ status }) {
      return h('span', { className: 'kb-state', 'data-status': status ?? 'ready' },
        statusNames[status] ?? status ?? '就绪',
      )
    }

    function ChunkCards({ chunks, highlight }) {
      const current = useRef(null)
      useEffect(() => { current.current?.scrollIntoView({ block: 'center' }) }, [highlight, chunks])
      if (!chunks.length) return h('p', { className: 'kb-empty' }, '此资料还没有可查看的分块。')
      return h('ol', { className: 'kb-chunks' }, chunks.map((chunk, index) =>
        h('li', {
          key: chunk.id ?? chunk.chunk ?? index,
          ...(highlight != null && chunk.chunk === highlight ? { ref: current, 'aria-current': 'true' } : {}),
        },
          h('div', { className: 'kb-meta' },
            [chunk.page != null ? '第 ' + chunk.page + ' 页' : null, '片段 ' + (chunk.chunk ?? chunk.number ?? index + 1)]
              .filter(Boolean).join(' · '),
          ),
          h('p', { className: 'kb-snippet' }, chunk.text ?? chunk.content),
        ),
      ))
    }


    function pictureURL(libraryId, sourceId, picture, detail = false) {
      return endpoint + 'picture?' + new URLSearchParams({ libraryId, sourceId, picture, detail: detail ? '1' : '0' })
    }

    function PictureView({ libraryId, sourceId, pictures, selected, match }) {
      const [position, setPosition] = useState(() => Math.max(0, pictures.findIndex(pic => pic.picture === selected)))
      const [zoom, setZoom] = useState(false)
      const [marked, setMarked] = useState(true)
      const [error, setError] = useState('')
      const stage = useRef(null)
      const item = pictures[position]
      const box = item?.picture === selected && match?.box
      const hasBox = Array.isArray(box) && box.length === 4 && box.every(Number.isFinite) &&
        box[0] >= 0 && box[1] >= 0 && box[2] > box[0] && box[3] > box[1] &&
        box[2] <= item.width && box[3] <= item.height

      function center() {
        const el = stage.current
        if (!el) return
        if (!zoom) {
          el.scrollTo(0, 0)
          return
        }
        if (!hasBox || !marked) return
        el.scrollTo(
          el.scrollWidth * (box[0] + box[2]) / (2 * item.width) - el.clientWidth / 2,
          el.scrollHeight * (box[1] + box[3]) / (2 * item.height) - el.clientHeight / 2,
        )
      }
      useLayoutEffect(center, [position, zoom, marked])

      function navigate(index) {
        setPosition(index)
        setZoom(false)
        setMarked(true)
        setError('')
      }
      if (!item) return h('p', { className: 'kb-empty' }, '这份资料暂无可预览的图片。')
      const natural = item.width
      const width = zoom ? natural + 'px' : 'min(100%, ' + natural + 'px, ' + 58 * item.width / item.height + 'vh)'
      return h('div', { className: 'kb-stack' },
        h('div', { className: 'kb-split' },
          h('p', { className: 'kb-meta' }, item.location, ' · ', item.width, ' × ', item.height),
          h('div', { className: 'kb-row' },
            h(Button, { disabled: position === 0, onClick: () => navigate(position - 1) }, '上一张'),
            h('span', { className: 'kb-meta' }, (position + 1) + ' / ' + pictures.length),
            h(Button, { disabled: position + 1 === pictures.length, onClick: () => navigate(position + 1) }, '下一张'),
            hasBox && h(Button, { onClick: () => setMarked(!marked) }, marked ? '隐藏标注' : '显示标注'),
            h(Button, { onClick: () => setZoom(!zoom) }, zoom ? '适应窗口' : '放大查看'),
            h('a', { className: 'kb-link-button', href: pictureURL(libraryId, sourceId, item.picture) + '&original=1',
              download: true }, '下载原图'),
          ),
        ),
        item.picture === selected && match?.kind && h(PictureMatch, { match }),
        h('div', { className: 'kb-lightbox', 'data-zoom': zoom, key: item.picture, ref: stage },
          h('div', { className: 'kb-picture-frame', style: { width, aspectRatio: item.width + ' / ' + item.height } },
            h('img', { src: pictureURL(libraryId, sourceId, item.picture, true), alt: '资料图片 ' + item.picture,
              onLoad: center, onError: () => setError('图片不可用，请刷新资料或下载原件查看。') }),
            hasBox && marked && !error && h('span', { className: 'kb-picture-marker', 'aria-label': '图中文字命中位置',
              style: { left: 100 * box[0] / item.width + '%', top: 100 * box[1] / item.height + '%',
                width: 100 * (box[2] - box[0]) / item.width + '%', height: 100 * (box[3] - box[1]) / item.height + '%' } }),
          ),
          error && h('p', { role: 'alert', className: 'kb-error' }, error),
        ),
      )
    }

    function PictureMatch({ match }) {
      const label = { ocr: '图中文字', ocrVariant: '图中文字近似匹配', caption: '附近图题', filename: '文件名' }
      return h('div', { className: 'kb-picture-match' },
        h('strong', null, label[match.kind]), ' ', match.text,
        match.caption && h('p', { className: 'kb-meta' }, match.caption),
      )
    }

    function PictureResults({ hits, onOpen }) {
      if (!hits.length) return h('p', { className: 'kb-empty' },
        '当前库没有可检索的图片。可导入 PNG、JPEG、WebP 或带有图片的 DOCX、PPTX、XLSX 资料。')
      return h(Fragment, null,
        h('p', { className: 'kb-meta' }, hits.some(item => item.match)
          ? '优先显示匹配文字或图题的图片。分数是 WeMM 视觉相似度。点开整图可核对识别结果。'
          : '按 WeMM 视觉相似度排列。点击缩略图查看整图。'),
        h('ol', { className: 'kb-gallery' }, hits.map((item, i) => h('li', { key: item.sourceId + ':' + item.picture },
          h(Button, { className: 'kb-thumb', 'aria-label': '查看相似图片 ' + (i + 1),
            onClick: () => onOpen(item.sourceId, 'pictures', item.picture, item.match) },
            h('img', { src: pictureURL(item.libraryId, item.sourceId, item.picture), loading: 'lazy',
              alt: item.location + ' · 图 ' + item.picture }),
          ),
          h('div', { className: 'kb-split' },
            h('strong', { className: 'kb-score' }, '#' + (i + 1) + ' · ' + Number(item.score).toFixed(4)),
            h('span', { className: 'kb-meta' }, item.width + ' × ' + item.height),
          ),
          item.match && h(PictureMatch, { match: item.match }),
          h(Button, { kind: 'text', onClick: () => onOpen(item.sourceId, 'preview', item.picture, item.match) }, item.path),
          h('p', { className: 'kb-meta' }, item.location, ' · 图 ', item.picture,
            item.occurrences > 1 ? ' · 共 ' + item.occurrences + ' 处' : ''),
          item.otherLocations?.length > 0 && h('details', { className: 'kb-duplicates' },
            h('summary', null, '查看同图的其他位置'),
            item.otherLocations.map(place => h(Button, { kind: 'text', key: place.sourceId + ':' + place.picture,
              onClick: () => onOpen(place.sourceId, 'pictures', place.picture, item.match?.box ? { box: item.match.box } : null) },
              place.path + ' · ' + place.location + ' · 图 ' + place.picture)),
          ),
        ))),
      )
    }

    function SourceDetail({ libraryId, sourceId, initialTab, highlight, picture, match, onClose }) {
      const [view, setView] = useState(null)
      const [error, setError] = useState('')
      const [tab, setTab] = useState(initialTab ?? 'preview')
      useEffect(() => {
        const controller = new AbortController()
        let timer
        async function refresh() {
          try {
            const value = await rpc('source_get', { libraryId, sourceId }, controller.signal)
            if (controller.signal.aborted) return
            setView(value)
            if (['reading', 'embedding'].includes(value.source.status)) timer = setTimeout(refresh, 1500)
          } catch (failure) {
            if (!controller.signal.aborted) setError(failure.message)
          }
        }
        void refresh()
        return () => { controller.abort(); clearTimeout(timer) }
      }, [libraryId, sourceId])
      const source = view?.source
      const indexing = ['reading', 'embedding'].includes(source?.status)
      const name = source?.name ?? source?.path ?? '资料详情'
      const original = sourceURL(libraryId, sourceId)
      const inline = /\.(pdf|txt|md|csv|html?)$/i.test(name) && source?.canDownload !== false
      return h(Modal, { title: name, onClose },
        h(Feedback, { error }),
        !view && !error && h('p', { className: 'kb-meta', role: 'status' }, '正在读取资料…'),
        view && h('div', { className: 'kb-stack' },
          h('p', { className: 'kb-meta' }, source.path ?? source.url ?? ''),
          h('div', { className: 'kb-toolbar' },
            [['preview', '原文预览'], ['text', '解析正文'], ['chunks', 'Chunks'],
              ...(view.pictures?.length ? [['pictures', '图片 · ' + view.pictures.length]] : [])].map(([id, label]) =>
              h(Button, { key: id, kind: 'quiet', 'aria-pressed': tab === id, onClick: () => setTab(id) }, label)),
            source.canDownload !== false && h('a', { className: 'kb-link-button', href: original, download: name }, '下载原件'),
          ),
          tab === 'preview' && (inline
            ? h('iframe', { className: 'kb-preview', title: '原文预览', sandbox: '', src: sourceURL(libraryId, sourceId, true) })
            : h('p', { className: 'kb-meta' }, source.canDownload !== false
              ? '可下载原件，或切换到解析正文查看。' : '此资料暂无原件，可切换到解析正文查看。')),
          tab === 'pictures' && h(PictureView, { libraryId, sourceId, pictures: view.pictures ?? [], selected: picture, match }),
          tab === 'text' && h('pre', { className: 'kb-text' }, view.text || '没有可显示的解析正文。'),
          tab === 'chunks' && (indexing
            ? h('p', { className: 'kb-meta', role: 'status' }, '正在建立索引，完成后会自动显示分块。')
            : h(ChunkCards, { chunks: view.chunks ?? [], highlight })),
        ),
      )
    }

    function SourcePanel({ library, onOpen }) {
      const [sources, setSources] = useState([])
      const [choices, setChoices] = useState([])
      const [importMode, setImportMode] = useState('file')
      const [conflict, setConflict] = useState('replace')
      const [name, setName] = useState('')
      const [note, setNote] = useState('')
      const [url, setUrl] = useState('')
      const [progress, setProgress] = useState(null)
      const [error, setError] = useState('')
      const [message, setMessage] = useState('')
      const [selection, setSelection] = useState([])
      const [confirm, setConfirm] = useState(null)
      const [rename, setRename] = useState(null)
      const [busy, setBusy] = useState(false)
      const [over, setOver] = useState(false)
      const pending = useRef(null)
      const picker = useRef(null)
      const directory = useRef(null)
      const libraryId = library.id
      const fresh = useRef(0)
      const refreshing = useRef(0)
      const operationTargets = useRef(null)

      async function refresh(signal) {
        const tag = ++fresh.current
        refreshing.current++
        try {
          const value = await rpc('sources', { libraryId }, signal)
          if (tag === fresh.current && !signal?.aborted) {
            const next = value.sources ?? []
            const ids = new Set(next.map(source => source.id))
            setSources(next)
            setSelection(previous => previous.filter(id => ids.has(id)))
          }
        } finally {
          refreshing.current--
        }
      }

      useEffect(() => {
        const controller = new AbortController()
        refresh(controller.signal).catch(failure => { if (!controller.signal.aborted) setError(failure.message) })
        return () => { controller.abort(); pending.current?.abort(); fresh.current++ }
      }, [libraryId])

      const activeSources = sources.some(source => ['reading', 'embedding', 'processing', 'queued', 'indexing'].includes(source.status))
      useEffect(() => {
        if (!busy && !activeSources) return
        const controller = new AbortController()
        // A poll started during the final import refresh would supersede it,
        // then get aborted by the busy -> idle transition.
        const id = setInterval(() => {
          if (!refreshing.current) void refresh(controller.signal).catch(() => {})
        }, 1700)
        return () => { clearInterval(id); controller.abort() }
      }, [busy, activeSources, libraryId])

      function mark(id, checked) {
        setSelection(old => checked ? [...old.filter(item => item !== id), id] : old.filter(item => item !== id))
      }

      async function run(work, sourceIds = null) {
        if (pending.current) return
        const controller = new AbortController()
        pending.current = controller
        operationTargets.current = sourceIds
        setError('')
        setMessage('')
        setBusy(true)
        try {
          const output = await work(controller.signal)
          setMessage(output)
        } catch (failure) {
          if (controller.signal.aborted) setMessage('已取消当前操作，先前已完成的资料仍在库中。')
          else setError(failure.message)
        } finally {
          try { await refresh() } catch (failure) {
            setError(previous => previous || '资料列表刷新失败，' + failure.message)
          }
          if (pending.current === controller) pending.current = null
          operationTargets.current = null
          setProgress(null)
          setBusy(false)
        }
      }

      async function acceptDrop(event) {
        event.preventDefault()
        setOver(false)
        if (busy) return
        try {
          const files = await droppedFiles(event.dataTransfer)
          setChoices(previous => {
            const paths = new Set(previous.map(row => row.relativePath))
            return [...previous, ...files.filter(row => {
              if (paths.has(row.relativePath)) return false
              paths.add(row.relativePath)
              return true
            })]
          })
        } catch (failure) {
          setError(failure.message)
        }
      }

      function importSelection(event) {
        event.preventDefault()
        void run(async signal => {
          if (importMode === 'note') {
            const value = await rpc('note_import', { libraryId, name: name.trim(), text: note, conflict }, signal)
            setName('')
            setNote('')
            return (value.name ?? '笔记') + '已导入'
          }
          if (importMode === 'url') {
            await rpc('url_import', { libraryId, url: url.trim(), conflict }, signal)
            setUrl('')
            return '网页已导入'
          }

          let imported = 0
          const errors = []
          const retry = []
          for (const [index, row] of choices.entries()) {
            if (signal.aborted) { retry.push(...choices.slice(index)); break }
            const { file, relativePath } = row
            setProgress({ index, count: choices.length, filename: relativePath })
            try {
              const extension = /\.[^.]+$/.exec(file.name.toLowerCase())?.[0]
              if (!extensions.has(extension)) throw new Error('暂不支持此文件格式')
              if (file.size > fileLimit) throw new Error('文件超过 10 MiB')
              if (!file.size) throw new Error('空文件')
              const params = new URLSearchParams({ name: file.name, libraryId, relativePath, conflict })
              await request('upload?' + params, { body: file, signal, headers: { 'Content-Type': 'application/octet-stream' } })
              imported++
            } catch (failure) {
              if (signal.aborted) {
                retry.push(...choices.slice(index))
                break
              }
              errors.push(relativePath + '：' + failure.message)
              retry.push(row)
            }
          }
          setChoices(retry)
          if (picker.current) picker.current.value = ''
          if (directory.current) directory.current.value = ''
          if (errors.length) setError(errors.join('\n'))
          if (imported && !signal.aborted && settingsOf(library).embedding.kind === 'wemm') {
            const info = await rpc('model_status', { libraryId, kind: 'wemm' }, signal)
            await completeImageText(libraryId, info, signal, next => {
              if (next.ocrPending) setProgress({ index: next.ocrScanned, count: next.placements, filename: '正在识别图中文字' })
            })
          }
          return (signal.aborted ? '已取消，' : '') + '已导入 ' + imported + ' / ' + choices.length + ' 份资料。'
        })
      }

      function sourceAction(action, sourceIds) {
        setConfirm(null)
        void run(async signal => {
          const results = await rpc(action, { libraryId, sourceIds }, signal)
          const failed = results.failed ?? results.errors ?? results.results?.filter(row => row.error)
          if (Array.isArray(failed) && failed.length) {
            setError(failed.map(error => error.error ?? error.message ?? String(error)).join('\n'))
          }
          return action === 'source_delete' ? '已移除所选资料'
            : failed?.length ? '重新索引完成，部分资料处理失败。' : '重新索引完成'
        }, sourceIds)
      }

      async function cancel(sourceId) {
        try {
          await rpc('source_cancel', { libraryId, sourceId })
          await refresh()
        } catch (failure) { setError(failure.message) }
      }

      function cancelOperation() {
        const ids = operationTargets.current
        const expected = progress?.filename || (importMode === 'note' ? name.trim() : importMode === 'url' ? url.trim() : null)
        const activeIds = sources.filter(source => ['reading', 'embedding', 'processing', 'queued', 'indexing'].includes(source.status)
          && (ids ? ids.includes(source.id) : expected && [source.path, source.name, source.originalPath].includes(expected)))
          .map(source => source.id)
        pending.current?.abort()
        if (activeIds.length) {
          rpc('source_cancel', { libraryId, sourceIds: activeIds }).then(() => refresh())
            .catch(failure => setError(failure.message))
        }
      }

      function renameSource(event) {
        event.preventDefault()
        const current = rename
        if (!current?.name.trim()) return
        void run(async signal => {
          await rpc('source_rename', { libraryId, sourceId: current.id, name: current.name.trim() }, signal)
          setRename(null)
          return '资料名称已更新'
        })
      }

      const disabled = busy || (importMode === 'file' ? !choices.length : importMode === 'note' ? !(name.trim() && note.trim()) : !url.trim())
      const fileChoice = h('div', {
        className: 'kb-drop', 'data-over': over || undefined,
        onDragOver: event => { event.preventDefault(); if (!busy) setOver(true) },
        onDragLeave: () => setOver(false), onDrop: event => void acceptDrop(event),
      },
      h('div', { className: 'kb-row' },
        h('input', {
          ref: picker, type: 'file', accept: fileTypes, multiple: true, disabled: busy,
          'aria-label': '选择文档', onChange: e => setChoices(selectedFiles(e.target.files ?? [])),
        }),
        h('input', {
          ref: directory, type: 'file', webkitdirectory: '', multiple: true, disabled: busy,
          'aria-label': '选择目录', onChange: e => setChoices(selectedFiles(e.target.files ?? [])),
        }),
      ),
      h('p', { className: 'kb-meta' }, '可拖入文件或目录，单文件最多 10 MiB。' + (settingsOf(library).embedding.kind === 'wemm'
        ? '支持独立图片及 DOCX、XLSX、PPTX 中的内嵌图片。' : '图片原件会保留，选择 WeMM 后可建立图片索引。')),
      choices.length > 0 && h('details', { className: 'kb-files' },
        h('summary', null, '已选择 ' + choices.length + ' 份文件'),
        h('ul', null, choices.map((row, index) => h('li', { key: row.relativePath + ':' + index },
          h('span', null, row.relativePath),
          h(Button, { kind: 'quiet', disabled: busy, onClick: () => setChoices(items => items.filter((_, i) => i !== index)),
            'aria-label': '移除 ' + row.relativePath }, '移除'),
        ))),
      ),
      )

      return h('div', { className: 'kb-stack', 'aria-label': '资料' },
        h('section', { className: 'kb-section' },
          h('h2', null, '导入资料'),
          h('form', { className: 'kb-form', onSubmit: importSelection },
            h('div', { className: 'kb-toolbar', 'aria-label': '资料来源' },
              [['file', '文件与目录'], ['note', '笔记'], ['url', '网页 URL']].map(([id, label]) =>
                h(Button, { key: id, kind: 'quiet', disabled: busy, 'aria-pressed': importMode === id,
                  onClick: () => setImportMode(id) }, label)),
            ),
            importMode === 'file' ? fileChoice : importMode === 'note'
              ? h('div', { className: 'kb-form' },
                h(TextField, { label: '笔记标题', value: name, required: true, onChange: e => setName(e.target.value) }),
                h(Field, { label: '笔记正文（支持 Markdown）' },
                  h('textarea', { value: note, rows: 6, required: true, onChange: e => setNote(e.target.value) })),
              )
              : h(TextField, { label: '网页 URL', value: url, type: 'url', required: true, placeholder: 'https://…',
                onChange: e => setUrl(e.target.value) }),
            h('div', { className: 'kb-row kb-import-bar' },
              h(SelectField, { label: '同名资料', value: conflict, disabled: busy,
                onChange: e => setConflict(e.target.value), options: [['replace', '替换已有资料'], ['keep', '同时保留']] }),
              h(Button, { kind: 'primary', type: 'submit', disabled }, busy ? '处理中…' : '导入'),
              busy && h(Button, { onClick: cancelOperation }, '取消当前操作'),
            ),
            progress && h('div', { className: 'kb-progress', role: 'status' },
              h('progress', { value: progress.index, max: progress.count, 'aria-label': '批量导入进度' }),
              h('span', null, (progress.index + 1) + ' / ' + progress.count + ' · ' + progress.filename),
            ),
          ),
          h(Feedback, { error, message }),
        ),
        h('section', { className: 'kb-section' },
          h('div', { className: 'kb-split' },
            h('h2', null, '资料列表'),
            h('div', { className: 'kb-row' },
              selection.length > 0 && h(Button, { disabled: busy, onClick: () => sourceAction('source_reindex', selection) }, '批量重新索引'),
              selection.length > 0 && h(Button, { kind: 'danger', disabled: busy, onClick: () => setConfirm([...selection]) }, '删除所选'),
              h(Button, { onClick: () => void refresh().catch(failure => setError(failure.message)) }, '刷新'),
            ),
          ),
          sources.length
            ? h('div', { className: 'kb-table-wrap' },
              h('table', { className: 'kb-table' },
                h('thead', null, h('tr', null,
                  h('th', { scope: 'col' }, h('input', { type: 'checkbox', 'aria-label': '选择全部资料',
                    checked: sources.length === selection.length,
                    onChange: e => setSelection(e.target.checked ? sources.map(source => source.id) : []) })),
                  h('th', { scope: 'col' }, '资料'), h('th', { scope: 'col' }, '状态'), h('th', { scope: 'col' }, '操作'),
                )),
                h('tbody', null, sources.map(source => {
                  const sourceName = source.name ?? source.path ?? source.url
                  const path = source.relativePath ?? source.path ?? source.url
                  const running = ['reading', 'embedding', 'processing', 'queued', 'indexing'].includes(source.status)
                  return h('tr', { key: source.id },
                    h('td', null, h('input', { type: 'checkbox', 'aria-label': '选择资料 ' + sourceName,
                      checked: selection.includes(source.id), onChange: e => mark(source.id, e.target.checked) })),
                    h('td', null,
                      h('button', { type: 'button', 'data-kind': 'text', className: 'kb-source-name',
                        onClick: () => onOpen(source.id, 'preview') }, sourceName),
                      h('div', { className: 'kb-meta' }, [sourceKinds[source.kind], path !== sourceName ? path : null].filter(Boolean).join(' · ')),
                    ),
                    h('td', null,
                      h(StateBadge, { status: source.status }),
                      !!source.chunkCount && h('div', { className: 'kb-meta' }, source.chunkCount + ' 个片段'),
                      (source.error || source.errorMessage) && h('p', { className: 'kb-meta' }, source.error || source.errorMessage),
                    ),
                    h('td', null, h('div', { className: 'kb-row kb-table-actions' },
                      h(Button, { kind: 'quiet', onClick: () => onOpen(source.id, 'text'), 'aria-label': '查看 ' + sourceName }, '查看'),
                      h(Button, { kind: 'quiet', disabled: busy, 'aria-label': '重命名资料 ' + sourceName,
                        onClick: () => setRename({ id: source.id, name: sourceName }) }, '重命名'),
                      running
                        ? h(Button, { kind: 'quiet', onClick: () => void cancel(source.id) }, '取消')
                        : ['failed', 'canceled', 'cancelled', 'error'].includes(source.status)
                          ? h(Button, { kind: 'quiet', disabled: busy, onClick: () => sourceAction('source_retry', [source.id]),
                            'aria-label': '重试 ' + sourceName }, '重试')
                          : h(Button, { kind: 'quiet', disabled: busy, onClick: () => sourceAction('source_reindex', [source.id]),
                            'aria-label': '重新索引 ' + sourceName }, '重新索引'),
                      h(Button, { kind: 'quiet', disabled: busy, onClick: () => setConfirm([source.id]),
                        'aria-label': '删除资料 ' + sourceName }, '删除'),
                    )),
                  )
                })),
              ),
            )
            : h('p', { className: 'kb-empty' }, '此库还没有资料。导入后可查看正文和索引状态。'),
        ),
        confirm && h(Modal, { title: '删除资料', onClose: () => setConfirm(null) },
          h('p', null, '删除所选 ' + confirm.length + ' 份资料的库内记录和检索索引？'),
          h('div', { className: 'kb-row' },
            h(Button, { onClick: () => setConfirm(null) }, '返回'),
            h(Button, { kind: 'danger', onClick: () => sourceAction('source_delete', confirm) }, '确认删除'),
          ),
        ),
        rename && h(Modal, { title: '重命名资料', onClose: () => { if (!busy) setRename(null) } },
          h('form', { className: 'kb-form', onSubmit: renameSource },
            h(TextField, { label: '资料名称', required: true, maxLength: 200, value: rename.name,
              autoFocus: true, onChange: e => setRename(old => ({ ...old, name: e.target.value })) }),
            h(Feedback, { error }),
            h(Button, { kind: 'primary', type: 'submit', disabled: busy || !rename.name.trim() }, '保存'),
          ),
        ),
      )
    }



    function RecallPanel({ library, onOpen, onSettings }) {
      const [query, setQuery] = useState('')
      const [result, setResult] = useState(null)
      const [history, setHistory] = useState([])
      const [error, setError] = useState('')
      const [busy, setBusy] = useState(false)
      const operation = useRef(null)
      const libraryId = library.id
      const { topK, embedding } = settingsOf(library)
      const current = embedding.kind
      const [target, setTarget] = useState(current)
      const [mode, setMode] = useState('text')
      const [image, setImage] = useState(null)
      const [imageURL, setImageURL] = useState('')
      const [matchText, setMatchText] = useState(true)
      const state = useIndexInfo(libraryId, target)
      const options = [...localModels]
      if (!localModels.has(current)) options.unshift([current, current === 'none' ? '关键词' : '自定义模型'])
      const similar = mode === 'similar'
      const visual = target === 'wemm'
      const unavailable = localModels.has(target) && target !== current && !state.info?.ready
      const modelOptions = options.map(([key, label]) => [key, label + (key === current ? ' · 当前库' : '')])

      useEffect(() => {
        if (!image) { setImageURL(''); return }
        const url = URL.createObjectURL(image)
        setImageURL(url)
        return () => URL.revokeObjectURL(url)
      }, [image])

      function selectImage(file) {
        if (!file || busy) return
        setResult(null)
        setError('')
        if (!/^image\/(png|jpeg|webp|bmp|gif)$/i.test(file.type) || !file.size || file.size > 6 * 1024 * 1024) {
          setImage(null)
          setError('请选择 6 MiB 内的 PNG、JPEG、WebP、BMP 或 GIF 图片。')
        } else setImage(file)
      }

      function choose(model, nextMode) {
        setTarget(model)
        setMode(nextMode)
        setImage(null)
        setResult(null)
        setError('')
      }

      async function loadHistory(signal) {
        const value = await rpc('history', { libraryId }, signal)
        if (!signal?.aborted) setHistory(value.history ?? [])
      }

      useEffect(() => {
        const controller = new AbortController()
        loadHistory(controller.signal).catch(failure => { if (!controller.signal.aborted) setError(failure.message) })
        return () => { controller.abort(); operation.current?.abort() }
      }, [libraryId])

      async function search(input) {
        const text = input.trim()
        if (operation.current || unavailable || (similar ? !image : !text)) return
        const controller = new AbortController()
        operation.current = controller
        const { signal } = controller
        setBusy(true)
        setQuery(text)
        setError('')
        setResult(null)
        try {
          const args = { libraryId }
          if (target !== current) args.testModel = target
          if (similar) {
            setResult(await request('similar?' + new URLSearchParams(args), {
              body: image, headers: { 'Content-Type': 'application/octet-stream' }, signal,
            }))
          } else if (mode === 'pictures') {
            setResult(await rpc('picture_recall', { ...args, query: text, topK, matchText }, signal))
          } else {
            setResult(await rpc('recall', { ...args, query: text, topK, recordHistory: true }, signal))
            await loadHistory(signal)
          }
        } catch (failure) {
          if (!signal.aborted) setError(failure.message)
        } finally {
          operation.current = null
          if (!signal.aborted) setBusy(false)
        }
      }

      async function changeHistory(action, query) {
        try {
          await rpc(action, { libraryId, query })
          await loadHistory()
        } catch (failure) {
          setError(failure.message)
        }
      }

      return h('div', { className: 'kb-stack' },
        h('section', { className: 'kb-section' },
          h('div', { className: 'kb-split' },
            h('h2', null, '召回测试'),
            h(Button, { kind: 'text', onClick: onSettings, disabled: busy }, '更改库模型'),
          ),
          h('div', { className: 'kb-test-head' },
            h(SelectField, { label: '测试模型', value: target, disabled: busy, options: modelOptions,
              onChange: e => choose(e.target.value, 'text') }),
            h('div', null, h(IndexInfo, { state, kind: target }),
              h('p', { className: 'kb-meta' }, '此处切换仅影响本次测试。保存库设置后，对话才会使用新模型。')),
          ),
          visual ? h('div', { className: 'kb-toolbar', 'aria-label': '检索方式' },
            [['text', '文本检索'], ['pictures', '文字搜图'], ['similar', '以图搜图']].map(([key, label]) =>
              h(Button, { key, kind: 'quiet', disabled: busy, 'aria-pressed': mode === key,
                onClick: () => choose(target, key) }, label)),
          ) : h('div', { className: 'kb-row' },
            h(Button, { onClick: () => choose('wemm', 'pictures'), disabled: busy }, '用 WeMM 搜图')),
          visual && !!state.info?.ocrPending && state.info.ocrAvailable && h('p', { className: 'kb-meta' },
            '部分图片还没有文字索引，可在设置里选择 WeMM 并点击「补齐图片文字」。'),
          mode === 'pictures' && h('label', { className: 'kb-row kb-check' },
            h('input', { type: 'checkbox', checked: matchText, disabled: busy,
              onChange: e => { setMatchText(e.target.checked); setResult(null) } }), '优先匹配图中文字和图题'),
          unavailable && state.info && h('p', { className: 'kb-meta' },
            '请在设置中选择这个模型并点击「准备索引」。已准备的索引可以直接使用。'),
          h('form', { className: 'kb-form', onSubmit: event => { event.preventDefault(); void search(query) }, 'aria-busy': busy },
            similar ? h('div', { className: 'kb-drop kb-image-input', tabIndex: 0,
              onDragOver: e => e.preventDefault(),
              onDrop: e => { e.preventDefault(); selectImage(e.dataTransfer.files?.[0]) },
              onPaste: e => { if (e.clipboardData.files?.length) { e.preventDefault(); selectImage(e.clipboardData.files[0]) } } },
              imageURL && h('img', { src: imageURL, alt: '查询图片预览' }),
              h('div', { className: 'kb-stack' },
                h('p', { className: 'kb-meta' }, '选择、拖入或在此粘贴一张图片。图片仅用于本地查询，不会入库或写入历史。'),
                h('input', { type: 'file', 'aria-label': '查询图片', disabled: busy, accept: imageTypes,
                  onChange: e => selectImage(e.target.files?.[0]) }),
                h(Button, { kind: 'primary', type: 'submit', disabled: busy || unavailable || !image },
                  busy ? '搜图中…' : '搜索相似图片'),
              ),
            ) : h('div', { className: 'kb-query' },
              h('input', { type: 'search', 'aria-label': '召回查询',
                placeholder: mode === 'pictures' ? '输入画板节点、编号、图题或画面描述' : '输入问题或关键词',
                maxLength: 2000, value: query, onChange: e => setQuery(e.target.value), disabled: busy }),
              h(Button, { kind: 'primary', type: 'submit', disabled: busy || unavailable || !query.trim() },
                busy ? '召回中…' : mode === 'pictures' ? '搜图' : '召回'),
            ),
            h('p', { className: 'kb-meta' }, '最多返回 ' + topK + (mode === 'text' ? ' 个文本片段。' : ' 张不同图片。图片独立排序，不占用文本名额。')),
          ),
          h(Feedback, { error }),
        ),
        mode === 'text' && history.length > 0 && h('section', { className: 'kb-section' },
          h('div', { className: 'kb-split' }, h('h2', null, '最近查询'),
            h(Button, { kind: 'quiet', onClick: () => void changeHistory('history_clear') }, '清空历史'),
          ),
          h('ul', { className: 'kb-history' }, history.map(row => {
            const text = typeof row === 'string' ? row : row.query
            return h('li', { key: text },
              h(Button, { kind: 'text', disabled: busy || unavailable, onClick: () => void search(text) }, text),
              h(Button, { kind: 'quiet', 'aria-label': '删除历史 ' + text,
                onClick: () => void changeHistory('history_delete', text) }, '移除'),
            )
          })),
        ),
        result && mode !== 'text' && h('section', { className: 'kb-section', 'aria-label': '图片结果' },
          h('div', { className: 'kb-split' }, h('h2', null, result.results.some(item => item.match) ? '匹配图片' : '相似图片'),
            h('span', { className: 'kb-meta', role: 'status' }, result.results.length + ' 张图片')),
          mode === 'pictures' && matchText && result.results.length > 0 && !result.results.some(item => item.match) &&
            h('p', { className: 'kb-meta', role: 'status' }, '没有找到对应的文字标记。下方仅为相似画面，请打开原图核对。'),
          h(PictureResults, { hits: result.results, onOpen }),
        ),
        mode === 'text' && !!result?.pictures?.length && h('section', { className: 'kb-section', 'aria-label': '匹配的图片' },
          h('div', { className: 'kb-split' }, h('h2', null, '匹配的图片'),
            h(Button, { kind: 'text', onClick: () => { choose('wemm', 'pictures'); setMatchText(true) } }, '转到文字搜图')),
          h(PictureResults, { hits: result.pictures, onOpen }),
        ),
        result && mode === 'text' && h('section', { className: 'kb-section', 'aria-label': '召回结果' },
          h('div', { className: 'kb-split' }, h('h2', null, '召回结果'),
            h('p', { className: 'kb-meta', role: 'status' }, '找到 ' + result.results.length + ' 个片段'),
          ),
          result.warnings?.length > 0 && h('p', { className: 'kb-error', role: 'status' }, result.warnings.join('\n')),
          result.results.length
            ? h('ol', { className: 'kb-hit-list' }, result.results.map((match, index) => {
              const score = Number(match.score)
              return h('li', { key: (match.sourceId ?? match.path) + ':' + match.chunk + ':' + index },
                h('div', { className: 'kb-hit-head' },
                  match.sourceId
                    ? h(Button, { kind: 'text', onClick: () => onOpen(match.sourceId, 'chunks') },
                      match.name ?? match.relativePath ?? match.path)
                    : h('strong', null, match.name ?? match.path),
                  Number.isFinite(score) && h('span', { className: 'kb-score' }, '得分 ' + score.toFixed(4)),
                ),
                h('p', { className: 'kb-meta' },
                  [match.page != null ? '第 ' + match.page + ' 页' : null, '片段 ' + match.chunk].filter(Boolean).join(' · ')),
                h('p', { className: 'kb-snippet' }, match.text),
              )
            }))
            : h('p', { className: 'kb-empty' }, '当前查询未找到可返回的资料片段。'),
        ),
      )
    }

    function ScopePanel({ catalog, activeId, onCatalogChange }) {
      const [scope, setScope] = useState('session')
      const [id, setId] = useState('')
      const [context, setContext] = useState({})
      const [binding, setBinding] = useState(null)
      const [loaded, setLoaded] = useState(false)
      const [backupPath, setBackupPath] = useState('')
      const [backupMode, setBackupMode] = useState('export')
      const [confirm, setConfirm] = useState(false)
      const [scopeMessage, setScopeMessage] = useState('')
      const [scopeError, setScopeError] = useState('')
      const [backupMessage, setBackupMessage] = useState('')
      const [backupError, setBackupError] = useState('')
      const [scopeBusy, setScopeBusy] = useState(false)
      const [backupBusy, setBackupBusy] = useState(false)

      useEffect(() => {
        const controller = new AbortController()
        rpc('context', {}, controller.signal).then(value => {
          if (controller.signal.aborted) return
          setContext(value)
          if (value.sessionId) setId(value.sessionId)
        }).catch(() => {})
        return () => controller.abort()
      }, [])

      useEffect(() => {
        const controller = new AbortController()
        setLoaded(false)
        setScopeMessage('')
        setScopeError('')
        setBinding(null)
        let timer
        if (id.trim()) {
          timer = setTimeout(() => rpc('scope_get', { type: scope, id: id.trim() }, controller.signal).then(value => {
            if (controller.signal.aborted) return
            setBinding(Array.isArray(value.libraryIds) ? value.libraryIds : [])
            setLoaded(true)
          }).catch(failure => {
            if (!controller.signal.aborted) setScopeError(failure.message)
          }), 250)
        }
        return () => { clearTimeout(timer); controller.abort() }
      }, [scope, id])

      function selectScope(type) {
        setScope(type)
        setId(type === 'session' ? context.sessionId ?? '' : context.agentId ?? '')
      }

      async function saveBinding(event) {
        event.preventDefault()
        if (!loaded) return
        setScopeBusy(true)
        setScopeMessage('')
        setScopeError('')
        try {
          await rpc('scope_set', { type: scope, id: id.trim(), libraryIds: binding })
          setScopeMessage('已保存知识库范围')
        } catch (failure) {
          setScopeError(failure.message)
        } finally {
          setScopeBusy(false)
        }
      }

      async function backup(event) {
        event.preventDefault()
        if (backupMode === 'restore' && !confirm) {
          setConfirm(true)
          return
        }
        setBackupBusy(true)
        setBackupError('')
        setBackupMessage('')
        try {
          const result = await rpc(backupMode === 'export' ? 'backup_export' : 'backup_restore',
            { ...(backupPath.trim() ? { path: backupPath.trim() } : {}) })
          if (backupMode === 'restore') {
            await onCatalogChange()
            setBackupMessage('备份已恢复，可打开恢复的知识库测试召回。')
          } else {
            setBackupMessage('备份已导出' + (result.path ? ' · ' + result.path : ''))
          }
        } catch (failure) {
          setBackupError(failure.message)
        } finally {
          setConfirm(false)
          setBackupBusy(false)
        }
      }

      const options = scope === 'session' ? context.sessions ?? [] : context.agents ?? []
      const current = options.find(row => row.id === id)
      return h('div', { className: 'kb-stack' },
        h('section', { className: 'kb-section' },
          h('h2', null, '会话与 Agent 绑定'),
          h('form', { className: 'kb-form', onSubmit: saveBinding },
            h('div', { className: 'kb-fields' },
              h(SelectField, { label: '绑定对象', options: [['session', '会话'], ['agent', 'Agent']], value: scope,
                disabled: scopeBusy, onChange: e => selectScope(e.target.value) }),
              options.length > 0 && h(SelectField, {
                label: scope === 'session' ? '选择会话' : '选择 Agent',
                value: current ? id : '', disabled: scopeBusy,
                options: [['', '按 ID 选择'], ...options.map(row => [row.id, row.name || row.title || row.id])],
                onChange: e => setId(e.target.value),
              }),
              h(TextField, { label: scope === 'session' ? '会话 ID' : 'Agent ID', value: id, required: true,
                disabled: scopeBusy, onChange: e => setId(e.target.value) }),
            ),
            loaded && h('fieldset', { className: 'kb-provider' }, h('legend', null, '可检索的知识库'),
              h('div', { className: 'kb-bindings' }, catalog.libraries.map(library =>
                h('label', { key: library.id },
                  h('input', { type: 'checkbox', checked: binding.includes(library.id), disabled: scopeBusy,
                    onChange: e => {
                      const checked = e.target.checked
                      setBinding(old => checked ? [...old, library.id] : old.filter(key => key !== library.id))
                    } }),
                  ' ', library.name, library.id === activeId && h('small', { className: 'kb-meta' }, ' · 当前打开'),
                ),
              )),
              h('p', { className: 'kb-meta' }, '取消全部选中项可清空该对象的库范围。'),
            ),
            h(Feedback, { message: scopeMessage, error: scopeError }),
            h(Button, { kind: 'primary', type: 'submit', disabled: scopeBusy || !loaded }, scopeBusy ? '保存中…' : '保存绑定'),
          ),
        ),
        h('section', { className: 'kb-section' },
          h('h2', null, '备份与恢复'),
          h('form', { className: 'kb-form', onSubmit: backup },
            h(SelectField, {
              label: '备份操作', options: [['export', '导出完整备份'], ['restore', '从备份恢复']],
              value: backupMode, disabled: backupBusy, onChange: e => { setBackupMode(e.target.value); setConfirm(false) },
            }),
            h(TextField, {
              label: '备份文件路径', disabled: backupBusy, required: backupMode === 'restore',
              value: backupPath, onChange: e => { setBackupPath(e.target.value); setConfirm(false) },
              description: backupMode === 'export' ? '工作区内的路径，留空时自动生成。' : '输入工作区内先前生成的备份文件路径。',
            }),
            confirm && h('p', { role: 'status' }, '确认从此备份恢复知识库数据？'),
            h(Feedback, { message: backupMessage, error: backupError }),
            h('div', { className: 'kb-row' },
              h(Button, { kind: confirm ? 'danger' : 'primary', type: 'submit', disabled: backupBusy },
                backupBusy ? '处理中…' : backupMode === 'export' ? '导出备份' : confirm ? '确认恢复' : '恢复备份'),
              confirm && h(Button, { disabled: backupBusy, onClick: () => setConfirm(false) }, '取消恢复'),
            ),
          ),
        ),
      )
    }

    function KnowledgePanel() {
      const [catalog, setCatalog] = useState({ libraries: [], groups: [] })
      const [loading, setLoading] = useState(true)
      const [error, setError] = useState('')
      const [activeId, setActiveId] = useState(null)
      const [tab, setTab] = useState('sources')
      const [editor, setEditor] = useState(null)
      const [detail, setDetail] = useState(null)
      const active = catalog.libraries.find(library => library.id === activeId)
      const catalogEpoch = useRef(0)

      async function loadCatalog(preferred, removed, signal) {
        const tag = ++catalogEpoch.current
        const value = await rpc('catalog', {}, signal)
        if (tag !== catalogEpoch.current || signal?.aborted) return
        const sort = (a, b) => (a.position ?? 0) - (b.position ?? 0)
        const libraries = [...(value.libraries ?? [])].sort(sort)
        const groups = [...(value.groups ?? [])].sort(sort)
        setCatalog({ libraries, groups, defaultEmbedding: value.defaultEmbedding ?? 'local' })
        setActiveId(old => {
          const desired = preferred ?? old
          return libraries.some(row => row.id === desired && row.id !== removed)
            ? desired : libraries[0]?.id ?? null
        })
        setError('')
        setLoading(false)
      }

      function retry() {
        setLoading(true)
        setError('')
        loadCatalog().catch(failure => { setError(failure.message); setLoading(false) })
      }

      useEffect(() => {
        const controller = new AbortController()
        loadCatalog(undefined, undefined, controller.signal).catch(failure => {
          if (controller.signal.aborted) return
          setError(failure.message)
          setLoading(false)
        })
        return () => controller.abort()
      }, [])

      function selectLibrary(id) {
        setActiveId(id)
        setDetail(null)
        setTab('sources')
      }

      function edit(mode, item = null) {
        setEditor({ mode, item })
      }

      async function afterEdit(id, removed) {
        await loadCatalog(id, removed)
        if (id || removed) setTab('sources')
      }

      function openSource(sourceId, initialTab, picture, match) {
        setDetail({ sourceId, initialTab, picture, match })
      }

      const tabs = [['sources', '资料'], ['recall', '召回测试'], ['settings', '设置'], ['binding', '绑定与备份']]
      return h('main', { className: 'dsh-kb' },
        h('style', null, styles),
        h('div', { className: 'kb-shell' },
          h(CatalogNav, { catalog, activeId, onSelect: selectLibrary, onEdit: edit }),
          h('div', { className: 'kb-work' },
            h('header', { className: 'kb-work-head kb-split' },
              h('div', null,
                active && h('p', { className: 'kb-meta' }, title),
                h('h1', null, active?.name ?? title),
              ),
              active && h('div', { className: 'kb-row' },
                h(Button, { onClick: () => edit('library-edit', active) }, '管理知识库'),
                h(Button, { onClick: () => edit('library-restore', active) }, '恢复为新库'),
              ),
            ),
            h(Feedback, { error }),
            error && h(Button, { onClick: retry }, '重试'),
            active?.settings?.embedding?.kind === 'none' && h('p', { className: 'kb-meta' },
              '当前使用关键词检索。可在「设置 → 嵌入模型 → 模型下载与管理」中下载并选用模型，保存设置后启用向量检索。'),
            active && h('nav', { className: 'kb-tabs', 'aria-label': '知识库页面' }, tabs.map(([id, label]) =>
              h(Button, { key: id, kind: 'quiet', 'aria-pressed': tab === id, onClick: () => setTab(id) }, label))),
            loading && !active && h('p', { className: 'kb-meta', role: 'status' }, '正在加载知识库…'),
            !active && !loading && !error && h('section', { className: 'kb-section' },
              h('p', null, '新建知识库后即可导入资料并测试召回。')),
            active && tab === 'sources' && h(SourcePanel, { key: active.id, library: active, onOpen: openSource }),
            active && tab === 'recall' && h(RecallPanel, { key: active.id, library: active, onOpen: openSource, onSettings: () => setTab('settings') }),
            active && tab === 'settings' && h(LibrarySettings, {
              key: active.id, library: active, defaultEmbedding: catalog.defaultEmbedding, onSave: loadCatalog,
            }),
            active && tab === 'binding' && h(ScopePanel, { catalog, activeId, onCatalogChange: loadCatalog }),
          ),
        ),
        editor && h(CatalogEditor, {
          key: editor.mode + ':' + (editor.item?.id ?? ''), ...editor, catalog,
          onClose: () => setEditor(null), onChange: afterEdit,
        }),
        detail && active && h(SourceDetail, {
          key: detail.sourceId, libraryId: active.id, ...detail, onClose: () => setDetail(null),
        }),
      )
    }


    // The native + menu, toolbar and composer dock are separate DSH contributions.
    // Only the matching, mounted dock owns a selection. Blank sessions also have IDs.
    const openPicker = new EventTarget()
    function showPicker(sessionId) {
      openPicker.dispatchEvent(new CustomEvent('open', { detail: sessionId }))
    }

    function ChatShortcut({ sessionId, useInput }) {
      const busy = useInput(state => !['plain', 'claimed'].includes(state.phase))
      return h('button', {
        className: 'dsh-kb-shortcut', type: 'button', disabled: busy,
        'aria-label': '选择知识库', title: '选择知识库（/kb）', 'aria-haspopup': 'dialog',
        onClick: () => showPicker(sessionId),
      }, h(BookIcon, { size: 16 }), h('span', null, '知识库'))
    }

    function LibraryPicker({ anchor, scope, busy, error, onClose, onManage, onRetry, onSave }) {
      const dialog = useRef(null)
      const search = useRef(null)
      const listId = useId()
      const [query, setQuery] = useState('')
      const [cursor, setCursor] = useState(0)
      const [draft, setDraft] = useState(null)
      const libraries = scope?.libraries ?? []
      const ids = draft ?? scope?.libraryIds ?? []
      const needle = query.trim().toLowerCase()
      const visible = libraries.filter(row => row.name.toLowerCase().includes(needle) || row.id.toLowerCase().includes(needle))
      const current = visible[cursor]

      useLayoutEffect(() => {
        const el = dialog.current
        function align() {
          const rect = anchor.current?.getBoundingClientRect()
          if (!rect) return
          const width = Math.min(Math.max(340, rect.width), window.innerWidth - 20)
          el.style.width = width + 'px'
          el.style.left = Math.max(10, Math.min(rect.left, window.innerWidth - width - 10)) + 'px'
          // The home composer is centered. Short windows need the full viewport.
          const raised = rect.top >= 280
          el.style.bottom = raised ? (window.innerHeight - rect.top + 5) + 'px' : '10px'
          el.style.maxHeight = (raised ? rect.top - 16 : window.innerHeight - 20) + 'px'
        }
        align()
        el.showModal()
        const frame = requestAnimationFrame(() => search.current?.focus())
        window.addEventListener('resize', align)
        return () => {
          cancelAnimationFrame(frame)
          window.removeEventListener('resize', align)
          el.close()
        }
      }, [])
      useEffect(() => {
        dialog.current?.querySelector('[data-current]')?.scrollIntoView({ block: 'nearest' })
      }, [cursor, current?.id])

      function toggle(id) {
        return ids.includes(id) ? ids.filter(item => item !== id) : [...ids, id]
      }

      function keyboard(event) {
        if (event.nativeEvent.isComposing || busy || !current) return
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
          const step = event.ctrlKey ? 6 : 1
          setCursor(Math.max(0, Math.min(visible.length - 1, cursor + (event.key === 'ArrowDown' ? step : -step))))
        } else if (event.key === 'Tab' && !event.shiftKey) {
          setDraft(toggle(current.id))
        } else if (event.key === 'Enter') {
          onSave({ libraryIds: draft ?? toggle(current.id) })
        } else return
        event.preventDefault()
        event.stopPropagation()
      }

      return createPortal(h('dialog', {
        ref: dialog, className: 'dsh-kb-picker', 'aria-label': '对话知识库',
        onCancel: event => { event.preventDefault(); if (!busy) onClose() },
        onClick: event => { if (!busy && event.target === dialog.current) onClose() },
      }, h('div', { className: 'kb-picker-body' },
        h('div', { className: 'kb-picker-row' },
          h(BookIcon, { size: 17 }),
          h('input', { ref: search, type: 'search', role: 'combobox', 'aria-label': '搜索知识库',
            placeholder: '搜索知识库名称或 ID', value: query, autoComplete: 'off', readOnly: busy,
            'aria-expanded': true, 'aria-controls': listId,
            'aria-activedescendant': current ? listId + '-' + cursor : undefined,
            onChange: event => { setQuery(event.target.value); setCursor(0) }, onKeyDown: keyboard }),
          h('span', { className: 'kb-dim' }, '已选 ' + ids.length),
          h(Button, { disabled: busy, onClick: onClose, 'aria-label': '取消选库' }, '×'),
        ),
        h('div', { className: 'kb-picker-list', id: listId, role: 'listbox',
          'aria-multiselectable': true, 'aria-label': '可用知识库' },
          visible.map((lib, i) => h('button', {
            key: lib.id, type: 'button', role: 'option', id: listId + '-' + i,
            'aria-selected': ids.includes(lib.id), 'data-current': cursor === i || undefined,
            tabIndex: -1, disabled: busy, onMouseMove: () => setCursor(i),
            onClick: () => { setDraft(toggle(lib.id)); setCursor(i); search.current?.focus() },
          }, h('span', { className: 'kb-picker-tick', 'aria-hidden': true }, ids.includes(lib.id) ? '✓' : ''),
          h('span', { className: 'kb-ellipsis', title: lib.name }, lib.name),
          h('span', { className: 'kb-dim' }, lib.sourceCount + ' 份文档'))),
          !current && !error && h('div', { className: 'kb-dim kb-picker-row' },
            !scope ? '正在读取知识库…' : query.trim() ? '没有匹配的知识库' :
              scope.restricted ? '当前 Agent 未获准使用知识库' : '还没有知识库，请到管理页新建。'),
        ),
        h('div', { className: 'kb-picker-note' },
          '选中后，命中片段会随问题发送给当前对话模型并保留在会话中。',
          scope?.restricted && '仅显示当前 Agent 可用的库。',
            libraries.some(lib => ids.includes(lib.id) && (![...localModels.keys(), 'none'].includes(lib.settings?.embedding?.kind)
              || lib.settings?.rerank?.kind !== 'none')) && '所选库使用外部服务，可能发送当前问题和候选原文。'),
        error && h('div', { className: 'kb-picker-row kb-chat-error', role: 'alert' }, error,
          !scope && h(Button, { onClick: onRetry }, '重试')),
        h('div', { className: 'kb-picker-row kb-picker-footer' },
          h(Button, { disabled: busy, onClick: onManage }, '管理知识库'),
          scope?.bound && scope.restricted && h(Button, { disabled: busy,
            onClick: () => onSave({ inherit: true }) }, '跟随 Agent'),
          h('span', { className: 'kb-dim kb-keys' }, '↑↓ 导航　Tab 多选　Esc 取消'),
          h(Button, { disabled: busy || !ids.length, onClick: () => setDraft([]) }, '清空'),
          h(Button, { kind: 'primary', disabled: busy || !scope,
            onClick: () => draft === null ? onClose() : onSave({ libraryIds: ids }) }, busy ? '保存中…' : '完成'),
        ),
      )), document.body)
    }

    function ChatSelection({ ctx, sessionId, agentPreset, usePanelInfo, input }) {
      const anchor = useRef(null)
      const pending = useRef(null)
      const [scope, setScope] = useState(null)
      const [open, setOpen] = useState(false)
      const [busy, setBusy] = useState(false)
      const [error, setError] = useState('')
      const inChat = usePanelInfo(info => info.activePanelId == null)
      const addressed = { sessionId, agentPreset: agentPreset || undefined }

      function refresh() {
        pending.current?.abort()
        const controller = pending.current = new AbortController()
        setError('')
        rpc('chat_scope', addressed, controller.signal).then(value => {
          if (!controller.signal.aborted) setScope(value)
        }).catch(failure => { if (!controller.signal.aborted) setError(failure.message) })
      }
      useEffect(() => {
        if (!inChat) return
        refresh()
        function launch(event) {
          if (event.detail !== sessionId || !anchor.current?.isConnected) return
          refresh()
          setOpen(true)
        }
        openPicker.addEventListener('open', launch)
        return () => {
          openPicker.removeEventListener('open', launch)
          pending.current?.abort()
        }
      }, [inChat])

      const restoreInput = useRef(false)
      function close() {
        restoreInput.current = true
        setOpen(false)
      }
      useLayoutEffect(() => {
        if (open || busy || !inChat || !restoreInput.current) return
        const frame = requestAnimationFrame(() => {
          restoreInput.current = false
          const dock = anchor.current
          if (!dock?.isConnected) return
          // Closing a native dialog restores its opener. A blank session can lack an
          // agent scope, so restore this composer's input without touching the draft.
          const active = document.activeElement
          if (active !== document.body && !active?.closest('.dsh-kb-shortcut, .dsh-kb-dock')) return
          const stack = dock.parentElement?.parentElement
          const inputs = stack?.querySelectorAll('[data-composer-input="true"][contenteditable="true"]')
          if (inputs?.length === 1 && (active === document.body || stack.contains(active))) {
            inputs[0].focus({ preventScroll: true })
            return
          }
          const actx = ctx.get('sessions')?.scope(sessionId)
          if (actx) ctx.get('conversation')?.input.for(actx).focus()
        })
        return () => cancelAnimationFrame(frame)
      }, [open, busy, inChat])
      async function save(change) {
        if (busy) return
        pending.current?.abort()
        setError('')
        setBusy(true)
        // Guard a quick Enter after chip removal, without replacing a host-owned block.
        const blocks = ctx.get('conversation')?.blocks
        const current = blocks?.storeFor(sessionId)
        const saving = { reason: '正在保存知识库选择…' }
        if (current && !current.getSnapshot()) blocks.set(sessionId, saving)
        try {
          const value = await rpc('chat_select', { ...addressed, ...change }, AbortSignal.timeout(20000))
          setScope(value)
          close()
        } catch (failure) {
          setError(failure.message)
        } finally {
          if (current?.getSnapshot() === saving) blocks.set(sessionId, undefined)
          setBusy(false)
        }
      }

      const picked = scope?.libraryIds.map(id => scope.libraries.find(item => item.id === id)).filter(Boolean) ?? []
      const disabled = busy || !['plain', 'claimed'].includes(input.phase)
      return h(Fragment, null,
        h('style', null, chatStyles),
        h('div', { ref: anchor, className: 'dsh-kb-dock', hidden: !open && !picked.length && !error },
          !!picked.length && h('div', { className: 'kb-picks', role: 'group', 'aria-label': '本对话已选知识库' },
            h(BookIcon, { size: 15 }),
            !scope.bound && h('span', { className: 'kb-dim' }, '跟随 Agent'),
            picked.map(lib => h('span', { className: 'kb-picked', key: lib.id },
              h(Button, { disabled, onClick: () => showPicker(sessionId), title: lib.name,
                className: 'kb-ellipsis' }, lib.name),
              h(Button, { disabled, 'aria-label': '移除知识库 ' + lib.name,
                onClick: () => save({ libraryIds: scope.libraryIds.filter(id => id !== lib.id) }) }, '×'))),
            busy && h('span', { className: 'kb-dim', role: 'status' }, '保存中…'),
          ),
          !open && error && h('div', { className: 'kb-chat-error', role: 'alert' }, error,
            h(Button, { onClick: refresh }, '重新加载知识库')),
        ),
        open && inChat && h(LibraryPicker, {
          anchor, scope, busy, error, onClose: close, onRetry: refresh, onSave: save,
          onManage: () => { setOpen(false); ctx.get('layout').selectPanel(panelId) },
        }),
      )
    }

    function Evidence({ sessionId, turn, seq }) {
      const [evidence, setEvidence] = useState(null)
      const [source, setSource] = useState(null)
      const [expanded, setExpanded] = useState(false)
      const number = turn.turn
      const startSeq = turn.start?.seq
      const endSeq = turn.end?.seq ?? seq
      useEffect(() => {
        const controller = new AbortController()
        rpc('chat_evidence', { sessionId, turn: number, startSeq, endSeq }, controller.signal)
          .then(value => { if (!controller.signal.aborted) setEvidence(value) })
          .catch(() => {}) // Never break the transcript when the knowledge service is unavailable.
        return () => controller.abort()
      }, [sessionId, number, startSeq, endSeq])
      if (!evidence?.active) return null
      const { results, warnings, usedHistory } = evidence
      const cited = results.filter(item => item.cited)
      return h('details', { className: 'dsh-kb-evidence', onToggle: event => setExpanded(event.currentTarget.open) },
        h('summary', null, h(BookIcon, { size: 14 }), '知识库 · ',
          results.length ? results.length + ' 条检索依据' : '未命中',
          cited.length > 0 && ' · 已引用 ' + cited.length + ' 条',
          usedHistory && ' · 已结合前文',
          warnings?.length ? '（有提示）' : ''),
        warnings?.map((text, i) => h('p', { className: 'kb-dim', key: i }, text)),
        expanded && [...cited, ...results.filter(item => !item.cited)].map(hit => h('article', { key: hit.ref },
          h('div', { className: 'kb-proof-head' },
            h('strong', null, '[' + hit.ref + ']'),
            hit.cited && h('span', { className: 'kb-cited' }, '已引用'),
            h('span', { className: 'kb-ellipsis', title: hit.path }, hit.libraryName, ' · ', hit.path),
            h('span', { className: 'kb-dim' }, [
              hit.page != null && '第 ' + hit.page + ' 页', hit.chunk != null && '片段 ' + hit.chunk,
              hit.line != null && '第 ' + hit.line + ' 行',
            ].filter(Boolean).join(' · ')),
            h(Button, { onClick: () => setSource(hit), 'aria-label': '查看当前文档 ' + hit.ref }, hit.picture ? '查看图片' : '查看当前文档'),
          ),
          h('p', null, hit.text),
        )),
        source && createPortal(h('div', { className: 'dsh-kb', style: { display: 'contents' } },
          h('style', null, styles),
          h(SourceDetail, { libraryId: source.libraryId, sourceId: source.sourceId, initialTab: source.picture ? 'pictures' : source.chunk == null ? 'text' : 'chunks', picture: source.picture,
            match: { box: source.pictureBox }, highlight: source.chunk, onClose: () => setSource(null) }),
        ), document.body),
      )
    }

    const chatStyles = `
:is(.dsh-kb-shortcut, .dsh-kb-dock, .dsh-kb-picker, .dsh-kb-evidence) {
  --kb-paper: var(--dsw-alias-bg-base, #fff);
  --kb-hover: var(--dsw-alias-interactive-bg-hover, #7772);
  --kb-rule: var(--dsw-alias-border-l2, #dedfe4);
  --kb-link: var(--dsw-alias-link, #2557b0);
  color: var(--dsw-alias-label-primary, #202124);
  font: inherit;
  font-size: 13px;
  line-height: 1.5;
}
button.dsh-kb-shortcut, :is(.dsh-kb-dock,.dsh-kb-picker,.dsh-kb-evidence) button {
  padding: 4px 7px; border: none; border-radius: 7px; color: inherit; background: transparent;
  font: inherit; cursor: pointer;
}
button.dsh-kb-shortcut { display: inline-flex; align-items: center; justify-content: center; gap: 5px; flex-shrink: 0;
  min-width: 28px; height: 28px; padding: 0 6px; font-size: 12px; color: var(--dsw-alias-label-secondary, #686b73); }
button.dsh-kb-shortcut span { display: var(--dsh-composer-model-text-display, inline); white-space: nowrap; }
@media (max-width: 960px) { button.dsh-kb-shortcut span { display: none; } }
button.dsh-kb-shortcut:hover, :is(.dsh-kb-dock,.dsh-kb-picker,.dsh-kb-evidence) button:not(:disabled):hover,
.dsh-kb-picker button[data-current] { background: var(--kb-hover); }
:is(.dsh-kb-dock,.dsh-kb-picker,.dsh-kb-evidence) button:disabled { cursor: default; opacity: .55; }
:is(.dsh-kb-dock,.dsh-kb-picker,.dsh-kb-evidence) .kb-dim { color: var(--dsw-alias-label-secondary, #686b73); font-size: 12px; }
:is(.dsh-kb-dock,.dsh-kb-picker,.dsh-kb-evidence) .kb-ellipsis { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; min-width: 0; }
:is(.dsh-kb-dock,.dsh-kb-picker) .kb-chat-error { color: var(--dsw-alias-label-error, #a82432); overflow-wrap: anywhere; }
.dsh-kb-dock[hidden] { display: none; }
.dsh-kb-dock { align-self: center; width: min(var(--dsh-composer-card-max-width, 760px), calc(100% - 2 * var(--dsh-composer-side-clearance, 16px))); }
.dsh-kb-dock .kb-picks { display: flex; align-items: center; gap: 6px; padding-inline: 6px; overflow-x: auto; }
.dsh-kb-dock .kb-picks > * { flex-shrink: 0; white-space: nowrap; }
.dsh-kb-dock .kb-picked { display: inline-flex; max-width: min(65%, 16rem); align-items: center; border-radius: 7px; color: var(--kb-link); background: color-mix(in srgb, var(--kb-link) 8%, transparent); }
.dsh-kb-dock .kb-picked button { padding-block: 3px; }
dialog.dsh-kb-picker {
  position: fixed; margin: 0; inset: auto; padding: 0; box-sizing: border-box;
  background: var(--kb-paper); border: 1px solid var(--kb-rule); border-radius: 15px;
  box-shadow: 0 8px 36px #1519261a, 0 2px 6px #1519260d;
}
.dsh-kb-picker::backdrop { background: transparent; }
.dsh-kb-picker .kb-picker-body { display: flex; flex-direction: column; max-height: inherit; }
.dsh-kb-picker .kb-picker-row { display: flex; gap: 8px; align-items: center; padding: 7px 11px; }
.dsh-kb-picker input { background: transparent; color: inherit; flex: 1; border: 0; outline: none; min-width: 0; font: inherit; }
.dsh-kb-picker .kb-picker-list { padding: 6px; border-top: 1px solid var(--kb-rule); overflow-y: auto; min-height: 50px; max-height: 35vh; }
.dsh-kb-picker button[role=option] { display: grid; grid-template-columns: 18px 1fr auto; gap: 8px; align-items: center; text-align: start; padding: 8px; width: 100%; }
.dsh-kb-picker .kb-picker-tick {
  display: grid; place-items: center; width: 15px; height: 15px; border: 1px solid var(--kb-rule);
  border-radius: 4px; box-sizing: border-box; font-size: 11px; line-height: 1; color: #fff;
}
.dsh-kb-picker [aria-selected=true] .kb-picker-tick { background: var(--kb-link); border-color: transparent; }
.dsh-kb-picker .kb-picker-note { padding: 0 14px 9px; font-size: 12px; color: var(--dsw-alias-label-secondary, #686b73); }
.dsh-kb-picker .kb-picker-footer { padding-inline: 6px 10px; border-top: 1px solid var(--kb-rule); flex-wrap: wrap; gap: 4px; }
.dsh-kb-picker .kb-keys { flex: 1; text-align: end; margin-inline-end: 10px; }
.dsh-kb-picker .kb-picker-footer button[data-kind=primary] { padding-inline: 12px; background: var(--kb-link); color: #fff; }
.dsh-kb-evidence { margin: 8px 0; overflow-wrap: anywhere; }
.dsh-kb-evidence summary { width: fit-content; cursor: pointer; color: var(--dsw-alias-label-secondary, #686b73); }
.dsh-kb-evidence summary svg { display: inline; margin-inline: 4px; vertical-align: -2px; }
.dsh-kb-evidence .kb-proof-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.dsh-kb-evidence .kb-cited { color: var(--kb-link); font-size: 12px; }
.dsh-kb-evidence article { padding: 8px 12px; margin-top: 6px; border: 1px solid var(--kb-rule); border-radius: 10px; }
.dsh-kb-evidence article button { margin-inline-start: auto; color: var(--kb-link); font-size: 12px; }
.dsh-kb-evidence article p { white-space: pre-wrap; max-height: 14rem; margin: 4px 0 0; overflow-y: auto; line-height: 1.7; }
@media (max-width: 680px) { .dsh-kb-picker .kb-keys { visibility: hidden; width: 0; min-width: 0; height: 0; } }
`

    const styles = `
.dsh-kb {
  --kb-text: var(--dsw-alias-label-primary, #202124);
  --kb-muted: var(--dsw-alias-label-secondary, #686b73);
  --kb-border: var(--dsw-alias-border-l2, #dedfe4);
  --kb-surface: var(--dsw-alias-bg-layer-2, #f6f7f8);
  --kb-base: var(--dsw-alias-bg-base, #fff);
  --kb-accent: var(--dsw-alias-link, #2557b0);
  --kb-radius: var(--dsw-radius-md, 12px);
  height: 100%;
  overflow: auto;
  min-width: 0;
  color: var(--kb-text);
}
.dsh-kb *, .kb-modal * { box-sizing: border-box; }
.dsh-kb h1, .dsh-kb h2, .dsh-kb p, .dsh-kb ol, .dsh-kb ul { margin: 0; }
.dsh-kb h1 { font-size: clamp(1.4rem, 3vw, 2rem); line-height: 1.25; font-weight: 700; overflow-wrap: anywhere; }
.dsh-kb h2 { font-size: 1rem; line-height: 1.35; font-weight: 650; }
.dsh-kb .kb-shell {
  display: grid;
  grid-template-columns: minmax(11.5rem, 15rem) minmax(0, 1fr);
  min-height: 100%;
  max-width: 105rem;
  margin-inline: auto;
}
.dsh-kb .kb-catalog {
  padding: 1.4rem 1rem;
  display: grid;
  align-content: start;
  gap: .9rem;
  border-inline-end: 1px solid var(--kb-border);
  background: var(--kb-surface);
}
.dsh-kb .kb-catalog-title { display: grid; gap: .55rem; }
.dsh-kb .kb-catalog-group { display: grid; gap: .35rem; min-width: 0; }
.dsh-kb .kb-catalog-group ul, .dsh-kb .kb-files ul { display: grid; list-style: none; padding: 0; gap: .25rem; }
.dsh-kb .kb-group-head { color: var(--kb-muted); font-size: .78rem; padding-inline: .3rem; }
.dsh-kb .kb-group-head span { overflow-wrap: anywhere; min-width: 0; }
.dsh-kb .kb-work { min-width: 0; display: grid; align-content: start; gap: .9rem; padding: clamp(1rem, 3vw, 2.4rem); }
.dsh-kb .kb-work-head { gap: 1rem; padding-block: 0 .3rem; }
.dsh-kb .kb-work-head .kb-meta { margin-bottom: .35rem; }
.dsh-kb .kb-meta { color: var(--kb-muted); font-size: .79rem; line-height: 1.55; overflow-wrap: anywhere; }
.dsh-kb .kb-section, .dsh-kb .kb-provider {
  display: grid;
  align-content: start;
  min-width: 0;
  gap: .75rem;
  padding: clamp(.85rem, 2.4vw, 1.2rem);
  border: 1px solid var(--kb-border);
  border-radius: var(--kb-radius);
  background: var(--kb-surface);
}
.dsh-kb .kb-provider { margin: 0; }
.dsh-kb .kb-provider legend { font-weight: 650; font-size: .82rem; padding-inline: .3rem; }
.dsh-kb .kb-stack, .dsh-kb .kb-form { display: grid; align-content: start; gap: .9rem; }
.dsh-kb .kb-settings-grid, .dsh-kb .kb-fields {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 14rem), 1fr));
  gap: .7rem;
}
.dsh-kb .kb-settings-grid { grid-template-columns: repeat(auto-fit, minmax(min(100%, 20rem), 1fr)); }
.dsh-kb .kb-row, .dsh-kb .kb-split, .dsh-kb .kb-toolbar, .dsh-kb .kb-tabs {
  display: flex; flex-wrap: wrap; align-items: center; gap: .5rem;
}
.dsh-kb .kb-split { justify-content: space-between; }
.dsh-kb .kb-toolbar { gap: .3rem; }
.dsh-kb .kb-tabs { border-bottom: 1px solid var(--kb-border); padding: .1rem 0 .35rem; }
.dsh-kb .kb-query { display: flex; align-items: stretch; gap: .55rem; flex-wrap: wrap; }
.dsh-kb .kb-query input { flex: 1 1 15rem; }
.dsh-kb .kb-field { display: grid; align-content: start; gap: .28rem; min-width: 0; }
.dsh-kb .kb-field-title { font-size: .81rem; font-weight: 580; }
.dsh-kb :is(input:not([type=checkbox]), select, textarea) {
  min-width: 0;
  padding: .5rem .65rem;
  color: inherit;
  font: inherit;
  border: 1px solid var(--kb-border);
  border-radius: calc(var(--kb-radius) * .7);
  background: var(--kb-base);
}
.dsh-kb select { min-height: 2.3rem; }
.dsh-kb textarea { resize: vertical; width: 100%; }
.dsh-kb input[type=file] { width: min(100%, 21rem); padding: .3rem .4rem; }
.dsh-kb input::file-selector-button {
  color: inherit; border: 0; margin-inline-end: .45rem; padding: .3rem .55rem;
  background: var(--dsw-alias-interactive-bg-hover, #7772); border-radius: 5px; font: inherit; cursor: pointer;
}
.dsh-kb button, .dsh-kb .kb-link-button {
  display: inline-flex; align-items: center; gap: .35rem; width: fit-content;
  color: inherit; font: inherit; font-size: .82rem; font-weight: 550; text-decoration: none;
  border: 1px solid var(--kb-border); background: var(--kb-base);
  border-radius: calc(var(--kb-radius) * .65); padding: .4rem .7rem; cursor: pointer;
}
.dsh-kb button[data-kind='primary'] {
  background: var(--dsw-alias-button-primary-fill, #2557b0);
  color: var(--dsw-alias-label-primary-inverted, #fff);
  border-color: transparent;
}
.dsh-kb button[data-kind='danger'] {
  color: var(--dsw-alias-label-error, #a82432);
  background: var(--kb-base);
}
.dsh-kb button:is([data-kind='quiet'], [data-kind='text'], [data-kind='library']) {
  border-color: transparent; background: transparent;
}
.dsh-kb button[data-kind='text'] { padding: 0; text-align: start; color: var(--kb-accent); overflow-wrap: anywhere; }
.dsh-kb button[data-kind='library'] { width: 100%; text-align: start; padding-inline: .45rem; min-width: 0; }
.dsh-kb button[data-kind='library'] span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dsh-kb button:not(:disabled):hover, .dsh-kb .kb-link-button:hover,
.dsh-kb button:is([aria-current='true'], [aria-pressed='true']) {
  background: var(--dsw-alias-interactive-bg-hover, #7772);
}
.dsh-kb button[data-kind='primary']:not(:disabled):hover { background: var(--dsw-alias-button-primary-hover, #204a94); }
.dsh-kb button:disabled { cursor: default; opacity: .52; }
.dsh-kb :is(button, input, textarea, select, a):focus-visible { outline: 2px solid var(--kb-accent); outline-offset: 2px; }
.dsh-kb .kb-error { color: var(--dsw-alias-label-error, #a82432); white-space: pre-wrap; overflow-wrap: anywhere; font-size: .83rem; }
.dsh-kb .kb-feedback:empty { display: none; }
.dsh-kb .kb-feedback { display: grid; gap: .25rem; }
.dsh-kb .kb-empty { font-size: .86rem; line-height: 1.6; padding: .6rem 0; color: var(--kb-muted); }
.dsh-kb .kb-drop { display: grid; gap: .5rem; border: 1px dashed var(--kb-border); border-radius: 8px; padding: .7rem; }

.dsh-kb .kb-test-head { display: flex; flex-wrap: wrap; align-items: end; gap: .6rem 1.1rem; }
.dsh-kb .kb-test-head .kb-field { flex: 0 1 23rem; }
.dsh-kb .kb-test-head .kb-field select, .dsh-kb .kb-provider select { width: 100%; }
.dsh-kb .kb-index-info progress { display:block; width:100%; margin-top:.4rem; accent-color:var(--kb-accent); }
.dsh-kb .kb-index-info strong[data-ready='true'] { color:var(--dsw-alias-label-success, #21855d); }
.dsh-kb .kb-model-list { display:grid; min-width:0; list-style:none; padding:0; }
.dsh-kb .kb-model-item, .dsh-kb .kb-model-review {
  display:grid; gap:.55rem; min-width:0; font-size:.84rem; overflow-wrap:anywhere;
}
.dsh-kb .kb-model-item { padding:.95rem 0; border-top:1px solid var(--kb-border); }
.dsh-kb .kb-model-item .kb-state[data-ready='true'] { color:var(--dsw-alias-label-success, #21855d); }
.dsh-kb .kb-model-review { padding:.8rem; border-radius:var(--kb-radius); background:var(--kb-surface); }
.dsh-kb .kb-install-progress { min-width:0; }
.dsh-kb .kb-install-progress progress { display:block; width:100%; margin-top:.35rem; accent-color:var(--kb-accent); }
.dsh-kb .kb-gallery { display:grid; grid-template-columns:repeat(auto-fill, minmax(min(100%, 15rem), 1fr)); gap:1rem; padding:0; list-style:none; }
.dsh-kb .kb-gallery li { display:grid; align-content:start; gap:.45rem; min-width:0; }
.dsh-kb .kb-thumb { display:flex; justify-content:center; width:100%; height:10rem; padding:.3rem; overflow:hidden; cursor:zoom-in; }
.dsh-kb .kb-thumb img { width:100%; height:100%; object-fit:contain; }
.dsh-kb .kb-gallery button[data-kind='text'] { max-width:100%; overflow-wrap:anywhere; display:block; }
.dsh-kb .kb-duplicates { font-size:.8rem; max-height:10rem; overflow:auto; }
.dsh-kb .kb-duplicates summary { color:var(--kb-muted); cursor:pointer; }
.dsh-kb .kb-duplicates button { margin-top:.5rem; }
.dsh-kb .kb-lightbox { max-height:60vh; overflow:auto; text-align:center; background:var(--kb-surface); }
.dsh-kb .kb-picture-frame { position:relative; margin:auto; }
.dsh-kb .kb-picture-frame img { display:block; width:100%; height:auto; }
.dsh-kb .kb-picture-marker { position:absolute; background:#ffca282e; outline:2px solid #e28107; outline-offset:2px; border-radius:2px; pointer-events:none; }
.dsh-kb .kb-picture-match { line-height:1.55; font-size:.83rem; overflow-wrap:anywhere; }
.dsh-kb .kb-picture-match strong { color:var(--kb-accent); margin-right:.25rem; }
.dsh-kb .kb-gallery .kb-picture-match { display:-webkit-box; -webkit-box-orient:vertical; -webkit-line-clamp:3; overflow:hidden; }
.dsh-kb .kb-check { font-size:.84rem; width:fit-content; cursor:pointer; }
.dsh-kb .kb-check input { width:auto; accent-color:var(--kb-accent); }
.dsh-kb .kb-modal:has(.kb-lightbox) { width:min(95%,78rem); }
.dsh-kb .kb-image-input { display:flex; flex-wrap:wrap; gap:1rem; align-items:center; padding:1rem; }
.dsh-kb .kb-image-input img { max-width:min(100%,12rem); max-height:8rem; object-fit:contain; }
.dsh-kb .kb-image-input .kb-stack { min-width:0; }
.dsh-kb .kb-image-input:focus { outline:2px solid var(--kb-accent); }
.dsh-kb .kb-settings-grid[aria-busy='true'] { opacity:.8; }
.dsh-kb .kb-drop[data-over] { border-color: var(--kb-accent); }
.dsh-kb .kb-files summary { cursor: pointer; font-size: .8rem; }
.dsh-kb .kb-files ul { max-height: 10rem; overflow: auto; padding-block: .3rem; }
.dsh-kb .kb-files li, .dsh-kb .kb-history li { display: flex; align-items: center; gap: .55rem; justify-content: space-between; }
.dsh-kb .kb-files li span { overflow-wrap: anywhere; min-width: 0; }
.dsh-kb .kb-import-bar { align-items: end; }
.dsh-kb .kb-progress { display: grid; gap: .3rem; font-size: .8rem; }
.dsh-kb .kb-progress progress { width: 100%; max-width: 28rem; }
.dsh-kb .kb-table-wrap { overflow: auto; }
.dsh-kb .kb-table { width: 100%; border-collapse: collapse; font-size: .82rem; }
.dsh-kb .kb-table :is(th, td) { text-align: start; vertical-align: middle; padding: .52rem .4rem; border-bottom: 1px solid var(--kb-border); }
.dsh-kb .kb-table tr:last-child td { border-bottom: 0; }
.dsh-kb .kb-table td:nth-child(2) { min-width: min(30vw, 12rem); overflow-wrap: anywhere; }
.dsh-kb .kb-table-actions { gap: .15rem; }
.dsh-kb .kb-table-actions button { padding: .26rem .38rem; white-space: nowrap; }
.dsh-kb .kb-state { display: inline-block; font-size: .76rem; border-radius: 6px; background: var(--kb-base); border: 1px solid var(--kb-border); padding: .15rem .4rem; white-space: nowrap; }
.dsh-kb .kb-state:is([data-status='failed'], [data-status='error']) { color: var(--dsw-alias-label-error, #a82432); }
.dsh-kb .kb-history, .dsh-kb .kb-hit-list, .dsh-kb .kb-chunks { display: grid; gap: .45rem; padding-inline-start: 1.4rem; }
.dsh-kb .kb-history { list-style: none; padding: 0; }
.dsh-kb .kb-hit-list li, .dsh-kb .kb-chunks li { padding: .65rem .15rem; border-bottom: 1px solid var(--kb-border); }
.dsh-kb :is(.kb-hit-list, .kb-chunks) li:last-child { border-bottom: 0; }
.dsh-kb .kb-chunks li[aria-current] { box-shadow: inset 3px 0 var(--kb-accent); padding-left: .7rem; background: var(--kb-surface); }
.dsh-kb .kb-hit-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: .35rem .65rem; overflow-wrap: anywhere; }
.dsh-kb .kb-score { color: var(--kb-muted); font-size: .77rem; font-variant-numeric: tabular-nums; }
.dsh-kb .kb-snippet { white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.65; font-size: .89rem; }
.dsh-kb .kb-bindings { display: flex; flex-wrap: wrap; gap: .6rem 1rem; }
.dsh-kb .kb-modal {
  background: var(--kb-base); color: inherit; border: 1px solid var(--kb-border);
  border-radius: var(--kb-radius); margin: auto; padding: 1.2rem;
  width: min(95%, 46rem); max-height: 85vh; overflow: auto;
}
.dsh-kb .kb-modal::backdrop { background: #17192080; }
.dsh-kb .kb-modal-head { display: flex; align-items: center; justify-content: space-between; gap: .55rem; padding-bottom: .9rem; }
.dsh-kb .kb-modal-head h2 { overflow-wrap: anywhere; min-width: 0; }
.dsh-kb .kb-preview { width: 100%; height: min(65vh, 40rem); border: 1px solid var(--kb-border); background: var(--kb-base); }
.dsh-kb .kb-text { padding: .75rem; margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.55; }
@media (max-width: 740px) {
  .dsh-kb .kb-shell { display: block; }
  .dsh-kb .kb-catalog { border-inline-end: 0; border-bottom: 1px solid var(--kb-border); padding: .8rem 1rem; gap: .55rem; }
  .dsh-kb .kb-catalog-title { display: flex; align-items: center; gap: .65rem; }
  .dsh-kb .kb-catalog-group ul { display: flex; flex-wrap: wrap; }
}
`

    return {
      inject: ['slots'],
      apply(ctx) {
        ctx.slots.inject('main', () => ctx.slots.register({
          name: 'main', key: panelId,
        }, KnowledgePanel))
        ctx.slots.inject('sidebar.panellist', () => ctx.slots.register({
          name: 'sidebar.panellist', id: panelId, order: 6, label: () => title,
        }, BookIcon))
        ctx.inject(['commandUi'], scope => {
          scope.effect(() => scope.commandUi.register({
            name: 'kb', label: () => '知识库', description: () => '选择本对话要检索的知识库',
            icon: BookIcon, available: session => !!session.sessionId,
            ui: { kind: 'action', run: session => showPicker(session.sessionId) },
          }), 'knowledge: composer command')
        })
        ctx.slots.inject('conversation.input.left', () => ctx.slots.register({
          name: 'conversation.input.left', id: panelId, order: 25, label: '知识库',
        }, ChatShortcut))
        ctx.slots.inject('conversation.input.dock', () => ctx.slots.register({
          name: 'conversation.input.dock', id: panelId, order: 25,
        }, function KnowledgeDock({ sessionId, useProjection, usePanelInfo, input }) {
          const agentPreset = useProjection('agentPreset')
          return h(ChatSelection, { ctx, sessionId, agentPreset, usePanelInfo, input,
            key: JSON.stringify([sessionId, agentPreset]) })
        }))
        ctx.slots.inject('conversation.chat.turnTail', () => ctx.slots.register({
          name: 'conversation.chat.turnTail', id: panelId, order: 12,
        }, props => h(Evidence, { ...props, key: JSON.stringify([props.sessionId, props.seq]) })))
      },
    }
  },
})
