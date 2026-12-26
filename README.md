# XvPromptStudio 2.2.1

[Windows 发行包](https://github.com/ahhfzlj/XvPromptStudio/releases/tag/v2.2.1) · [BGE-M3 安装、路由与实测](docs/BGE.md)

Full 内置 BGE-M3 INT8，Lite 支持手动安装。解压后双击 XvPromptStudio.exe。升级前备份 data。模型只在本地进行检索，最终生成使用你选择的服务。

用自己的话写下需求，点「智能优化」。可以复制结果，或在下方直接说「再短一点」「保留验证步骤」。展开学习详情可看模型理解、选用的方法、来源和术语。

## 智能调度与快速单轮

默认由模型按需发现和组合 Skill，工程方法库单独开启。可勾选快速单轮切换成本地文本匹配。[使用示例、预算和限制](docs/本地单轮优化.md)

[本次更新的请求预算、目录去重与故障排查](docs/周报002落地记录.md)

## 第一次打开

1. 双击 XvPromptStudio.exe。运行包里还有 _internal，请和 EXE 放在同一文件夹。
2. 打开「模型设置与备份」。有官方 Codex CLI 时可点「探测本机 CLI」，在官方工具中用自己的 ChatGPT 帐户登录。选中「启用模型接入」并保存。留空模型名时使用官方 CLI 的默认模型。
3. 回到「智能优化」，写一句大白话即可。目标 AI 可留为「通用助手」。点击后会向界面显示的服务提交你的需求、对应方法和必要的续改上下文。
4. 无模型或暂时断网时，点「复制元提示词」，到已有的 AI 工具中使用。知识、收藏、历史、笔记、备份仍可本地操作。

## 切换模型服务

- **官方 Codex CLI**。在 CLI 完成 ChatGPT 登录后，从 Xv 探测路径。模型名称可留空，以 CLI 的默认模型为准。
- **官方 Antigravity CLI**。可探测本机版本、检查 Google 登录用量并获取动态模型列表。生成前显式选择模型。有全局 Hook、MCP 或插件配置时，Xv 会阻止生成。Google 的会话设置无法关闭全局 Hook，Hook 可能在生成前执行命令。模型调用要求使用无这些全局扩展的环境。详见 [Antigravity 官方权限说明](https://antigravity.google/docs/permissions/)和[官方 Hook 文档](https://antigravity.google/docs/hooks/)。
- **DeepSeek 官方 API**。保存 DeepSeek API Key，点「更新模型列表」并选择模型后再次保存。可以选择思考模式和推理强度。用量来自本次响应。费用只有在单价与缓存统计均足够时才估算，可在「可选费用估算」按官网填写。
- **其他服务**。OpenAI 兼容 API、Gemini API、Claude API 和本机回环地址上的 Ollama 仍可使用。

每项服务独立保存设置。优化期间可以看接收状态并取消。界面会注明订阅额度、API 计费或本机模型以及提供方返回的用量。密钥由 Windows DPAPI 加密，备份 JSON 不包含模型设置和密钥。

## 知识库来源与更新

- pstack 原文取自 [Cursor 官方仓库的固定提交](https://github.com/cursor/plugins/tree/ec2ee9f09a3165bd40808da23ae20ac6290fdc15/pstack)，保留作者的 MIT 许可、文件链接与逐条 SHA-256。
- [Poteto 资料网站](https://poteto.fyi/)收录为二手资料索引。站内各页保留标题、原链接和抓取校验值，外部引用的核验状态见审计清单。应用中的中文方法说明与 AI 建议分别标注。
- 在知识库点「导入知识包」。离线导入会显示待核验索引。选择联网核验会从 GitHub 获取对应提交的公开归档，逐文件比对原文和许可证后再更新。已有个人笔记不受影响。

## 本地验证和发布

源码、数据库、WebView2 与 PyInstaller 构建都在本项目。V1 的 entries、notes、settings 和 data/.secrets.bin 可以继续使用。V2 新增 compile_runs 表保存每次优化和修订。

    .\.venv\Scripts\python.exe -B scripts/check_offline.py
    node --check .\web\app.js
    node --test --test-concurrency=1 tests/local_route.test.cjs tests/xv008_dispatch_trace.test.cjs tests/xv008a_trace.test.cjs tests/xv007_skills_flow.test.cjs tests/xv008b_feedback.test.cjs
    & .\build\build_exe.ps1 -CandidateId fix221 -WithModel
    .\.venv\Scripts\python.exe -B .\tests\smoke_exe.py --bundle .\build\.stage\fix221\XvPromptStudio --proof-prefix fix221
    .\.venv\Scripts\python.exe -B scripts/package_release.py fix221 2.2.1

- 使用 Python 3.12。完整版构建需要将[独立模型包](https://github.com/ahhfzlj/XvPromptStudio/releases/download/v2.2.0/BGE-M3-INT8.zip)解压至项目根目录。仅构建 Lite 可省略 `-WithModel` 和最后的双版本打包步骤。双版本打包会拒绝含 data 的候选、校验模型并生成校验清单，输出目录须尚未存在。

- 运行 scripts/sync_knowledge_base.py 可同步已核验版本，输出 build/.proof/kb-audit.json 和知识包。
- 回归和桌面验收仅使用本地数据与模拟服务。桌面验收只允许预览和复制元提示词，核对生成记录为零。
- 默认构建仅更新 build/.stage 里的候选。确认旧窗口关闭后，build/build_exe.ps1 -CandidateId fix221 -Publish 将已验收的新包换到原来路径，校验已复制的数据文件并保留整份旧版备份。JSON 备份适合合并传统库项目；迁移完整修订链和同帐户密钥时请复制整个已关闭的 data 文件夹。
