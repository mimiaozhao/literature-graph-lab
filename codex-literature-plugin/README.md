# 本地文献库插件 1.1.2

这是文献书房 Windows 发行包中的 Codex 插件。请先在发行包根目录运行 `deploy.ps1`。安装器会把插件绑定到同一目录下的 Python 虚拟环境和文献库，并用 Codex 实际检查工具列表。无需单独下载插件、编辑路径或提供密钥。

- 插件源名为 `wenxianku-local`，插件名为 `local-literature`。请保留安装目录中的 `.state/codex-marketplace`。这里的配置只在本机生成。
- 只检查插件可运行 `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\codex-literature-plugin\install.ps1 -CheckOnly`。去掉 `-CheckOnly` 可在已部署的文献库里安装或更新插件。退出码 0 表示本机库及 9 个工具均已验证，2 表示仍需处理提示。
- 先在文献书房中为选定论文生成解读。重新打开 Codex 对话，可说“请从本地文献库检索相关知识卡，在原文中核对证据，列出页码。”空库的卡片数为 0。语义索引不可用时保留关键词检索。
- 普通查询直接读取本机已发布的阅读包。深度追查需要本机文献库服务和用户自己的 Codex 登录。只在用户明确要求时提交这类任务。
- 如发现其他目录已经注册了同名插件源，请先核对要使用的文献库。卸载插件可用 `codex plugin remove local-literature@wenxianku-local`，本地文献不受影响。

| 工具 | 用途 |
|---|---|
| `library_status` | 检查文献库和知识卡覆盖 |
| `search_knowledge` | 检索知识卡和出处 |
| `read_knowledge_card` | 核对结论、原文证据和页码 |
| `read_paper_overview` | 查看已有分层解读 |
| `read_fulltext` | 按页或关键词读取单篇原文 |
| `get_citation` | 获取引用信息和 BibTeX |
| `start_evidence_trace` | 启动指定问题的深度追查 |
| `read_evidence_trace` | 查看进度、证据和结论 |
| `control_evidence_trace` | 按要求暂停、继续或取消追查 |
