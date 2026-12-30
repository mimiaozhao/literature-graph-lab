# 文献书房 v0.6.0 · Windows 安装包

[下载文献书房和 Codex 插件](https://github.com/mimiaozhao/literature-graph-lab/releases/download/v0.6.0/literature-graph-lab-0.6.0.zip) · [下载 SHA-256 校验文件](https://github.com/mimiaozhao/literature-graph-lab/releases/download/v0.6.0/literature-graph-lab-0.6.0.zip.sha256) · [查看更新说明](https://github.com/mimiaozhao/literature-graph-lab/releases/tag/v0.6.0)

## 复制给同学的本机 AI

> 请下载 https://github.com/mimiaozhao/literature-graph-lab/releases/download/v0.6.0/literature-graph-lab-0.6.0.zip ，核对 SHA-256 后完整解压，按根目录 AGENTS.md 在我的 Windows 电脑部署文献书房和随包的 Codex 插件。保留已有文献和设置，检查 Zotero、Codex 登录、日常浏览器和插件的 9 个工具，打开文献库并把访问地址发给我。不要自动导入或解读论文。

### 安装前校验

请使用上述 Release ZIP，SHA-256 应为 `4e58bbb882b6aeebd1d7c7e0dc257517fae436f48fed79d59ff53dd4799b8098`。下载后在 PowerShell 中将 `$zip` 设为该文件的绝对路径，执行以下检查。校验失败时请停止安装。

```powershell
if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne '4e58bbb882b6aeebd1d7c7e0dc257517fae436f48fed79d59ff53dd4799b8098') {
    throw 'ZIP checksum does not match v0.6.0.'
}
```

如需升级，请先确认任务已经结束，备份原目录，保留现有数据库、PDF、阅读包和本机配置。新安装使用同学本人的 Zotero 文献与 Codex 登录。安装脚本不需要原作者的数据。

## 部署指南

将 ZIP 完整解压到 Windows 10/11 x64 当前用户可写、长期保留的目录。双击 `start-library.cmd` 即可安装并打开文献库。让 Agent 部署时，先把下方的 `$root` 设为包含 `deploy.ps1` 的目录绝对路径。

## 随包 Codex 插件

此包包含文献书房 0.6.0 和本地文献库 Codex 插件 1.1.2。升级前先确认没有正在运行的任务并备份原目录。请在本机部署，保留已有配置和数据。自检阶段不要导入文献或启动解读。

使用下方部署命令安装时会同时检查随包的插件。若只安装文献库，请给两条命令都加上 `-SkipPlugin`。检查返回的 plugin 字段，核对 9 个工具，必要时重新打开 Codex。详情见 [插件说明](codex-literature-plugin/README.md)。

## 安装、启动与自检

```powershell
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'deploy.ps1')
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'deploy.ps1') -Check
```

安装程序会检测 Python 3.12 x64，包括系统 Python 和当前用户已有的 Codex 运行环境。若未找到，可安装 Python.Python.3.12 后重新打开终端，或传入 `-Python '完整的 python.exe 路径'`。首次安装需要访问 Python 软件包源。默认使用浏览器阅读器和本机全文关键词索引。独立窗口和离线翻译可通过 `setup-reader.ps1` 选装。

安装会创建专属虚拟环境和本机配置。再次部署请复用原目录。只读自检输出 JSON，请打开其中的 `url` 并将地址交给用户。退出码 0 表示文献库、Zotero 和 Codex 登录检查通过，1 表示安装或服务需要修复，2 表示文献库已经可用，Zotero 或 Codex 仍需配置。可选的浏览器连接条件见 `browser` 字段。处理后重新运行 `-Check`。

- 使用本机 Zotero 时，打开桌面程序，在“设置 → 高级”中允许本机应用通过本地 API 访问文献库。保持 Zotero 运行。
- 生成检索策略和解读需要 Codex CLI。请使用本人的账号登录，在“设置”中点击“登录 Codex”或运行 `codex login`。自检检查登录状态，首次生成时才会验证账号的模型访问权限。
- 在“文献扩充”选择系统默认浏览器或常用浏览器。日常浏览器下载无需连接调试端口、安装浏览器扩展或提供账号凭据。
- 在“设置 → 学校与机构登录”中可选填学校名称与图书馆提供的 Shibboleth entityID。部分出版平台支持用该标识直达机构登录页。校园网或手动选择学校时可留空。由使用者本人在登录页完成认证。

升级时先等进行中的任务结束，运行 `stop.ps1`。备份旧安装目录，解压新版覆盖其中的发行文件，再执行部署。保留原目录中的 `.state`、`downloads`、`readings`、`reader`、`config.local.json` 和其他用户数据。仅转发干净的发行 ZIP。

## 选文、下载与自动解读

在“文献扩充”跨页勾选，点“下载并解读已选 N 篇”逐篇处理清单，或点“在所选范围内自动筛选”按目标数扩充。自动扩充仍需本人确认下一轮。文献处理可一次提交最多 5,000 篇，后台按篇核验并去重。已有解读可直接查看。

已有正文优先复用。仅在有权获取全文且来源允许时使用已配置的 Sci-Hub 途径。设置 download.strategy 为 legal_only 可禁用该途径。专著、章节和学位论文按资料类型核验。未取得有效正文时，程序逐篇打开日常浏览器。登录和验证由本人完成。遇到验证循环请勿反复刷新。

默认检测 Windows 下载目录，并在支持的浏览器上读取当前配置的下载路径。只核对待接收期间新建或更新的 PDF，不搬动原文件，不读取密码和 Cookie。等待 35 秒未发现匹配文件就继续处理下一篇，服务保持运行时还会接收迟到的文件。网页仅显示预览且没有实际下载时，程序会显示未收到 PDF，不能据此判断学校是否订阅。

在“设置”分别填写题录初筛和全文解读的模型标识、思考等级。可在提交前展开“本批模型与思考等级”覆盖本批设置。全文解读默认最多同时处理 6 篇，可调 1–32。遇到限流自动降速，连续失败时保留进度。请使用本人账号可用的模型。

重启弹窗显示上次中断的任务。等用户选择继续，或暂不继续。已完成、已取消、主动暂停及等待下一轮的任务不自动重启。不确定是否已完成的模型调用须先核对。

## 复查下载失败的论文

多批历史失败项可以单独复查。只选择原任务实际尝试且失败的记录，排除已取消、未确认和未尝试的候选。新任务按题录标识去重，每组最多 10 篇，先检查本机是否已有可核验正文。原任务的轮次、确认和下载结果不随新任务改动。确认范围固定，不自动补检或解读。可在历史复查任务中暂停和继续。

历史复查不改变原任务。浏览器下载逐篇执行，遇到需验证的文献只挂起该篇。

前台补查适用于历史复查的主队列结束后。先在程序根目录执行 `./.venv/Scripts/python.exe -m litreader.history_followup --session 任务编号 --request-id 本次操作编号` 预览。在本人要求复查的范围内加 `--run` 处理预览中的可核验旧文件、可恢复的中断和需复核的公开来源。中断后使用相同操作编号，已完成的组不会重跑。该命令和网页共用下载队列，不启动其他阅读任务。题录按来源保留，字节完全相同的 PDF 只计一次新增。

只复验已存文件时可加 `--local-only`，不联系外部来源。只处理断点和因分段响应冲突而未收全的文件时可加 `--resume-only`。这两个模式互斥，仍需 `--run` 才会执行。

在等待下一轮确认时，点“复查失败项”核对本机文件并重试。也可以跨页勾选失败项后只重试勾选的文献。独立历史复查不会启动下一轮。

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
| POST /api/v1/browser/daily/{browser} | 设置日常浏览器，可用 default、edge、chrome、brave、vivaldi、chromium、opera。 |
| POST /api/v1/reader/expansions/{id}/platforms/select | 提交 expected_revision、access_snapshot、platform_ids、paper_ids、request_id。手选清单使用 manual=true。 |
| GET /api/v1/reader/interrupted | 只读列出等待本人确认的中断任务，不自动提交。 |
| POST /api/v1/reader/interrupted | 用户选择后传 tokens 和布尔值 resume，重复请求不重复恢复。 |
| POST /api/v1/browser/open-regular | 仅在本人点击后传 paper_id 和 browser（edge、chrome 或 default）。程序只打开库内已知 ScienceDirect 论文的正式链接。 |
| POST /api/v1/reader/expansions/{id}/open-publication | 仅在本人点击后，传 expected_revision、paper_id 和 browser（edge、chrome 或 default），用日常浏览器打开已复查失败项的 DOI 题录。 |
| POST /api/v1/reader/expansions/{id}/manual-pdf | 用户选定本机 PDF 后，以 multipart 表单提交 expected_revision、paper_id、file。核对指定题录，不触发自动解读。 |
| GET /api/v1/reader/zotero/search | q 为 URL 编码的关键词，offset 从 0 开始，limit 为 1–100。翻页时沿用查询和 snapshot_id。allow_cached=true 时可在离线状态查看此前导入的题录。 |
| POST /api/v1/reader/zotero/read | JSON 如 {"keys":["ABCD2345"]}，返回选文任务 id。提交前应有用户选文意图。 |
| GET /api/v1/jobs/{id} | 查看 status、逐条 papers 和 message。completed 表示选文导入已结束。 |
| GET /api/v1/reader/batches/{batch_id} | 查看实际解读进度和错误；完成项提供 reading_id。 |
| GET /api/v1/reader/readings/{reading_id}/source-map | 核对证据节点和 PDF 页码，同前缀的 /pdf 可打开原件。 |

只读自检与部署验收无需提交论文。真实解读会向当前用户配置的 Codex 发送所选论文的证据文本。初次验证请使用有权处理的论文。
