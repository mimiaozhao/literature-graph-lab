# 文献书房 v0.5.5 · Windows 一键部署

本版包含文献书房和本地文献库 Codex 插件 v1.1.2。新安装从空库开始，使用同学本机的 Zotero、Codex 登录和个人文献。安装包不含论文、阅读包、账号或模型缓存。

**可以把这句话发给能在本机运行 PowerShell 的 AI 助手。**

> 请按 https://github.com/mimiaozhao/literature-graph-lab/blob/v0.5.5/AGENTS.md 在我的 Windows 电脑部署文献书房和随包 Codex 插件，核验压缩包与 9 个工具，检查 Zotero 和 Codex 登录，打开文献库，向我报告访问地址和需要本人完成的步骤。请保留已有数据，不自动导入论文或开始解读。

[下载完整安装包](https://github.com/mimiaozhao/literature-graph-lab/releases/download/v0.5.5/literature-graph-lab-0.5.5.zip) · [SHA-256 校验文件](https://github.com/mimiaozhao/literature-graph-lab/releases/download/v0.5.5/literature-graph-lab-0.5.5.zip.sha256) · [插件使用说明](codex-literature-plugin/README.md)

## 给本机 Agent 的部署步骤

1. 使用 Windows 10/11 x64 的当前用户账户。优先选择同学指定的长期目录。检查可用磁盘空间，阅读包会随论文和页数增加。若已有安装，先看下方升级说明。不要在临时目录中长期运行。
2. 如果已经取得 v0.5.5 源码或解压包，把 `$root` 设为包含 `deploy.ps1` 的绝对路径，跳到安装步骤。首次从链接部署时，可运行以下 PowerShell 命令下载、核对校验值并解压。默认位置在当前用户的本地应用数据目录。

```powershell
$ErrorActionPreference = 'Stop'
$root = Join-Path $env:LOCALAPPDATA 'LiteratureGraphLab'
if (Test-Path -LiteralPath $root) { throw 'Existing folder. Inspect it before continuing.' }
$base = 'https://github.com/mimiaozhao/literature-graph-lab/releases/download/v0.5.5'
$name = 'literature-graph-lab-0.5.5.zip'
$tmp = Join-Path $env:TEMP ([guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tmp | Out-Null
$zip = Join-Path $tmp $name
Invoke-WebRequest -UseBasicParsing -Uri "$base/$name" -OutFile $zip
Invoke-WebRequest -UseBasicParsing -Uri "$base/$name.sha256" -OutFile "$zip.sha256"
$expected = ((Get-Content -LiteralPath "$zip.sha256" -Raw).Trim() -split '\s+')[0]
if ($expected -notmatch '^[0-9a-fA-F]{64}$' -or (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $expected) {
    throw 'SHA-256 mismatch. Do not run the installer.'
}
Expand-Archive -LiteralPath $zip -DestinationPath $root
```

3. 在安装前检查 Python 3.12 x64 和 `codex plugin --help`。如果缺少 Python，可运行 `winget install -e --id Python.Python.3.12 --scope user`。缺少支持插件的 Codex CLI 时，先按官方方式安装或更新，重新打开终端后再执行部署。已有 Codex 桌面端时，脚本也会检查随附的 CLI。安装就绪后执行以下步骤。

## 安装、启动与自检

```powershell
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'deploy.ps1')
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'deploy.ps1') -Check
```

安装程序会检测 Python 3.12 x64，包括系统 Python 和当前用户已有的 Codex 运行环境。若未找到，可安装 Python.Python.3.12 后重新打开终端，或传入 `-Python '完整的 python.exe 路径'`。首次安装需要访问 Python 软件包源。默认使用浏览器阅读器和本机全文关键词索引。独立窗口和离线翻译可通过 `setup-reader.ps1` 选装。

安装会创建专属虚拟环境与本机配置，并通过 Codex CLI 在当前用户的插件源中注册 `wenxianku-local`、启用 `local-literature`。插件路径由本机生成。再次部署时复用原目录。只有在用户明确只要阅读器时才加 `-SkipPlugin`。

读取 `-Check` 返回的 JSON 和退出码。即使退出码为 2，只要 `library.ready` 为真也应打开 `url` 并将实际地址交给用户。文献库会自动选择空闲端口。退出码 0 表示所有请求的组件均可用，1 表示安装或服务异常，2 表示文献库已启动但插件、Zotero 或 Codex 仍有待办。

- 确认 `plugin.ready` 为真且 `plugin.tools` 为 9。脚本会用已安装的插件调用 `library_status` 核对文献库目录，并向 Codex 宿主查询已加载的工具。空库显示 0 张卡片是正常结果。旧对话看不到工具时重新打开对话或重启 Codex。
- 如果刚安装了 Codex 或需要修复插件，重新执行不带 `-Check` 的部署命令，然后再自检。若已注册的同名插件源属于其他目录，先向用户核对要使用的库，不擅自移除。插件 CLI 指令及卸载方式见 [插件说明](codex-literature-plugin/README.md)。
- 若尚未发布文献地图，空库会显示 `map_available=false`。磁盘不足 2 GiB 时，启动器保留未处理队列，先释放空间再重启。日常打开文献库用 `start-library.cmd`。

- 使用本机 Zotero 时，打开桌面程序，在“设置 → 高级”中允许本机应用通过本地 API 访问文献库。保持 Zotero 运行。
- 生成检索策略和解读需要 Codex CLI。请使用本人的账号登录，在“设置”中点击“登录 Codex”或运行 `codex login`。自检检查登录状态，首次生成时才会验证账号的模型访问权限。
- 使用校园订阅时，请在“文献扩充”里选择本机浏览器并手动连接。支持检测 Edge、Chrome、Brave、Vivaldi、Chromium 和 Opera。连接需要 Node.js，推荐 22 或更新版本。专用窗口与日常浏览器分别保存登录状态。普通网页阅读、Zotero 导入和公开来源检索可独立使用。
- 在“设置 → 学校与机构登录”中可选填学校名称与图书馆提供的 Shibboleth entityID。部分出版平台支持用该标识直达机构登录页。校园网或手动选择学校时可留空。由使用者本人在登录页完成认证。

升级时先等进行中的任务结束，运行 `stop.ps1`。备份旧安装目录，核验新版 ZIP 后覆盖发行文件，再执行部署。保留原目录中的 `.state`、`downloads`、`readings`、`reader`、`config.local.json` 和其他用户数据。需要本人登录、授权或开启 Zotero 本地 API 时，说明操作步骤，完成后原地继续。自检不应发起解读、导入或深度追查。仅转发干净的发行 ZIP。

## ScienceDirect 验证反复出现时

1. 如果日常 Edge 或 Chrome 可以打开论文，专用窗口点击验证后却在同一页循环，请关闭这一张验证页。无需清除 Cookie 或反复连接浏览器。
2. 在“文献扩充 → 浏览器连接”勾选“ScienceDirect 使用日常浏览器”。新安装和文献库创建的专用窗口默认采用此方式。原来手动配置的校园连接会保留，可以随时改为日常浏览器模式。选择仅记录在本机。
3. 回到原任务。可点“用日常 Edge 打开”或“用日常 Chrome 打开”。在常用浏览器中完成学校授权，手动下载有权访问的论文，再回到原条目点“导入本篇 PDF”。没有浏览器按钮时，可复制论文链接。文献库只交给浏览器一条题录链接，不读取日常浏览器的账号、Cookie 或下载目录。
4. 若先处理其他论文，可点击“切到日常模式并继续”或“继续查找公开全文”。程序将检索公开副本，不会在日常浏览器自动打开新页面。缺少全文时，可在“下载结果”筛选“待手动获取”，待本轮结束或暂停后再导入。核验未通过时原任务保留。
5. 升级前已卡住的任务通过右上角历史记录打开。若已勾选日常模式，无需为 ScienceDirect 再连接专用窗口。原任务中手工补入的 PDF 核验通过后，点击“继续原任务”将复用该文件。其他出版社仍可单独使用校园浏览器。

## 复查下载失败的论文

多批历史失败项可以单独复查。只选择原任务实际尝试且失败的记录，排除已取消、未确认和未尝试的候选。新任务按题录标识去重，每组最多 10 篇，先检查本机是否已有可核验正文。原任务的轮次、确认和下载结果不随新任务改动。确认范围固定，不自动补检或解读。可在历史复查任务中暂停和继续。

未连接校园浏览器时，历史任务可同时检查最多 3 个不同主要来源，同一主要来源串行。传输仍受各站点限流和访问限制。暂停后，已完成的条目按题录标识保留，即使文件到达顺序与派发顺序不同也不会重新派发。已连接的校园浏览器沿用原有单篇队列。

前台补查适用于历史复查的主队列结束后。先在程序根目录执行 `./.venv/Scripts/python.exe -m litreader.history_followup --session 任务编号 --request-id 本次操作编号` 预览。在本人要求复查的范围内加 `--run` 处理预览中的可核验旧文件、可恢复的中断和需复核的公开来源。中断后使用相同操作编号，已完成的组不会重跑。该命令和网页共用下载队列，不启动其他阅读任务。题录按来源保留，字节完全相同的 PDF 只计一次新增。

只复验已存文件时可加 `--local-only`，不联系外部来源。只处理断点和因分段响应冲突而未收全的文件时可加 `--resume-only`。这两个模式互斥，仍需 `--run` 才会执行。

在等待下一轮确认时，选择“复查失败项”。每次最多处理 10 篇，限于该任务当前已确认范围内、仍缺少有效正文的失败项。复查会核验本机记录，检查论文的公开来源，并可使用本人已连接的校园浏览器核对 IEEE Xplore 和 Springer 的论文页面。遇到登录、验证或多个正文候选时，请查看逐篇原因。没有获得并核验正文的论文不会计入成功数。同题预印本和正式版的 DOI 分开记录。

复查时，程序还可用 DOI 查询 [OpenAIRE 公开索引](https://graph.openaire.eu/docs/apis/graph-api/)，只核对与所选论文匹配、对应版本标记为开放获取的链接。复查不会启动下一轮检索、自动解读或强制启动浏览器。复查后若仍未达到目标，任务回到原轮次的确认页。请保留用户输入的下一轮要求，等待本人确认。

已复查的期刊或会议论文仍缺正文时，可在对应结果点“用日常 Edge 打开”或“用日常 Chrome 打开”，也可选择“导入本篇 PDF”。程序只在本人点击后打开正式题录。导入时按原题录核验 DOI 与题名，不会扫描个人下载目录。在线阅读链接和同题预印本均单独注明，不计为已下载的正式版。

## 查找和解读

下载时程序会核对已选论文的公开来源。正式版缺失时，只有在出版题录、作者、题名和版本标识相互吻合的情况下才接收对应的预印本或机构库存档版。结果会注明版本，页码以实际入库的文件为准。对有可靠公开来源的部分失败记录，程序会在用户已确认的平台范围内自动复核一次，保留原下载记录。遇到人机验证、登录要求或站点限流时，不会自动反复请求原受限地址。执行器短暂断网时，程序会保留当前批次并最多自动重试两次。

- **整库关联**。进入“文献处理 → 本机 Zotero → 预览整库”，核对来源、条数和附件大小。用户确认导入后，文献库会读取个人库题录、收藏夹、标签和笔记，复制本机 PDF 并去重。以后用“预览更新”重新读入，已关联条目按来源键及 DOI 复用。选择“选取此库待处理文献”后核对清单，再点“处理所选”启动解读。可用“全部记录”查看缺少 PDF 的题录。
- **按篇解读**。在“文献库 → 从本机 Zotero 查找”按标题、作者或 DOI 搜索，跨页勾选后点“解读所选论文”。每次可选 1–100 篇。Zotero 断开时可以查询此前导入的本地题录。
- **按主题检索**。进入“文献扩充”，按首次引导填写研究需求，生成策略后核对关键词与年份，再确认检索。可通过“使用引导”重新打开说明。

### 专著、章节与学位论文

1. 在“文献扩充”选择资料类型。输入主题可生成检索策略。已有 ISBN、DOI 或 White Rose 等 EPrints 记录链接时，直接粘贴单个标识并确认，程序会精确查找题录。ISBN 支持 10 位和 13 位，默认找整书，选择“书籍章节”则检索该书各章。
2. 核对平台及候选。可跨页筛选资料类型，点击“仅选此类（全部分页）”把范围限定在已勾选平台中的该类资料。单独找整书、章节或学位论文时，缺摘要的记录可按题名和书目信息初筛。在混合检索或历史任务中，符合范围但缺摘要的条目，可在本轮结束后点“按题录尝试下载”。
3. 整书下载后会检查书名、版权页 DOI 或 ISBN、可核对的版次、目录和正文。章节单独核验，样章、目录和疑似残缺文件留待核对。公开学位论文可通过机构库记录与封面题名、作者、年份及学位声明核验。旧任务中因缺 DOI 跳过的记录可点“重试下载”，或通过“打开来源页”查看原始记录。
4. 分章下载时优先核对本机同版整书。若书号、目录书签、出版页码、章名及独立 DOI 均吻合且文件允许复制，程序会提取所选章节，保留书内页码和“打开整书原页”链接。若未取得单章，可点“查找所属整书”预填 ISBN，确认取得整书后再从任务历史返回重试。也可从整书点“查找本书章节”。这两个入口只预填检索条件。
5. 打开旧任务时，程序会从本机已保存的书目中核对 DOI 与完整题名，补充所属书名、书号和页码。选中资料后若仍缺少书目信息，可在已有请求额度内按 DOI 查询 Crossref。

Agent 也可使用同一台电脑的 HTTP API。以下路径以自检返回地址的源站为基准。

| 方法与路径 | 用法 |
|---|---|
| GET /api/v1/imports/zotero/status | 检查连接、当前来源、已关联条数和最近导入任务。 |
| GET /api/v1/imports/zotero/preview | 只读预览整库，返回 source_id 和 totals。 |
| POST /api/v1/imports/zotero | 确认导入时传入预览中的 source_id，返回导入任务 id。 |
| GET /api/v1/reader/processing/selection | scope=zotero，source_id 为目标来源，返回正文和处理资格。 |
| POST /api/v1/reader/expansions | prompt 为主题或单个标识，document_scope 可选 all、book、chapter、thesis、article。 |
| GET /api/v1/reader/expansions/{id} | kind 可选资料类型，offset 和 limit 在筛选后分页。kind_counts 提供全量分类计数。 |
| POST /api/v1/reader/expansions/history-recheck | 传 source_ids、可选的 extra_paper_ids 和唯一 request_id。先用 preview=true 核对去重篇数，再用 preview=false 和 expected_count 提交。额外条目仅接受此前独立下载任务已尝试但未成功的题录键。重发同一请求请沿用 request_id。 |
| POST /api/v1/reader/expansions/{id}/recheck-failed | 在 round_review、waiting_user 时传 expected_revision、expected_round 和唯一 request_id。相同操作重发时沿用原 request_id。可用 paper_ids 缩小范围，或用 new_sources_only=true 只检查新增的公开来源和新支持的中转页。 |
| POST /api/v1/reader/expansions/{id}/catalog-downloads | 用户选定后提交 expected_revision、paper_ids 和 request_id，仅接受标记为 catalog_download_available 的候选。 |
| POST /api/v1/browser/sciencedirect-mode | 经本人选择，mode 可设为 manual（日常浏览器）、connected（专用连接）或 auto（按当前配置选择）。 |
| POST /api/v1/browser/open-regular | 仅在本人点击后传 paper_id 和 browser（edge、chrome 或 default）。程序只打开库内已知 ScienceDirect 论文的正式链接。 |
| POST /api/v1/reader/expansions/{id}/open-publication | 仅在本人点击后，传 expected_revision、paper_id 和 browser（edge、chrome 或 default），用日常浏览器打开已复查失败项的 DOI 题录。 |
| POST /api/v1/reader/expansions/{id}/manual-pdf | 用户选定本机 PDF 后，以 multipart 表单提交 expected_revision、paper_id、file。核对指定题录，不触发自动解读。 |
| GET /api/v1/reader/zotero/search | q 为 URL 编码的关键词，offset 从 0 开始，limit 为 1–100。翻页时沿用查询和 snapshot_id。allow_cached=true 时可在离线状态查看此前导入的题录。 |
| POST /api/v1/reader/zotero/read | JSON 如 {"keys":["ABCD2345"]}，返回选文任务 id。提交前应有用户选文意图。 |
| GET /api/v1/jobs/{id} | 查看 status、逐条 papers 和 message。completed 表示选文导入已结束。 |
| GET /api/v1/reader/batches/{batch_id} | 查看实际解读进度和错误；完成项提供 reading_id。 |
| GET /api/v1/reader/readings/{reading_id}/source-map | 核对证据节点和 PDF 页码，同前缀的 /pdf 可打开原件。 |

只读自检与部署验收无需提交论文。真实解读会向当前用户配置的 Codex 发送所选论文的证据文本。初次验证请使用有权处理的论文。
