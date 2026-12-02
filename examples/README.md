# Agent Runtime 业务样例与真实测试指南

本目录提供一套**零 FakeCLI、可直接对接真实原生 CLI（Claude / Codex / Antigravity）与真实 PostgreSQL** 的最小可运行业务样例，以及仓库内测试套件的中文索引对照。

> 所有 PowerShell 样例脚本都会把运行根目录与临时业务项目复制到独立的临时工作目录（默认 `%TEMP%\agent_runtime_example_*`，也可通过 `-WorkDir` 指定），**不会污染本仓库或修改样例模板**。

---

## 1. 业务样例清单（覆盖全部 4 类 Preset 与核心特性）

| 样例 | Preset | 覆盖核心能力 | 适用 CLI | 入口 |
| --- | --- | --- | --- | --- |
| [01_structured_output](01_structured_output/) | `structured_output` | 纯结构化抽取（无工具）、`TaskDefinition` JSON 注册、`--request-id` 幂等、`--view output` | Claude / Codex / Antigravity | `01_structured_output/run.ps1` |
| [02_file_review](02_file_review/) | `file_review` | `module_registration.json` v4 源注册、`--material-root` / `--all-materials` 只读材料、草稿写入 `scratch/`、`--progress`、`--view files` & `--view tools` | Claude / Codex / Antigravity | `02_file_review/run.ps1` |
| [03_code_change_deliverables](03_code_change_deliverables/) | `code_change` | `--project-directory` 真实业务代码修改、`--deliverable` 停止后逐文件快照、`--context-tag` 非秘密标签、`inspect --list`、可选 `--archive` | Claude / Codex | `03_code_change_deliverables/run.ps1` |
| [04_mcp_native_project](04_mcp_native_project/) | `mcp_data` + `--native-project` | 业务项目原生指令、无明文密钥的 MCP 连接配置（`setup --mcp --mcp-config`）、自带本地合成 Python MCP Server | Claude / Codex | `04_mcp_native_project/run.ps1` |
| [05_python_e2e_archive.py](05_python_e2e_archive.py) | `code_change`（Python API 全链路） | `TaskDefinition` → `register_task` → `run_task`（含交付物与进度回调）→ `list_local_runs` → `extract_tool_trace` →（可选真实 PG）归档／无回执 `list`／`read --extract-to`／`cleanup --query` | Claude / Codex | `python examples/05_python_e2e_archive.py` |

### 快速运行前检查

1. 确认已安装 `agent-runtime-core` 且至少一个原生 CLI 已登录（详见 [统一安装与部署手册](../docs/installation.md)）。
2. 先用 `--validate-only` 做一次零模型调用的离线样例校验（检查全部 JSON、Schema、路径与 API 导出）：

```powershell
python .\examples\05_python_e2e_archive.py --validate-only
```

3. 选择你本机已登录的 Provider 与模型直接运行某个样例（会消耗少量账号额度）：

```powershell
# 示例 1：纯结构化输出（默认 Claude；可切换 -Transport codex_cli -Model gpt-6-astra 或 antigravity_cli -Model gemini-4-carbon-low）
pwsh -NoProfile -File .\examples\01_structured_output\run.ps1 -Transport claude_cli -Model claude-sonnet-5-5 -Effort low

# 示例 2：材料审查 + 进度条 + 原生工具视图
pwsh -NoProfile -File .\examples\02_file_review\run.ps1 -Transport claude_cli -Model claude-sonnet-5-5 -Effort low

# 示例 3：代码修复 + 交付物快照 + 上下文标签
pwsh -NoProfile -File .\examples\03_code_change_deliverables\run.ps1 -Transport claude_cli -Model claude-sonnet-5-5 -Effort low

# 示例 4：原生项目 + 本地合成 MCP Server
pwsh -NoProfile -File .\examples\04_mcp_native_project\run.ps1 -Transport claude_cli -Model claude-sonnet-5-5 -Effort low

# 示例 5：Python API 端到端（可选追加 --pg-dsn 串接隔离测试 PostgreSQL）
python .\examples\05_python_e2e_archive.py --transport claude_cli --model claude-sonnet-5-5 --effort low
```

---

### 归档样例的前提与验收

样例 03 默认创建新的运行根目录。使用 `-Archive` 前，先按 [安装手册 §5.3](../docs/installation.md#53-配置运行归档绑定与-wscred-凭据)
在指定 `<WorkDir>/host/.runtime/config.json` 中配置 `run_archive`，再传 `-WorkDir` 和 `-Archive`。
脚本在注册和模型调用前检查绑定是否存在；不复制宿主凭据，不替你配置中央数据库。

样例 05 先核对模型 nonce、项目文件与交付物快照的精确字节，全部符合才继续。
带 `--pg-dsn` 时仅使用隔离测试库：归档 verified 后才模拟丢失 receipt；恢复字节和 cleanup query
均通过后才删除该次新建的测试 schema。失败时保留测试 schema 与现有回执，打印位置供排查，
不能用重新执行模型来补归档。cleanup 在本样例中只查询，不删除 Attempt。

本地到期丢弃、共享 PG 任务定义、AGY 原生项目与能力查询等完整用法详见 [用户使用指南](../docs/user-guide.md) 与 [文档中心](../docs/README.md)。AGY `code_change` 的真实项目用例见 `R-20`；AGY MCP 当前未开放。

## 2. 仓库真实测试套件（`tests/real/`）中文对照索引

本仓库把**真实原生 CLI 验收**与**确定性单元回归**严格分开：
- **`tests/real/`**（零 FakeCLI、零 Provider Mock）：按场景调用本机真实 `claude.exe`、`codex.exe`、`agy.exe` 或隔离 PostgreSQL，实测结果留存在 [tests/real/RESULTS.md](../tests/real/RESULTS.md)。
- **`tests/runtime/`**（常规默认 `pytest` 入口）：测试确定性契约、Windows 并发替换与零抢占锁、Schema 投影、归档与定义存储、样例失败分支；需要时使用明确的测试替身，不冒充真实 CLI 验收。

用 `python -m pytest --collect-only -q tests/runtime` 或 `tests/real` 查看当前用例数，不在文档维护固定总数。

### 真实 CLI 验收用例地图

| 编号 | 所在文件 | 验收场景（全部真实 CLI / 真实隔离 PG） | 标记 |
| --- | --- | --- | --- |
| `R-01` | `tests/real/test_real_setup_and_wheel.py` | 三家 CLI 的 `agent-runtime-setup` 自动发现、版本／登录探测、Skill 安装与幂等性 | `real_smoke` |
| `R-02` | `tests/real/test_real_setup_and_wheel.py` | 干净 venv 安装构建出的 wheel，调用真实 `.exe` 入口完成注册→执行（`--progress` 仅 stderr）→检查 | `real_full` |
| `R-17` | `tests/real/test_real_setup_and_wheel.py` | 干净 venv 中直接执行 `setup` 生成的 `--smoke` PowerShell 模板，严格校验随机 nonce 且保留相对路径配置 | `real_smoke` |
| `R-03` / `R-03b` | `tests/real/test_real_presets.py` | 三家 CLI 无工具 `structured_output` 与 Claude `prompt_only_json` | `real_smoke` / `real_full` |
| `R-04` / `R-04b` | `tests/real/test_real_presets.py` | 三家 `file_review` 只读材料读取与草稿写入；显式 `--command-permit` 执行脚本（含 Antigravity 精确正则） | `real_smoke` / `real_full` |
| `R-05` | `tests/real/test_real_presets.py` | `code_change` 修复项目缺陷并验证默认屏蔽无关项目指令（decoy doc） | `real_smoke` |
| `R-06` | `tests/real/test_real_presets.py` | `mcp_data` 仅暴露显式声明的 MCP 服务器 | `real_full` |
| `R-07` | `tests/real/test_real_native_project.py` | `--native-project` 原生项目 Skill、MCP、脚本与文件实证（Claude / Codex） | `real_smoke` |
| `R-08` / `R-09` | `tests/real/test_real_lifecycle_windows.py` | Windows Job 超时终止 CLI + MCP + 孙进程树（按 PID 创建时间核验）；主动取消与进度通道 | `real_full` |
| `R-10` / `R-11` / `R-12` | `tests/real/test_real_lifecycle_windows.py` | `request_id` 复用／冲突／未知结果拒绝；非法模型快速退出诊断；复杂可选／可空 Schema 投影 | `real_smoke` / `real_full` |
| `R-13` | `tests/real/test_real_archive_compat.py` | 真实运行 → PG 归档 → 删除本地回执 → `list_archives` 找回 → 凭 `archive_id` 恢复／清理／清理后可读 | `real_full` |
| `R-14a` / `R-14b` | `tests/real/test_real_archive_compat.py` | 冻结 dev24 本地定义与 PG 5 表只读快照定义在真实 CLI 上执行 | `real_full` |
| `R-15` / `R-16` | `tests/real/test_real_windows_env.py` | 中文／空格／括号 Windows 路径；宿主秘密环境变量金丝雀不泄漏到子进程与输出 | `real_smoke` / `real_full` |
| `R-18` | `tests/real/test_real_inspection.py` | 三家 CLI 真实文件任务执行期间高频并发 `list_local_runs`，校验连续租约、`lease_held`、封存与 `view="tools"` | `real_full` |
| `R-19` | `tests/real/test_real_deliverables.py` | 安装态 CLI 运行中文路径原生项目并采集 `--deliverable` + `--context-tag`；修改项目原件后经真实 PG 清理并精确恢复原快照 | `real_full` |
| `R-20` | `tests/real/test_real_agy_project.py` | AGY 原生项目 Skill → 明确许可脚本 → 随机证明文件 → 结构化结果 → 交付物快照 | `real_smoke` |

### 常用测试运行命令

```powershell
# 1) 常规回归（不调真实模型；未设 AGENT_RUNTIME_TEST_DATABASE_URL 时跳过 PG 测试）
python -B -m pytest -q

# 2) 仅跑真实 CLI 冒烟集（消耗少量账号额度）
python -B -m pytest -v -rs tests/real -m real_smoke

# 3) 只测指定 Provider 并保存完整原始记录与 real_summary.json
$env:AGENT_RUNTIME_REAL_PROVIDERS = "claude_cli"
$env:AGENT_RUNTIME_REAL_EVIDENCE_DIR = ".\.scratch\my_real_run"
python -B -m pytest -v -rs tests/real -k "r17 or r18"

# 4) 跑隔离 PostgreSQL 测试（严禁指向生产或业务数据库！）
$env:AGENT_RUNTIME_TEST_DATABASE_URL = "postgresql://postgres@127.0.0.1:54329/postgres"
python -B -m pytest -v tests/runtime/test_postgres_archive.py tests/runtime/test_postgres_index.py tests/runtime/test_postgres_tasks.py
```
