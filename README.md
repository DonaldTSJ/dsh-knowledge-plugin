# DSH 本地知识库

在 DeepSeek Harness 侧栏中整理资料，用关键词、向量或图片召回，再在对话中选库、追问和核对引用。支持多库分组、笔记、文件、目录、网页快照、备份与恢复。

**v0.10.0** 适配 DSH 0.3.0-rc.3。知识库配色跟随桌面外观切换，宽窗口显示五地线稿，窄窗口优先显示操作区。可与「五地流光」主题配合使用，也可单独安装。支持目录批量整理、任务中断后继续、回收站、文档阅读和对话引用定位。升级沿用已有工作区、模型配置和索引。替换插件文件后需重启 DSH，让服务和界面加载同一版本。

可与提供 kb_search 和 kb_read 的 Cherry Studio 插件同时启用。本地库检索、深读分别使用 local_kb_search、local_kb_read，原 kb_search、kb_read 留给 Cherry Studio 插件。

## 安装和首次使用

1. 在项目目录运行 `python scripts/package_plugin.py`，使用生成的 `dist/dsh-knowledge-plugin-0.10.0.tgz`。安装包不包含权重和个人数据。
2. 在 DSH 桌面版打开「插件 → 添加插件 → 安装第三方插件」，在「包名或地址」填写下载文件的**绝对路径**，例如 `D:\Downloads\dsh-knowledge-plugin-0.10.0.tgz`。确认安装并按提示重新加载。如果已安装同名插件，请先保留原有数据和自定义配置。
3. 在左侧打开「本地知识库」，导入一个 Markdown 或 TXT 文件，或者新建笔记，写入“青鸟门禁在每周二进行测试”。到「召回测试」搜“青鸟门禁”。在新对话点「＋ → 知识库」选择对应库即可提问。
4. 需要语义检索或搜图时，打开「设置 → 嵌入模型 → 模型下载与管理」，可直接在插件内下载安装。**安装插件不会自动下载模型、执行 pip 或导入发布者的数据。**

宿主声明兼容 `>=0.3.0-rc.1 <0.4.0-0`，需要 Node.js 24.9+（桌面版自带）和 Python 3.11+（SQLite 需支持 FTS5 trigram）。实测环境为 Windows x64、DSH 桌面版 0.3.0-rc.3 的隔离 Web 配置。桌面版和 Web 界面提供侧栏、选库和引用卡。纯命令行配置需要相应的工具、Agent 和会话服务，无法展示侧栏。其他系统和版本尚未逐一验证。

已有 DSH CLI 时，可以按 [DSH 官方组合包安装说明](https://deepseek-harness.github.io/deepseek-harness/develop/basic/publish) 安装到所用的 Web profile。以下示例假设终端位于下载目录。

```powershell
dsh plugin --profile web add (Resolve-Path .\dsh-knowledge-plugin-0.10.0.tgz).Path
```

在桌面版 0.3.0-rc.1 的干净 profile 中，pnpm 可能提示找不到 `@deepseek-ai/dsh-tools` 和 `@deepseek-ai/schemastery` 这两个 peer。该版本由 DSH 宿主提供它们。可用 `dsh --profile web --dump-config` 检查组合包是否激活，再以实际导入和召回验证。

## 从导入到核对资料

1. 进入目标库和目录，点「选择文件」「选择文件夹」或拖入资料。窄窗口先展开「导入资料」。单个文件最多 10 MiB，每批最多 5,000 份。确认清单会标出空文件、超限、格式不支持及同批路径重复的项目。
2. 路径相同默认跳过，也可以同时保留或替换。就绪且内容和切分规则相同的资料不会重复入库。同路径有多份时不能直接替换。更新失败会保留旧内容。重试替换时会再次检查原版本。
3. 暂存阶段请勿退出或刷新客户端。提交成功后可切换页面，后台会继续。通过「任务记录」核对本库最近的任务、处理结果和失败原因。暂停或取消在当前文件或处理批次结束后生效。遇到中断请先继续任务，再重试失败项。取消不撤回已经完成的文件。
4. 资料每页最多显示 50 行。勾选表头只选当前页的文件。勾选目录可选中其下的资料。按住 Shift 在同一页范围选择。按名称、路径、类型或状态筛选后可跨页选中全部结果，单次最多处理 5,000 份。注意「不在本页」的数量，操作前可清空已选。
5. 移除资料可以撤销，也可以在「回收站」按需恢复。替换成功的旧版也会进入回收站。界面恢复时会重新建索引，已有版本保留。原件恢复后若索引失败，可在待处理资料中重试。永久移除和删除整个库无法通过本库回收站撤销。
6. 点文件名打开阅读器。DOCX 可阅读标题、段落、主要样式、表格及插图，部分 Office 文件以结构化内容显示，PDF 可翻页。精确版式以下载的原件为准。文字页按 Ctrl+F 查找本页内容，缩放范围为 50% 至 250%。还可切到「解析正文」「检索片段」和「图片」核对实际入库内容。

## 在知识库里下载模型

1. 打开「本地知识库」，选中一个库。在「设置 → 嵌入模型」点击「模型下载与管理」。即使当前库只使用关键词检索，也可以打开此面板。
2. 查看每个模型的用途、体积和本机安装状态。选择「下载模型」，核对所需权重和依赖，点击「确认下载」。只想搜索文字时可先选 Qwen3 0.6B。要搜画板或原图时选 WeMM。GGUF 模型可额外勾选 Vulkan 加速，默认使用 CPU。
3. 首次安装会在工作区创建独立的 Python 环境、安装文档和推理依赖，按需下载权重和运行时并核对 SHA-256。下载时可以离开设置页，返回后可查看进度。请保持 DSH 运行。取消可能需等当前依赖安装或网络请求结束。已完成的文件可以复用，中断的单个文件下次从头下载。
4. 完成后点击「选用」，再点「保存设置」。这时才会为当前库准备索引并切换模型，其他库保持不变。也可先点「准备索引」试用。已安装模型可以点「校验文件」离线复核。列表中的安装状态只检查文件大小、依赖与运行时是否存在。
5. 依赖、模型和运行时从 PyPI、Hugging Face 和 GitHub 下载，其他用户无需访问本仓库即可使用已拿到的插件包。安装过程中不会发送知识库原文或查询。模型管理仅对已连接的 DSH 所有者开放，聊天工具不能触发下载。

同一个工作区的库共享模型文件。每次进行一项安装任务。如果已配置外部 Python 或工作区有其他应用创建的虚拟环境，插件会复用其中现有的依赖，不会自动改写该环境。若提示缺少依赖，可配置独立工作区或将所需依赖安装到明确指定的解释器中。


没有 0.6B 权重或依赖时，新库默认使用关键词检索（BM25），可直接处理笔记、UTF-8 文本、Markdown 和普通 DOCX 等。准备好 0.6B 之后，新建库默认启用混合检索。**已有库保持原来的选择**，在「设置 → 嵌入模型」选择目标模型并保存即可补建索引。只安装了 4B、Gemma 或 WeMM 时也需手动选择。

### 可选的命令行安装与检查

以下供批量部署、手动检查和仅安装文档依赖时使用。Windows PowerShell 示例针对默认桌面配置，优先使用 DSH 已准备的 Python。若使用其他 profile，请将 `desktop` 换成其名称。也可在下载解压后的源码根目录直接执行 `python setup_kb.py`。

```powershell
$dshHome = if ($env:DSH_HOME) { $env:DSH_HOME } else { Join-Path $HOME '.dsh' }
$setup = Join-Path $dshHome 'profiles\desktop\node_modules\dsh-knowledge-plugin\setup_kb.py'
$python = Join-Path $dshHome 'dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    $app = Get-Process -Name 'DeepSeek Harness' -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($app.Path) {
        $python = Join-Path (Split-Path $app.Path) 'resources\runtime\primary-runtime\dependencies\python\python.exe'
    }
}
if (-not (Test-Path -LiteralPath $python)) { $python = 'python' }

# 创建独立 Python 环境并下载默认 Qwen 0.6B
& $python $setup
```

以下按需选择，不必全部执行。同一工作区中已校验的文件会复用。

```powershell
# 仅安装文档解析、OCR 和推理依赖
& $python $setup --models none
# WeMM 文字搜图、以图搜图及文本索引
& $python $setup --models wemm

# Windows x64 CPU，模型权重与查询依赖
& $python $setup --models gemma2
& $python $setup --check --models gemma2
# 四款模型及其依赖，另为 GGUF 模型安装 Vulkan 运行时
& $python $setup --models all --vulkan
# 只在本地检查上一步的依赖和文件
& $python $setup --check --models all --vulkan
```

macOS 或 Linux 的默认 Web profile 可以用 `python3 "${DSH_HOME:-$HOME/.dsh}/profiles/web/node_modules/dsh-knowledge-plugin/setup_kb.py" --models local`。需要系统能安装对应的 Python 二进制依赖。**打包脚本提供的 4B 和 WeMM 运行时仅支持 Windows x64**。

- 模型下载量约为 [Qwen 0.6B](https://huggingface.co/onnx-community/Qwen3-Embedding-0.6B-ONNX) 625 MB、[Qwen 4B](https://huggingface.co/Qwen/Qwen3-Embedding-4B-GGUF) 2.50 GB、[WeMM 图文组件](https://huggingface.co/tencent/WeMM-Embedding-Omni-0.9B-GGUF) 1.41 GB。WeMM 不下载音频组件。Gemma 约 485 MB，另需 LiteRT-LM 依赖和首次推理生成的本地缓存。另需 Python 依赖、[llama.cpp b13171](https://github.com/ggml-org/llama.cpp/releases/tag/b13171) 运行时及资料索引空间。使用各模型时请遵循上游许可。
- 依赖来自 PyPI，权重来自 Hugging Face 固定版本，GGUF 运行时来自 GitHub Releases。脚本会核对模型及运行时的 SHA-256。遇到不匹配的已有文件会停止并保留原件。`--check` 仅做离线检查，`--skip-deps` 跳过虚拟环境步骤，适合已有独立 Python 环境的用户。
- 自定义工作区请传 `--workspace "D:\MyKnowledge"` 并让 DSH 指向**同一目录**。不要把整个用户主目录设为工作区。只在自己信任的目录中使用已有的 `.venv`。

## 四个本地模型

Gemma 使用官方通用版 .litertlm 文件和 litert-lm-api 0.20.1。查询与文档分别加上[检索前缀](https://huggingface.co/docs/transformers/model_doc/embedding_gemma2)，输出归一化的 768 维向量。此版本只接入文本，搜图继续使用 WeMM。选用后请保存设置。使用外部 Python 时先在该环境安装 numpy 和 litert-lm-api==0.20.1。

1. 进入「本地知识库 → 召回测试」，在「测试模型」中选择本次检索使用的模型。切换会保留问题，不会改变库设置。选择「用 WeMM 搜图」可直接测试图片。
2. 进入「设置 → 嵌入模型」，选好模型后点「保存设置」，该库之后的导入、召回和对话都会使用它。四个本地模型各有独立索引。首次使用另一种模型，或新导入、重建了资料，可能需要补索引。可以先点「准备索引」再试用，也可以直接保存并等候切换。离开设置页后后台任务继续，完成后需回到设置页选好目标模型并保存。已有资料另行改动分块或解析参数后需要重新索引。
3. WeMM 下可选「文本检索」「文字搜图」「以图搜图」。输入图片描述，或选择、拖入、粘贴一张不超过 6 MiB 的图片。查询图片只用于当次本地推理，不写入资料、查询历史或上传目录。点击缩略图可查看位置、放大、翻页、下载原图和原始文档。同图按文件内容去重，重复位置可展开。缩略图和大图预览使用 JPEG，下载原图保留原始字节。
4. WeMM「文字搜图」默认勾选「优先匹配图中文字和图题」。输入画板里的节点文字或编号，可查看命中说明和完整图片，放大后自动定位到该行。标注可以隐藏。取消勾选可复现纯视觉相似度排序。「文本检索」也会单列最多六张匹配图片。以图搜图始终使用原有 WeMM 图向量。
5. 在对话选用的库保存 WeMM 后，询问截图、原型图或图片时可在文本片段之外附加最多三条图片位置。查画板、流程图、思维导图或短编号时，最多附加六条，均受库的 Top K 限制。展开回答下的知识库依据，点「查看图片」。工具可用 `local_kb_search` 的 `pictures: true` 只查图。图片检索只向对话提供来源、匹配类型和位置，像素与 OCR 抄录留在本地。核对图中细节请打开原图。

| 嵌入模型 | 维度 | 本地能力 |
| --- | ---: | --- |
| Qwen3-Embedding-0.6B ONNX Q8 | 1,024 | CPU 文本检索 |
| Qwen3-Embedding-4B GGUF Q4_K_M | 2,560 | 文本检索 |
| EmbeddingGemma 2 740M LiteRT-LM | 768 | Windows x64 CPU 文本检索 |
| WeMM-Embedding-Omni-0.9B GGUF Q6_K | 1,024 | 文本与原图检索，图文可跨模态匹配 |

### 本地文件及多模态补充

- Word 提取正文、表格及单元格内的图片。CSV 保留记录序号和列名。XLSX 保留工作表、单元格地址、首行表头、公式和已有的缓存结果，图片记录锚点。不执行公式或宏。
- 飞书 BASE 读取本地 gzipSnapshot 中的表名、字段、记录、选项及能解析的关联名称。没有保存到本地的原件、画板节点、附件、仪表盘和自动化不属于此索引。不会沿链接访问飞书或外部网站。
- DOCX、XLSX、PPTX 和 PDF 里的可读附件按父文档下的独立片段索引。附件路径随片段和图片保留，最多 3 层、128 个附件、累计 160 MiB。未知或损坏附件会显示读取提示。未下载的链接无法读取。OLE 支持常见 Package、Ole10Native 等封装。
- WeMM 搜索 PNG、JPEG、WebP、BMP、GIF 静态首帧、Office 内嵌位图及附件图。PDF 和 PPT/PPTX 同时建立整页视觉索引，即使原页已有文字。每份文档最多 300 页、1,000 个图片位置，单张图片最大 24 MiB、4,000 万像素、单边 32,768 像素。页图存于本地库，可预览及随库备份。
- PPT/PPTX 整页渲染和旧版 Office 文档需要本机 LibreOffice。可设置 `DSH_KB_SOFFICE`，也可放在工作区 `tools/LibreOffice/program/soffice.com` 并使用工作区虚拟环境。转换使用独立临时配置和高宏安全级别。请仅导入可信文件。
- 在「召回测试 → 用 WeMM 搜图」可提前搜到已完成的图片。未完成时，图片范围会有提示，当前文本模型不变。全部完成后才可将 WeMM 保存为库的默认模型。后台准备不会改动已设置的对话范围。
- 大库可用本地 Python 运行 `prepare_local.py <工作区> <库ID> --phase all`，按图片、OCR、文本分阶段补建 WeMM。进度在 `.dsh-knowledge/v2/index.prepare.json`。同目录新建 `index.pause` 会在当前处理单元结束后暂停。移除该标记并重复命令可续算。程序不会注册系统启动任务。完成时检查 `stage`、`errors`、`skipped` 和 `ocrPending`，部分失败记作 `partial`。
- 旧版已入库的正文不会自动替换。准备图片会补扫旧版图像记录。对需要刷新表格正文或新增附件文字的其他旧资料，先备份，再只重建这些资料。重建会重新切片并替换该资料旧向量。

### 画板和图中文字

- 新导入的内嵌图片按原图计算本地 OCR。大图按重叠区分片识别，保存的坐标始终指向整图。识别和预览有各自上限，下载原图可查看原始分辨率。超过 1,000 行或约 48,000 字的超密图只保留识别结果的前一部分。
- 旧版已有视觉索引时，在「设置」选 WeMM，点击「补齐图片文字」。已完成批次会保留，可以暂停。不需要切换库模型或重算旧向量。图题来自图片描述、附近短段落或表格行首，可能需要打开原文确认。无法识别文字时仍可以按画面匹配。
- 对短编号忽略大小写及字母和数字间的空格、下划线与连字符。仅当同图出现同前缀的其他编号时，才把 OCR 末尾的字母 l 或 I 作为数字 1 的候选，并标注近似匹配。近似判断可能有误。相似度仍是原始余弦值。
- 图片只能索引导出时可见的内容。图片搜索不会读取在线画板、展开折叠节点、跟随外部链接或还原连线结构。

## 在对话中使用

1. 在输入框点「＋ → 知识库」、书本按钮，或输入 `/kb` 并选择知识库命令。搜索名称或 ID，勾选一个或多个库并点「完成」。也可以用方向键定位、Tab 多选、Enter 确认。Esc 放弃本次修改。
2. 已选库显示在输入框上方，后续提问沿用同一组库。可以先问“白鹭巡检站周几检修”，再追问“那进去要带什么？”或“请展开 [K1]”。这些例子需要库里先有对应资料。
3. 鼠标悬停或用键盘聚焦回答中的引用序号可看摘录。点击序号或回答下方的知识库摘要打开依据侧栏，分别核对「已引用」和「仅检索」。点击「定位原文」或「定位图片」查看对应位置，资料有变时保留当轮摘录。若宿主更新导致行内序号不可用，仍可从回答下方查看依据。编号匹配只能说明回答标注了该来源，请结合原文核对结论。用「复制引用」可以在本对话追问早前回答，避免不同轮次的同编号混淆。
4. 点标签的 × 去掉单库，清空并确认可暂停本会话检索。已有 Agent 权限时可以切回「跟随 Agent」。新会话单独选库。管理入口可打开资料页。

### 检索与隐私

- 「绑定与备份」中的 Agent 绑定分别控制可用知识库与每次提问自动召回。关闭自动召回后，用户仍可手动选库，Agent 可在当前范围内调用 `local_kb_search` 和 `local_kb_read`。清空库列表会禁止访问。只想减少自动注入时请保留库列表。
- `scope_set` 在 `type=agent` 时接受可选布尔字段 `autoRecall`。未指定时保留原策略，新绑定默认开启。会话与预设的授权取交集，任一适用 Agent 关闭自动召回时不自动注入。手动检索仍会把命中内容交给当前聊天模型。该策略随本机工作区保存，合并导入备份时需另行核对。

- 在 DSH 的 `agent/pre-step` 阶段检索。只取用户问题，超长问题保留首尾共 2,000 个字符。识别为追问时最多结合三个先前用户问题。支持按上一轮的明确引用重查尚在库内的片段。同轮工具继续执行时不重复注入。
- 当前会话、Agent 实例和预设共同限制访问范围。新问题提交时记录可读库，真正检索与工具深读时再核对，排队期间新增的授权不会扩大已提交问题的范围。自动召回不写入侧栏的查询历史。
- 对话检索默认复用本地模型。每个插件实例通过私有管道串行处理自动召回和显式搜索，空闲 120 秒后退出。首次查询和空闲后的首个查询仍需加载模型。每次请求重新打开索引、按当前授权选库，不复用历史命中或答案。模型文件更新、凭据变化或正在执行的检索被取消后，下次检索会重新加载。导入、管理和原文读取沿用独立进程。
- 要对比每次独立启动的耗时，可在启动 DSH 前设置环境变量 `DSH_KB_WARM=0`。取消该变量并重启即恢复复用。对比时固定库、查询、排序和返回条数，分开记录首题和后续查询耗时，同时核对片段编号、顺序和内容。
- 支持同一步提交多个只读请求。每个插件实例的 `local_kb_search`、`kb_recall`、`local_kb_read` 和 `kb_list` 共用两个执行名额，按到达顺序排队。宿主仍可限制并行度。导入和管理未声明并发安全。此上限不包括会话自动召回和侧栏操作。并行搜索会同时加载模型，显存较小时可能更慢。
- 有效片段以独立的上下文消息交给对话模型，不改写用户草稿。原文按库排名交错合并，去掉重复内容并按需补邻段，正文总预算 12,000 字符。模型可用 `local_kb_search` 补搜，用 `local_kb_read` 分页、指定片段或按行匹配正则，使用返回的编号标识来源。
- **选库后，命中原文会随问题交给当前聊天模型，保存在 DSH 会话记录中。** 使用云端聊天模型时这部分内容将离开本机。自定义嵌入服务还会收到当前查询，重排服务会收到查询与候选正文。默认嵌入在本机运行。
- 发给聊天、远端嵌入和重排服务的文本会遮挡能直接识别的飞书及 Lark 机器人回调地址。该保护不覆盖所有私密字段、拆散的地址、用户直接发送的消息和第三方文档解析，仍要遵守资料使用权限。
- 新问题进入时，用 DSH 的会话替换事件移出前轮自动摘录和本插件的工具结果。旧轮的证据仍可回看。移除库不会抹掉既往对话、已生成的回答或摘要。需要完全分离话题时请新建会话。

## 检索设置与工具

可在「召回测试」核对命中片段，在「绑定与备份」设置会话和 Agent 的可检索库。工具支持 `local_kb_search`、`local_kb_read`、`kb_list`、`kb_manage`，保留 `kb_import` 和 `kb_recall`。绑定多个库时，向已有库写入必须指定目标 `libraryId`。`kb_import` 默认跳过同路径资料。整库重建需要明确传入 `all: true`。

停用嵌入时执行 BM25，启用嵌入时执行 BM25、余弦与排名融合。设置可配置结构／分隔符分块、分块大小、重叠、Top K、自定义嵌入和重排。外部解析器选项包括 Open MinerU、PaddleOCR-VL、MinerU、Doc2X、Mistral OCR。自定义模型支持 OpenAI 兼容的嵌入接口和兼容重排接口。通过 DSH 凭据服务保存密钥，或使用现有环境变量引用。面板的本地导入和召回无需聊天模型。

## 数据位置与升级

- 文件暂存位于 `.dsh-knowledge/staging-v1`。已入库、跳过或取消的文件会清理暂存副本。暂停任务与仍需原件的失败项会保留暂存。未提交且超过 24 小时的批次会在后续加载目录时清理。不会主动清除旧版上传目录。任务记录按库显示最近 20 个任务，仍待处理的失败替换也可以从资料行重试。备份恢复包含回收站原件，不会重放暂存或任务队列。
- 默认工作区是 `$DSH_HOME/knowledge`，未设置 `DSH_HOME` 时为 `~/.dsh/knowledge`。同一个 DSH_HOME 的多个 profile 默认共享该目录，需隔离时分别指定工作区。插件卸载或更新不主动删除资料。
- `local-knowledge` 配置行支持 `workspace`、`python`、`model`、`library` 和 `legacyLibrary`。工作区按显式配置、`DSH_KB_WORKSPACE`、默认目录的顺序确定。Python 依次尝试显式配置、`DSH_KB_PYTHON`、工作区 `.venv`、DSH 主运行时和系统 Python。若已指定解释器，请确保它也安装了 `requirements.txt` 中的依赖，或改为指定安装脚本创建的解释器。更改环境变量后需重新启动宿主。
- 从旧版本升级且之前未指定工作区时，请将 `workspace` 指向旧的工作区根目录再启动，以便继续使用原库。请先备份。新版库位于 `.dsh-knowledge/v2/index.sqlite`，首次初始化可读取 `.dsh-knowledge/index.sqlite` 并保留旧文件。上传文件和备份也在 `.dsh-knowledge` 中。浏览器单文件上限 10 MiB，工作区工具支持最大 64 MiB。
- 工作区下的 `models/Qwen3-Embedding-0.6B-ONNX` 为默认模型目录，Gemma 目录、两个 GGUF 目录及 `runtime/llama-b13171` 与其同级。模型、分词器和运行时的文件名与校验值见 [安装脚本](./setup_kb.py)。GGUF 优先 Vulkan，启动失败回退 CPU，也可设置 `DSH_KB_CPU_ONLY=1`。推理进程仅监听回环地址，使用随机密钥，工作结束后退出。
- 文本 PDF 使用 pypdf。扫描件请选择「本地文档解析」，依赖 pypdfium2、RapidOCR 和 Pillow。XLSX 使用 openpyxl。旧版 DOC、XLS 和 RTF 需要另装 LibreOffice。遇到缺少模块的提示时先运行 `setup_kb.py --models none`。

## 构建与验证

在源码根目录执行 `node --test tests/read_pool.test.mjs` 验证只读工具排队、取消和失败恢复。DSH 在同一工具批次内独占执行写操作，不提供跨会话的全局写锁。

使用 `python scripts/package_plugin.py` 生成 `dist/` 内的 .tgz 和 SHA-256 校验文件。脚本调用 npm pack，仅打包白名单内的运行文件、安装脚本和说明。校验下载文件时可用 `Get-FileHash .\dsh-knowledge-plugin-0.10.0.tgz -Algorithm SHA256`。

执行 `node --test tests/*.test.mjs` 验证对话授权、自动召回和常驻读取进程。若要测试工具共存，将 `DSH_KB_TEST_COMPANION` 设为隔离配置内已安装的 Cherry Studio 插件包名。

安装 Python 依赖后，在源码根目录执行 `python -m unittest discover -s tests -p "*_test.py"`。`tests/portable_test.py` 还可在无第三方依赖时单独运行。以下为 Windows 桌面版集成验证示例，请在新终端中使用独立的临时配置。测试使用合成文档和本机模拟聊天模型。

```powershell
$env:DSH_KB_TEST_EXE = (Read-Host 'DeepSeek Harness.exe 的完整路径')
$env:DSH_KB_TEST_WORKSPACE = Join-Path $HOME '.dsh\knowledge'
$env:DSH_HOME = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
$env:DSH_KB_TEST_HOME = $env:DSH_HOME
dsh --profile kbtest --from-default-profile web --dump-config | Out-Null
dsh plugin --profile kbtest add (Resolve-Path .\dist\dsh-knowledge-plugin-0.10.0.tgz).Path
python tests/portable_smoke.py kbtest
# 使用已安装 litert-lm-api 的 Python 和本地 Gemma 权重进行真实语义检索测试
python tests/gemma_smoke.py kbtest
# 后三项沿用原有回归环境，models_smoke.py 需要 Qwen 两款及 WeMM
python tests/smoke.py kbtest
python tests/chat_smoke.py kbtest
python tests/models_smoke.py kbtest
```

若要运行界面测试，请另外安装 Chrome 和 Python Playwright，使用上面的测试配置运行 `python tests/ui_smoke.py kbtest`、`python tests/chat_ui.py kbtest` 和 `python tests/workflow_ui.py kbtest`。最后一项使用合成文件覆盖目录、导入冲突、阅读、引用、暂存、任务与冷启动恢复。可用 `--mode` 单独运行 `batch`、`mistakes`、`reader`、`evidence`、`tasks`、`restart`。测试只允许浏览器请求临时 DSH 主机。

在测试配置下可用 `python tests/model_install_smoke.py kbtest` 检查下载权限与错误处理，或运行 `python tests/model_install_ui.py kbtest` 检查模型管理界面。默认不访问外网。前者加 `--online` 会在临时环境进行一次真实依赖安装、取消重试、0.6B 模型下载、校验和检索，追加 `--reuse-weights` 可复用本机的 ONNX 权重。后者加 `--online` 将使用权重副本并通过界面实际下载分词器。

Windows x64 上执行 `python tests/model_install_smoke.py kbtest --gguf-online` 可用本机模型副本测试运行时下载、校验以及 4B 和 WeMM 的推理。临时目录需要约 4.5 GB 可用空间。
