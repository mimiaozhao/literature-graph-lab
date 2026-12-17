# 文献书房 v0.3.0 · Windows Agent 部署指南

本项目在同学自己的 Windows 10/11 x64 账户下运行。从 Release ZIP 解压到长期保留、当前用户可写的目录，或克隆仓库。所有命令均可从任意工作目录调用。以下 PowerShell 示例中，先把 $root 设为解压目录的绝对路径。

## 安装、启动与自检

```powershell
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'deploy.ps1')
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'deploy.ps1') -Check
```

使用 Python 3.12 x64。若未安装，可用 Windows 包管理器安装 Python.Python.3.12 后重新打开终端。也可传入 `-Python '完整的 python.exe 路径'`。首次安装需要访问 Python 软件包源。默认使用浏览器阅读器和本机全文关键词索引；需要独立桌面窗口或离线翻译时，再运行 setup-reader.ps1。

安装会创建项目专属 .venv 和配置，并启动仅监听本机的服务。再次部署复用原目录。只读自检的标准输出为 JSON，url 是实际访问地址。退出码 0 表示三个探测均已通过，1 表示安装或服务需要修复，2 表示服务已启动，Zotero 或 Codex 需要操作。Zotero 在“设置 → 高级”启用本地 API 并保持运行；Codex CLI 用本人的账号运行 `codex login`。模型调用需要账号可以使用配置的解读模型。自检仅检查登录，具体模型可用性在首次解读时验证。修复后一律再运行 -Check。访问地址以自检结果为准。以后可运行根目录的 `start-library.ps1` 打开浏览器。

根目录中 .state、downloads、readings、reader 和 config.local.json 属于当前用户。升级前停止本项目服务并备份这些目录、配置及其他用户工作成果，覆盖发行文件后重跑部署。不要把运行后的目录提交给其他同学。

## 查找和解读

在“文献库 → 从本机 Zotero 查找”输入标题、作者或 DOI，可跨页勾选。点击“解读所选论文”才会复制相应的本机 PDF 并调用当前同学的 Codex。已有解读可直接打开，解读中的论文可查看进度。需要选择正文时进入“管理正文”，核对附件再提交。

每次可选 1–100 篇。若 Zotero 暂时无法连接，页面可查阅此前已导入的题录。重新连接后即可继续选文。

Agent 也可使用同一台电脑的 HTTP API。以下路径以自检返回地址的源站为基准。

| 方法与路径 | 用法 |
|---|---|
| GET /api/v1/reader/zotero/search | q 为 URL 编码的关键词，offset 从 0 开始，limit 为 1–100。返回 papers、total、offset、snapshot_id 和 source。翻页时沿用原查询及 snapshot_id。传 allow_cached=true 可在断连时查找已导入的题录，source 为 imported_only 时仅供查阅。 |
| POST /api/v1/reader/zotero/read | JSON 如 {"keys":["ABCD2345"]}，返回选文任务 id。提交前应有用户选文意图。 |
| GET /api/v1/jobs/{id} | 查看 status、逐条 papers 和 message。completed 表示选文导入已结束。 |
| GET /api/v1/reader/batches/{batch_id} | 查看实际解读进度和错误；完成项提供 reading_id。 |
| GET /api/v1/reader/readings/{reading_id}/source-map | 核对证据节点和 PDF 页码，同前缀的 /pdf 可打开原件。 |

只读自检与部署验收无需提交论文。真实解读会向当前用户配置的 Codex 发送所选论文的证据文本。初次验证请使用有权处理的论文。
