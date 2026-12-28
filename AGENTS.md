# 文献书房 v0.5.0 · Windows Agent 部署指南

将 ZIP 完整解压到 Windows 10/11 x64 当前用户可写、长期保留的目录。双击 `start-library.cmd` 即可安装并打开文献库。让 Agent 部署时，先把下方的 `$root` 设为包含 `deploy.ps1` 的目录绝对路径。

## 安装、启动与自检

```powershell
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'deploy.ps1')
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'deploy.ps1') -Check
```

安装程序会检测 Python 3.12 x64，包括系统 Python 和当前用户已有的 Codex 运行环境。若未找到，可安装 Python.Python.3.12 后重新打开终端，或传入 `-Python '完整的 python.exe 路径'`。首次安装需要访问 Python 软件包源。默认使用浏览器阅读器和本机全文关键词索引。独立窗口和离线翻译可通过 `setup-reader.ps1` 选装。

安装会创建专属虚拟环境和本机配置。再次部署请复用原目录。只读自检输出 JSON，请打开其中的 `url` 并将地址交给用户。退出码 0 表示文献库、Zotero 和 Codex 登录检查通过，1 表示安装或服务需要修复，2 表示文献库已经可用，Zotero 或 Codex 仍需配置。可选的浏览器连接条件见 `browser` 字段。处理后重新运行 `-Check`。

- 使用本机 Zotero 时，打开桌面程序，在“设置 → 高级”中允许本机应用通过本地 API 访问文献库。保持 Zotero 运行。
- 生成检索策略和解读需要 Codex CLI。请使用本人的账号登录，在“设置”中点击“登录 Codex”或运行 `codex login`。自检检查登录状态，首次生成时才会验证账号的模型访问权限。
- 使用校园订阅时，请在“文献扩充”里选择本机浏览器并手动连接。支持检测 Edge、Chrome、Brave、Vivaldi、Chromium 和 Opera。连接需要 Node.js，推荐 22 或更新版本。专用窗口与日常浏览器分别保存登录状态。普通网页阅读、Zotero 导入和公开来源检索可独立使用。
- 在“设置 → 学校与机构登录”中可选填学校名称与图书馆提供的 Shibboleth entityID。部分出版平台支持用该标识直达机构登录页。校园网或手动选择学校时可留空。由使用者本人在登录页完成认证。

升级时先等进行中的任务结束，运行 `stop.ps1`。备份旧安装目录，解压新版覆盖其中的发行文件，再执行部署。保留原目录中的 `.state`、`downloads`、`readings`、`reader`、`config.local.json` 和其他用户数据。仅转发干净的发行 ZIP。

## 查找和解读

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
| POST /api/v1/reader/expansions/{id}/catalog-downloads | 用户选定后提交 expected_revision、paper_ids 和 request_id，仅接受标记为 catalog_download_available 的候选。 |
| GET /api/v1/reader/zotero/search | q 为 URL 编码的关键词，offset 从 0 开始，limit 为 1–100。翻页时沿用查询和 snapshot_id。allow_cached=true 时可在离线状态查看此前导入的题录。 |
| POST /api/v1/reader/zotero/read | JSON 如 {"keys":["ABCD2345"]}，返回选文任务 id。提交前应有用户选文意图。 |
| GET /api/v1/jobs/{id} | 查看 status、逐条 papers 和 message。completed 表示选文导入已结束。 |
| GET /api/v1/reader/batches/{batch_id} | 查看实际解读进度和错误；完成项提供 reading_id。 |
| GET /api/v1/reader/readings/{reading_id}/source-map | 核对证据节点和 PDF 页码，同前缀的 /pdf 可打开原件。 |

只读自检与部署验收无需提交论文。真实解读会向当前用户配置的 Codex 发送所选论文的证据文本。初次验证请使用有权处理的论文。
