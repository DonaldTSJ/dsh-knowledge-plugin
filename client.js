window.__ModuleLoader__.load({
  id: 'dsh-knowledge-plugin',
  factory(require) {
    const { createElement: h, Fragment, useEffect, useId, useLayoutEffect, useRef, useState } = require('react')
    const { createPortal } = require('react-dom')
    const panelId = 'local-knowledge-base'
    const title = '本地知识库'
    const endpoint = '/dsh-knowledge-base/'
    const imageTypes = '.png,.jpg,.jpeg,.webp,.gif,.bmp'
    const fileTypes = imageTypes + ',.pdf,.docx,.doc,.ppt,.pptx,.base,.xlsx,.xls,.odt,.odp,.ods,.rtf,.md,.txt,.csv,.html,.htm,.epub'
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
      ['gemma2', 'EmbeddingGemma 2 740M · LiteRT-LM'],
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
      if (!response.ok) {
        const error = new Error(value?.error || '请求失败（HTTP ' + response.status + '）')
        // Preserve actionable service errors (e.g. missing Python also returns 503).
        // rc.3 serves its GET/HEAD-only static fallback before the RPC is mounted.
        const fallback = response.status === 405 && value === null &&
          /^GET,\s*HEAD$/i.test(response.headers.get('Allow') ?? '')
        error.unavailable = fallback || (!value?.error && [404, 502, 503, 504].includes(response.status))
        throw error
      }
      if (value === null) throw new Error('无法读取知识库返回的数据。')
      if (value.readerVersion && !response.headers.has('X-DSH-KB-Workflow')) {
        throw new Error('插件服务仍在使用旧版本，请重启 DSH 后重试。')
      }
      return value
    }

    function rpc(action, args = {}, signal) {
      return request('rpc', {
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action, ...args }), signal,
      })
    }

    // During startup the UI can mount before the host has registered our route.
    // Only repeat these two reads. Selections, imports and other writes use rpc directly.
    async function loadInitial(action, args, signal) {
      const delays = [250, 750, 1500]
      for (let attempt = 0; ; attempt++) {
        signal.throwIfAborted()
        try {
          return await rpc(action, args, signal)
        } catch (error) {
          if (signal.aborted || attempt >= delays.length ||
              !(error.unavailable || error instanceof TypeError)) throw error
          await new Promise(resolve => {
            function done() {
              clearTimeout(timer)
              signal.removeEventListener('abort', done)
              resolve()
            }
            const timer = setTimeout(done, delays[attempt])
            signal.addEventListener('abort', done, { once: true })
          })
        }
      }
    }

    function sourceURL(libraryId, sourceId, version) {
      const params = new URLSearchParams({ libraryId, sourceId, version })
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

    function KnowledgeLogo({ size = 16 } = {}) {
      return h('img', {
        src: require.asset('plugins/dsh-knowledge-plugin/assets/knowledge-book.5522a277542b.svg'),
        className: 'dsh-kb-logo', alt: '', width: size, height: size, draggable: false, style: { display: 'block', flexShrink: 0 },
      })
    }

    function BookIcon({ size = 18 } = {}) {
      return h('svg', {
        width: size, height: size, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor',
        strokeWidth: 1.65, strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': 'true',
      },
      h('path', { d: 'M3.5 5.2c3.4-1 6.2-.6 8.5 1.1 2.3-1.7 5.1-2.1 8.5-1.1v13c-3.4-1-6.2-.6-8.5 1.1-2.3-1.7-5.1-2.1-8.5-1.1z' }),
      h('path', { d: 'M12 6.5v12.7' }))
    }

    const glyphPaths = {
      plus:'M12 5v14M5 12h14',
      group:'M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM12 10v7m-3.5-3.5h7',
      sources:'M4 4h6v16H4zM10 5h5v15h-5M5 8h4m2 8h3M17 5l3.5 14',
      recall:'M17 10.5a6.5 6.5 0 1 1-13 0 6.5 6.5 0 1 1 13 0ZM15.5 15.5 21 21',
      settings:'M3 7h4m4 0h10M3 17h10m4 0h4M11 7a2 2 0 1 1-4 0 2 2 0 0 1 4 0Zm6 10a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z',
      binding:'M10 13a4.5 4.5 0 0 0 6.6 0l3-3a4.5 4.5 0 0 0-6.4-6.4L11.6 5M14 11a4.5 4.5 0 0 0-6.6 0l-3 3a4.5 4.5 0 0 0 6.4 6.4l1.6-1.5',
      edit:'M13 4H5a1.5 1.5 0 0 0-1.5 1.5v13A1.5 1.5 0 0 0 5 20h13.5a1.5 1.5 0 0 0 1.5-1.5V12M9 15l1-4 8-8a2.12 2.12 0 0 1 3 3l-8 8-4 1ZM16 5l3 3',
      restore:'M3 4v6h6M3.5 10a8.6 8.6 0 1 1 1.1 7M12 7.5V12l3.5 2',
      history:'M5 3h14v18H5ZM9 8h6m-6 4h6m-6 4h3',
      upload:'M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4M12 15V3m-5 5 5-5 5 5',
      refresh:'M20 4v6h-6M4 20v-6h6M4.2 9a8.25 8.25 0 0 1 15.2-1L20 10M4 14l.6 2a8.25 8.25 0 0 0 15.2-1',
      bin:'M3.5 6h17M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7',
    }
    function Glyph({ name, size = 15 }) {
      return h('svg', { className:'kb-glyph', width:size,height:size,viewBox:'0 0 24 24',fill:'none',
        stroke:'currentColor',strokeWidth:1.7,strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true },
        h('path',{ d:glyphPaths[name] }))
    }

    // A compact, non-interactive illustration for the library header. One viewBox
    // keeps the disc and the bridge aligned as the host's side panels change width.
    function LibrarySkyline() {
      const id = useId()
      const paint = name => 'url(#' + id + '-' + name + ')'
      const path = (d,props) => h('path',{d,...props})
      const line = (d,color) => path(d,{stroke:color || 'currentColor'})
      const district = (ink, silhouette, details) => h('g',{style:{color:ink}},
        path(silhouette,{fill:'var(--kb-base)',stroke:'currentColor'}),
        path(silhouette,{fill:'currentColor',opacity:.09}),
        path(details,{stroke:'currentColor',strokeWidth:.68,opacity:.8}))
      return h('svg',{ className:'kb-skyline',viewBox:'0 0 400 80',preserveAspectRatio:'xMidYMid meet',
        fill:'none',strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true,focusable:false },
        h('defs',null,
          h('linearGradient',{id:id+'-land'},
            ['hk','sa','us','ae','kz'].map((code,i)=>h('stop',{key:code,offset:i/4,stopColor:'var(--kb-'+code+')'}))),
          h('linearGradient',{id:id+'-orb',x2:0,y2:1},
            h('stop',{stopColor:'var(--kb-orb)'}),h('stop',{offset:1,stopColor:'var(--kb-orb-base)'})),
          h('linearGradient',{id:id+'-edge'},
            [0,1,1,0].map((opacity,i)=>h('stop',{key:i,offset:[0,.095,.91,1][i],stopColor:'#fff',stopOpacity:opacity}))),
          h('mask',{id:id+'-veil'},h('rect',{width:400,height:80,fill:paint('edge')}))),
        h('g',{ mask:paint('veil') },
          h('circle',{className:'kb-sky-disc',cx:200,cy:44,r:19,fill:paint('orb')}),
          path('M0 38Q26 32 56 48T132 46T200 56T288 43T355 42T400 36V68H0Z',
            {fill:'var(--kb-sky-ink)',opacity:.13}),
          path('M0 44h15v8h7V40h11v10h8V38h6v15h8v-8h9v-9h6v10h15v4h13V37h8v11h9V34h11v5h5v19h10V46h9v10h8v4h19v7h44v-8h12V49h5v8h9V37h10v16h12V36h7v-6h9v18h10V23h9v19h8V31h8v20h14V35h8v14h15V36h11v10h10v-8h9v11h13v18H0Z',
            {fill:paint('land'),opacity:.11}),
          district('var(--kb-hk)',
            'M8 67V50h14v17M26 67V38l7-5 7 5v29M44 67V32Q44 23 48 22v-3h7v3q5 1 5 10v35M67 67V32l10-12v47M77 67V40l10 9v18',
            'M14 67V54m3 0v13M29 44h8m-8 5h8m-8 5h8m-8 5h8M48 24v43m4-46v46m4-43v43M44 38h16m-16 15h16M67 32l10 8-10 10 10 9-10 8M77 40v27m0-8 10-10M77 20v-7M73 25v-7'),
          district('var(--kb-sa)',
            'M91 67V49l6-5 6 5v18M106 67l10-38 10 38M132 67l-2-43h18l-2 43M151 67V53l5-6 6 6v14',
            'M94 51v16m5-16v16M116 29v-8m-7 37h14m-12-8 11 8m-1-8-12 8M131 25q8 26 16 0M134 42h10m-10 5h10m-10 5h10m-10 5h10m-10 5h10M136 41v26m6-26v26M156 52v15'),
          h('circle',{cx:116,cy:44,r:2.9,fill:'var(--kb-gold)',stroke:'var(--kb-sa)',strokeWidth:.66}),
          district('var(--kb-ae)',
            'M243 67V45l7-7 7 7v22M261 67V33l6-6 6 6v34M276 67V49h3V37h2V24h2V12h2v12h2v13h2v12h3v18M296 67V34l6-4 6 4v33M313 67q-1-14 12-27l4 27Z',
            'M247 45v22m6-22v22m-10-15h14m-14 7h14M265 35v32m4-32v32M284 67V3m-3 25h6m-6 6h6m-8 8h10m-10 6h10m-13 6h16m-16 6h16M302 29v-5m-6 16h12m-12 7h12m-12 7h12m-12 7h12M325 40q-4 14 2 27m-2-27v-6m-8 20h9m-11 6h12'),
          district('var(--kb-kz)',
            'M332 67V54h3q3-16 8 0h3v13M351 67q9-16 0-34h17q-9 18 0 34ZM372 67V46q8-19 16 0v21M390 67V40l8-5v32',
            'M332 58h14m-10 0v9m6-9v9m-3-21v-5M351 33q15 14 4 34m13-34q-15 14-4 34m-5-34v34M372 46h16m-16 6h16m-16 6h16m-12-6v15m8-15v15'),
          h('circle',{cx:359.5,cy:29,r:6.8,fill:'var(--kb-gold)',stroke:'var(--kb-kz)',strokeWidth:.7}),
          line('M353 29h13m-6.5-6.8q-9 7 0 13.6m0-13.6q9 7 0 13.6','var(--kb-kz)'),
          h('g',{style:{color:'var(--kb-us)'},stroke:'currentColor'},
            path('M154 59Q166 55 174 39Q200 75 226 39Q234 55 246 59M154 60h92m-92 2h92'),
            path('M173 67V37m2 0v30m50 0V37m2 0v30M171 67h6m46 0h6',{strokeWidth:1.6}),
            path('M159 57v3m5-7v7m5-13v13m10-15v15m4-11v11m4-8v8m4-6v6m4-4v4m5-3v3m5-4v4m4-6v6m4-8v8m4-11v11m4-15v15m10-13v13m5-7v7m5-3v3',
              {strokeWidth:.68,opacity:.87}),
            path('M96 25q3-.5 5 2 1-3 5-3m127-5q3-.3 5 2 1-3 5-3m-21 8q2 0 4 1.7 1-2 4-2.5',{opacity:.68})),
          path('M0 67h400m-394 3h36m6 4h27m-6-4h40m13 2h20m12-2h19m6 4h14m6-4h24m11 4h29m-3-4h36m8 3h16m15-3h27m-6 4h21m5-4h16',
            {stroke:paint('land'),opacity:.52,strokeWidth:.8}),
          path('M50 68q2-8 8-12v12Zm10-7q4 2 6 7h-6Zm-12 9h20l-4 2H52Z',{fill:'var(--kb-brand)'})))
    }


    function Modal({ title: heading, onClose, children, className = '', actions, onKeyDown }) {
      const ref = useRef(null)
      useEffect(() => {
        const dialog = ref.current
        if (dialog && !dialog.open) dialog.showModal()
        return () => { if (dialog?.open) dialog.close() }
      }, [])
      return h('dialog', {
        ref, className: 'kb-modal ' + className, 'aria-label': heading, onKeyDown,
        onCancel: event => { event.preventDefault(); onClose() },
      }, h('div', { className: 'kb-modal-head' },
        h('h2', { title: heading }, heading), actions, h(Button, { onClick: onClose, 'aria-label': '关闭' }, '关闭')),
      children,
      )
    }

    function CatalogNav({ catalog, activeId, onSelect, onEdit }) {
      const groups = [...catalog.groups, { id: null, name: '未分组' }]
      const groupIds = new Set(catalog.groups.map(group => group.id))
      const [expanded, setExpanded] = useState(false)
      return h('aside', { className: 'kb-catalog', 'aria-label': '知识库列表', 'data-open': expanded },
        h('div', { className: 'kb-catalog-title' },
          h('h2', null, h(KnowledgeLogo,{size:24}), '知识库',
            h('span',{className:'kb-total','aria-hidden':true},catalog.libraries.length)),
          h(Button, { className:'kb-switch-library', kind:'quiet', 'aria-expanded':expanded, onClick:() => setExpanded(!expanded) },
            h(BookIcon,{ size:16 }), expanded ? '收起列表' : '切换知识库', '（' + catalog.libraries.length + '）'),
          h(Button, { kind: 'primary', onClick: () => onEdit('library-create') }, h(Glyph,{name:'plus',size:16}), '新建知识库'),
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
                kind: 'library', onClick: () => { setExpanded(false); onSelect(library.id) },
                'aria-current': library.id === activeId ? 'true' : undefined, title:library.name,
              }, h(BookIcon, { size: 15 }), h('span', null, library.name)),
            ))),
          )
        }),
        h(Button, { kind:'quiet', className:'kb-create-group', onClick: () => onEdit('group-create') }, h(Glyph,{name:'group'}),'新建分组'),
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
            : '将永久删除「' + item.name + '」的资料、笔记、索引、回收站与任务记录。此操作无法撤销，工作区的源文件会保留。'),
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
      gemma2: '本地文本检索 · 768 维 · Windows x64 CPU',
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
        const gguf = kind === 'qwen4' || kind === 'wemm'
        const needsVulkan = gguf && !vulkanReady
        const review = !active && confirm === kind
        const locked = pending || active
        const install = () => {
          setConfirm(kind)
          setVulkan(installed && needsVulkan)
          setError('')
        }
        const start = check => submit('model_install', { kind, confirm: true, check,
          vulkan: gguf && (check ? vulkanReady : vulkan) })
        const state = running ? '处理中' : invalid ? '校验失败' : !supported ? '暂不支持' : installed ? '已安装'
          : remaining ? '待下载' : '待安装依赖'
        return h('li', { key: kind, role: 'group', 'aria-label': name, className: 'kb-model-item' },
          h('div', { className: 'kb-split' },
            h('strong', null, name),
            h('span', { className: 'kb-state', 'data-ready': supported && installed && !invalid }, state)),
          h('p', { className: 'kb-meta' }, modelSize(model.size), ' · ', modelDescriptions[kind],
            gguf && vulkanReady && ' · Vulkan 已安装'),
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
              gguf && !runtimeReady && '安装 CPU 运行时',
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
        info.staged > 0 && '当前资料已缓存 ' + info.staged + ' 张图片向量',
        info.skipped > 0 && '跳过 ' + info.skipped + ' 处无法解码的图片',
      ].filter(Boolean)
      return h('div', { className: 'kb-index-info', role: 'status' },
        h('p', { className: 'kb-meta' }, h('strong', { 'data-ready': info.ready },
          info.background ? '后台准备中' : info.ready ? '索引就绪' : info.active ? '资料处理中' : '待准备'), ' · ', stats.join(' · ')),
        !info.ready && h(Button, { kind: 'text', onClick: refresh }, '刷新索引进度'),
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

      return h('fieldset', { className: 'kb-provider kb-service' },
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

    function LibrarySettings({ library, board, defaultEmbedding, onSave }) {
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
        const info = await rpc('model_status', args, signal)
        state.setInfo(info)
        if (info.active) throw new Error('还有资料正在入库，请在完成后重试。')
        if (info.ready && !(includeText && info.ocrAvailable && info.ocrPending)) return
        setBuilding(true)
        const task = await rpc('task_create', { libraryId: library.id, kind:'prepare', model:target, ocr:includeText })
        notifyTasks(library.id)
        // Leaving this form stops waiting, never the server job. Unsaved settings stay unsaved.
        while (!signal.aborted) {
          await new Promise(resolve => setTimeout(resolve,1600))
          signal.throwIfAborted()
          const current = await rpc('task_list', { libraryId:library.id, taskId:task.id }, signal)
          state.setInfo(await rpc('model_status',args,signal))
          if (current.state === 'done') break
          if (['paused','canceled','partial'].includes(current.state)) {
            throw new Error(current.errors[0]?.error || '索引任务已暂停或取消，未切换模型。可在任务记录中查看。')
          }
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
          const switching = target !== previous.embedding.kind && (localModels.has(target) || target === 'none')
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
            : switching ? '已切换到 ' + (localModels.get(target) || '关键词检索') + '，原索引已保留。' : '已保存设置')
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
                ? '支持文本和以图搜图。文字搜图会检索 Office 图片、PDF 和幻灯片整页、画板图中文字及附近图题。'
                : '仅检索文本。搜图请使用 WeMM。'),
              h('p', { className: 'kb-meta' }, '本地模型独立建索引，切换时保留原有向量。'),
              state.info && (!state.info.ready || (state.info.ocrAvailable && !!state.info.ocrPending)) && !state.info.active && !state.info.background && h(Button, {
                disabled: busy || !!board.active, onClick: e => void save(e, true),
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
          h('span', { className: 'kb-meta' }, '本机后台正在准备索引。离开设置页后任务继续，完成后需回来保存设置。')),
        h('div', { className: 'kb-row' },
          h(Button, { kind: 'primary', type: 'submit', disabled: busy || !!missing || checking || !!board.active }, busy ? '保存中…' : '保存设置'),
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

    // Render a small, read-only subset. Never mount document HTML, external images, or executable links.
    function safeLink(value) {
      if (!/^https?:\/\/[^\s<>]{1,2048}$/i.test(value || '')) return null
      try {
        const url = new URL(value)
        return url.username || url.password ? null : url.href
      } catch { return null }
    }

    function Highlight({ text, query }) {
      if (!query || typeof text !== 'string') return text
      const probe = new RegExp('(' + query.replace(/[.*+?^$()|[\]\\]/g, '\\$&') + ')', 'gi')
      return text.split(probe).map((s, index) => index % 2
        ? h('mark', { key: index, 'data-kb-match': '' }, s) : s)
    }

    function inlineText(text, query) {
      // Cap individual tokens so a half-parsed Markdown table cannot stall the transcript.
      const pattern = /<br\s*\/?>|!\[([^\]\n]{0,320})\]\([^\)\n]{1,2000}\)|\[([^\]\n]{1,320})\]\(([^\)\n]{1,2000})\)|\*\*([^*\n]{1,1200})\*\*|\x60([^\x60\n]{1,1200})\x60/gi
      const nodes = []
      let index = 0
      function push(value, tag, props) {
        if (!value) return
        const child = h(Highlight, { text: value, query, key: nodes.length })
        nodes.push(tag ? h(tag, { ...props, key: nodes.length }, child) : child)
      }
      for (const m of text.matchAll(pattern)) {
        push(text.slice(index, m.index))
        index = m.index + m[0].length
        if (m[1] != null) push(m[1] || '图片', 'em')
        else if (m[2] != null) {
          const href = safeLink(m[3])
          push(m[2], href ? 'a' : 'span', href ? { href, target: '_blank', rel: 'noopener noreferrer' } : {})
        } else if (m[4]) push(m[4], 'strong')
        else if (m[5]) push(m[5], 'code')
        else nodes.push(h('br', { key: nodes.length }))
      }
      push(text.slice(index))
      return nodes
    }

    function richBlocks(text, query) {
      const lines = text.replace(/\r\n?/g, '\n').split('\n')
      const output = []
      let i = 0
      const isRow = line => /^\s*\|.*\|/.test(line) || /[^\\]\|.*[^\\]\|/.test(line)
      const divider = line => /^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(line)
      while (i < lines.length) {
        const line = lines[i++].trim()
        if (!line) continue
        if (/^\x60{3}/.test(line)) {
          const code = []
          while (i < lines.length && !/^\s*\x60{3}/.test(lines[i])) code.push(lines[i++])
          i++
          output.push(h('pre', { key: i }, h(Highlight, { query, text: code.join('\n') })))
          continue
        }
        if (divider(line)) continue
        if (isRow(line) || (line.includes('|') && divider(lines[i] || ''))) {
          const rows = [line]
          while (i < lines.length && (isRow(lines[i]) || divider(lines[i]) ||
            (lines[i].includes('|') && divider(rows[1] || '')))) rows.push(lines[i++].trim())
          const heading = divider(rows[1] || '')
          output.push(h('div', { className: 'kb-grid-scroll', key: i },
            h('table', null, h('tbody', null, rows.map((row, r) => {
              if (divider(row)) return null
              const cells = row.replace(/^\||\|$/g, '').split(/(?<!\\)\|/)
              if (cells.every(x => !x.trim())) return null
              return h('tr', { key: r }, cells.map((cell, c) => h(heading && !r ? 'th' : 'td',
                { key: c }, inlineText(cell.trim().replace(/\\\|/g, '|'), query))))
            })))))
        } else {
          const heading = line.match(/^(#{1,6})\s+(.+)/)
          const bullet = line.match(/^[-+*]\s+(.+)/)
          const quote = /^>\s?/.test(line)
          const cleaned = heading ? heading[2] : bullet ? '•  ' + bullet[1] : line.replace(/^>\s?/, '')
          output.push(h(heading ? 'h' + heading[1].length : quote ? 'blockquote' : 'p',
            { key: i }, inlineText(cleaned, query)))
        }
      }
      return output
    }

    function RichText({ text, query = '', plain = false }) {
      if (!text) return null
      return h('div', { className: 'kb-rich' }, plain
        ? h('p', null, h(Highlight, { text, query })) : richBlocks(text, query))
    }

    function excerpt(text, limit = 160) {
      const value = String(text || '').replace(/<br\s*\/?>/gi, ' ')
        .replace(/!?\[([^\]\n]{0,320})\]\([^\)\n]{1,2000}\)/g, '$1')
        .replace(/^[#\s]+|\*\*|\x60|(?:\|\s*:?-+:?\s*)+\|?/gm, '').replace(/\s*\|+\s*/g, ' · ')
        .replace(/\s+/g, ' ').trim().replace(/·(?: ·)+/g, '·').replace(/^· ?| ?·$/g, '')
      return value.length > limit ? value.slice(0,limit) + '…' : value
    }

    function ChunkCards({ chunks, anchor, query }) {
      if (!chunks.length) return h('p', { className: 'kb-empty' }, '没有文本片段。图片资料请查看原图或准备图文索引。')
      return h('ol', { className: 'kb-chunks' }, chunks.map(chunk => {
        const active = chunk.chunk === anchor?.chunk
        const chars = active && anchor.textOffset != null ? Array.from(chunk.text) : null
        const partial = chars && anchor.length < chars.length
        const at = anchor?.textOffset
        return h('li', { key: chunk.chunk, 'aria-current': active || undefined,
          'data-kb-anchor': active && !partial ? '' : undefined },
          h('div', { className: 'kb-meta' },
            [chunk.page != null ? '第 ' + chunk.page + ' 页' : null, '片段 ' + chunk.chunk,
              active && '当前依据'].filter(Boolean).join(' · ')),
          partial ? h(Fragment, null,
            h(RichText, { text: chars.slice(0,at).join(''), query }),
            h('section', { className: 'kb-passage', 'data-kb-anchor': '' },
              h('div', { className: 'kb-meta' }, '本轮引用摘录'),
              h(RichText, { text: chars.slice(at,at+anchor.length).join(''), query })),
            h(RichText, { text: chars.slice(at+anchor.length).join(''), query }))
          : h(RichText, { text: chunk.text, query }))
      }))
    }

    function PageNav({ page, pages, more, onPage, busy, label = '翻页' }) {
      if (!(pages > 1 || more || page > 1)) return null
      return h('nav', { className: 'kb-toolbar kb-pages', 'aria-label': label },
        h(Button, { kind: 'quiet', disabled: busy || page <= 1, onClick: () => onPage(page-1) }, '上一页'),
        pages > 1 && pages <= 250
          ? h('select', { value: page, disabled: busy, 'aria-label': label + '页码',
            onChange: e => onPage(Number(e.target.value)) },
            Array.from({ length: pages }, (_, n) => h('option', { key: n+1, value: n+1 }, (n+1) + ' / ' + pages)))
          : h('span', { className: 'kb-meta' }, '第 ' + page + ' 页', pages && ' / ' + pages),
        h(Button, { kind: 'quiet', disabled: busy || !(more || page < pages), onClick: () => onPage(page+1) }, '下一页'),
      )
    }


    function pictureURL(libraryId, sourceId, picture, detail = false, pictureVersion) {
      return endpoint + 'picture?' + new URLSearchParams({ libraryId, sourceId, picture, detail: detail ? '1' : '0',
        ...(pictureVersion ? { pictureVersion } : {}) })
    }

    function PictureView({ libraryId, sourceId, pictures, selected, match }) {
      const [position, setPosition] = useState(() => selected == null ? 0 : pictures.findIndex(pic => pic.picture === selected))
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
            h('a', { className: 'kb-link-button', href: pictureURL(libraryId, sourceId, item.picture, false, item.pictureVersion) + '&original=1',
              download: true }, '下载原图'),
          ),
        ),
        item.picture === selected && match?.kind && h(PictureMatch, { match }),
        h('div', { className: 'kb-lightbox', 'data-zoom': zoom, key: item.picture, ref: stage },
          h('div', { className: 'kb-picture-frame', style: { width, aspectRatio: item.width + ' / ' + item.height } },
            h('img', { src: pictureURL(libraryId, sourceId, item.picture, true, item.pictureVersion), alt: '资料图片 ' + item.picture,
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
        '当前库没有可检索的图片。可导入图片、DOCX、XLSX、PDF 或演示文稿。')
      return h(Fragment, null,
        h('p', { className: 'kb-meta' }, hits.some(item => item.match)
          ? '优先显示匹配文字或图题的图片。分数是 WeMM 视觉相似度。点开整图可核对识别结果。'
          : '按 WeMM 视觉相似度排列。点击缩略图查看整图。'),
        h('ol', { className: 'kb-gallery' }, hits.map((item, i) => h('li', { key: item.sourceId + ':' + item.picture },
          h(Button, { className: 'kb-thumb', 'aria-label': '查看相似图片 ' + (i + 1),
            onClick: () => onOpen(item.sourceId, 'pictures', item.picture, item.match, item) },
            h('img', { src: pictureURL(item.libraryId, item.sourceId, item.picture, false, item.pictureVersion), loading: 'lazy',
              alt: item.location + ' · 图 ' + item.picture }),
          ),
          h('div', { className: 'kb-split' },
            h('strong', { className: 'kb-score' }, '#' + (i + 1) + ' · ' + Number(item.score).toFixed(4)),
            h('span', { className: 'kb-meta' }, item.width + ' × ' + item.height),
          ),
          item.match && h(PictureMatch, { match: item.match }),
          h(Button, { kind: 'text', onClick: () => onOpen(item.sourceId, 'preview', item.picture, item.match, item) }, item.path),
          h('p', { className: 'kb-meta' }, item.location, ' · 图 ', item.picture,
            item.occurrences > 1 ? ' · 共 ' + item.occurrences + ' 处' : ''),
          item.otherLocations?.length > 0 && h('details', { className: 'kb-duplicates' },
            h('summary', null, '查看同图的其他位置'),
            item.otherLocations.map(place => h(Button, { kind: 'text', key: place.sourceId + ':' + place.picture,
              onClick: () => onOpen(place.sourceId, 'pictures', place.picture, item.match?.box ? { box: item.match.box } : null, place) },
              place.path + ' · ' + place.location + ' · 图 ' + place.picture)),
          ),
        ))),
      )
    }

    function OriginalImage({ source, member, page }) {
      const [failed, setFailed] = useState(false)
      const query = new URLSearchParams({ libraryId: source.libraryId, sourceId: source.id, version: source.version })
      if (member) query.set('member', member)
      if (page) query.set('page', page)
      return failed ? h('span', { className: 'kb-meta' }, '图片未能载入，请下载原件核对。')
        : h('img', { src: endpoint + 'reader-image?' + query, alt: page ? '原件第 ' + page + ' 页' : '文档插图',
          loading: 'lazy', decoding: 'async', onError: () => setFailed(true) })
    }

    function DocumentBlocks({ blocks, source, query }) {
      return blocks.map((block, index) => {
        if (block.type === 'table') {
          return h('div', { className: 'kb-grid-scroll', key: index },
            h('table', null, h('tbody', null, block.rows.map((row, i) =>
              h('tr', { key: i }, row.map((cell, j) =>
                h('td', { key: j, style: { backgroundColor: cell.shade }, colSpan: cell.span, rowSpan: cell.down },
                  h(DocumentBlocks, { blocks: cell.body, source, query }))))))))
        }
        return h(block.level ? 'h' + block.level : 'p', { key: index, style: { textAlign: block.align } },
          block.list && '•  ', block.runs.map((run, i) => {
            if (run.image) return h(OriginalImage, { key: i, source, member: run.image })
            const href = safeLink(run.href)
            const style = {
              color: run.color, backgroundColor: run.background, fontWeight: run.b ? 'bold' : undefined,
              fontSize: run.size ? run.size + 'pt' : undefined, fontStyle: run.i ? 'italic' : undefined,
              textDecoration: run.strike ? 'line-through' : run.u ? 'underline' : undefined,
            }
            return h(href ? 'a' : 'span', { key: i, style, ...(href ? { href, target: '_blank', rel: 'noopener noreferrer' } : {}) },
              h(Highlight, { text: run.text, query }))
          }))
      })
    }

    function ReadingPage({ view, query, picture, match, libraryId, sourceId, busy }) {
      const { tab, source, anchor } = view
      if (anchor?.stale) return null
      if (tab === 'pictures') return h(PictureView, { libraryId, sourceId, pictures: view.pictures,
        selected: anchor?.picture ?? picture, match, version: source.version })
      if (tab === 'chunks') return h(ChunkCards, { chunks: view.chunks, anchor, query })
      if (view.format === 'image') return h('div', { className: 'kb-page-image' },
        h(OriginalImage, { key: view.page, source, page: view.page }))
      if (view.blocks) return h('article', { className: 'kb-rich kb-office' }, h(DocumentBlocks, { blocks: view.blocks, source, query }))
      if (!view.text) return h('p', { className: 'kb-empty' }, busy ? '正在处理…' : '这份资料没有可显示的正文。可查看图片或下载原件。')
      if (tab === 'text' && anchor?.offset != null) {
        const chars = Array.from(view.text)
        const at = anchor.offset - view.start
        if (at >= 0 && at < chars.length) return h(Fragment, null,
          h(RichText, { text: chars.slice(0, at).join(''), query }),
          h('section', { className: 'kb-passage', 'data-kb-anchor': '' },
            h('div', { className: 'kb-meta' }, '当前依据'),
            h(RichText, { text: chars.slice(at, at + anchor.length).join(''), query })),
          h(RichText, { text: chars.slice(at + anchor.length).join(''), query }))
      }
      return h(RichText, { text: view.text, query, plain: view.format === 'plain' })
    }

    function SourceDetail({ libraryId, sourceId, initialTab, picture, match, hit, onClose }) {
      const [view, setView] = useState(null)
      const [error, setError] = useState('')
      const [loading, setLoading] = useState(true)
      const [destination, setDestination] = useState({ tab: initialTab ?? 'preview', locate: !!hit && initialTab !== 'preview', page: 1 })
      const [zoom, setZoom] = useState(100)
      const [full, setFull] = useState(false)
      const [query, setQuery] = useState('')
      const [matches, setMatches] = useState([0, 0])
      const pageRef = useRef(null)
      const find = useRef(null)
      const positions = useRef(new Map())
      const version = useRef(null)
      const source = view?.source
      const name = source?.name ?? hit?.path?.split('/').at(-1) ?? '资料详情'
      const tab = view?.tab ?? destination.tab
      const active = ['reading','embedding'].includes(source?.status)
      const stale = view?.anchor?.stale
      const location = view && (tab + '/' + view.page)
      useEffect(() => {
        const controller = new AbortController()
        const signal = controller.signal
        let timer
        async function read() {
          try {
            const value = await rpc('source_view', { libraryId, sourceId, ...destination, version: version.current, hit }, signal)
            if (signal.aborted) return
            if (['reading','embedding'].includes(value.source?.status)) timer = setTimeout(read, 1800)
            else if (value.source) version.current = value.source.version
            setView(value)
            setLoading(false)
          } catch (failure) {
            if (!signal.aborted) { setLoading(false); setError(failure.message) }
          }
        }
        void read()
        return () => { controller.abort(); clearTimeout(timer) }
      }, [libraryId, sourceId, destination, hit])

      function go(nextTab, nextPage = 1, locate = false) {
        const node = pageRef.current
        if (node && view) positions.current.set(location, [node.scrollLeft, node.scrollTop])
        setError('')
        setLoading(true)
        setQuery('')
        setDestination({ tab: nextTab, page: nextPage, locate })
      }
      function navigateMatch(delta, reset = false) {
        const marks = pageRef.current?.querySelectorAll('mark[data-kb-match]') || []
        const total = marks.length
        const index = reset ? 0 : (matches[0] - 1 + delta + total) % total
        if (total) {
          pageRef.current.querySelector('mark[aria-current]')?.removeAttribute('aria-current')
          marks[index].setAttribute('aria-current', 'true')
          marks[index].scrollIntoView({ block: 'center', inline: 'nearest' })
        }
        setMatches([total ? index + 1 : 0, total])
      }
      useLayoutEffect(() => {
        if (!view || !pageRef.current || loading) return
        const body = pageRef.current
        const anchor = body.querySelector('[data-kb-anchor]')
        const previous = positions.current.get(location)
        if (anchor && (destination.locate || !previous)) anchor.scrollIntoView({ block: 'center', inline: 'nearest' })
        else body.scrollTo(...(previous ?? [0, 0]))
      }, [view, loading, destination, location])
      useLayoutEffect(() => { navigateMatch(0, true) }, [query, view])
      function shortcut(e) {
        if (!(e.ctrlKey || e.metaKey)) return
        if (e.key.toLowerCase() === 'f' && find.current) {
          e.preventDefault()
          find.current.focus()
          find.current.select()
        }
      }
      const tools = h(Fragment, null,
        source?.canDownload && !error && h('a', { className: 'kb-link-button', href: sourceURL(libraryId, sourceId, source.version), download: name }, '下载原件'),
        h(Button, { kind: 'quiet', onClick: () => setFull(!full) }, full ? '还原窗口' : '放大窗口'))
      return h(Modal, { title: name, onClose, actions: tools, className: 'kb-reader' + (full ? ' kb-expanded' : ''), onKeyDown: shortcut },
        h('div', { className: 'kb-read-controls' },
          source && source.name !== source.path && h('div', { className: 'kb-path', title: source.path }, source.path),
          source && h('div', { className: 'kb-split' },
            h('nav', { className: 'kb-toolbar', 'aria-label': '阅读方式' },
              [['preview', '原文预览'], ['text', '解析正文'], ['chunks', '检索片段'],
                ...(view.pictures?.length ? [['pictures', '图片 · ' + view.pictures.length]] : [])].map(([id, label]) =>
                h(Button, { key: id, kind: 'quiet', disabled: loading, 'aria-pressed': tab === id,
                  onClick: () => { if (id !== tab) go(id) } }, label))),
            tab !== 'pictures' && h('div', { className: 'kb-toolbar kb-zoom' },
              h(Button, { kind: 'quiet', 'aria-label': '缩小', disabled: zoom <= 50, onClick: () => setZoom(Math.max(50,zoom-10)) }, '−'),
              h('input', { type: 'range', min: 50, max: 250, step: 1, value: zoom, 'aria-label': '文档缩放',
                onChange: e => setZoom(+e.target.value) }),
              h(Button, { kind: 'quiet', title: '恢复到 100%', onClick: () => setZoom(100) }, zoom + '%'),
              h(Button, { kind: 'quiet', 'aria-label': '放大', disabled: zoom >= 250, onClick: () => setZoom(Math.min(250,zoom+10)) }, '+'))),
          source && h('div', { className: 'kb-split' },
            tab !== 'pictures' && view.format !== 'image' && h('div', { className: 'kb-toolbar kb-find' },
              h('input', { type: 'search', value: query, ref: find, maxLength: 120, placeholder: '在本页查找', 'aria-label': '在本页查找',
                onChange: e => setQuery(e.target.value), onKeyDown: e => {
                  if (e.key === 'Enter') { e.preventDefault(); navigateMatch(e.shiftKey ? -1 : 1) }
                } }),
              query && h(Fragment, null,
                h('span', { className: 'kb-meta', role: 'status' }, matches.join(' / ')),
                h(Button, { kind: 'quiet', disabled: !matches[1], 'aria-label': '上一个匹配', onClick: () => navigateMatch(-1) }, '↑'),
                h(Button, { kind: 'quiet', disabled: !matches[1], 'aria-label': '下一个匹配', onClick: () => navigateMatch(1) }, '↓'))),
            hit && h(Button, { kind: 'text', disabled: loading, onClick: () => go(tab,1,true) }, '回到引用处'),
            h(PageNav, { ...view, busy: loading, label: '文档', onPage: n => go(tab,n) })),
          view?.anchor?.legacy && h('p', { className: 'kb-meta' }, '旧引用没有版本记录，已核对当前摘录，完整版本可能有差异。'),
          view?.notice && h('p', { className: 'kb-meta' }, view.notice),
          tab === 'preview' && view?.blocks && h('p', { className: 'kb-meta' }, '阅读视图保留主要内容，精确排版请以原件为准。'),
          source?.error && h('p', { className: 'kb-error' }, source.error),
          (active || loading) && h('p', { className: 'kb-meta', role: 'status' }, active ? '正在处理，完成后自动更新…' : '正在读取资料…'),
          error && h('div', { className: 'kb-row' }, h(Feedback, { error }),
            h(Button, { onClick: () => go(destination.tab, destination.page, destination.locate) }, '重试'))),
        h('div', { className: 'kb-reader-body', ref: pageRef, tabIndex: 0, 'aria-label': '阅读区', 'aria-busy': loading },
          stale && h('section', { className: 'kb-snapshot' },
            h('h2', null, '原引用已无法定位'),
            h('p', { className: 'kb-meta' }, '资料可能已更新、移除或重新索引。下方保留本轮摘录。'),
            h('p', { className: 'kb-meta' }, hit?.path),
            h(RichText, { text: hit?.text })),
          source && !error && !loading && h('div', { key: location, className: 'kb-paper' + (view.blocks ? ' kb-sheet' : ''),
            style: { zoom: tab === 'pictures' ? 1 : zoom/100,
              width: tab === 'preview' && (view.format === 'image' || view.blocks) ? zoom + '%' : undefined } },
            h(ReadingPage, { view, query, libraryId, sourceId, picture, match, busy: active }))),
      )
    }


    const taskKinds = { import: '导入资料', reindex: '重新索引', retry: '重试资料', prepare: '准备索引', replace:'重试替换' }
    const taskStates = {
      queued: '排队中', running: '处理中', pausing: '准备暂停', stopping: '准备取消',
      paused: '已暂停', done: '已完成', partial: '部分失败', canceled: '已取消',
    }
    const outcomes = {
      added: '新增', updated: '替换', unchanged: '未变化', skipped: '跳过', indexed: '已索引',
      failed: '失败', waiting: '未处理', running: '处理中',
    }
    const isActiveTask = row => row && !['done', 'partial', 'canceled'].includes(row.state)
    const isWorking = item => ['reading', 'embedding'].includes(item.status)
    const asTargets = rows => rows.map(({ id, version }) => ({ id, version }))
    const taskEvents = new EventTarget()
    const notifyTasks = id => taskEvents.dispatchEvent(new CustomEvent('change', { detail: id }))
    const timeLabel = stamp => new Date(stamp).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', hour12: false })

    function useTasks(libraryId) {
      const [snapshot, setSnapshot] = useState({})
      const [epoch, setEpoch] = useState(0)
      const refresh = () => setEpoch(n => n+1)
      useEffect(() => {
        if (!libraryId) return
        const controller = new AbortController()
        let timer
        async function poll() {
          try {
            const { tasks } = await rpc('task_list', { libraryId }, controller.signal)
            if (controller.signal.aborted) return
            setSnapshot({ libraryId, tasks })
            if (isActiveTask(tasks[0]) && tasks[0].state !== 'paused') timer = setTimeout(poll, 1600)
          } catch (failure) {
            if (!controller.signal.aborted) {
              setSnapshot(old => ({ libraryId, tasks: old.libraryId === libraryId ? old.tasks : [], error: failure.message }))
              timer = setTimeout(poll, 10000)
            }
          }
        }
        const change = e => { if (e.detail === libraryId) refresh() }
        taskEvents.addEventListener('change', change)
        window.addEventListener('focus', refresh)
        void poll()
        return () => {
          clearTimeout(timer)
          controller.abort()
          window.removeEventListener('focus', refresh)
          taskEvents.removeEventListener('change', change)
        }
      }, [libraryId, epoch])
      const current = snapshot.libraryId === libraryId
      const rows = current ? snapshot.tasks || [] : []
      const active = rows.find(isActiveTask)
      const revision = rows[0] ? [rows[0].id,rows[0].state,rows[0].total-(rows[0].counts.waiting||0)-(rows[0].counts.running||0)].join('/') : ''
      function accept(task) {
        setSnapshot({ libraryId, tasks: [task,...rows.filter(t => t.id !== task.id)] })
      }
      return { libraryId, rows, active, revision, ready: current && !snapshot.error, error: current && snapshot.error, refresh, accept }
    }

    function TaskSummary({ task }) {
      const { total, counts, state } = task
      const completed = total - (counts.waiting || 0) - (counts.running || 0)
      return h('div', { className: 'kb-task-summary', 'data-state':state, 'data-updated':task.updated },
        h('div', { className: 'kb-row' },
          h('strong', null, taskKinds[task.kind], task.model && ' · ' + (localModels.get(task.model) || task.model)),
          h('span', { className: counts.failed ? 'kb-error' : 'kb-meta' }, taskStates[state],
            task.kind !== 'prepare' && '  ' + completed + ' / ' + total)),
        isActiveTask(task) && h('progress', { max: total, 'aria-label': '任务进度',
          value: task.kind === 'prepare' ? undefined : completed }),
        task.kind !== 'prepare' && h('div', { className: 'kb-meta' },
          Object.keys(outcomes).filter(k => counts[k]).map(k => outcomes[k] + ' ' + counts[k]).join(' · ')),
        task.current && task.kind !== 'prepare' && h('div', { className: 'kb-path', title: task.current }, task.current),
        ['pausing','stopping'].includes(state) && h('div', { className: 'kb-meta' }, '当前文件或索引批次处理完即停止，已完成项保留。'),
        task.note && h('div', { className: 'kb-meta' }, task.note),
        !!counts.failed && task.errors[0] && h('div', { className: 'kb-error' }, task.errors[0].path, ' · ', task.errors[0].error))
    }

    function TaskHistory({ board, initial, onClose, actions, error }) {
      const [id, setId] = useState(initial?.id)
      const [page, setPage] = useState(1)
      const [failed, setFailed] = useState(!!initial?.counts.failed)
      const [value, setValue] = useState(null)
      const [issue, setIssue] = useState('')
      const task = board.rows.find(row => row.id === id)
      const count = failed ? task?.counts.failed || 0 : task?.total || 0
      useEffect(() => {
        if (!id) return
        const controller = new AbortController()
        setIssue('')
        rpc('task_list', { libraryId: board.libraryId, taskId: id, details: true, failedOnly: failed, offset: (page-1)*25 },
          controller.signal).then(result => { if (!controller.signal.aborted) setValue(result) })
          .catch(failure => { if (!controller.signal.aborted) setIssue(failure.message) })
        return () => controller.abort()
      }, [board.libraryId, board.revision, page, failed, id])
      return h(Modal, { title: '任务记录', onClose }, h('div', { className: 'kb-stack' },
        h(Feedback, { error: error || issue }),
        h('select', { 'aria-label': '选择任务', value: id, onChange: e => {
          setId(e.target.value); setPage(1); setValue(null); setFailed(false)
        } }, board.rows.map(t => h('option', { key: t.id, value: t.id },
          timeLabel(t.updated) + ' · ' + taskKinds[t.kind] + ' · ' + taskStates[t.state] + ' · ' + t.total + ' 项'))),
        task && h(TaskSummary, { task }),
        task && h('div', { className: 'kb-split' },
          h('label', { className: 'kb-row kb-check' }, h('input', { type: 'checkbox', checked: failed,
            onChange: e => { setFailed(e.target.checked); setPage(1); setValue(null) } }), '只看失败项'),
          actions(task)),
        h('ul', { className: 'kb-list-lines' }, value?.id === id && value.items.map(item =>
          h('li', { key: item.n },
            h('span', null, item.path, item.error && h('div', { className: 'kb-error' }, item.error)),
            h('span', { className: 'kb-meta' }, outcomes[item.status])))),
        !count && h('p', { className: 'kb-meta' }, '当前没有符合条件的记录。'),
        h(PageNav, { page, pages: Math.ceil(count / 25), onPage: setPage, label: '任务' })))
    }

    function TaskBar({ board, historySlot }) {
      const [history, setHistory] = useState(null)
      const [pending, setPending] = useState(false)
      const [error, setError] = useState('')
      const [confirm, setConfirm] = useState(null)
      const [hidden, setHidden] = useState('')
      const current = board.rows[0]
      async function control(task, command) {
        if (pending) return
        setPending(true)
        setError('')
        try {
          board.accept(await rpc('task_control', { libraryId: board.libraryId, taskId: task.id, command }))
          setConfirm(null)
        } catch (failure) { setError(failure.message) }
        finally { setPending(false); board.refresh() }
      }
      function actions(task) {
        const { state, counts } = task
        const command = (label, key) => h(Button, { disabled: pending, onClick: () =>
          key === 'cancel' || (key === 'retry' && task.conflict === 'replace')
            ? setConfirm({ task,key }) : void control(task,key) }, label)
        return h('div', { className: 'kb-toolbar' },
          ['queued','running'].includes(state) && command('暂停','pause'),
          state === 'paused' && command('继续任务','resume'),
          ['queued','running','paused','pausing'].includes(state) && command('取消任务','cancel'),
          !board.active && !!counts.failed && command('重试失败项','retry'))
      }
      const collapsed = current && hidden === current.id && !board.active
      return h(Fragment, null,
        (board.error || error) && h('div', { className: 'kb-row' }, h(Feedback, { error: board.error || error }),
          h(Button, { onClick: () => { setError(''); board.refresh() } }, '刷新任务')),
        collapsed && historySlot ? createPortal(h(Button, {kind:'quiet',onClick:()=>setHistory(current)},
          h(Glyph,{name:'history'}),'任务记录'),historySlot) :
        current && h('div', { className: 'kb-split ' + (collapsed ? 'kb-past' : 'kb-task-bar'), 'data-state':current.state },
          !collapsed && h('div', { role: 'status' }, h(TaskSummary, { task: current })),
          h('div', { className: 'kb-row' }, !collapsed && actions(current),
            h(Button, { kind: 'text', onClick: () => setHistory(current) }, '任务记录'),
            !collapsed && !board.active && h(Button, { kind: 'quiet', onClick: () => setHidden(current.id) }, '收起'))),
        history && h(TaskHistory, { board, initial: history, actions, error, onClose: () => setHistory(null) }),
        confirm && h(Modal, { title: confirm.key === 'retry' ? '重试替换' : '取消任务', onClose: () => setConfirm(null) },
          h('div', { className: 'kb-stack' },
            h('p', null, confirm.key === 'retry' ? '将重试原任务中失败的 ' + confirm.task.counts.failed + ' 份资料。经原版本校验后，替换成功的旧资料会移入回收站。'
              : '当前文件或批次完成后停止。已完成项保留，尚未开始的项目将不再处理。'),
            h(Feedback, { error }),
            h('div', { className: 'kb-row' }, h(Button, { onClick: () => setConfirm(null) }, '返回'),
              h(Button, { kind: 'danger', disabled: pending, onClick: () => control(confirm.task,confirm.key) },
                confirm.key === 'retry' ? '确认重试替换' : '确认取消任务')))))
    }

    // Uploads are owned by the plugin until the server accepts their durable task.
    // Switching tabs or libraries must not abort, duplicate or redirect a batch.
    const transfers = new Map()
    const transferEvents = new EventTarget()
    function transferChanged(id) { transferEvents.dispatchEvent(new CustomEvent('change', { detail: id })) }
    function useTransfer(id) {
      const [, redraw] = useState(0)
      useEffect(() => {
        const update = event => { if (event.detail === id) redraw(n => n+1) }
        transferEvents.addEventListener('change',update)
        return () => transferEvents.removeEventListener('change',update)
      }, [id])
      return transfers.get(id)
    }
    async function transferFiles(libraryId, batch, conflict, prepareImages) {
      if (transfers.get(libraryId)?.running) return
      const controller = new AbortController()
      const ticket = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2,'0')).join('')
      const state = { running: true, done: 0, total: batch.length, failed: [], controller }
      transfers.set(libraryId,state)
      transferChanged(libraryId)
      const files = []
      let cursor = 0
      async function next() {
        while (!controller.signal.aborted && cursor < batch.length) {
          const row = batch[cursor++]
          try {
            const { file, relativePath, expected } = row
            const params = new URLSearchParams({ stage: '1', ticket, name: file.name })
            const staged = await request('upload?' + params, { body: file, signal: controller.signal })
            if (!staged.digest) throw new Error('请重启 DSH 加载新版导入服务。')
            files.push({ name: file.name, relativePath, expected, digest: staged.digest })
          } catch (failure) {
            if (!controller.signal.aborted) state.failed.push({ ...row, issue: failure.message })
          }
          state.done++
          transferChanged(libraryId)
        }
      }
      try {
        await Promise.all(Array.from({ length: Math.min(3, batch.length) }, next))
        controller.signal.throwIfAborted()
        if (files.length) {
          state.accepting = true
          transferChanged(libraryId)
          await rpc('task_create', { libraryId, kind: 'import', ticket, conflict, files, prepareImages })
        }
      } catch (failure) {
        state.issue = controller.signal.aborted ? '已取消暂存，本批未提交入库。' : '未确认任务是否提交，请先查任务记录。' + failure.message
        state.failed = batch
      } finally {
        if (state.issue || !files.length) {
          // The server ignores this request if a task has already claimed the batch.
          await rpc('task_discard', { libraryId, ticket }).catch(() => {})
        }
        state.running = false
        if (!state.failed.length && !state.issue) transfers.delete(libraryId)
        transferChanged(libraryId)
        notifyTasks(libraryId)
      }
    }

    function ImportBox({ library, board, folder, changed }) {
      const id = library.id
      const [mode, setMode] = useState('file')
      const [choices, setChoices] = useState([])
      const [over, setOver] = useState(false)
      const [note, setNote] = useState('')
      const [name, setName] = useState('')
      const [url, setUrl] = useState('')
      const [conflict, setConflict] = useState('skip')
      const [prepare, setPrepare] = useState(true)
      const [showImport, setShowImport] = useState(false)
      const [check, setCheck] = useState(null)
      const [busy, setBusy] = useState(false)
      const [error, setError] = useState('')
      const [message, setMessage] = useState('')
      const picker = useRef(null)
      const directory = useRef(null)
      const mounted = useRef(false)
      const transfer = useTransfer(id)
      const visual = settingsOf(library).embedding.kind === 'wemm'
      const disabled = busy || !!transfer?.running || !!board.active || !board.ready
      useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
      function append(rows, keepLocation = false) {
        if (rows.length + choices.length > 5000) return setError('每批最多 5000 份，请分批选择。')
        setError('')
        setMessage('')
        const start = folder ? folder + '/' : ''
        setChoices(old => old.concat(rows.map(({ file, relativePath }) => ({ file,
          relativePath: (keepLocation ? '' : start) + relativePath.replaceAll('\\','/') }))))
      }
      async function drop(e) {
        e.preventDefault()
        setOver(false)
        if (disabled) return
        setBusy(true)
        try { append(await droppedFiles(e.dataTransfer)) }
        catch (failure) { setError('文件夹读取失败，请重新选择。' + failure.message) }
        finally { setBusy(false) }
      }
      const seen = new Set()
      const rows = choices.map(row => {
        const { file, relativePath } = row
        const ext = /\.[^.]+$/.exec(file.name.toLowerCase())?.[0]
        const issue = !extensions.has(ext) ? '不支持的格式' : file.size > fileLimit ? '超过 10 MiB' :
          !file.size ? '空文件' : file.name.length > 160 || relativePath.length > 2048 ? '名称或路径过长' :
          seen.has(relativePath) ? '本批路径重复' : null
        if (!issue) seen.add(relativePath)
        return { ...row, issue }
      })
      const eligible = rows.filter(row => !row.issue)
      const excluded = rows.filter(row => row.issue)
      const ready = mode === 'file' ? eligible.length : mode === 'note' ? name.trim() && note.trim() : url.trim()

      async function review(e) {
        e.preventDefault()
        if (disabled || !ready) return
        if (mode === 'file' && transfer?.failed.length) {
          setError('上批还有文件未提交。请先把它们重新加入待导入，或选择忽略。')
          return
        }
        setError('')
        setMessage('')
        setBusy(true)
        try {
          const paths = mode === 'note' ? ['笔记/' + name.trim()] : mode === 'url' ? [url.trim()] : eligible.map(row => row.relativePath)
          const { matches } = await rpc('source_preflight', { libraryId: id, paths, kind: mode })
          if (!mounted.current) return
          const batch = paths.map((path,i) => ({ ...(mode === 'file' ? eligible[i] : {}), relativePath: path, expected: asTargets(matches[i]) }))
          const conflicts = batch.filter(item => item.expected.length)
          const plan = { batch, conflicts, excluded: mode === 'file' ? excluded : [], mode, name: name.trim(), note, url: url.trim() }
          setConflict('skip')
          if (conflicts.length || plan.excluded.length || batch.length > 20) setCheck(plan)
          else await commit(plan,'skip')
        } catch (failure) { setError(failure.message) }
        finally { setBusy(false) }
      }
      async function commit(plan, policy) {
        setBusy(true)
        setError('')
        try {
          if (plan.mode === 'file') {
            setChoices([])
            if (plan.excluded.length) setMessage(plan.excluded.length + ' 份不符合条件的文件未提交。')
            void transferFiles(id,plan.batch,policy,visual && prepare)
          } else {
            const value = await rpc(plan.mode === 'note' ? 'note_import' : 'url_import', {
              libraryId: id, conflict: policy, expected: plan.batch[0].expected,
              ...(plan.mode === 'note' ? { name: plan.name, text: plan.note } : { url: plan.url }),
            })
            setMessage(value.skipped ? '已跳过同名资料，原内容保留。' : value.unchanged ? '内容一致，无需重复导入。'
              : value.replaced ? '已替换，原版本已移入回收站。' : '已导入 1 份资料。')
            if (!value.skipped) {
              if (plan.mode === 'note') { setName(''); setNote('') }
              else setUrl('')
            }
            changed()
            board.refresh()
          }
          setCheck(null)
        } catch (failure) {
          changed()
          board.refresh()
          setCheck(null)
          setError(failure.message + (policy === 'replace' ? ' 请核对待处理资料或任务记录，再重试替换。' : ''))
        }
        finally { setBusy(false) }
      }
      function pick(ref, label, isFolder) {
        return h(Fragment, null,
          h('input', { hidden: true, type: 'file', multiple: true, ref, 'aria-label': isFolder ? '选择目录' : '选择文档',
            ...(isFolder ? { webkitdirectory: '' } : { accept: fileTypes }), onChange: e => {
              append(selectedFiles(e.target.files ?? []))
              e.target.value = ''
            } }),
          h(Button, { disabled, onClick: () => ref.current.click() }, h(FileGlyph, { folder: isFolder }), label))
      }
      function discard() { transfers.delete(id); transferChanged(id); setError('') }

      return h('section', { className: 'kb-section kb-import', 'aria-label': '导入资料' },
        h(Button, { kind:'quiet', className:'kb-mobile-import', 'aria-expanded':showImport,
          onClick:() => setShowImport(!showImport) }, showImport ? '收起导入' : '＋ 导入资料',
          !showImport && !!rows.length && ' · 已选 ' + rows.length + ' 份'),
        h('form', { className: 'kb-form', onSubmit: review, 'data-open':showImport },
          h('div', { className: 'kb-split' },
            h('div', { className: 'kb-toolbar', 'aria-label': '资料来源' },
              [['file','文件与文件夹'],['note','笔记'],['url','网页']].map(([value,label]) =>
                h(Button, { key: value, kind: 'quiet', disabled: busy, 'aria-pressed': mode === value,
                  onClick: () => { setMode(value); setError(''); setMessage('') } }, label))),
            h(Button, { kind: 'primary', type: 'submit', disabled: disabled || !ready }, h(Glyph,{name:'upload'}),busy ? '处理中…' : '导入')),
          mode === 'file' ? h('div', { className: 'kb-drop', 'data-over': over || undefined, onDrop: drop,
            onDragOver: e => { e.preventDefault(); if (!disabled) setOver(true) }, onDragLeave: () => setOver(false) },
            h('div', { className: 'kb-row' }, pick(picker,'选择文件',false), pick(directory,'选择文件夹',true),
              h('span', { className: 'kb-meta' }, '也可拖放到这里 · 单文件上限 10 MiB')),
            folder && h('p', { className: 'kb-meta' }, '新选择的文件将加入目录「' + folder + '」。'),
            !!rows.length && h('details', { className: 'kb-files', open: excluded.length > 0 || undefined },
              h('summary', null, '待导入 ' + eligible.length + ' 份', !!excluded.length && ' · 不可导入 ' + excluded.length + ' 份'),
              h('ul', null, rows.map((row,i) => h('li', { key: i },
                h('span', { className: row.issue ? 'kb-error' : '' }, row.relativePath, row.issue && ' · ' + row.issue),
                h(Button, { kind: 'quiet', disabled: busy, 'aria-label': '移除待导入 ' + row.relativePath,
                  onClick: () => setChoices(old => old.filter((_,idx) => idx !== i)) }, '移除')))),
              h(Button, { kind: 'quiet', disabled: busy, onClick: () => setChoices([]) }, '清空选择')),
            visual && !!rows.length && h('label', { className: 'kb-row kb-check' }, h('input', { type: 'checkbox',
              checked: prepare, onChange: e => setPrepare(e.target.checked) }), '导入后继续准备本库图文索引和图片文字识别'),
            h('details', { className: 'kb-help' }, h('summary', null, '支持哪些资料？'),
              h('p', { className: 'kb-meta' }, '支持 Office、PDF、Markdown、飞书 BASE、CSV、电子书和常见图片。保留原件与目录结构。旧版 Office 格式与演示文稿整页渲染需要 LibreOffice。图像检索需选用 WeMM。')))
            : mode === 'note' ? h('div', { className: 'kb-form' },
              h(TextField, { label: '笔记标题', value: name, required: true, maxLength: 128, disabled: busy, onChange: e => setName(e.target.value) }),
              h(Field, { label: '笔记正文（支持 Markdown）' }, h('textarea', { rows: 5, required: true, value: note,
                disabled: busy, onChange: e => setNote(e.target.value) })))
            : h(TextField, { label: '网页 URL', type: 'url', placeholder: 'https://…', required: true, value: url,
              disabled: busy, onChange: e => setUrl(e.target.value), description: '只导入本次获取的公开网页正文，不会自动同步更新。' })),
        transfer && (transfer.running
          ? h('div', { className: 'kb-row', role: 'status' }, h('progress', { value: transfer.done, max: transfer.total }),
            transfer.accepting ? '正在提交任务…' : '正在暂存 ' + transfer.done + ' / ' + transfer.total + '，提交前请勿退出客户端。',
            !transfer.accepting && h(Button, { onClick: () => transfer.controller.abort() }, '取消暂存'))
          : h('div', { className: 'kb-stack' },
            h('p', { className: 'kb-error' }, transfer.issue || transfer.failed.length + ' 份文件暂存失败。'),
            h('div', { className: 'kb-row' },
              h(Button, { disabled: busy, onClick: () => {
                if (choices.length + transfer.failed.length > 5000) return setError('请先清理当前选择。')
                setMode('file'); append(transfer.failed,true); discard()
              } }, '重新加入待导入'),
              h(Button, { kind: 'quiet', onClick: discard }, '忽略')),
            h('ul', { className: 'kb-list-lines' }, transfer.failed.map((r,i) => h('li',{ key:i },r.relativePath,r.issue))))),
        h(Feedback, { error, message }),
        check && h(Modal, { title: '确认导入', onClose: () => { if (!busy) setCheck(null) } },
          h('div', { className: 'kb-stack' },
            h('p', null, '导入到「' + library.name + '」 · 新路径 ' + (check.batch.length-check.conflicts.length) +
              ' · 已存在 ' + check.conflicts.length + ' · 排除 ' + check.excluded.length),
            !!check.conflicts.length && h(Fragment, null,
              h(SelectField, { label: '同路径资料', value: conflict, disabled: busy, onChange: e => setConflict(e.target.value),
                options: [['skip','跳过同名资料'],['keep','同时保留'],['replace','替换已有资料']] }),
              h('p', { className: 'kb-meta' }, '路径与内容一致的就绪资料不会重复导入。替换成功后，旧版本进入回收站。'),
              conflict === 'replace' && check.conflicts.some(r => r.expected.length > 1) &&
                h('p', { className: 'kb-error' }, '部分路径有多个版本，请改为跳过或保留，再逐一核对。')),
            h('ul', { className: 'kb-list-lines' }, [...check.conflicts,...check.excluded,
              ...check.batch.filter(r => !r.expected.length)].map((item,i) =>
              h('li', { key: i }, h('span', null, item.relativePath), h('span', { className: item.issue ? 'kb-error' : 'kb-meta' },
                item.issue || (item.expected.length ? { skip:'跳过', keep:'保留', replace:'替换' }[conflict] : '新增'))))),
            h(Feedback, { error }),
            h('div', { className: 'kb-row' },
              h(Button, { disabled: busy, onClick: () => setCheck(null) }, '返回'),
              h(Button, { kind: conflict === 'replace' ? 'danger' : 'primary', disabled: disabled ||
                (conflict === 'replace' && check.conflicts.some(r => r.expected.length > 1)),
              onClick: () => commit(check,conflict) }, conflict === 'replace' ? '确认替换并导入' : '确认导入')))))
    }


    function FileGlyph({ folder, kind }) {
      return h('svg', { viewBox: '0 0 24 24', width: 17, height: 17, fill: 'none', stroke: 'currentColor',
        strokeWidth: 1.6, strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': true },
        folder ? h('path', { d: 'M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z M3 10h18' })
          : kind === 'url' ? h(Fragment, null, h('circle', { cx: 12, cy: 12, r: 9 }),
            h('path', { d: 'M3 12h18M12 3q-8 9 0 18q8-9 0-18' }))
          : h('path', { d: 'M6 3h8l5 5v13H5V3z M14 3v6h5 M9 13h6 M9 17h4' }))
    }

    function Check({ mixed, ...props }) {
      const node = useRef(null)
      useLayoutEffect(() => { node.current.indeterminate = !!mixed }, [mixed, props.checked])
      return h('input', { type: 'checkbox', ref: node, ...props })
    }

    function Trash({ libraryId, onClose, onRestore, changed, blocked }) {
      const [page,setPage] = useState(1)
      const [version,setVersion] = useState(0)
      const [result,setResult] = useState(null)
      const [selected,setSelected] = useState(new Set())
      const [confirm,setConfirm] = useState(null)
      const [error,setError] = useState('')
      const [busy,setBusy] = useState(false)
      useEffect(() => {
        const controller = new AbortController()
        setResult(null)
        rpc('source_trash', { libraryId, offset: (page-1)*50 },controller.signal).then(value => {
          if (!controller.signal.aborted) {
            if (!value.items.length && page > 1) setPage(page-1)
            else setResult(value)
          }
        }).catch(failure => { if (!controller.signal.aborted) setError(failure.message) })
        return () => controller.abort()
      }, [libraryId,page,version])
      function toggle(ids, yes) {
        setSelected(old => {
          const next = new Set(old)
          for (const id of ids) { if (yes) next.add(id); else next.delete(id) }
          return next
        })
      }
      async function act() {
        setError('')
        setBusy(true)
        try {
          if (confirm.purge) {
            await rpc('source_trash', { libraryId, operation: 'purge', sourceId: confirm.purge.id })
            toggle([confirm.purge.id],false)
            setVersion(n => n+1)
            changed()
          } else {
            await onRestore(confirm.ids)
            onClose()
          }
          setConfirm(null)
        } catch (failure) { setError(failure.message) }
        finally { setBusy(false) }
      }
      const ids = result?.items.map(row => row.id) ?? []
      const count = ids.filter(id => selected.has(id)).length
      const disabled = busy || blocked
      return h(Modal, { title: '回收站', onClose },
        h('div', { className: 'kb-stack' },
          h('p', { className: 'kb-meta' }, '移除和替换的资料保留在本库。恢复时保留同路径的其他版本，并重新建立索引。'),
          h(Feedback, { error }),
          !result && !error && h('p', { className: 'kb-meta' }, '正在读取…'),
          result && !ids.length && h('p', { className: 'kb-empty' }, '回收站为空。'),
          !!ids.length && h('div', { className: 'kb-split' },
            h('label', { className: 'kb-row kb-check' }, h(Check, { checked: count === ids.length,
              mixed: !!count && count < ids.length, onChange: e => toggle(ids,e.target.checked) }), '本页全选 · 共 ' + result.total + ' 份'),
            h(Button, { disabled: disabled || !selected.size, onClick: () => setConfirm({ ids: [...selected] }) },
              '恢复所选（' + selected.size + '）')),
          h('ul', { className: 'kb-list-lines kb-trash' }, result?.items.map(item => h('li', { key: item.id },
            h(Check, { checked: selected.has(item.id), 'aria-label': '选择恢复 ' + item.path,
              onChange: e => toggle([item.id],e.target.checked) }),
            h('span', null, item.path, h('div', { className: 'kb-meta' }, item.reason === 'replaced' ? '被替换' : '已移除',
              ' · ', timeLabel(item.removed))),
            h(Button, { disabled, onClick: () => setConfirm({ ids: [item.id] }) }, '恢复'),
            h(Button, { kind: 'quiet', disabled, onClick: () => setConfirm({ purge: item }) }, '永久移除')))),
          h(PageNav, { page, pages: Math.ceil((result?.total ?? 0)/50), onPage: setPage, label: '回收站' })),
        confirm && h(Modal, { title: confirm.purge ? '永久移除资料' : '恢复资料', onClose: () => setConfirm(null) },
          h('div', { className: 'kb-stack' },
            h('p', null, confirm.purge ? '永久移除「' + confirm.purge.path + '」后无法从本库恢复。不会删除工作区的源文件。'
              : '恢复 ' + confirm.ids.length + ' 份资料并重新索引，已有版本将保留。'),
            h(Feedback, { error }),
            h('div', { className: 'kb-row' }, h(Button, { onClick: () => setConfirm(null) }, '取消'),
              h(Button, { kind: confirm.purge ? 'danger' : 'primary', disabled, onClick: act },
                confirm.purge ? '确认永久移除' : '确认恢复')))))
    }

    function SourcePanel({ library, board, onOpen, visible }) {
      const libraryId = library.id
      const [view,setView] = useState(null)
      const [scope,setScope] = useState({ folder: '', query: '', state: '', kind: '', recursive: false, sort: 'updated', asc: false, page: 1 })
      const [query,setQuery] = useState('')
      const [waiting,setWaiting] = useState(true)
      const [busy,setBusy] = useState(false)
      const [epoch,setEpoch] = useState(0)
      const [picked,setPicked] = useState(new Map())
      const [error,setError] = useState('')
      const [message,setMessage] = useState('')
      const [plan,setPlan] = useState(null)
      const [rename,setRename] = useState(null)
      const [trash,setTrash] = useState(false)
      const [undo,setUndo] = useState([])
      const transfer = useTransfer(libraryId)
      const previous = useRef(null)
      const table = useRef(null)
      const prevRange = useRef('')
      const textFilter = useRef(null)
      const changed = () => setEpoch(n => n+1)
      const locked = busy || !!board.active || !board.ready || !!transfer?.running
      const rows = view?.sources ?? []
      const folders = view?.folders ?? []
      const children = rows.filter(item => !isWorking(item))
      const marked = children.filter(item => picked.has(item.id)).length
      const selected = [...picked.values()]
      const allOnPage = !!marked && marked === children.length
      const path = scope.folder ? scope.folder.split('/') : []
      const mismatch = query.trim() !== scope.query
      const filtering = !!(scope.query || scope.state || scope.kind)
      const scopeKey = JSON.stringify(scope)
      const frozen = waiting || mismatch || !view || prevRange.current !== scopeKey
      const [readError,setReadError] = useState('')

      function update(values) {
        setScope(old => ({ ...old, page: 1, ...values }))
        previous.current = null
      }
      function navigate(folder) {
        setQuery('')
        update({ folder, query: '', kind: '', state: '', recursive: false })
      }
      useEffect(() => {
        if (mismatch) {
          const timer = setTimeout(() => update({ query: query.trim() }),270)
          return () => clearTimeout(timer)
        }
      }, [query,scope.query])
      useEffect(() => {
        if (!visible) return
        const controller = new AbortController()
        let timer
        async function load() {
          const moved = prevRange.current !== scopeKey
          if (moved) setWaiting(true)
          try {
            const data = await rpc('source_browse', { libraryId, ...scope },controller.signal)
            if (controller.signal.aborted) return
            setReadError('')
            setView(data)
            if (moved && table.current) table.current.scrollTop = 0
            prevRange.current = scopeKey
            if (scope.page !== data.page) setScope(old => ({ ...old, page: data.page }))
            if (data.active && !board.active) timer = setTimeout(load,2500)
          } catch (failure) { if (!controller.signal.aborted) setReadError(failure.message) }
          finally { if (!controller.signal.aborted) setWaiting(false) }
        }
        void load()
        return () => { controller.abort(); clearTimeout(timer) }
      }, [scope,libraryId,epoch,visible,board.revision])
      useEffect(() => {
        if (!visible) return
        const key = e => {
          if (document.querySelector('dialog[open]') || !textFilter.current?.getClientRects().length) return
          if (e.key === 'Escape' && e.target === textFilter.current) { setQuery(''); return }
          if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'f') {
            e.preventDefault()
            textFilter.current.focus()
            textFilter.current.select()
          }
        }
        window.addEventListener('keydown',key)
        return () => window.removeEventListener('keydown',key)
      }, [visible])

      function mark(items,yes) {
        setPicked(old => {
          const next = new Map(old)
          for (const item of items) { if (yes) next.set(item.id,item); else next.delete(item.id) }
          return next
        })
      }
      function markOne(item,e) {
        const at = children.indexOf(item)
        const before = children.findIndex(row => row.id === previous.current)
        mark(e.nativeEvent.shiftKey && before >= 0 ? children.slice(Math.min(at,before),Math.max(at,before)+1) : [item],e.target.checked)
        previous.current = item.id
      }
      async function selectScope(folder,yes=true) {
        if (busy || frozen) return
        setBusy(true)
        setError('')
        setMessage('正在核对所选范围…')
        try {
          const { targets, total } = await rpc('source_browse', { libraryId, ...scope, selectAll: true,
            ...(folder ? { folder, recursive: true } : {}) })
          if (yes && new Set([...picked.keys(),...targets.map(item => item.id)]).size > 5000) throw new Error('最多选择 5000 份，请缩小范围。')
          mark(targets,yes)
          setMessage(total > targets.length ? (total-targets.length) + ' 份资料正在处理，已排除。' : '')
        } catch (failure) { setError(failure.message); setMessage('') }
        finally { setBusy(false) }
      }
      function propose(action,items) {
        if (!items.length) return
        setError('')
        setMessage('')
        if (action !== 'remove' && items.some(item => item.replacementTask)) {
          if (items.length > 1) return setError('已选资料含失败的替换，请先逐项确认重试替换。')
          action = 'replace'
        }
        setPlan({ action, items: items.slice() })
      }
      async function write(action) {
        if (locked) return
        setBusy(true)
        setError('')
        setMessage('')
        try { await action() } catch (failure) { setError(failure.message) }
        finally { setBusy(false); changed(); board.refresh() }
      }
      async function restore(ids) {
        const value = await rpc('source_trash', { libraryId, operation: 'restore', sourceIds: ids })
        setUndo([])
        changed()
        try {
          await rpc('task_create', { libraryId, kind: 'retry', targets: value.targets })
          setMessage('已恢复 ' + ids.length + ' 份资料，正在重建索引。')
        } catch (failure) { setError('原件已恢复，索引任务未确认，请查看任务记录和待处理资料。' + failure.message) }
        board.refresh()
      }
      function confirm() {
        const { action, items } = plan
        void write(async () => {
          const targets = asTargets(items)
          if (action === 'remove') {
            const value = await rpc('source_trash', { libraryId, operation: 'remove', targets })
            setUndo(targets.map(t => t.id))
            setMessage('已将 ' + value.removed + ' 份资料移入回收站。')
          } else if (action === 'replace') {
            await rpc('task_control', { libraryId, taskId:items[0].replacementTask, command:'retry', sourceId:items[0].id })
          } else {
            await rpc('task_create', { libraryId, kind: action, targets })
          }
          mark(items,false)
          setPlan(null)
        })
      }
      function headerCheck() {
        return h(Check, { 'aria-label': '选择本页文件', checked: allOnPage, mixed: !!marked && !allOnPage,
          disabled: frozen || busy || !children.length, onChange: e => mark(children,e.target.checked) })
      }
      function sort(key,label) {
        return h(Button, { kind: 'quiet', disabled: busy, onClick: () => update({ sort:key,
          asc: scope.sort === key ? !scope.asc : key !== 'updated' }) },
        label, scope.sort === key && (scope.asc ? ' ↑' : ' ↓'))
      }
      function folderRow(dir) {
        const present = selected.filter(item => item.kind === 'file' && item.path.startsWith(dir.path + '/')).length
        const total = dir.total - dir.active
        return h('tr', { key: 'dir/' + dir.path, className: 'kb-folder' },
          h('td', null, h(Check, { 'aria-label': '选择整个文件夹 ' + dir.title, checked: !!total && present === total,
            disabled: frozen || busy || !total, mixed: !!present && present !== total, onChange: e => selectScope(dir.path,e.target.checked) })),
          h('td', null, h(Button, { kind: 'text', disabled: busy, onClick: () => navigate(dir.path) },
            h(FileGlyph, { folder:true }), dir.title)),
          h('td', null, h('span', { className: 'kb-meta' }, dir.total + ' 份资料',
            !!dir.attention && ' · ' + dir.attention + ' 待处理', !!dir.active && ' · ' + dir.active + ' 处理中')),
          h('td', { className: 'kb-col-time' }, timeLabel(dir.latest * 1000)),
          h('td', null, h(Button, { kind: 'quiet', onClick: () => navigate(dir.path), disabled: busy }, '进入')))
      }
      function sourceRow(item) {
        const active = isWorking(item)
        const problem = !!item.error || ['failed','canceled'].includes(item.status)
        const status = active ? h(StateBadge, { status:item.status })
          : problem ? h('span', { className:'kb-attention' }, item.status === 'completed' ? '待检查' : statusNames[item.status])
          : h('span', { className: 'kb-ready', 'data-has-text':!!item.chunkCount }, item.chunkCount ? '就绪' : '无文本片段')
        const relative = item.path.slice(scope.folder ? scope.folder.length+1 : 0)
        return h('tr', { key:item.id, 'data-selected': picked.has(item.id) || undefined },
          h('td', null, h(Check, { 'aria-label': '选择资料 ' + item.name, checked: picked.has(item.id),
            disabled: frozen || busy || active, onChange: e => markOne(item,e) })),
          h('td', null,
            h(Button, { kind:'text', className:'kb-source-name', title:item.path, onClick: () => onOpen(item.id,'preview') },
              h(FileGlyph, { kind:item.kind }), h('span',null,item.name)),
            (item.kind !== 'file' || relative !== item.name || item.samePath > 1) && h('div', { className:'kb-path', title: item.path },
              [item.kind === 'note' ? '笔记' : relative !== item.name ? relative : null,
                item.samePath > 1 && '同路径第 ' + item.copyIndex + '/' + item.samePath + ' 份 · ' + timeLabel(item.updatedAt)]
                .filter(Boolean).join(' · ')),
            item.error && h('div', { className:'kb-error' }, item.error)),
          h('td', null, status, !!item.chunkCount && h('span', { className:'kb-meta' }, ' · ' + item.chunkCount + ' 段')),
          h('td', { className:'kb-col-time', title: new Date(item.updatedAt).toLocaleString('zh-CN') }, timeLabel(item.updatedAt)),
          h('td', null, h('div', { className:'kb-row kb-table-actions' },
            active ? !board.active && h(Button, { kind:'quiet', disabled:locked, onClick: () => write(async () => {
              await rpc('source_cancel',{ libraryId, sourceId:item.id })
              setMessage('已请求取消。')
            }) }, '取消') : h(Fragment, null,
              h(Button, { kind:'quiet', disabled:locked || frozen, 'aria-label':'重命名资料 ' + item.name,
                onClick: () => { setError(''); setRename({ ...item, next:item.name }) } }, '重命名'),
              h(Button, { kind:'quiet', disabled:locked || frozen, 'aria-label': (item.replacementTask ? '重试替换 ' : problem ? '重试 ' : '重新索引 ') + item.name,
                onClick: () => propose(problem ? 'retry':'reindex',[item]) }, item.replacementTask ? '重试替换' : problem ? '重试':'重建'),
              h(Button, { kind:'quiet', className:'kb-remove', disabled:locked || frozen, 'aria-label':'移除资料 ' + item.name,
                onClick: () => propose('remove',[item]) }, '移除')))))
      }
      const pageNav = view && h(PageNav, { page:view.page, pages:Math.ceil(view.rowCount / 50), busy:frozen || busy,
        onPage: page => update({ page }), label:'资料列表' })
      return h('div', { className:'kb-stack kb-browser', 'aria-label':'资料' },
        h(ImportBox, { library, board, folder:scope.folder, changed }),
        h('section', { className:'kb-explorer', 'aria-label':'资料管理' },
            h('div', { className:'kb-split' },
            h('div', { className:'kb-row' },
              h('h2',null,'资料管理'),
              view && h('span', { className:'kb-meta kb-quantity' }, '全库 ' + view.libraryTotal + ' 份'),
              !!view?.attention && h(Button, { kind:'text', onClick: () => {
                setQuery(''); update({ folder:'', query:'', kind:'', state:'attention' })
              } }, '待处理 ' + view.attention),
              !!view?.noText && h(Button, { kind:'text', onClick: () => {
                setQuery(''); update({ folder:'', query:'', kind:'', state:'empty' })
              } }, '无文本 ' + view.noText)),
            h('div', { className:'kb-toolbar' },
              h(Button, { kind:'quiet', disabled:busy, onClick: () => { changed(); board.refresh() } }, h(Glyph,{name:'refresh'}), '刷新'),
              h(Button, { kind:'quiet', onClick: () => setTrash(true) }, h(Glyph,{name:'bin'}),'回收站' + (view?.trash ? ' · ' + view.trash : '')))),
          h('div', { className:'kb-row kb-filters' },
            h('div',{className:'kb-filter-query'},h(Glyph,{name:'recall',size:16}),
              h('input', { type:'search', ref:textFilter, 'aria-label':'搜索资料', placeholder:'搜索名称或路径', value:query, maxLength:240,
                disabled:busy, onChange: e => setQuery(e.target.value) })),
            h('select', { value:scope.state, 'aria-label':'资料状态', disabled:busy, onChange:e => update({ state:e.target.value }) },
              [['','全部状态'],['ready','就绪'],['attention','待处理'],['active','处理中'],['empty','无文本片段']].map(([k,label]) =>
                h('option', { key:k,value:k }, label))),
            h('select', { value:scope.kind, 'aria-label':'资料类型', disabled:busy, onChange:e => update({ kind:e.target.value }) },
              ['', 'file','note','url'].map(k => h('option', { key:k,value:k }, sourceKinds[k] || '全部类型'))),
            h('label', { className:'kb-check kb-row' }, h(Check, { checked:scope.recursive || filtering, disabled:filtering || busy,
              onChange:e => update({ recursive:e.target.checked }) }), '包含子目录'),
            (filtering || scope.recursive) && h(Button, { kind:'text', onClick: () => navigate(scope.folder) }, '清除筛选')),
          h('div', { className:'kb-split' },
            h('nav', { className:'kb-row kb-crumbs', 'aria-label':'目录位置' },
              h(Button, { kind:'text', disabled:busy, onClick: () => navigate('') }, '全部资料'),
              path.map((part,i) => h(Fragment, { key:i }, h('span',{ 'aria-hidden': true },'/'),
                h(Button, { kind:'text', disabled:busy, onClick: () => navigate(path.slice(0,i+1).join('/')) }, part))),
              filtering && h('span', { className:'kb-meta' }, '筛选结果 ' + (view?.total || 0) + ' 份')),
            pageNav),
          scope.state === 'empty' && h('p', { className:'kb-meta' }, '仅图片或扫描件可能没有可检索正文。可查看原件、用本地文档解析处理 PDF，或在设置中准备 WeMM 图文索引。'),
          h('div', { className:'kb-split kb-selection', 'data-picked':!!picked.size },
            h('div', { className:'kb-row' },
              h('span', { className:'kb-meta', role:'status' }, picked.size
                ? '已选 ' + picked.size + ' 份' + (picked.size > marked ? ' · 其中 ' + (picked.size-marked) + ' 份不在本页' : '')
                : '勾选表头仅选本页文件'),
              !!view?.total && view.total > children.length && h(Button, { kind:'text', disabled:frozen || busy,
                onClick: () => selectScope() }, '选择' + (filtering ? '全部结果' : view.recursive ? '含子目录' : '本层文件') + '（' + view.total + '）'),
              !!picked.size && h(Button, { kind:'text', disabled:busy, onClick: () => setPicked(new Map()) }, '清空已选')),
            !!picked.size && h('div', { className:'kb-toolbar' },
              h(Button, { disabled:locked || frozen, onClick: () => propose(scope.state === 'attention' ? 'retry':'reindex',selected) },
                scope.state === 'attention' ? '重试所选' : '重建所选'),
              h(Button, { disabled:locked || frozen, kind:'danger', onClick: () => propose('remove',selected) }, '移入回收站'))),
          h(Feedback, { error:error || readError, message }),
          !!undo.length && h(Button, { disabled:locked, kind:'text', onClick: () => write(() => restore(undo)) }, '撤销上次移除（' + undo.length + '）'),
          readError && h(Button, { onClick:changed }, '重试读取'),
          !view && waiting && h('p', { className:'kb-meta', role:'status' }, '正在加载资料…'),
          view && !view.rowCount && !waiting && h('p', { className:'kb-empty' },
            !view.libraryTotal ? '还没有资料。选择文件、文件夹、笔记或网页后点击导入。' :
              filtering ? '没有符合条件的资料，请更换关键词或清除筛选。' : '当前目录已空，可返回上一级。'),
          !!view?.rowCount && h('div', { className:'kb-table-wrap', ref:table, 'aria-busy':frozen },
            h('table', { className:'kb-table', 'aria-label':'资料列表' },
              h('thead', null, h('tr',null,h('th',null,headerCheck()),h('th',null,sort('name','名称')),
                h('th',null,sort('status','状态')),h('th',{ className:'kb-col-time' },sort('updated','更新时间')),h('th',null,'操作'))),
              h('tbody',null,folders.map(folderRow),rows.map(sourceRow))))),
        plan && h(Modal, { title:plan.action === 'remove' ? '移入回收站' : taskKinds[plan.action], onClose: () => { if (!busy) setPlan(null) } },
          h('div', { className:'kb-stack' },
            h('p',null,'知识库「' + library.name + '」 · 共 ' + plan.items.length + ' 份',
              plan.items.some(t => !rows.some(row => row.id === t.id)) && '，包含不在本页的资料。'),
            h('p', { className:'kb-meta' }, plan.action === 'remove' ? '移除后将停止检索，原件可在本库回收站恢复。' :
              plan.action === 'replace' ? '按原任务重试，校验通过且替换成功后，旧版本会移入回收站。' :
              '按当前知识库设置处理下列资料。建立新索引失败时保留原有索引。'),
            h('ul', { className:'kb-list-lines' },plan.items.map(item => h('li',{ key:item.id },item.path))),
            h(Feedback, { error }),
            h('div', { className:'kb-row' },
              h(Button, { disabled:busy, onClick: () => setPlan(null) },'取消'),
              h(Button, { disabled:locked, kind:plan.action === 'remove' ? 'danger':'primary', onClick:confirm },
                plan.action === 'remove' ? '确认移入回收站':'确认开始')))),
        rename && h(Modal, { title:'重命名资料', onClose: () => { if (!busy) setRename(null) } },
          h('form', { className:'kb-form', onSubmit: e => {
            e.preventDefault()
            void write(async () => {
              const result = await rpc('source_rename', { libraryId, sourceId:rename.id, version:rename.version, name:rename.next.trim() })
              if (picked.has(rename.id)) mark([result.source],true)
              setRename(null)
              setMessage('已重命名。工作区中的原文件保持不变。')
            })
          } }, h(TextField, { label:'资料名称', value:rename.next, required:true, maxLength:200,
            onChange:e => setRename({ ...rename,next:e.target.value }) }),
          h(Feedback, { error }),
          h('div', { className:'kb-row' }, h(Button, { disabled:busy, onClick: () => setRename(null) },'取消'),
            h(Button, { type:'submit', kind:'primary', disabled:locked || !rename.next.trim() },'保存名称')))),
        trash && h(Trash, { libraryId, onClose: () => setTrash(false), onRestore:restore, changed, blocked:locked }))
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
      const partialImages = visual && mode !== 'text' && state.info?.pictures > 0 && !state.info.ready
      const unavailable = localModels.has(target) && target !== current && !state.info?.ready && !partialImages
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
          partialImages && h('p', { className: 'kb-meta', role: 'status' },
            '仅搜索已完成的 ' + state.info.pictures.toLocaleString('zh-CN') + ' 张图片，当前库的文本模型保持不变。'),
          visual && !!state.info?.ocrPending && state.info.ocrAvailable && !state.info.background && h('p', { className: 'kb-meta' },
            '部分图片还没有文字索引，可在设置里选择 WeMM 并点击「补齐图片文字」。'),
          mode === 'pictures' && h('label', { className: 'kb-row kb-check' },
            h('input', { type: 'checkbox', checked: matchText, disabled: busy,
              onChange: e => { setMatchText(e.target.checked); setResult(null) } }), '优先匹配图中文字和图题'),
          unavailable && state.info && h('p', { className: 'kb-meta' },
            state.info.background ? '正在本机分批建立索引。可刷新进度，或切回当前库模型查正文。'
              : '请在设置中选择这个模型并点击「准备索引」。已准备的索引可以直接使用。'),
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
                    ? h(Button, { kind: 'text', onClick: () => onOpen(match.sourceId, 'chunks', null, null, match) },
                      match.name ?? match.relativePath ?? match.path)
                    : h('strong', null, match.name ?? match.path),
                  Number.isFinite(score) && h('span', { className: 'kb-score' }, '得分 ' + score.toFixed(4)),
                ),
                h('p', { className: 'kb-meta' },
                  [match.page != null ? '第 ' + match.page + ' 页' : null, '片段 ' + match.chunk].filter(Boolean).join(' · ')),
                h(RichText, { text: match.text }),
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
      const [autoRecall, setAutoRecall] = useState(true)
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
            setAutoRecall(value.autoRecall !== false)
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
          await rpc('scope_set', { type: scope, id: id.trim(), libraryIds: binding,
            ...(scope === 'agent' ? { autoRecall } : {}) })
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
            setBackupMessage('备份已恢复，可打开恢复的知识库检查资料和回收站，或测试召回。')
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
              scope === 'agent' && h('label', null,
                h('input', { type: 'checkbox', checked: autoRecall, disabled: scopeBusy,
                  onChange: e => setAutoRecall(e.target.checked) }),
                ' 每次提问自动召回。关闭后，Agent 仍可按需检索已选知识库。'),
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
      const [historySlot, setHistorySlot] = useState(null)
      const [tab, setTab] = useState('sources')
      const [editor, setEditor] = useState(null)
      const [detail, setDetail] = useState(null)
      const active = catalog.libraries.find(library => library.id === activeId)
      const board = useTasks(active?.id)
      const uploading = useTransfer(active?.id)?.running
      const catalogEpoch = useRef(0)

      async function loadCatalog(preferred, removed, signal) {
        const tag = ++catalogEpoch.current
        const value = signal ? await loadInitial('catalog', {}, signal) : await rpc('catalog')
        if (tag !== catalogEpoch.current || signal?.aborted) return
        if (!value.readerVersion) throw new Error('本地知识库已更新，请在方便时重启 DSH 加载新版服务。')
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

      function openSource(sourceId, initialTab, picture, match, hit) {
        setDetail({ sourceId, initialTab, picture, match, hit })
      }

      const tabs = [['sources', '资料'], ['recall', '召回测试'], ['settings', '设置'], ['binding', '绑定与备份']]
      const engine = active?.settings?.embedding?.kind
      return h('main', { className: 'dsh-kb' },
        h('style', null, styles),
        h('div', { className: 'kb-shell' },
          h(CatalogNav, { catalog, activeId, onSelect: selectLibrary, onEdit: edit }),
          h('div', { className: 'kb-work' },
            h('header', { className: 'kb-work-head' },
              h('div', {className:'kb-title-block'},
                h('h1', null, active?.name ?? title),
                engine && h('p',{className:'kb-meta kb-engine'},
                  engine === 'none' ? '当前使用关键词检索。可在「设置」中启用向量检索。'
                    : '嵌入模型 · ' + (localModels.get(engine) || '自定义模型')),
              ),
              active && h(LibrarySkyline),
              active && h('nav', { className: 'kb-tabs', 'aria-label': '知识库页面' }, tabs.map(([id, label]) =>
                h(Button, { key: id, kind: 'quiet', 'aria-pressed': tab === id, onClick: () => setTab(id) },
                  h(Glyph,{name:id,size:16}),label))),
              active && h('div', { className: 'kb-row kb-library-actions' },
                h('span',{ref:setHistorySlot,className:'kb-task-slot'}),
                h(Button, { kind:'quiet', disabled:!!uploading, onClick: () => edit('library-edit', active) }, h(Glyph,{name:'edit'}),'管理知识库'),
                h(Button, { kind:'quiet', onClick: () => edit('library-restore', active) }, h(Glyph,{name:'restore'}),'恢复为新库'),
              ),
            ),
            h(Feedback, { error }),
            error && h(Button, { onClick: retry }, '重试'),
            loading && !active && h('p', { className: 'kb-meta', role: 'status' }, '正在加载知识库…'),
            !active && !loading && !error && h('section', { className: 'kb-section' },
              h('p', null, '新建知识库后即可导入资料并测试召回。')),
            active && h(TaskBar, { key:'tasks-' + active.id, board, historySlot }),
            active && h('div', { hidden:tab !== 'sources', className:'kb-source-host' },
              h(SourcePanel, { key:active.id, board, library:active, onOpen:openSource, visible:tab === 'sources' })),
            active && tab === 'recall' && h(RecallPanel, { key: active.id, library: active, onOpen: openSource, onSettings: () => setTab('settings') }),
            active && tab === 'settings' && h(LibrarySettings, {
              key: active.id, library: active, board, defaultEmbedding: catalog.defaultEmbedding, onSave: loadCatalog,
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
          scope?.autoRecall === false
            ? '本 Agent 已关闭自动召回。按需检索的片段会发送给当前对话模型并保留在会话中。'
            : '选中后，命中片段会随问题发送给当前对话模型并保留在会话中。',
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
        loadInitial('chat_scope', addressed, controller.signal).then(value => {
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

    function hitLocation(hit) {
      return [hit.page != null && '第 ' + hit.page + ' 页', hit.chunk != null && '片段 ' + hit.chunk,
        hit.line != null && '第 ' + hit.line + ' 行', hit.picture && '图片 ' + hit.picture].filter(Boolean).join(' · ')
    }

    function SourceDrawer({ evidence, initial, onClose }) {
      const cited = evidence.results.filter(hit => hit.cited).sort((a,b) => a.number - b.number)
      const others = evidence.results.filter(hit => !hit.cited)
      const [tab,setTab] = useState(cited.length ? 'cited' : 'other')
      const [filter,setFilter] = useState('')
      const [expanded,setExpanded] = useState(new Set())
      const [detail,setDetail] = useState(null)
      const [copied,setCopied] = useState('')
      const list = useRef(null)
      const selected = useRef(null)
      const rows = tab === 'cited' ? cited : others
      const visible = rows.filter(hit => !filter || [hit.libraryName, hit.path, hit.text, hit.ref].join('\n').toLowerCase()
        .includes(filter.toLowerCase()))
      useEffect(() => {
        const frame = requestAnimationFrame(() => {
          if (selected.current && tab === 'cited' && !filter) selected.current.scrollIntoView({ block:'center' })
          else list.current?.scrollTo(0,0)
        })
        return () => cancelAnimationFrame(frame)
      }, [tab,filter])
      function toggle(ref, article) {
        if (!expanded.has(ref)) requestAnimationFrame(() => {
          if (!article?.isConnected || !list.current) return
          article.scrollIntoView({ block:article.offsetHeight >= list.current.clientHeight ? 'start' : 'nearest' })
        })
        setExpanded(old => {
          const next = new Set(old)
          if (next.has(ref)) next.delete(ref)
          else next.add(ref)
          return next
        })
      }
      async function copy(hit) {
        const label = hit.copyRef || '[' + hit.ref + ']'
        try {
          await navigator.clipboard.writeText(label)
          setCopied('已复制引用，可在本对话粘贴追问。')
        } catch { setCopied('可手动复制 ' + label + '，在下一轮追问。') }
      }
      return h(Fragment, null,
        h(Modal, { title:'知识库依据', onClose, className:'kb-drawer' },
          h('div', { className:'kb-drawer-tools' },
            h('div', { className:'kb-toolbar' },
              [['cited','已引用 ' + cited.length],['other','仅检索 ' + others.length]].map(([value,label]) =>
                h(Button, { key:value, kind:'quiet','aria-pressed':tab===value,onClick:() => setTab(value) }, label))),
            h('p', { className:'kb-meta' }, '“已引用”表示回答标注了该依据。请结合原文核对结论。'),
            evidence.results.length > 3 && h('input', { type:'search', value:filter, maxLength:120,
              placeholder:'搜索文档、知识库或摘录', 'aria-label':'搜索依据', onChange:e => setFilter(e.target.value) }),
            copied && h('p', { className:'kb-meta', role:'status' }, copied)),
          h('div', { className:'kb-drawer-list', ref:list },
            evidence.warnings?.map((warning,i) => h('p',{ key:i, className:'kb-error' },warning)),
            visible.length === 0 && h('p',{ className:'kb-empty' }, filter ? '当前分类下没有匹配的依据。' :
              tab === 'cited' ? '这轮回答没有标注知识库依据。' : '没有其他检索结果。'),
            visible.map(hit => {
              const open = expanded.has(hit.ref)
              const active = hit.ref === initial
              const short = excerpt(hit.text, 185)
              return h('article', { key: hit.ref, ref: active ? selected : null, 'aria-current': active || undefined },
                h('div', { className:'kb-proof-head' },
                  hit.cited && h('span', { className:'kb-citation-number' },hit.number),
                  h('strong', { title:hit.path },hit.path?.split('/').at(-1) || '知识库资料')),
                h('div', { className:'kb-meta' }, [hit.libraryName,hitLocation(hit)].filter(Boolean).join(' · ')),
                open && hit.path?.includes('/') && h('div', { className:'kb-meta' },hit.path),
                open ? h(RichText,{ text:hit.text,query:filter }) : h('p',{ className:'kb-excerpt' },short),
                h('div',{ className:'kb-toolbar' },
                  h(Button,{ kind:'text', onClick:() => setDetail(hit), 'aria-label':'查看当前文档 ' + hit.ref },
                    hit.picture ? '定位图片' : '定位原文'),
                  (short !== hit.text || hit.path?.includes('/')) && h(Button,{ kind:'quiet',
                    'aria-expanded':open, onClick:e => toggle(hit.ref,e.currentTarget.closest('article')) }, open ? '收起' : '展开摘录'),
                  h(Button,{ kind:'quiet', title:'原编号 [' + hit.ref + ']', onClick:() => copy(hit) },'复制引用')))
            }))),
        detail && h(SourceDetail,{ libraryId:detail.libraryId, sourceId:detail.sourceId, hit:detail,
          initialTab:detail.picture ? 'pictures' : 'chunks', picture:detail.picture, match:{ box:detail.pictureBox },
          onClose:() => setDetail(null) }))
    }

    // DSH exposes a turn tail but no inline Markdown slot. Decorate only finalized assistant
    // prose belonging to this very tail. Keep the text content (and DSH copy offsets) identical.
    // If the host layout changes, the accessible turn-tail drawer continues to work on its own.
    function decorateReferences(root, turn, results, show, hover) {
      const tail = root?.closest('[data-chat-flow-kind="turn-tail"]')
      if (!tail || tail.dataset.chatTurn !== String(turn)) return
      const entries = new Map(results.filter(row => row.cited && row.number).map(row => ['[' + row.ref + ']',row]))
      if (!entries.size) return
      const undos = []
      const scope = tail.parentElement
      if (!scope) return
      function decorate(text) {
        const raw = text.data
        const items = []
        let start = 0
        for (const found of raw.matchAll(/\[(K\d+(?:\.\d+)?|R[0-9a-f]{10})\]/g)) {
          const hit = entries.get(found[0])
          if (!hit) continue
          if (found.index > start) items.push(document.createTextNode(raw.slice(start,found.index)))
          const chip = document.createElement('button')
          chip.type = 'button'
          chip.className = 'dsh-kb-inline'
          chip.dataset.index = hit.number
          chip.textContent = found[0]
          chip.setAttribute('aria-label','知识库引用 ' + hit.number + '，' + hit.path)
          chip.setAttribute('aria-haspopup','dialog')
          chip.onclick = event => { event.stopPropagation(); hover(null); show(hit.ref) }
          chip.onfocus = chip.onmouseenter = () => hover({ hit, rect:chip.getBoundingClientRect() })
          chip.onblur = chip.onmouseleave = () => hover(null)
          chip.onkeydown = e => { if (e.key === 'Escape') hover(null) }
          items.push(chip)
          start = found.index + found[0].length
        }
        if (!start) return
        if (start < raw.length) items.push(document.createTextNode(raw.slice(start)))
        const parent = text.parentNode
        const first = items[0]?.nodeType === Node.TEXT_NODE ? items.shift().data : ''
        text.data = first
        text.after(...items)
        undos.push(() => {
          if (text.parentNode === parent && text.data === first && items.every(el => el.parentNode === parent)) text.data = raw
          for (const el of items) el.remove()
        })
      }
      function apply() {
        const selector = '[data-chat-flow-kind="assistant-step"][data-chat-group-part="response"][data-chat-turn="' + turn + '"]'
        for (const node of scope.querySelectorAll(selector)) {
          if (node.parentElement !== scope || node.hasAttribute('hidden')) continue
          for (const markdown of node.querySelectorAll('[data-text-interaction-source]')) {
            const walker = document.createTreeWalker(markdown,NodeFilter.SHOW_TEXT)
            const found = []
            while (walker.nextNode()) {
              const item = walker.currentNode
              if (item.data.includes('[') && !item.parentElement.closest('a,pre,code,button,textarea,[contenteditable],svg,[hidden]')) found.push(item)
            }
            for (const item of found) decorate(item)
          }
        }
      }
      apply()
      // DSH virtualizes long conversations. Only rescan when this turn is mounted again.
      const observer = new MutationObserver(changes => {
        if (changes.some(change => Array.from(change.addedNodes).some(node => node.dataset?.chatTurn === String(turn)))) apply()
      })
      observer.observe(scope,{ childList:true })
      return () => { observer.disconnect(); for (const undo of undos) undo() }
    }

    function Evidence({ sessionId, turn, seq }) {
      const [evidence, setEvidence] = useState(null)
      const [drawer,setDrawer] = useState(null)
      const [hint,setHint] = useState(null)
      const root = useRef(null)
      const number = turn.turn
      const startSeq = turn.start?.seq
      const endSeq = turn.end?.seq ?? seq
      useEffect(() => {
        const controller = new AbortController()
        let timer
        async function load(retry) {
          try {
            const value = await rpc('chat_evidence', { sessionId, turn:number, startSeq, endSeq }, controller.signal)
            if (!controller.signal.aborted) setEvidence(value)
          } catch {
            // A temporary service interruption should not break the transcript.
            if (retry && !controller.signal.aborted) timer = setTimeout(() => load(false),2200)
          }
        }
        void load(true)
        return () => { controller.abort(); clearTimeout(timer) }
      }, [sessionId,number,startSeq,endSeq])
      useLayoutEffect(() => {
        if (evidence?.active && Number.isSafeInteger(number)) {
          return decorateReferences(root.current,number,evidence.results,setDrawer,setHint)
        }
      }, [evidence,number])
      useEffect(() => {
        if (!hint) return
        const clear = () => setHint(null)
        window.addEventListener('scroll',clear,true)
        window.addEventListener('resize',clear)
        return () => { window.removeEventListener('scroll',clear,true); window.removeEventListener('resize',clear) }
      }, [hint])
      if (!evidence?.active) return null
      const { results, warnings, usedHistory } = evidence
      const cited = results.filter(item => item.cited)
      return h('div', { className:'dsh-kb-evidence', ref:root },
        h('button', { type:'button', className:'kb-cite-summary', onClick:() => setDrawer(''), 'aria-haspopup':'dialog',
          'aria-expanded':drawer != null }, h(BookIcon,{ size:14 }), '知识库',
        results.length ? ' · 已引用 ' + cited.length + ' 条 · 检索 ' + results.length + ' 条' : ' · 未命中',
        usedHistory && ' · 已结合前文', !!warnings?.length && ' · 有提示', h('span',{ 'aria-hidden':true },'›')),
        (drawer != null || hint) && createPortal(h('div', { className:'dsh-kb', style:{ display:'contents' } },
          h('style', null,styles),
          drawer != null ? h(SourceDrawer, { evidence, initial:drawer, onClose:() => { setDrawer(null); setHint(null) } }) :
            h('div', { role:'tooltip', className:'kb-hint', style:{
              left:Math.max(10,Math.min(window.innerWidth-360,hint.rect.left-22)),
              ...(hint.rect.top>230 ? { bottom:window.innerHeight-hint.rect.top+9 } : { top:hint.rect.bottom+9 }) } },
              h('strong', null,hint.hit.path?.split('/').at(-1)),
              h('div', { className:'kb-meta' },[hint.hit.libraryName,hitLocation(hint.hit)].filter(Boolean).join(' · ')),
              h('p', null,excerpt(hint.hit.text,130)))),document.body))
    }


    // Scoped design variables are shared by panel roots, chat controls and portals.
    // The host owns appearance preferences. No theme package or DOM polling is required.
    const palette = `
:where(.dsh-kb, .dsh-kb-picker, .dsh-kb-dock, .dsh-kb-shortcut, .dsh-kb-evidence, .dsh-kb-inline) {
  --kb-brand: #e31646;
  --kb-action: #081e37;
  --kb-action-hover: #173856;
  --kb-accent: #bd1c44;
  --kb-tint: #fce9ee;
  --kb-positive: #167859;
  --kb-error: #b02535;
  --kb-text: var(--dsw-alias-label-primary, #0b1c32);
  --kb-muted: var(--dsw-alias-label-secondary, #536379);
  --kb-surface: var(--dsw-alias-bg-layer-1, #f6f8fb);
  --kb-base: var(--dsw-alias-bg-base, #fff);
  --kb-hover: var(--dsw-alias-interactive-bg-hover, #edf1f7);
  --kb-border: var(--dsw-alias-border-l3, #d7dee7);
  --kb-rule: color-mix(in srgb, var(--kb-border) 72%, var(--kb-base));
  --kb-link: var(--kb-accent);
  --kb-radius: 12px;
}
[data-ds-dark-theme] :where(.dsh-kb, .dsh-kb-picker, .dsh-kb-dock, .dsh-kb-shortcut, .dsh-kb-evidence, .dsh-kb-inline) {
  --kb-brand: #ff496b;
  --kb-action: #e31646;
  --kb-action-hover: #cd123d;
  --kb-accent: #ff86a1;
  --kb-tint: #392339;
  --kb-positive: #68d7b0;
  --kb-error: #ff9d9d;
  color-scheme: dark;
}
`
    const chatStyles = palette + `
:is(.dsh-kb-shortcut, .dsh-kb-dock, .dsh-kb-picker, .dsh-kb-evidence) {
  --kb-paper: var(--kb-base);
  color: var(--kb-text);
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
.dsh-kb-dock .kb-picked { display: inline-flex; max-width: min(65%, 16rem); align-items: center; border-radius: 7px; color: var(--kb-link); background: var(--kb-tint); }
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
.dsh-kb-picker button[aria-selected=true] { color:var(--kb-link); background:var(--kb-tint); }
.dsh-kb-picker [aria-selected=true] .kb-picker-tick { background: #d51341; border-color: transparent; }
.dsh-kb-picker button[role=option][data-current] { box-shadow: inset 0 0 0 1px var(--kb-brand); }
.dsh-kb-picker input { caret-color: var(--kb-brand); }
.dsh-kb-picker .kb-picker-note { padding: 0 14px 9px; font-size: 12px; color: var(--dsw-alias-label-secondary, #686b73); }
.dsh-kb-picker .kb-picker-footer { padding-inline: 6px 10px; border-top: 1px solid var(--kb-rule); flex-wrap: wrap; gap: 4px; }
.dsh-kb-picker .kb-keys { flex: 1; text-align: end; margin-inline-end: 10px; }
.dsh-kb-picker .kb-picker-footer button[data-kind=primary] { padding-inline: 12px; background: var(--kb-action); color: #fff; }
.dsh-kb-picker .kb-picker-footer button[data-kind=primary]:hover { background:var(--kb-action-hover); }
.dsh-kb-evidence .kb-cite-summary svg { color:var(--kb-accent); }
.dsh-kb-evidence { margin: 8px 0; overflow-wrap:anywhere; }
.dsh-kb-evidence button.kb-cite-summary { display: inline-flex; align-items: center; gap: 6px;
  color: var(--dsw-alias-label-secondary,#686b73); font-size: 12px; flex-wrap: wrap; padding: 5px 7px; }
.dsh-kb-evidence .kb-cite-summary span { font-size: 16px; line-height: 1; }
button.dsh-kb-inline {
  display: inline-flex; align-items: center; justify-content: center; vertical-align: .15em; cursor: pointer;
  min-width: 18px; height: 18px; padding: 0 5px; margin-inline: 2px; border: 0; border-radius: 8px;
  color: var(--kb-link); background: var(--kb-tint);
  font-size: 0; line-height: 1; font-variant-numeric: tabular-nums; user-select: text;
}
button.dsh-kb-inline::after { content:attr(data-index); font-size: 11px; font-weight: 600; }
button.dsh-kb-inline:hover, button.dsh-kb-inline:focus-visible { outline:1px solid currentColor; background: color-mix(in srgb,currentColor 18%,transparent); }

@media (max-width: 680px) { .dsh-kb-picker .kb-keys { visibility: hidden; width: 0; min-width: 0; height: 0; } }
`

    const styles = palette + `
.dsh-kb {
  height: 100%;
  overflow: auto;
  min-width: 0;
  background: var(--kb-base);
  color: var(--kb-text);
  line-height: 1.5;
  font-variant-numeric: tabular-nums;
}
.dsh-kb *, .kb-modal * { box-sizing: border-box; }
.dsh-kb h1, .dsh-kb h2, .dsh-kb p, .dsh-kb ol, .dsh-kb ul { margin: 0; }
.dsh-kb h1 { font-size: clamp(1.4rem, 3vw, 2rem); line-height: 1.25; font-weight: 700; overflow-wrap: anywhere; }
.dsh-kb h2 { font-size: 1rem; line-height: 1.35; font-weight: 650; }
.dsh-kb .kb-shell {
  display: grid;
  grid-template-columns: clamp(12.25rem, 18.5cqw, 15rem) minmax(0, 1fr);
  min-height: 100%;
  max-width: 105rem;
  margin-inline: auto;
}
.dsh-kb .kb-catalog {
  padding: 1.3rem .9rem;
  display: grid;
  align-content: start;
  gap: .9rem;
  border-inline-end: 1px solid var(--kb-rule);
  background: color-mix(in srgb,var(--kb-surface) 65%,var(--kb-base));
}
.dsh-kb .kb-catalog-title { display: grid; gap: .55rem; }
.dsh-kb .kb-catalog-group { display: grid; gap: .35rem; min-width: 0; }
/* Let long library names shrink inside both grids before applying the label ellipsis. */
.dsh-kb .kb-catalog-group, .dsh-kb .kb-catalog-group ul { grid-template-columns: minmax(0, 1fr); }
.dsh-kb .kb-catalog-group ul, .dsh-kb .kb-files ul { display: grid; list-style: none; padding: 0; gap: .25rem; }
.dsh-kb .kb-group-head { color: var(--kb-muted); font-size: .78rem; padding-inline: .3rem; }
.dsh-kb .kb-group-head span { overflow-wrap: anywhere; min-width: 0; }
.dsh-kb .kb-work { container: kb-work / inline-size; min-width: 0; display: grid; align-content: start; gap: .9rem; padding: .95rem clamp(.9rem,2vw,1.8rem) 1.6rem; }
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
.dsh-kb .kb-tabs { align-self:end; grid-area:tabs; gap:1rem; }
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
  background: var(--kb-action);
  color: white;
  border-color: transparent;
}
.dsh-kb button[data-kind='danger'] {
  color: var(--kb-error);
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
.dsh-kb button[data-kind='primary']:not(:disabled):hover { background: var(--kb-action-hover); }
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
/* Keep controls outside the scrolling surface, even at high zoom. */
.dsh-kb .kb-reader[open] {
  width: min(96vw, 73rem); max-width: 100vw; height: min(92dvh, 70rem); max-height: 100dvh; padding: 0;
  display: grid; grid-template-rows: auto auto minmax(0,1fr); overflow: hidden;
  box-shadow: 0 20px 80px #0b203329; container-type: inline-size;
}
.dsh-kb .kb-reader.kb-expanded[open] { width: 100vw; height: 100dvh; border-radius: 0; }
.dsh-kb .kb-reader .kb-modal-head { padding: 1rem 1.25rem .35rem; min-width: 0; gap: .4rem; }
.dsh-kb .kb-reader .kb-modal-head h2 { flex: 1; white-space: nowrap; text-overflow: ellipsis; overflow: hidden; }
.dsh-kb .kb-reader .kb-modal-head :is(button,a) { flex: none; }
.dsh-kb .kb-read-controls { display: grid; gap: .4rem; padding: 0 1.25rem .7rem; min-width: 0; max-height: 36dvh; overflow: auto; }
.dsh-kb .kb-read-controls .kb-split:empty { display: none; }
.dsh-kb .kb-path { color: var(--kb-muted); font-size: .79rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
.dsh-kb .kb-reader .kb-toolbar button { padding: .32rem .55rem; }
.dsh-kb .kb-reader .kb-toolbar button[aria-pressed=true] { color: var(--kb-accent); background: color-mix(in srgb, var(--kb-accent) 9%, transparent); }
.dsh-kb .kb-zoom input[type=range] { width: 6rem; min-height: 1.5rem; padding: 0; accent-color: var(--kb-accent); }
.dsh-kb .kb-reader .kb-find input { width: 11rem; min-height: 1.95rem; font-size: .83rem; padding: .3rem .6rem; }
.dsh-kb .kb-pages select { min-height: 1.9rem; padding: .3rem .5rem; font-size: .8rem; }
.dsh-kb .kb-reader-body {
  min-height: 0; min-width: 0; overflow: auto; background: var(--kb-surface); border-top: 1px solid var(--kb-border);
  padding: clamp(.55rem, 2.5cqw, 1.65rem); outline-offset: -3px; overscroll-behavior: contain;
}
.dsh-kb .kb-paper, .dsh-kb .kb-snapshot {
  display: block; min-width: 0; max-width: 56rem; margin-inline: auto; background: var(--kb-base);
  padding: clamp(.9rem, 4cqw, 2.8rem); border-radius: .4rem; border: 1px solid var(--kb-border);
  color: var(--kb-text); box-shadow: 0 3px 12px #10223206; overflow-wrap: anywhere; line-height: 1.72;
}
.dsh-kb .kb-paper:has(.kb-lightbox), .dsh-kb .kb-paper:has(.kb-page-image) { max-width: none; padding: .5rem; }
.dsh-kb .kb-sheet { background: #fff; color: #1c283b; }
.dsh-kb .kb-paper .kb-chunks { padding-inline-start: 0; list-style: none; }
.dsh-kb .kb-paper .kb-chunks li { padding: 1rem; border: 0; }
.dsh-kb .kb-paper .kb-chunks li + li { border-top: 1px solid var(--kb-border); }
.dsh-kb .kb-passage, .dsh-kb .kb-paper .kb-chunks li[aria-current] {
  box-shadow: inset 3px 0 var(--kb-accent); background: color-mix(in srgb,var(--kb-accent) 7%, transparent);
  border-radius: .3rem; padding: 1rem; margin-block: .5rem;
}
.dsh-kb .kb-rich { min-width: 0; line-height: 1.75; overflow-wrap: anywhere; font-size: .95rem; }
.dsh-kb .kb-rich p { margin: .4em 0; white-space: pre-wrap; }
.dsh-kb .kb-rich :is(h1,h2,h3,h4,h5,h6) { margin: 1.15em 0 .5em; line-height: 1.4; font-size: 1.05em; font-weight: 650; }
.dsh-kb .kb-rich > :first-child { margin-top: 0; }
.dsh-kb .kb-rich h1 { font-size: 1.55em; }
.dsh-kb .kb-rich h2 { font-size: 1.25em; }
.dsh-kb .kb-rich a { color: var(--kb-accent); text-decoration: underline; }
.dsh-kb .kb-rich blockquote { border-left: 3px solid var(--kb-border); margin: .5em 0; padding-inline-start: .75em; }
.dsh-kb .kb-rich :is(pre,code) { background: #80808014; border-radius: .35em; padding: .12em .27em; white-space: pre-wrap; font-size: .93em; }
.dsh-kb .kb-rich pre { padding: .8em; }
.dsh-kb .kb-grid-scroll { overflow-x: auto; margin: .8em 0; max-width: 100%; }
.dsh-kb .kb-rich table { width: 100%; border-collapse: collapse; font-size: .94em; line-height: 1.6; }
.dsh-kb .kb-rich :is(td,th) { border: 1px solid #93a1b266; padding: .42em .7em; min-width: 5em; text-align: left; vertical-align: top; }
.dsh-kb .kb-rich th { background: #7d91af15; }
.dsh-kb .kb-rich td p { margin: 0; }
.dsh-kb .kb-rich img, .dsh-kb .kb-page-image img { display: block; max-width: 100%; height: auto; margin: .6em auto; }
.dsh-kb .kb-reader-body mark { color: #432f03; background: #fff1ac; border-radius: 2px; }
.dsh-kb .kb-reader-body mark[aria-current] { background: #ffcc66; }
@container (max-width: 610px) {
  .dsh-kb .kb-reader .kb-modal-head { padding: .6rem .7rem; gap: .1rem; }
  .dsh-kb .kb-reader .kb-modal-head h2 { font-size: .9rem; }
  .dsh-kb .kb-reader .kb-read-controls { padding: 0 .7rem .5rem; gap: .25rem; }
  .dsh-kb .kb-reader :is(.kb-toolbar,.kb-modal-head) :is(button,a) { padding: .32rem .4rem; font-size: .78rem; }
  .dsh-kb .kb-reader .kb-toolbar { gap: .05rem; }
  .dsh-kb .kb-reader .kb-find input { width: 8rem; }
}

/* Library browser */
.dsh-kb .kb-source-host, .dsh-kb .kb-browser, .dsh-kb .kb-browser .kb-form,
.dsh-kb .kb-browser :is(.kb-drop,.kb-files,.kb-explorer,.kb-table-wrap) { min-width: 0; }
.dsh-kb .kb-source-host { container-type: inline-size; }
.dsh-kb .kb-browser .kb-form { gap: .65rem; }
.dsh-kb .kb-import { padding: .85rem 1rem; background: var(--kb-base); }
.dsh-kb .kb-import .kb-drop { background: color-mix(in srgb,var(--kb-surface) 60%,transparent); padding: .85rem; }
.dsh-kb .kb-drop[data-over] { background: color-mix(in srgb,var(--kb-accent) 8%, var(--kb-base)); }
.dsh-kb .kb-import input[type=file][hidden] { display: none; }
.dsh-kb .kb-help { font-size: .78rem; line-height: 1.5; color: var(--kb-muted); }
.dsh-kb .kb-help summary { cursor: pointer; width: fit-content; }
.dsh-kb .kb-explorer { display: grid; align-content: start; gap: .75rem; }
.dsh-kb .kb-filter-query { flex: 1 1 12rem; min-width: min(100%,8rem); position:relative; }
.dsh-kb .kb-filter-query .kb-glyph { position:absolute; top:50%; transform:translateY(-50%); left:.7rem; pointer-events:none; color:var(--kb-muted); }
.dsh-kb .kb-filter-query input[type=search] { width:100%; padding-inline-start:2.1rem; }
.dsh-kb .kb-filters :is(input[type=search],select) { min-height: 2.2rem; font-size: .84rem; }
.dsh-kb .kb-crumbs { gap: .5rem; min-width: 0; font-size: .82rem; color: var(--kb-muted); }
.dsh-kb .kb-crumbs button:last-of-type { color: var(--kb-text); font-weight: 600; }
.dsh-kb .kb-selection { background: var(--kb-surface); padding: .55rem .75rem; border-radius: .5rem; }
.dsh-kb .kb-selection button { font-size: .8rem; }
.dsh-kb .kb-table-wrap { max-height: max(40vh, 25rem); border-bottom: 1px solid var(--kb-border); }
.dsh-kb .kb-table { table-layout:fixed; font-variant-numeric: tabular-nums; }
.dsh-kb .kb-table th { position: sticky; top: 0; z-index: 1; background: var(--kb-base); color: var(--kb-muted); font-weight: 500; }
.dsh-kb .kb-table th button { padding: .15rem .25rem; }
.dsh-kb .kb-table :is(th,td):first-child { width: 2.25rem; text-align: center; }
.dsh-kb .kb-table :is(th,td):nth-child(3) { width: 8.4rem; }
.dsh-kb .kb-table .kb-col-time { width: 7.4rem; color: var(--kb-muted); font-size: .78rem; }
.dsh-kb .kb-table :is(th,td):last-child { width: 10.2rem; text-align: right; }
.dsh-kb .kb-table :is(th,td):nth-child(2) { min-width: 0; overflow-wrap: anywhere; }
.dsh-kb .kb-table input[type=checkbox], .dsh-kb .kb-trash input[type=checkbox] { accent-color: var(--kb-accent); width: 15px; height: 15px; margin: 0; vertical-align: middle; }
.dsh-kb .kb-table tbody tr:hover { background: var(--kb-surface); }
.dsh-kb .kb-table tbody tr[data-selected] { background: color-mix(in srgb,var(--kb-accent) 6%,transparent); }
.dsh-kb .kb-table .kb-row { justify-content: flex-end; gap: .05rem; }
.dsh-kb .kb-table td button[data-kind=text] { max-width: 100%; color: var(--kb-text); gap: .55rem; text-align: start; }
.dsh-kb .kb-table td button[data-kind=text]:hover { background: none; color:var(--kb-accent); }
.dsh-kb .kb-table td button svg { flex: none; color: var(--kb-muted); }
.dsh-kb .kb-table .kb-folder svg { color: var(--kb-accent); fill: color-mix(in srgb,var(--kb-accent) 8%,transparent); }
.dsh-kb .kb-source-name span { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; min-width: 0; }
.dsh-kb .kb-ready { font-size: .78rem; color: var(--kb-muted); }
.dsh-kb .kb-attention { font-size: .78rem; color: var(--dsw-alias-label-error,#ac3042); }
.dsh-kb .kb-list-lines { list-style: none; padding: 0; overflow: auto; max-height: 44vh; font-size: .85rem; }
.dsh-kb .kb-list-lines li { display: flex; gap: .7rem; align-items: center; padding: .65rem .2rem; overflow-wrap: anywhere; border-bottom: 1px solid var(--kb-border); }
.dsh-kb .kb-list-lines li span:first-of-type { flex: 1 1 auto; min-width: 0; }
.dsh-kb .kb-list-lines li :is(button,span + span) { flex: none; }
.dsh-kb .kb-task-bar { padding: .75rem 1rem; border: 1px solid var(--kb-border); border-radius: var(--kb-radius); min-width: 0; }
.dsh-kb .kb-task-bar > div:first-child { min-width: 0; flex: 1 1 17rem; }
.dsh-kb .kb-task-summary { display: grid; gap: .25rem; min-width: 0; font-size: .84rem; }
.dsh-kb .kb-task-summary progress { width: min(22rem,100%); height:.55rem; accent-color: var(--kb-accent); }
.dsh-kb .kb-past { justify-content: flex-end; }
@container (max-width: 850px) {
  .dsh-kb .kb-col-time { display: none; }
}
@container (max-width: 620px) {
  .dsh-kb .kb-import { padding: .65rem; }
  .dsh-kb .kb-import :is(.kb-toolbar,.kb-drop) button { font-size: .78rem; padding: .38rem .45rem; }
  .dsh-kb .kb-table :is(th,td):nth-child(3) { width: 5.4rem; }
  .dsh-kb .kb-table :is(th,td):last-child { width: 6.3rem; }
  .dsh-kb .kb-table :is(th,td) { padding: .5rem .2rem; }
  .dsh-kb .kb-table :is(th,td):first-child { width: 1.7rem; }
  .dsh-kb .kb-table td button svg { display: none; }
  .dsh-kb .kb-table-actions button { font-size: .75rem; padding: .18rem .24rem; }
}

.dsh-kb .kb-hint { position: fixed; z-index: 2147483646; pointer-events: none; display: grid; gap: .38rem;
  padding: .9rem 1rem; width: min(350px, 100vw - 20px); color: var(--kb-text); background: var(--kb-base);
  border: 1px solid var(--kb-border); border-radius: .8rem; box-shadow: 0 8px 30px #13203920;
  font-size: .85rem; line-height: 1.6; overflow-wrap: anywhere; }
.dsh-kb .kb-hint strong, .dsh-kb .kb-proof-head strong { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
.dsh-kb .kb-hint p { display: -webkit-box; -webkit-line-clamp: 5; -webkit-box-orient: vertical; overflow: hidden; }
.dsh-kb .kb-drawer[open] {
  display: grid; grid-template-rows: auto auto minmax(0,1fr); width: min(29rem,100vw); height: 100dvh;
  max-height: 100dvh; max-width: 100vw; padding: 0; margin: 0 0 0 auto; border-radius: 0;
  overflow: hidden; border: none; border-left: 1px solid var(--kb-border); box-shadow: -10px 0 50px #0b203311;
}
.dsh-kb .kb-drawer::backdrop { background: #101b2e29; }
.dsh-kb .kb-drawer .kb-modal-head { padding: 1.1rem 1.25rem .5rem; }
.dsh-kb .kb-drawer-tools { display: grid; min-width: 0; gap: .55rem; padding: .3rem 1.25rem 1rem; border-bottom: 1px solid var(--kb-border); }
.dsh-kb .kb-drawer-tools button[aria-pressed=true] { color:var(--kb-accent); background: color-mix(in srgb,var(--kb-accent) 9%,transparent); }
.dsh-kb .kb-drawer-list { padding: .25rem 1.25rem 2rem; overflow-y: auto; overscroll-behavior: contain; min-width: 0; }
.dsh-kb .kb-drawer-list article { display:grid; gap:.45rem; padding:1.15rem 0; border-bottom:1px solid var(--kb-border); font-size: .88rem; }
.dsh-kb .kb-drawer-list article[aria-current] { background: color-mix(in srgb,var(--kb-accent) 5%,transparent);
  margin-inline: -1.25rem; padding-inline: 1.25rem; box-shadow: inset 3px 0 var(--kb-accent); }
.dsh-kb .kb-proof-head { display: flex; align-items:center; gap:.6rem; min-width:0; }
.dsh-kb .kb-citation-number { padding:.12rem .42rem; border-radius:.42rem; color:var(--kb-accent);
  background:color-mix(in srgb,var(--kb-accent) 10%,transparent); font-size:.75rem; font-weight:600; }
.dsh-kb .kb-excerpt, .dsh-kb .kb-drawer-list .kb-rich { overflow-wrap:anywhere; line-height:1.7; font-size:.86rem; }
.dsh-kb .kb-drawer-list :is(.kb-excerpt,.kb-rich,.kb-toolbar,.kb-meta) { min-width:0; }
.dsh-kb .kb-drawer-list button { font-size:.8rem; }
.dsh-kb .kb-drawer-list button[data-kind=quiet] { padding:.25rem .5rem; color:var(--kb-muted); }

.dsh-kb .kb-work-head h1 { font-size: 1.45rem; font-weight: 650; letter-spacing: .01em; }
.dsh-kb .kb-task-bar[data-state=done] { padding: .35rem .75rem; }
.dsh-kb .kb-task-bar[data-state=done] .kb-task-summary { display: flex; align-items: center; flex-wrap: wrap; gap: .7rem; }
.dsh-kb .kb-task-bar[data-state=done] .kb-task-summary strong { font-weight:550; }
.dsh-kb .kb-import .kb-drop { display:flex; flex-wrap:wrap; align-items:center; gap:.45rem .8rem; padding:.65rem .75rem; }
.dsh-kb .kb-drop .kb-files, .dsh-kb .kb-drop .kb-help[open] { flex:1 1 100%; }
.dsh-kb .kb-drop .kb-help:not([open]) { margin-inline-start: auto; }
.dsh-kb .kb-browser .kb-selection { min-height:2.4rem; padding:.35rem .65rem; }
.dsh-kb .kb-explorer { gap: .6rem; }
.dsh-kb .kb-filters select { max-width:100%; }
.dsh-kb .kb-table-actions button { padding: .24rem .33rem; }
.dsh-kb .kb-task-bar > * { max-width:100%; }

main.dsh-kb { container: kb-panel / inline-size; }
.dsh-kb .kb-switch-library, .dsh-kb .kb-mobile-import { display: none; }
@container kb-panel (max-width: 820px) {
  .dsh-kb .kb-shell { display: block; }
  .dsh-kb .kb-catalog { border: none; border-bottom: 1px solid var(--kb-border); padding: .55rem .9rem; gap: .55rem; }
  .dsh-kb .kb-catalog-title { display: flex; align-items: center; justify-content: space-between; }
  .dsh-kb .kb-catalog-title > h2, .dsh-kb .kb-catalog[data-open=false] > :not(.kb-catalog-title) { display: none; }
  .dsh-kb .kb-catalog .kb-switch-library { display: inline-flex; padding-inline-start: 0; }
  .dsh-kb .kb-catalog-group ul { display: flex; flex-wrap: wrap; }
  .dsh-kb .kb-work { padding: .8rem; gap: .6rem; }
  .dsh-kb .kb-work-head h1 { font-size: 1.12rem; }
  .dsh-kb .kb-work-head button, .dsh-kb .kb-tabs button { font-size: .8rem; padding: .33rem .52rem; }
  .dsh-kb .kb-task-bar[data-state=done] { padding: .25rem .45rem; }
  .dsh-kb .kb-task-bar[data-state=done] .kb-task-summary > .kb-meta { display: none; }
}
@container (max-width: 650px) {
  .dsh-kb .kb-browser .kb-import { padding: .2rem .5rem; }
  .dsh-kb .kb-import .kb-mobile-import { display: inline-flex; color: var(--kb-accent); width: 100%; padding: .35rem .15rem; }
  .dsh-kb .kb-import .kb-form[data-open=false] { display: none; }
  .dsh-kb .kb-import .kb-form[data-open=true] { padding-bottom:.5rem; }
  .dsh-kb .kb-browser .kb-selection { padding:.35rem .5rem; }
  .dsh-kb .kb-explorer .kb-table-wrap { max-height: 58dvh; }
}

/* The catalog and page header follow the desktop navy/rose palette. */
.dsh-kb .kb-glyph { flex: none; }
.dsh-kb .kb-catalog-title { gap: 1rem; }
.dsh-kb .kb-catalog-title h2 { display:flex; align-items:center; gap:.5rem; padding-inline:.3rem; font-size:1.05rem; }
.dsh-kb .kb-task-slot { display:contents; }
.dsh-kb .kb-total { margin-inline-start:auto; font-size:.76rem; color:var(--kb-muted); font-weight:500; }
.dsh-kb .kb-catalog-title button[data-kind=primary] { width:100%; min-height:2.3rem; justify-content:center; border-radius:9px; }
.dsh-kb .kb-group-head { padding-inline:.6rem .15rem; font-weight:500; }
.dsh-kb .kb-group-head button { font-size:.76rem; padding:.1rem .38rem; }
.dsh-kb .kb-catalog button[data-kind=library] { padding:.57rem .65rem; gap:.55rem; font-weight:450; border-radius:8px; }
.dsh-kb .kb-catalog button[data-kind=library] svg { flex:none; color:var(--kb-muted); }
.dsh-kb .kb-catalog button[data-kind=library][aria-current=true] {
  background:var(--kb-tint); color:var(--kb-accent); font-weight:600;
}
.dsh-kb .kb-catalog button[aria-current=true] svg { color:inherit; }
.dsh-kb .kb-catalog .kb-create-group { color:var(--kb-muted); gap:.55rem; padding:.4rem .65rem; font-weight:500; }
.dsh-kb .kb-work-head {
  display:grid; min-width:0; grid-template-columns:minmax(0,1fr) auto;
  grid-template-areas:"title art" "tabs actions"; gap:.25rem 1rem; align-items:center;
  border-bottom:1px solid var(--kb-rule);
}
.dsh-kb .kb-title-block { min-width:0; grid-area:title; padding-block:.35rem; }
.dsh-kb .kb-title-block .kb-engine { margin-top:.38rem; }
.dsh-kb .kb-work-head .kb-library-actions { grid-area:actions; justify-self:end; gap:.35rem; }
.dsh-kb .kb-library-actions button, .dsh-kb .kb-explorer > .kb-split:first-child .kb-toolbar button {
  font-weight:500; color:var(--kb-muted); padding:.33rem .48rem;
}
.dsh-kb .kb-skyline {
  grid-area:art; justify-self:end; width:clamp(16rem,41cqw,24rem); aspect-ratio:5/1; display:block;
  pointer-events:none; user-select:none; max-width:100%; overflow:hidden;
  --kb-sky-ink:#92a9c2; --kb-orb:#ffad9c; --kb-orb-base:#ffebe4; --kb-gold:#f7d899;
  --kb-hk:color-mix(in srgb,#bd234c 27%,var(--kb-sky-ink));
  --kb-sa:color-mix(in srgb,#008047 27%,var(--kb-sky-ink));
  --kb-us:color-mix(in srgb,#007980 27%,var(--kb-sky-ink));
  --kb-ae:color-mix(in srgb,#096cb4 27%,var(--kb-sky-ink));
  --kb-kz:color-mix(in srgb,#527811 27%,var(--kb-sky-ink));
}
[data-ds-dark-theme] .dsh-kb .kb-skyline {
  --kb-sky-ink:#607fa3; --kb-orb:#f1f8ff; --kb-orb-base:#b5dcff; --kb-gold:#e9ba6c;
  --kb-hk:color-mix(in srgb,#ff6488 27%,var(--kb-sky-ink));
  --kb-sa:color-mix(in srgb,#42eb86 27%,var(--kb-sky-ink));
  --kb-us:color-mix(in srgb,#53e4ea 27%,var(--kb-sky-ink));
  --kb-ae:color-mix(in srgb,#60c8ff 27%,var(--kb-sky-ink));
  --kb-kz:color-mix(in srgb,#b9e95d 27%,var(--kb-sky-ink));
}
.dsh-kb .kb-tabs button[data-kind=quiet] {
  padding:.72rem .2rem .8rem; color:var(--kb-muted); background:none;
  font-weight:500; font-size:.88rem; position:relative; white-space:nowrap; border:0;
}
.dsh-kb .kb-tabs button:hover { color:var(--kb-text); }
.dsh-kb .kb-tabs button[aria-pressed=true] { color:var(--kb-accent); font-weight:600; }
.dsh-kb .kb-tabs button[aria-pressed=true]::after {
  content:""; position:absolute; inset:auto .05rem -1px; height:2.5px; background:var(--kb-brand); border-radius:2px;
}
.dsh-kb :is(button,.kb-link-button) { transition:background-color 120ms,color 120ms,border-color 120ms; }
.dsh-kb :is(input,textarea) { caret-color:var(--kb-accent); }
.dsh-kb :is(input,textarea,select)::placeholder { color:var(--kb-muted); opacity:.85; }
.dsh-kb :is(button,input,textarea,select,a):focus-visible {
  outline:2px solid var(--kb-brand); outline-offset:2px;
}
.dsh-kb :is(.kb-import,.kb-read-controls,.kb-drawer-tools) button[data-kind=quiet][aria-pressed=true] {
  color:var(--kb-accent); background:var(--kb-tint);
}
.dsh-kb button[data-kind=primary]:disabled { opacity:1; color:var(--kb-muted); background:var(--kb-hover); }
.dsh-kb button[data-kind=danger] { color:var(--kb-error); }
.dsh-kb button[data-kind=danger]:not(:disabled):hover,
.dsh-kb .kb-remove:not(:disabled):hover { color:var(--kb-error); background:var(--kb-tint); }
.dsh-kb .kb-modal { box-shadow:0 15px 64px #02172d26; }
.dsh-kb .kb-modal::backdrop { background:#061a314d; }
.dsh-kb .kb-drawer::backdrop { background:#061a312b; }
.dsh-kb .kb-error, .dsh-kb .kb-attention { color:var(--kb-error); }
.dsh-kb .kb-import { border-color:var(--kb-rule); padding:.75rem .9rem; }
.dsh-kb .kb-import button[data-kind=quiet]:not([aria-pressed=true]) { color:var(--kb-muted); font-weight:500; }
.dsh-kb .kb-import .kb-drop { background:var(--kb-surface); }
.dsh-kb .kb-import .kb-drop[data-over] { background:var(--kb-tint); border-color:var(--kb-brand); }
.dsh-kb .kb-import .kb-drop .kb-row button svg { color:var(--kb-muted); }
.dsh-kb .kb-import .kb-drop .kb-row button:hover { color:var(--kb-accent); background:var(--kb-base); border-color:var(--kb-accent); }
.dsh-kb .kb-explorer > .kb-split:first-child .kb-toolbar button:hover,
.dsh-kb .kb-library-actions button:hover { color:var(--kb-text); }
.dsh-kb .kb-quantity { font-weight:400; font-size:.78rem; }
.dsh-kb .kb-quantity::before { content:""; border-left:1px solid var(--kb-border); margin-right:.65rem; }
.dsh-kb .kb-browser .kb-selection:not([data-picked=true]) { padding-inline:0; background:transparent; min-height:0; }
.dsh-kb .kb-selection[data-picked=true] { background:color-mix(in srgb,var(--kb-tint) 75%,var(--kb-base)); }
.dsh-kb .kb-table-wrap { border:1px solid var(--kb-rule); border-radius:10px; }
.dsh-kb .kb-table th { background:var(--kb-surface); }
.dsh-kb .kb-table :is(th,td) { border-color:var(--kb-rule); }
.dsh-kb .kb-table .kb-table-actions button { font-size:.78rem; font-weight:450; color:var(--kb-muted); }
.dsh-kb .kb-table .kb-table-actions button:hover { color:var(--kb-text); }
.dsh-kb .kb-table .kb-table-actions .kb-remove:hover { color:var(--kb-error); }
.dsh-kb .kb-table td button.kb-source-name { font-weight:500; }
.dsh-kb .kb-table tbody tr[data-selected] { background:color-mix(in srgb,var(--kb-tint) 52%,var(--kb-base)); }
.dsh-kb .kb-table tbody tr[data-selected]:hover { background:var(--kb-tint); }
.dsh-kb .kb-ready[data-has-text=true]::before,
.dsh-kb .kb-task-bar[data-state=done] .kb-task-summary strong::before {
  content:""; display:inline-block; width:.4rem; height:.4rem; margin-inline-end:.38rem;
  border-radius:50%; background:var(--kb-positive); vertical-align:.12em;
}
.dsh-kb .kb-task-bar[data-state=done] { background:var(--kb-surface); border-color:transparent; border-radius:8px; }
.dsh-kb .kb-task-bar[data-state=partial] { border-color:color-mix(in srgb,var(--kb-error) 48%,var(--kb-base)); }
.dsh-kb .kb-provider { background:var(--kb-base); border-color:var(--kb-rule); }
.dsh-kb .kb-provider legend { color:var(--kb-text); font-size:.89rem; }
/* The service legend and select share a name. Retain both accessible labels. */
.dsh-kb .kb-service > legend + label > .kb-field-title {
  position:absolute; width:1px; height:1px; overflow:hidden; clip-path:inset(50%); white-space:nowrap;
}
.dsh-kb .kb-hint { border-top:2px solid var(--kb-brand); }
.dsh-kb .kb-citation-number { background:var(--kb-tint); }
.dsh-kb .kb-reader .kb-sheet { background:#fff; color:#1c283b; --kb-accent:#bd1c44; }
@container kb-work (max-width: 750px) {
  .dsh-kb .kb-work-head { grid-template-columns:minmax(0,1fr) auto; grid-template-areas:"title actions" "tabs tabs"; gap:.25rem; }
  .dsh-kb .kb-skyline { display:none; }
  .dsh-kb .kb-tabs { gap:.7rem; }
  .dsh-kb .kb-work-head .kb-library-actions { gap:.05rem; }
  .dsh-kb .kb-work-head .kb-library-actions button { padding:.3rem .4rem; }
  .dsh-kb .kb-library-actions .kb-glyph { display:none; }
  .dsh-kb .kb-work-head .kb-title-block { padding:0; }
}
@container kb-panel (max-width:820px) {
  .dsh-kb .kb-catalog .kb-catalog-title h2 { display:none; }
  .dsh-kb .kb-catalog-title button[data-kind=primary] { width:auto; min-height:2rem; }
  .dsh-kb .kb-catalog-group li { max-width:100%; min-width:0; }
  .dsh-kb .kb-work { gap:.65rem; padding:.8rem; }
}
@container kb-work (max-width:540px) {
  .dsh-kb .kb-work-head { grid-template-areas:"title actions" "tabs tabs"; }
  .dsh-kb .kb-work-head .kb-title-block { display:contents; }
  .dsh-kb .kb-work-head .kb-title-block h1 { grid-area:title; }
  .dsh-kb .kb-work-head .kb-title-block .kb-engine { display:none; }
  .dsh-kb .kb-tabs { justify-content:space-between; gap:.12rem; }
  .dsh-kb .kb-tabs button[data-kind=quiet] { padding:.53rem .16rem; font-size:.8rem; }
  .dsh-kb .kb-tabs .kb-glyph, .dsh-kb .kb-explorer .kb-toolbar .kb-glyph { display:none; }
  .dsh-kb .kb-table .kb-table-actions button { font-size:.74rem; padding:.18rem .21rem; }
  .dsh-kb .kb-ready::before { display:none!important; }
}
@container kb-work (max-width:350px) {
  .dsh-kb .kb-work-head { grid-template-areas:"title title" "actions actions" "tabs tabs"; }
  .dsh-kb .kb-work-head .kb-library-actions { justify-self:start; }
}
@media (prefers-reduced-motion: reduce) {
  .dsh-kb :is(button,.kb-link-button) { transition:none; }
}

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
        }, KnowledgeLogo))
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
  meta: () => ({stylesheets:{'kb-mark.css':{text:()=>
    '[data-ds-dark-theme] img.dsh-kb-logo { filter: invert(1) hue-rotate(180deg) saturate(1.15); }'
  }}}),
})
