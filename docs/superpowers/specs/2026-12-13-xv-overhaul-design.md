# XvPromptStudio 务实深度重整设计文档（方案 A）

- 日期：2026-12-13
- 状态：已批准
- 范围：性能热路径加速、安全可控瘦身、历史 Bug 属性测试（Hypothesis）、隐式不变量形式化证明与反例修复（Z3 + 状态机检验）

---

## 1. 意图与背景

用户希望让 **XvPromptStudio** 整体更上一层楼：运行更快、代码库更轻盈干净、历史上修过的每类 bug 都不再复发（全部沉淀为属性测试），并且系统性地挖出代码中的隐式不变量——能形式化证明的给出可复现证明，不能成立的找出真实反例并修复。

结合当前仓库基线（总跟踪代码 14,264 行，其中核心产品代码 7,472 行：Python 4,349 行 + `web/` 3,123 行；测试 4,767 行；历史评测脚本 `scripts/` 2,025 行；另有静态知识库与许可证 7,782 行），我们需要在**零功能回归**的前提下，务实地落地四项工程目标。

---

## 2. 目标、非目标与反目标

### 目标（Goals）
1. **本地热路径显著加速（10×–100× 级）**：消除 `Store`、`SkillsStore`、`Knowledge` 和 `compiler.bridge` 中不必要的重复建连、全表扫描与重复解析，提供可复现前后对比基准脚本，且不破坏数据一致性、并发安全或持久化语义。
2. **可控瘦身（按零风险安全清单执行，毛削减约 1,920–2,160 行 / ~14%–15%，扣除新增测试与基准后净削减约 700–1,350 行 / ~5%–10%，零功能回退）**：直接移除 Git 历史 `f810ebc` 已留档的 7 个一次性历史阶段评测脚本（1,346 行），并收拢后端、前端与 UI 测试夹具中的重复样板，保持代码清晰可读。
3. **历史 Bug 全面属性测试化**：引入仅开发态依赖 `hypothesis`（写入 `requirements-dev.txt`，绝不打入 `XvPromptStudio.exe`），把项目已修复的每类关键 bug 转化为具备自动最小反例收缩能力的属性测试。
4. **隐式不变量清单 + 形式化证明 / 反例挖掘与修复**：梳理全库 14 条核心隐式不变量，引入仅开发态依赖 `z3-solver` 结合有界状态机检验，对可证明不变量给出可运行 SMT/模型检验数学证明，对证伪项给出真实反例、按 TDD 修复并固化为回归/属性测试。

### 非目标（Non-Goals）
- 不尝试把外部 LLM API/CLI 网络耗时或 Windows WebView2 桌面壳冷启动（~1.3–1.4s）强行压到 100 倍（物理与外部运行时不可控）。
- 不删减任何仍在使用的用户功能：保留全部 7 种模型接入（含 Google Gemini API）、Skill 智能发现与 MCP 只读工具链、GitHub Skill 目录与限流 ZIP 回退、视觉参考图与反馈精修、审美偏好、知识库导入核验、V1 兼容接口（`engine.py` / `/api/generate` / `/api/options`）以及全部 4 个目标平台（`通用助手`、`Codex`、`Antigravity`、`Google Flow`）。
- 不把代码压缩成难以阅读的“代码高尔夫”或单行黑盒来硬凑 50% 删除比例。

### 反目标（Anti-Goals，出现即视为失败）
- 任何既有功能回归或既有测试（95 项 Python 单元测试 + 30 项 Edge UI 测试 + `smoke_exe.py` 原生冒烟测试）失败。
- 缓存优化引入脏读、跨事务数据不一致、SQLite 锁死或进程退出未落盘丢失数据。
- 形式化“证明”仅停留在口头文字描述，而没有可执行的验证脚本或反例复现测试。
- 为满足运行时而引入破坏 PyInstaller 单目录打包体积/启动或泄露密钥的新运行期依赖。

---

## 3. 约束

1. **零新增运行期依赖（硬隔离）**：最终打包进 `XvPromptStudio.exe` 的运行时保持纯 Python 标准库 + 现有 `requirements-build.txt`（`pywebview`、`Pillow`、`PyYAML`、`PyInstaller`）。开发期测试/证明依赖（`hypothesis`、`z3-solver`）仅记录于 `requirements-dev.txt`；在 `build/build_exe.ps1` 中通过 PyInstaller `--exclude-module hypothesis --exclude-module z3` 强制隔离，并在打包后校验 `dist/XvPromptStudio/_internal` 不含 `hypothesis`/`z3` 相关目录与二进制。
2. **全量验证门禁**：所有改动完成后，必须重新通过全量 Python 单元测试（含新增属性测试）、`node --check`、全部 Edge 端到端 UI 测试、本地性能前后对比基准、PyInstaller 重新构建、`smoke_exe.py` 原生冒烟测试，并保持 `dist/XvPromptStudio/data` 完整可回滚。
3. **跨平台与 Windows 路径/安全约束**：保持 Windows DPAPI 密钥隔离、本地回环 `127.0.0.1` 绑定、`X-Xv-Token` / `Origin` / `Host` 防护、ZIP 安全限制（8 MB / 128 文件 / 无符号链接 / 无路径穿越）。

---

## 4. 实现方案对比与选择

在头脑风暴阶段对比了三条不同路径：
- **方案 A：务实深度重整（用户已选定）** — 热路径持久连接与失效可控缓存 + 零风险安全清单瘦身（直接移除 7 个历史阶段评测脚本 + 收拢前后端及测试夹具重复，毛减 ~14%–15%）+ Hypothesis 全量历史 Bug 属性测试 + Z3/模型检验隐式不变量证明与反例修复。兼顾真实收益、可读性与零回归。
- **方案 B：纯可靠性与性能加固** — 零删减，仅做不变量审计、属性测试和无侵入热路径加速。风险最低但无法减轻仓库历史包袱。
- **方案 C：激进瘦身重构（40%–50%）** — 正式下线 V1 `engine.py`、合并传输层并大改前端动效与测试夹具。仓库最轻但会放弃 V1 兼容并显著拉高回归面。

用户选择了 **方案 A**。

---

## 5. 四大支柱详细设计

### 支柱一：隐式不变量清单、形式化检验与反例修复

编写独立验证套件 `tests/verify_invariants.py`（兼做可运行证明/反例检验器），系统覆盖以下 14 条隐式不变量，每条均标注形式化规约、验证手段（SMT/有界穷举/状态机模型检验）及预侦察发现的候选反例：

| # | 模块 | 隐式不变量（自然语言 + 形式化性质） | 验证方式 | 预侦察状态 |
|---|------|--------------------------------------|----------|------------|
| I-01 | `compiler.py` / `server.py` | **目标平台完备性与封闭性**：对任意输入 `t`，`normalize_target(t)` 返回值必属于 `TARGETS ∪ {None}`；所有 `LEGACY_TARGETS` 必映射为 `"generic"`；API `/api/providers` 永不含 `gpt`/`gemini`。 | 穷举 + 属性检验 | 预期可证明 |
| I-02 | `scope_guard.py` | **未确认跨设备访问防泄露**：当 `unconfirmed_device_access(orig, inst) == True` 且模型输出包含未经否定词修饰的网络扩张指令（如 `0.0.0.0`、局域网访问、共享数据库）时，`guard_device_prompt` 必判定 `conflicting == True` 且输出不含该网络扩张指令。 | 语法组合穷举 + 反例搜索 | **已发现候选反例**：切句正则未切分冒号 `:`/`：`，`"不要在局域网访问：请直接绑定 0.0.0.0"` 会绕过拦截。需修复并验证！ |
| I-03 | `skills_store.py` | **文件路径安全封闭性**：对任意通过 `path_parts(p)` 的路径，所有片段均非空、非 `.`/`..`、无反斜杠/控制字符/冒号、不以空格或点结尾、不是 Windows 保留设备名（`CON`/`PRN`/`AUX`/`NUL`/`COM1-9`/`LPT1-9`），且规范化拼接后严格位于根目录之下。 | 字符集与模式生成检验 | **已发现候选反例**：未拦截 Windows 保留设备名（如 `references/CON.md`、`NUL`）。需确认是否加固并证明。 |
| I-04 | `skills_store.py` | **ZIP 体积与结构不变量**：`zip_files()` 绝不返回总字节数 `> MAX_PACKAGE`、单文件 `> MAX_FILE`、文件数 `> MAX_FILES`、大小写折叠冲突或符号链接；`catalog=True` 模式下必须存在合法 40 位十六进制 SHA 注释。 | 构造畸形/边界 ZIP 穷举检验 | 预期可证明 |
| I-05 | `skills_store.py` | **高风险 Skill 默闭与同意不变量**：任意 `safety.risk != "low"` 的新增或变更 Skill，在 `confirm()` 后必须满足 `enabled == False`；调用 `enable(..., True, confirmed_risk)` 时，若 `confirmed_risk is not True` 必抛异常。 | 状态机全转移检验 | 预期可证明 |
| I-06 | `agent_tools.py` | **MCP 多重集送达上界不变量**：在任意乱序/并发调用序列下，对任意 `(tool, args_digest)`，`delivered_count ≤ min(read_count, confirmed_completed_count)`；且总调用次数 `≤ 32`、总送达字符数 `≤ 150,000`。 | SMT / 状态机穷举（长度 ≤ 6 交错序列） | 预期可证明；同步检查 `args` 裁剪与摘要一致性 |
| I-07 | `compiler.py` | **声明真实性与类型互斥不变量**：`declarations()` 输出的 `knowledge_ids` 与 `skill_ids` 必须分别包含于实际送达的 `delivered["knowledge_ids"]` 与 `delivered["skill_ids"]`，两者无交集且各自无重复。 | 集合代数 / 穷举检验 | 预期可证明 |
| I-08 | `compiler.py` | **反幻觉 URL 守卫**：`visible(value, original)` 输出中保留的任意 `http(s)://` URL，必须是 `original` 中真实出现过的完整 URL（而非某长 URL 的意外前缀子串，也不应吞入中文右括号或引号）。 | URL 变体生成器 | **已发现候选反例**：`m[0].rstrip(").,") in original` 允许子串匹配且未排除 `）`/`"`/`'`。需修复并验证！ |
| I-09 | `provider_http.py` | **DeepSeek 费用估算非负与守恒不变量**：若 `estimate(config, usage)` 返回非 `None`，必满足 `cache_hit + cache_miss == input_tokens`、`cache_miss ≥ 0`、`amount ≥ 0` 且为有限浮点数（非 `NaN`/`Inf`）。 | SMT（Z3 实数/整数算术）或数值边界穷举 | 检查价格字段 `NaN`/`Inf`/负值边界 |
| I-10 | `db.py` | **备份导出-导入幂等与保真不变量**：`import_backup(backup())` 对同一数据库必须幂等（增量 0，不重复插入、不损坏既有条目），导入失败必须整事务回滚（原子性），且导出/导入不泄露密钥或丢失核心草稿字段（如 `optimization`）。 | 事务状态机 + 往返属性测试 | **已发现候选反例**：`clean_draft()` 在 `import_backup()` 时会静默丢弃 `draft["optimization"]`。需修复并证明往返保真！ |
| I-11 | `retriever.py` | **知识路由界限与防未核验泄露不变量**：`retrieve()` 返回候选数 `≤ limit`（`light=8, standard=10, deep=12`）、所有返回条目均 `routable == True` 且永不含 `imported_unverified`、同一 `canonical_id` 至多出现一次。 | 全库+随机输入检验 | 同步检查单汉字查询（`terms("画") == []`）是否造成 `search()` 漏召回 |
| I-12 | `optimizer_context.py` | **Flow 参考配置校验与原子写回不变量**：`FlowReference.validate()` 通过的数据，其 `default_*` 必在对应列表中且存在 `verified_source`；`update()` 在父目录尚未创建时也能原子落盘，不留临时文件。 | 组合输入 + 异常注入 | **已发现候选反例**：`self.override.parent.mkdir(exist_ok=True)` 缺少 `parents=True`，深层目录不存在时会抛 `FileNotFoundError`。需修复！ |
| I-13 | `github_catalog.py` | **GitHub 只读目录缓存与回退一致性**：REST 核心额度用尽时仅允许走 `codeload.github.com` 官方 ZIP 且必须验证 40 位 Commit SHA；`choices()` 缓存的 `HEAD` ZIP 快照应能被后续 `fetch(repo, None, path)` 或 `fetch(repo, "HEAD", path)` 命中而不重复下载。 | 状态机检验 | **已发现候选反例**：`choices()` 缓存键为 `(repo, "HEAD")`，当 `fetch()` 传入 `ref=None` 时缓存未命中导致重复下载。需修复！ |
| I-14 | `server.py` | **请求取消与持久化互斥不变量**：一旦某次优化的 `cancel` 事件在落盘前触发，绝不会向 `compile_runs` 或 `entries` 写入记录，且 `ai_lock` 与 `operations[op]` 必在 `finally` 中释放清理。 | 并发时序交错测试 | 预期可证明 |

**开发期验证工具栈（已确认）**：
- 新增 `requirements-dev.txt`，仅在开发态 `.venv` 中安装 `hypothesis` 与 `z3-solver`。
- `tests/verify_invariants.py` 使用 **Z3 SMT 求解器** 对算术、集合与状态机约束型不变量（如 I-06 MCP 乱序送达多重集上界、I-07 ID 声明真实性与互斥、I-09 DeepSeek 费用估算非负与守恒、I-11 知识路由界限）给出无界符号化证明；对其余语法/路径/IO/并发不变量结合 Hypothesis 策略与确定性边界检验给出证明或最小反例。
- 构建脚本 `build/build_exe.ps1` 显式排除 `hypothesis` 与 `z3`，确保正式版 EXE 零运行期增量与零体积膨胀。

---

### 支柱二：历史 Bug 属性测试套件（`tests/test_properties.py`）

将项目历史修复过的全部核心 Bug 固化为属性测试（每个属性跑 ≥ 100–300 组确定性种子生成用例，失败时输出最小复现样本）：
1. **旧目标平台兼容**（`gpt` / `gemini` 回退至 `generic`，任意非法目标被拒；模型接口 `gemini` 保持可用）。
2. **GitHub 目录、URL 解析、限流回退与防覆盖**（任意合法/非法仓库名、斜杠分支、`/blob/.../SKILL.md`、403/429 限流头、截断树、畸形 ZIP SHA 注释）。
3. **退休内置 Skill 不阻塞同名用户 Skill 导入**（含历史开关残留场景）。
4. **范围守卫 `scope_guard`**（含标点/冒号/否定词组合下的网络扩张拦截与合法明确授权放行）。
5. **Skill Frontmatter YAML 安全与 ZIP 防护**（禁锚点/别名、禁重复键、禁路径穿越/大小写重复/符号链接/解压炸弹/超限体积）。
6. **Agent/MCP 工具边界与声明核对**（ID 混淆拦截、未送达 ID 拦截、乱序确认计数上界、32 次/150 KB 硬上限）。
7. **视觉反馈与画幅冲突检测**（`ratio_conflicts` 在单画幅/多画幅/必选 vs 可选语境下的判定不变性）。
8. **备份导入原子性、幂等性与 V1/V2 数据迁移**（坏记录整事务回滚、合法往返保真、DPAPI 密钥永不出现在备份 JSON）。
9. **配置变更使旧确认令牌失效**（`config_version` 对任意配置字段扰动敏感）。

---

### 支柱三：本地热路径 10×–100× 加速

新增基准脚本 `scripts/bench_hotpaths.py`（前后同条件跑，记录中位数与 P95）：

1. **`db.py` (`Store`)**：
   - 使用线程安全的持久 SQLite 连接（`RLock` + `PRAGMA journal_mode=WAL` + `PRAGMA synchronous=NORMAL` + `PRAGMA temp_store=MEMORY`），提供显式 `close()` 并在 `XvServer.server_close()` 中关闭（避免 Windows 文件句柄锁）。
   - 为 `Store.list()` 增设轻量读缓存（按 `(kind, query, offset)` 缓存，任何写操作 `save` / `save_compile` / `delete` / `import_backup` 递增版本号立刻失效）+ 对无查询词请求直接在 SQL 使用 `LIMIT 101 OFFSET ?`（不再把全表扫描到 Python）。
   - 为 `settings_profiles()` / `notes()` 增加版本号失效缓存。
2. **`skills_store.py` (`SkillsStore`)**：
   - 持久 SQLite 连接（WAL + `foreign_keys=ON`）+ `self.lock` 保护 `list()` 与写入。
   - 缓存 `list()` 结果（写入 `confirm`/`enable`/`delete` 时清空缓存，返回深/浅拷贝防调用方污染）与内置 Skill 文件内容（按 mtime 缓存或只读缓存），彻底消除每次 `preview` / `bridge` / `Resources()` 重复打开 SQLite 与解析 JSON。
3. **`retriever.py` (`Knowledge`)**：
   - 预计算每张卡片的 `page()` 搜索小写索引串（`refresh()` 时一次性构建，不再每次 `page()` 对所有卡片拼接 5 个字段并 `.casefold()`）。
   - 缓存 `retrieve()` / `search()` / `guide()`（绑定 `self._version`，`refresh()` 时失效），重复或相似请求从 ~0.14 ms 降至微秒级（~100× 加速）；同时优化 `refresh()` 中的分词批处理以降低冷启动建索引耗时。
4. **`optimizer_context.py` (`FlowReference`)**：
   - 按文件路径 + `(mtime_ns, size)` 缓存 `read()`，避免每次请求重复读盘与 JSON 校验。

**一致性硬约束**：所有缓存必须绑定单调递增的版本号或文件 `(mtime_ns, size)`，任何写路径在同一锁内原子失效缓存；所有并发/多实例测试（含 `test_xv.py` 的重新打开 DB 测试）必须 100% 通过。

---

### 支柱四：安全可控代码库瘦身（已确认清单，零功能回退）

按已确认的「零风险安全清单」分三层瘦身：

1. **直接删除 7 个一次性历史阶段评测脚本（实测削减 1,346 行）**：
   - 删除 `scripts/` 中 7 个历史阶段验收脚本：`eval_xv007.py`（171 行）、`eval_xv008a.py`（388 行）、`eval_xv008b.py`（207 行）、`eval_xv008_dispatch.py`（262 行）、`eval_xv009.py`（108 行）、`report_xv009.py`（138 行）、`prepare_scope_review.py`（72 行）。这些文件已在 Git 提交 `f810ebc` 中永久留档，不参与应用运行或常规单测。
   - 保留仍在 `README.md` 提及且有持续维护价值的 `sync_knowledge_base.py`、`fetch_poteto_sources.py`、`eval_compiler.py`、`curriculum.json`（并新增 `bench_hotpaths.py`）。
2. **后端与 UI 测试夹具重复收拢（预计削减 ~430–570 行）**：
   - 统一 SQLite 持久连接与 WAL 生命周期管理辅助函数（`Store`、`SkillsStore`、`PreferencesStore` 共用），并抽取 `provider_http.py` 与 `agent_http.py` 中重复的各厂商 Usage 字段映射与解析逻辑（预计削减 ~80–120 行）。
   - 抽取 `tests/` 中 9 个 `.test.cjs` 文件各自复制的 Edge CDP 启动/连接/等待样板到共用辅助模块 `tests/edge_harness.cjs`（预计削减 ~350–450 行重复代码，且大幅提升 UI 测试可维护性）。
3. **前端重复样板整理（预计削减 ~150–250 行）**：
   - 在 `web/app.js` 中抽取重复的弹窗确认表单、列表渲染与目标/设置同步辅助函数，不改变任何 DOM ID、ARIA 属性、CSS 样式或动效时序（保证 `xv005`/`xv006`/`xv007` 全部动效与布局断言原样通过）。

**合计削减预期**：毛削减约 **1,920–2,160 行（约 13.5%–15.1%）**；扣除新增的 `tests/verify_invariants.py`、`tests/test_properties.py`、`scripts/bench_hotpaths.py` 后，仓库净削减约 **700–1,350 行（约 5%–10%）**，核心运行代码保持高可读性、零黑盒压缩、零功能回退。

---

## 6. 决定分工

- **已由用户确定**：
  1. 采用方案 A（务实深度重整，零功能回退）。
  2. 按零风险安全清单瘦身并直接删除 7 个历史阶段评测脚本（毛减 ~14%–15%），保留 V1 兼容链路（`engine.py`、`/api/generate`、`/api/options`）。
  3. 仅在开发态安装 `hypothesis` + `z3-solver`（写入 `requirements-dev.txt`），PyInstaller 打包强制排除、绝不进入 `XvPromptStudio.exe`。
- **我作出的次要技术决定（供审阅核对）**：
  1. 保留 `scripts/` 中的 `sync_knowledge_base.py`、`fetch_poteto_sources.py`、`eval_compiler.py`、`curriculum.json`（因其在 `README.md` 中作为知识库同步与合成评测入口仍有维护价值）。
  2. 将 6 条预侦察已发现的候选反例（`scope_guard` 冒号切句绕过、`skills_store` Windows 保留设备名、`compiler.visible` URL 子串与中文括号匹配、`db.clean_draft` 备份往返丢失 `optimization`、`FlowReference.update` 缺 `parents=True`、`github_catalog` `None`/`HEAD` 缓存键不一致）全部纳入 TDD 修复范围并转为永久属性测试。
  3. 热路径加速采用「线程安全持久 SQLite 连接（WAL）+ 单调版本号/mtime 失效缓存」，所有连接在 `XvServer.server_close()` 显式关闭以防 Windows 文件锁。
- **留给实现阶段决定的细节**：具体缓存数据结构与容量上限、`edge_harness.cjs` 内部 API 签名、Z3 建模辅助函数拆分与 Hypothesis profile 设置。

---

## 7. 验收标准

1. `scripts/bench_hotpaths.py` 输出优化前后实测对比：`Store.list`、`SkillsStore.list`、`Knowledge.retrieve`/`page`、`compiler.bridge` 在典型热路径下达到显著数量级提升（缓存命中路径 ≥ 50×–100×，冷路径明显下降）。
2. `tests/verify_invariants.py` 对全部 14 条隐式不变量给出可复现的验证报告（已证明项为 PASS，原反例项在修复前可复现失败、修复后证明通过）。
3. `tests/test_properties.py` 覆盖全部历史 bug 类别并通过。
4. 全量既有测试（Python 单元测试 + 全部 Edge UI `.test.cjs` + `node --check` + `smoke_exe.py`）0 失败、0 回归。
5. 打包后核验 `dist/XvPromptStudio/_internal` 中不含 `hypothesis`、`z3` 等任何开发依赖，重新发布 `dist/XvPromptStudio`（保留可回滚备份及原有 `data/`），同步更新文档并按需提交/推送。
