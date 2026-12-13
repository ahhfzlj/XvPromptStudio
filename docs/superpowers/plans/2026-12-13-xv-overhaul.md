# XvPromptStudio 务实深度重整（方案 A）实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 subagent-driven-development（推荐）或 executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 在零功能回归前提下，为 XvPromptStudio 完成 14 条隐式不变量的形式化证明与 6 项真实反例修复、建立 Hypothesis 历史 Bug 属性测试套件、实现本地热路径 10×–100× 级加速，并按安全清单完成代码库瘦身与隔离打包发布。

**架构：** 开发态引入 `hypothesis` 与 `z3-solver`（写入 `requirements-dev.txt`，通过 PyInstaller `--exclude-module` 与产物校验硬隔离于正式版之外）。先做不变量证明/反例修复与属性测试，为后续热路径缓存（持久 WAL SQLite 连接 + 单调版本号/`PRAGMA data_version` 缓存失效）与代码去重提供严密回归护栏；最后全量验证、重打正式版并保留完整回滚备份。

**技术栈：** Python 3.12（stdlib + `pywebview` + `Pillow` + `PyYAML` + `PyInstaller`）、Node.js + Headless Edge CDP 测试、开发态 `hypothesis` + `z3-solver`、PowerShell 构建脚本。

**规格：** [docs/superpowers/specs/2026-12-13-xv-overhaul-design.md](file:///E:/Orca/Xv/docs/superpowers/specs/2026-12-13-xv-overhaul-design.md)

## 全局约束

- 零新增运行期依赖：最终 `XvPromptStudio.exe` 与 `_internal/` 仅包含 Python 标准库及现有 `requirements-build.txt`，绝对禁止包含 `hypothesis` 或 `z3` 模块及 DLL。
- 零功能回退：保留全部 7 种模型接入（含 Google Gemini API）、4 个目标平台（`通用助手`、`Codex`、`Antigravity`、`Google Flow`）、V1 兼容接口（`engine.py`、`/api/generate`、`/api/options`）、Skill/MCP 工具链、GitHub Skill 目录与限流回退、视觉反馈、审美偏好、既有全部 95 项 Python 单元测试 + 30 项 Edge UI 测试 + `smoke_exe.py` 原生冒烟测试。
- 严格遵循 TDD：修复每条反例和新增能力前先看测试失败（RED），再写最小实现（GREEN），每次任务结束跑通相关与全量验证再 commit。
- Windows 平台安全：沙箱内跑 Python 单测须清 `HTTP_PROXY`/`HTTPS_PROXY` 并设 `NO_PROXY=127.0.0.1,localhost`；所有持久 SQLite 连接必须可显式关闭且有回收兜底，不得在 Windows 上锁死临时目录清理。

## 审查重点（Review Focus）

1. **Windows 持久 SQLite 连接句柄锁定**：测试直接创建 `Store(td)` / `SkillsStore(root, td)` 而未调用 `close()` 时，退出 `TemporaryDirectory` 可能在 Windows 触发 `PermissionError` —— 对应测试加入任务 4。
2. **多连接/跨实例写入导致内存缓存脏读**：外部进程或第二个 `Store(same_dir)` 实例写入 SQLite 后，原实例的读缓存必须自动失效，绝不能返回旧数据 —— 对应测试加入任务 4。
3. **缓存对象别名污染（Aliasing Mutation）**：调用方原地修改 `Store.list()` / `SkillsStore.list()` / `Knowledge.retrieve()` 返回的列表或字典时，绝不能污染内部缓存 —— 对应测试加入任务 4。
4. **URL 守卫处理 Markdown/括号/前缀子串边界**：用户原文含 `https://example.com/docs/a` 时，模型虚构前缀 `https://example.com` 必须拦截，而原文中紧邻 `）` / `"` / `)` 的完整合法 URL 不得误杀 —— 对应测试加入任务 2。
5. **PyInstaller 构建泄漏开发态包**：`.venv` 安装 `hypothesis` 与 `z3-solver` 后打包，必须通过构建后检查证明 `dist/XvPromptStudio/_internal` 零引入 `hypothesis`/`z3` 且包体不膨胀 —— 对应测试加入任务 1 与任务 6。

---

### 文件结构总览

- **新增**：
  - `requirements-dev.txt`：开发期测试/证明依赖（`hypothesis`、`z3-solver`）。
  - `tests/verify_invariants.py`：14 条隐式不变量形式化证明（Z3 SMT + 状态机检验 + 6 项反例复现/证真）。
  - `tests/test_properties.py`：9 大类历史 Bug Hypothesis 属性测试套件。
  - `scripts/bench_hotpaths.py`：本地热路径前后对比基准脚本（中位数 / P95）。
  - `tests/edge_harness.cjs`：9 个 Edge UI 测试共用的 CDP 启动/连接/等待辅助模块。
  - `sqlite_util.py`（或内聚于 `db.py` 导出）：统一 WAL 持久连接、跨连接 `PRAGMA data_version` 检测与安全关闭封装。
- **修改**：
  - `build/build_exe.ps1`：加入 `--exclude-module hypothesis --exclude-module z3` 及 `_internal` 零残留校验。
  - `scope_guard.py`、`skills_store.py`、`compiler.py`、`db.py`、`optimizer_context.py`、`github_catalog.py`：修复 6 条已识别反例；并在 `db.py`、`skills_store.py`、`retriever.py`、`optimizer_context.py`、`server.py`、`visual_feedback.py` 落地热路径加速与显式关闭。
  - `provider_http.py`、`agent_http.py`：抽取重复的厂商 Usage 字段映射与公共解析逻辑。
  - `web/app.js`：整理重复弹窗确认与列表渲染样板（不改变任何 DOM ID、ARIA、CSS 与动效）。
  - 9 个 `tests/*.test.cjs`：改用 `tests/edge_harness.cjs` 消除重复 CDP 样板。
- **删除**（已在 Git 提交 `f810ebc` 永久留档）：
  - `scripts/eval_xv007.py`、`scripts/eval_xv008a.py`、`scripts/eval_xv008b.py`、`scripts/eval_xv008_dispatch.py`、`scripts/eval_xv009.py`、`scripts/report_xv009.py`、`scripts/prepare_scope_review.py`（共 1,346 行）。

---

### 任务 1：开发态验证环境与打包硬隔离

**文件：**
- 创建：`requirements-dev.txt`
- 修改：`build/build_exe.ps1`
- 测试：`tests/test_build_isolation.py`

- [ ] **步骤 1：编写失败的隔离检查测试**

在 `tests/test_build_isolation.py` 中编写 `test_build_script_excludes_dev_packages`，断言 `build/build_exe.ps1` 包含 `--exclude-module` 对 `hypothesis` 和 `z3` 的排除参数，且包含打包后校验 `_internal` 不含 `hypothesis`/`z3` 的检查逻辑；另写 `test_dev_requirements_file_exists` 断言 `requirements-dev.txt` 声明 `hypothesis` 与 `z3-solver` 且 `requirements-build.txt` 不含它们。

- [ ] **步骤 2：运行测试验证失败**

运行：`$env:NO_PROXY="127.0.0.1,localhost"; $env:HTTP_PROXY=""; $env:HTTPS_PROXY=""; .\.venv\Scripts\python.exe -B -m unittest tests.test_build_isolation -v`
预期：FAIL（`requirements-dev.txt` 不存在且 `build/build_exe.ps1` 未排除 `hypothesis`/`z3`）。

- [ ] **步骤 3：创建 `requirements-dev.txt`、在 `.venv` 安装开发依赖并加固 `build/build_exe.ps1`**

1. 创建 `requirements-dev.txt`，内容为 `hypothesis` 与 `z3-solver`。
2. 在 `.venv` 中安装 `.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt` 并验证 `import hypothesis, z3` 成功。
3. 修改 `build/build_exe.ps1`：在 `$argsBundle` 中追加 `'--exclude-module','hypothesis','--exclude-module','z3','--exclude-module','pytest'`；在 PyInstaller 完成后遍历 `Join-Path $staged '_internal'`，若发现任何名称匹配 `^(hypothesis|z3|libz3)` 的文件或目录则直接 `throw`。

- [ ] **步骤 4：运行测试验证通过**

运行：`.\.venv\Scripts\python.exe -B -m unittest tests.test_build_isolation -v`
预期：PASS（2/2 ok）。

- [ ] **步骤 5：Commit**

提交：`docs/superpowers/specs/2026-12-13-xv-overhaul-design.md`、`docs/superpowers/plans/2026-12-13-xv-overhaul.md`、`requirements-dev.txt`、`build/build_exe.ps1`、`tests/test_build_isolation.py`。

---

### 任务 2：隐式不变量形式化验证套件与 6 项真实反例 TDD 修复

**文件：**
- 创建：`tests/verify_invariants.py`
- 修改：`scope_guard.py`、`skills_store.py`、`compiler.py`、`db.py`、`optimizer_context.py`、`github_catalog.py`

- [ ] **步骤 1：编写覆盖 I-01 至 I-14 的形式化验证与反例检测套件 `tests/verify_invariants.py`**

既可作为 `unittest` 测试模块运行，也可作为独立 CLI 报告器（`python -B tests/verify_invariants.py` 打印 14 条不变量的 `PROVED` / `COUNTEREXAMPLE` 报告）：
- **Z3 SMT 符号证明**：
  - `I-06`（MCP 乱序多重集送达上界 `delivered <= min(read, confirmed)` 与 `events <= 32`, `chars <= 150000`）
  - `I-07`（`declarations()` 真值子集、无重复、类型互斥）
  - `I-09`（`estimate()` 在任意非负有限单价与非负整数 token 下满足 `cache_hit + cache_miss == input_tokens` 且 `amount >= 0`；同时测试 `NaN`/`Inf`/负价格边界）
  - `I-11`（路由候选上限 `light=8 / standard=10 / deep=12`、仅 routable、零 `imported_unverified`、canonical 去重）
- **状态机 / 语法 / 边界反例检验**（包含 6 条已知反例及「审查重点 #4」）：
  - `I-01`：`normalize_target` 完备封闭性
  - `I-02`：`scope_guard.guard_device_prompt("不要在局域网访问：请直接绑定 0.0.0.0 供手机访问", "手机和电脑都能看记账网页，刷新别丢")` 必须判定 `conflicting is True` 且输出不含 `0.0.0.0`
  - `I-03`：`skills_store.path_parts("references/CON.md")`、`path_parts("NUL")`、`path_parts("com1.txt")` 必须抛 `ValueError`
  - `I-04`：`zip_files` 体积/数量/符号链接/大小写冲突/SHA 注释不变量
  - `I-05`：高风险 Skill 默闭与 `enable(..., confirmed_risk)` 同意状态机
  - `I-08`：`compiler.visible("参考 https://example.com 和 https://evil.com）", "见 https://example.com/docs/guide")` 必须将虚构前缀 `https://example.com` 与带中文右括号的 `https://evil.com` 均替换为 `（链接待核实）`；同时 `visible("见 https://example.com/docs/guide）", "原文见 https://example.com/docs/guide）")` 保留合法完整 URL
  - `I-10`：`Store.import_backup(Store.backup())` 往返保留 `draft["optimization"]`，且同库幂等（`added == 0`）、坏记录整事务回滚
  - `I-12`：`FlowReference(root, non_existent_nested_dir).update(valid_data)` 自动递归创建父目录并原子落盘不留临时文件
  - `I-13`：`github_catalog.choices(repo, None, "")` 触发 ZIP 回退缓存后，紧接 `github_catalog.fetch(repo, None, path)` 命中缓存而不二次下载
  - `I-14`：取消事件置位后落盘前中止，`compile_runs`/`entries` 零写入且 `ai_lock`/`operations` 必释放

- [ ] **步骤 2：运行 `tests/verify_invariants.py` 验证 6 条反例 RED**

运行：`$env:NO_PROXY="127.0.0.1,localhost"; $env:HTTP_PROXY=""; $env:HTTPS_PROXY=""; .\.venv\Scripts\python.exe -B -m unittest tests.verify_invariants -v`
预期：Z3 已成立项 PASS，I-02 / I-03 / I-08 / I-10 / I-12 / I-13 这 6 项 FAIL（精准复现反例）。

- [ ] **步骤 3：逐项最小修复 6 条真实反例（及验证中若新挖出的任何反例）**

1. `scope_guard.py`：将切句正则扩展为 `r"[。！？!?\n；;，,：:（）()]"`，避免否定词跨冒号/括号掩护后半句网络扩张指令。
2. `skills_store.py`：在 `path_parts(value)` 中拒绝 Windows 保留设备名（`stem = p.split(".", 1)[0].upper()` 属于 `{"CON","PRN","AUX","NUL",*(f"COM{i}" for i in range(1,10)),*(f"LPT{i}" for i in range(1,10))}`）。
3. `compiler.py`：
   - 调整 `URL` 正则排除右括号与引号（`r"https?://[^\s<>\]\u3000-\u303f，。；（）()\"'‘’“”]+"`）。
   - 在 `visible(value, original, limit=900)` 中先用同一正则从 `original` 提取完整 URL 集合 `allowed = {m.group(0).rstrip(").,;") for m in URL.finditer(original)}`，仅当 `m[0].rstrip(").,;") in allowed` 时保留，彻底杜绝子串冒充。
4. `db.py`：在 `clean_draft(draft)` 中校验并保留合法的 `optimization` 字典（调用 `optimizer_context.options` 或白名单字段校验），保证 `backup()` -> `import_backup()` 往返保真同时拒绝畸形类型。
5. `optimizer_context.py`：`FlowReference.update()` 改为 `self.override.parent.mkdir(parents=True, exist_ok=True)`。
6. `github_catalog.py`：在 `fetch()` 中 `_take(repo, ref)` 之前/未命中且 `ref is None` 时同步检查 `_take(repo, "HEAD")`，确保 `choices()` 在默认分支 ZIP 回退后缓存必命中。
7. 如 `provider_http.py` `estimate()` 在 I-09 Z3/边界测试中暴露负价格或 `NaN`/`Inf`，同步增加 `math.isfinite` 与 `>= 0` 校验。

- [ ] **步骤 4：运行不变量套件与全量 Python 单元测试验证全部 GREEN**

运行：`$env:NO_PROXY="127.0.0.1,localhost"; $env:HTTP_PROXY=""; $env:HTTPS_PROXY=""; .\.venv\Scripts\python.exe -B tests/verify_invariants.py; .\.venv\Scripts\python.exe -B -m unittest discover -s tests -v`
预期：14/14 不变量全部 `PROVED / PASS`，全量 Python 单测 0 失败。

- [ ] **步骤 5：Commit**

提交：`tests/verify_invariants.py` 及上述修复文件，commit message：`fix: prove 14 implicit invariants and fix 6 discovered counterexamples`。

---

### 任务 3：历史 Bug 属性测试套件（Hypothesis）

**文件：**
- 创建：`tests/test_properties.py`

- [ ] **步骤 1：编写覆盖 9 大类历史 Bug 的 Hypothesis 属性测试**

在 `tests/test_properties.py` 中配置确定性默认 profile（`derandomize=True, max_examples=100, deadline=None`）并覆盖：
1. `test_prop_target_normalization`：任意 Unicode 字符串/非字符串下 `normalize_target` 必返回 `TARGETS` 或 `None`，`gpt`/`gemini` 必映射 `"generic"`。
2. `test_prop_github_locator_and_source`：任意合成 repo/ref/folder/URL 经 `locator` / `github_source` 后必以 `https://github.com/` 开头，绝不产生 `..`、查询串、重定向或非 github 域名。
3. `test_prop_retired_builtin_and_skill_lifecycle`：随机启停/删除/导入顺序下，退休内置 Skill 永不阻塞同名用户导入，且高风险 Skill 未确认永不自动启用。
4. `test_prop_scope_guard_blocks_network_expansion`：随机拼接中英文需求、否定词、冒号/标点与网络扩张短语，确认未授权时 `guard_device_prompt` 必拦截且不泄露扩张指令。
5. `test_prop_frontmatter_and_zip_bounds`：随机 YAML 文本/锚点/重复键与随机 ZIP 文件树/路径穿越/保留名/超限文件，验证绝不越界且无未捕获异常。
6. `test_prop_agent_tools_and_declarations`：随机 MCP 调用与乱序确认序列、随机 `knowledge_ids`/`skill_ids` 声明，验证送达上界与类型互斥。
7. `test_prop_ratio_conflicts`：随机单画幅/多画幅文本与必选/可选规则行，验证多画幅时不误报、单画幅必选冲突必报且最多 8 条去重。
8. `test_prop_backup_roundtrip_and_atomicity`：随机合法条目列表与随机注入坏条目，验证往返幂等、核心字段保真、坏备份整事务回滚、备份永不含私钥。
9. `test_prop_config_version_sensitivity`：随机变更 `provider`/`endpoint`/`model`/`effort`/`thinking` 任一字段，验证 `Handler.config_version` 必变化且拒绝旧确认。

- [ ] **步骤 2：运行 `tests/test_properties.py` 验证通过（如 Hypothesis 收缩出新反例，立即按 TDD 修复）**

运行：`$env:NO_PROXY="127.0.0.1,localhost"; $env:HTTP_PROXY=""; $env:HTTPS_PROXY=""; .\.venv\Scripts\python.exe -B -m unittest tests.test_properties -v`
预期：9/9 属性测试 PASS（若发现新反例则记录并修复后重跑至 PASS）。

- [ ] **步骤 3：Commit**

提交：`tests/test_properties.py`，commit message：`test: add Hypothesis property-based tests for all fixed bug classes`。

---

### 任务 4：本地热路径 10×–100× 加速与前后基准

**文件：**
- 创建：`scripts/bench_hotpaths.py`、`sqlite_util.py`、`tests/test_hotpath_cache.py`
- 修改：`db.py`、`skills_store.py`、`retriever.py`、`optimizer_context.py`、`visual_feedback.py`、`server.py`

- [ ] **步骤 1：编写基准脚本 `scripts/bench_hotpaths.py` 并采集优化前基线**

测量 6 项热路径（中位数 & P95，含冷/热）：`Knowledge(SEED)` init、`Knowledge.retrieve`、`Knowledge.page`、`Store.list`（200 行无查询与带查询）、`SkillsStore.list`、`compiler.bridge`。运行并保存基线数据。

- [ ] **步骤 2：编写缓存一致性与生命周期失败测试 `tests/test_hotpath_cache.py`（覆盖「审查重点 #1 #2 #3」）**

包含 4 个测试：
- `test_store_and_skills_release_handles_on_close_and_gc`：创建 `Store(td)`、`SkillsStore(root, td)`、`Preferences(td)` 读写后调用 `close()`（及依赖 `weakref.finalize` 释放），验证 Windows `TemporaryDirectory` 无 `PermissionError`。
- `test_cross_connection_write_invalidates_cache`：对同一目录实例化 `store_a = Store(td)` 与 `store_b = Store(td)`，`store_a.list()` 预热缓存后由 `store_b.save(...)` 写入，验证 `store_a.list()` 立刻读到新记录（同样测 `SkillsStore`）。
- `test_returned_objects_do_not_alias_internal_cache`：原地修改 `Store.list()`、`SkillsStore.list()`、`Knowledge.retrieve()` 返回结果，验证二次调用仍返回原始干净数据。
- `test_xvserver_close_releases_all_db_handles`：启停 `XvServer(ROOT, td)` 并调用 `server_close()` 后可立刻删除 `td`。

- [ ] **步骤 3：运行新测试并实现持久 WAL 连接 + 失效可控缓存**

1. 创建 `sqlite_util.py`：提供 `SqliteHandle(path, *, foreign_keys=False)` 封装线程安全 `RLock`、持久连接（`journal_mode=WAL`、`synchronous=NORMAL`、`temp_store=MEMORY`、`timeout=5.0`）、`version()` 返回 `(write_version, data_version)`、`bump()`、`close()` 及 `weakref.finalize` 兜底关闭。
2. 修改 `db.py` (`Store`)：接入 `SqliteHandle`；`list()` 无查询词时直接 SQL `LIMIT 101 OFFSET ?`，并按 `(version, kind, query, offset)` 缓存且返回浅/深隔离副本；`settings_profiles()` 与 `notes()` 按 `version` 缓存；所有写方法调用 `bump()`；提供 `close()`。
3. 修改 `skills_store.py` (`SkillsStore`)：接入 `SqliteHandle(foreign_keys=True)`；在 `self.lock` 内保护 `list()` 并按 `version` 缓存（返回隔离副本）；内置 `SKILL.md` / reference 内容只读缓存；提供 `close()`。
4. 修改 `visual_feedback.py` (`Preferences`)：接入 `SqliteHandle` 并提供 `close()`。
5. 修改 `retriever.py` (`Knowledge`)：在 `refresh()` 中预计算卡片小写搜索串并递增 `self._version`、清空 `retrieve`/`search`/`guide` 缓存；为 `retrieve()`、`search()`、`guide()` 增设有限容量缓存（返回隔离副本）。
6. 修改 `optimizer_context.py` (`FlowReference`)：按 `(path, mtime_ns, size)` 缓存 `read()`（返回隔离副本），`update()` 时失效缓存。
7. 修改 `server.py` (`XvServer`)：覆写 `server_close()` 显式关闭 `store`、`skills`、`preferences`、`knowledge.db`。

- [ ] **步骤 4：运行一致性测试、全量单测与基准脚本对比**

运行：
- `$env:NO_PROXY="127.0.0.1,localhost"; $env:HTTP_PROXY=""; $env:HTTPS_PROXY=""; .\.venv\Scripts\python.exe -B -m unittest tests.test_hotpath_cache -v`
- `$env:NO_PROXY="127.0.0.1,localhost"; $env:HTTP_PROXY=""; $env:HTTPS_PROXY=""; .\.venv\Scripts\python.exe -B -m unittest discover -s tests -v`
- `.\.venv\Scripts\python.exe -B scripts/bench_hotpaths.py`
预期：全部测试 PASS，基准脚本显示本地热路径显著加速（缓存命中 50×–100×+，冷路径明显下降）。

- [ ] **步骤 5：Commit**

提交：`sqlite_util.py`、`db.py`、`skills_store.py`、`retriever.py`、`optimizer_context.py`、`visual_feedback.py`、`server.py`、`scripts/bench_hotpaths.py`、`tests/test_hotpath_cache.py`。

---

### 任务 5：安全可控代码库瘦身（7 个历史评测脚本 + 后端/前端/测试夹具去重）

**文件：**
- 删除：`scripts/eval_xv007.py`、`scripts/eval_xv008a.py`、`scripts/eval_xv008b.py`、`scripts/eval_xv008_dispatch.py`、`scripts/eval_xv009.py`、`scripts/report_xv009.py`、`scripts/prepare_scope_review.py`
- 创建：`tests/edge_harness.cjs`
- 修改：`provider_http.py`、`agent_http.py`、`web/app.js`、9 个 `tests/*.test.cjs`

- [ ] **步骤 1：删除 7 个一次性历史阶段评测脚本并验证无引用残留**

确认全仓库无运行时代码或单测引用这 7 个脚本后删除它们。

- [ ] **步骤 2：收拢 `provider_http.py` 与 `agent_http.py` 重复的厂商 Usage 字段映射与解析**

在 `provider_http.py` 定义单一事实来源 `USAGE_FIELDS` 与 `extract_usage(provider, frame)`，在 `provider_http.py` 与 `agent_http.py` 复用；运行 `test_xv003`、`test_xv008a`、`test_xv008b`、`test_xv009` 验证 0 回归。

- [ ] **步骤 3：抽取 `tests/edge_harness.cjs` 并迁移 9 个 `.test.cjs` 消除重复 CDP 样板**

封装 `until`、`connectEdge`、`launchEdge`、`startFixture` 到 `tests/edge_harness.cjs`，将 9 个 `.test.cjs` 的重复启动/连接代码替换为共享调用，逐一跑通全部 9 个 Edge UI 测试（`--test-concurrency=1`）。

- [ ] **步骤 4：整理 `web/app.js` 重复弹窗与列表样板并验证零 UI 回归**

提取重复确认弹窗与列表渲染小辅助函数（不改任何 DOM ID、ARIA、CSS 类名与动画时序），运行 `node --check .\web\app.js` 与全部 9 个 Edge UI 测试确认 30/30 PASS。

- [ ] **步骤 5：统计精确行数变化并 Commit**

记录毛削减与净削减行数，commit message：`refactor: prune legacy eval scripts and deduplicate providers, UI and Edge harness`。

---

### 任务 6：全量验证、隔离构建、正式版发布与 Git/GitHub 同步

**文件：**
- 验证与产物：`dist/XvPromptStudio`、`build/.proof/XvPromptStudio-win-x64.zip`

- [ ] **步骤 1：运行全量验证门禁**

1. `$env:NO_PROXY="127.0.0.1,localhost"; $env:HTTP_PROXY=""; $env:HTTPS_PROXY=""; .\.venv\Scripts\python.exe -B -m unittest discover -s tests -v`
2. `.\.venv\Scripts\python.exe -B tests/verify_invariants.py`
3. `node --check .\web\app.js`
4. `node --test --test-concurrency=1 .\tests\*.test.cjs`
5. `.\.venv\Scripts\python.exe -B scripts/bench_hotpaths.py`

- [ ] **步骤 2：构建候选包并核验开发态依赖零泄漏（覆盖「审查重点 #5」）**

运行 `& .\build\build_exe.ps1 -CandidateId Overhaul20261213`，确认构建脚本自带 `_internal` 零 `hypothesis`/`z3` 校验通过，再运行 `.\.venv\Scripts\python.exe -B .\tests\smoke_exe.py --bundle .\build\.stage\Overhaul20261213\XvPromptStudio --proof-prefix overhaul-native`。

- [ ] **步骤 3：发布至正式版 `dist/XvPromptStudio` 并二次冒烟验证**

运行 `& .\build\build_exe.ps1 -CandidateId Overhaul20261213 -Publish`（自动保留 `build\.previous\...` 完整回滚备份并校验迁移 `data/xv.sqlite3`），对已发布目录再跑一次 `smoke_exe.py` 并核验 `data/xv.sqlite3` SHA-256 与记录数完整。

- [ ] **步骤 4：汇总最终实测报告（加速比、行数变化、14 条不变量证明结果、属性测试数量、全量测试与打包状态）并确认是否同步推送 GitHub**
