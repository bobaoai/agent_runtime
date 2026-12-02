# 从 `0.2.0.dev24` 迁移至 v0.3 指南

> 本指南仅面向从历史版本 `0.2.0.dev24`（Git 回滚基线 `86eb0d3`）升级的现有业务项目。新接入项目请直接从 [统一安装与部署手册](docs/installation.md) 开始。

v0.3 保留了日常 CLI 操作方式与历史单任务定义／归档的只读兼容性，同时有意简化并重构了 Python API 与内部记录结构（不与 `dev24` 的 Python 内部对象兼容）。

---

## 1. 保留与变化对照

| 历史能力／数据 | v0.3 行为 |
| --- | --- |
| `agent-runtime-setup` | 保持相同 Provider／路径／MCP 准备参数与 `.runtime/config.json` 结构；新增 `--smoke` 显式烟测与更新后的内置操作 Skills |
| `agent-runtime-registry`（`register-module` / `register-reviewer` / `register` / `load` / `select`） | 保留全部常用子命令；继续支持 `module_registration.json`（v2/v3/v4）与单目标编译 Bundle；新增 `--store NAME` 支持 PostgreSQL 单表任务库 |
| 本地 `.runtime/module/` 与 `.runtime/workflow/` 冻结定义 | **只读兼容，不做自动迁移**：自动核验关联的 Module、Prompt 与 Schema 摘要，单模块定义可直接执行 |
| 历史定义 Selection 与旧版 PG 5 表定义库 | 保留只读校验与 `REPEATABLE READ READ ONLY` 快照读取 |
| `agent-runtime-test-run --workflow` / `--selection` | 直接执行单任务（新增等价别名 `--task`），并支持 `--progress`、`--deliverable`、`--context-tag`、`--archive` |
| `agent-runtime-inspect --test-run-record` | 同时读取 `dev24`（`persistence="not_requested"`）与 v0.3 本地记录（`persistence="local"`），新增 `--list`、`--view tools`、`--providers`、`--discard-local` |
| `agent-runtime-archive save / read / cleanup` | 兼容已有 `runtime_run_archive_v1` 格式与回执；通过单语句原子 DDL（`run_archive_upgrade_ddl`）无损升级新增 11 个可空查询列与索引，老行保持 `NULL` |
| Python 公共 API | 收敛为 25 个顶层惰性导出符号（`TaskDefinition`、`register_task`、`load_task`、`run_task`、inspect/archive/task_store/setup 辅助函数），详见 [Python API 参考](docs/reference/python-api.md) |

---

## 2. 关键行为变化（升级前务必确认）

1. **所有 Preset 默认关闭 OS Sandbox**
   - Codex 默认 `--codex-execution-mode host`（`danger-full-access`），即便 `structured_output` 与 `file_review` 也不再默认开启受限沙箱；如需沙箱须显式传 `--codex-execution-mode configured`。
   - Claude 显式设置 `sandbox.enabled=false`，Antigravity 设置 `enableTerminalSandbox=false`。
   - `--native-project` 仅控制项目上下文加载，不再与沙箱开关耦合。
2. **Windows Job 进程树在所有退出路径终止**
   - CLI 启动时即通过 `PROC_THREAD_ATTRIBUTE_JOB_LIST` 绑定带 `KILL_ON_JOB_CLOSE` 的独占 Job。无论超时、取消、流异常还是**根进程自然退出**，Runtime 都会终止并确认调用内派生的全部子进程结束。
   - 若业务依赖常驻后台服务，必须由宿主独立拉起并管理，不得依赖单次调用遗留后台进程。
3. **移除自动模型重试**
   - `TaskDefinition` 与注册命令拒绝 `--max-attempts != 1`。遇到失败或停止未确认时，须人工或上层编排查看记录后显式发起新请求。
4. **标准五计数器用量口径（`normalized_tokens_v1`）**
   - 新记录统一写入 `usage_format="normalized_tokens_v1"` 与 5 个标准计数器（缺失为 `null`）；原始报告保留在 `provider_log.raw_usage`。历史无 `usage_format` 的记录保持原样，不重写。

---

## 3. 明确退役的平台能力

以下 `0.2.0.dev24` 平台面已在 v0.3 退役，历史代码冻结在 Git 提交 `86eb0d3`：

- 多节点 Workflow 编排图、Evaluation / Selection 评审图、Temporal 持久调度接口；
- Product Authorization / Gateway / HMAC 凭据声明链；
- 旧版执行 Ledger 表及其迁移脚本（与现有的 PostgreSQL `runtime_archive` 归档表完全独立）；
- SDK 回调与 Unix 命令扩展、Live Inspector HTTP 服务、手工维护的架构能力注册表。

> 历史多节点 Workflow 或非 Agent 定义仍可通过 `agent-runtime-registry load --root ROOT --kind workflow --id NAME --version VERSION --raw`（模块用 `--kind module`）只读查看，但不能由 v0.3 单任务执行器运行。旧版 Execution Ledger 数据库不会被迁移、改写或删除；仍强依赖旧平台 API 的消费方请留在 `0.2.0.dev24` 或按业务流程显式迁移。

---

## 4. 升级检查清单

1. 升级共享或项目虚拟环境至最新 `agent-runtime-core` wheel（参考 [统一安装与部署手册](docs/installation.md)）。
2. 如已部署中央 PostgreSQL `runtime_archive`，由数据库 Owner 执行单条原子升级语句 `run_archive_upgrade_ddl("runtime_archive")`（[部署手册 §5.2](docs/installation.md#52-已有旧版归档库无损升级)）。
3. 在业务项目根目录重新运行 `agent-runtime-setup --root <ROOT> --provider <PROVIDER>` 以同步最新的内置操作 Skills。
4. 对照 [CLI 命令参考](docs/reference/cli.md) 与 [Python API 参考](docs/reference/python-api.md) 更新调用脚本，并执行一次显式 `--smoke` 与核心任务验证。
