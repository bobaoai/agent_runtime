# 系统架构与数据契约

本文档说明 **Agent Runtime for Windows（`agent-runtime-core 0.3.0.dev7` 未发布候选）** 的总体分层架构、端到端调用时序、本地目录规范、核心 JSON Schema 契约、标准用量口径、PostgreSQL 数据模型及全局预算上限。各子系统的内部实现与状态机详见 [`docs/modules/`](README.md#分模块详细设计)。

---

## 1. 总体架构与代码分层

核心包 `src/agent_runtime/` 采用清晰的三层扁平架构，顶层 `__init__.py` 实现惰性导出（`import agent_runtime` 仅依赖 Python 标准库，访问具体 API 时才按需加载 `jsonschema` 或可选依赖 `psycopg`）。

```mermaid
flowchart LR
    Caller["调用方 / Agent<br/>(5 个 CLI 入口或 Python API)"] --> Reg["01 任务定义与注册表<br/>本地 .runtime/tasks 或 PG task_definition"]
    Caller --> Engine["02 单次执行引擎<br/>runtime.run_task"]
    Reg --> Engine
    Engine --> Adapter["03 三家 CLI 适配层<br/>providers + schema_projection"]
    Engine --> WinCore["04 Windows 原生底座<br/>Job 进程树 / 连续租约 / POSIX 替换"]
    Adapter --> CLI["claude.exe / codex.exe / agy.exe<br/>(默认关闭 OS Sandbox)"]
    CLI -. "按 Preset 与许可受控读写" .-> Proj["业务项目目录 / 声明 MCP<br/>(Runtime 不清理)"]
    Engine -- "确认停止后<br/>句柄锚定只读复制" --> Deliv["05 交付物快照<br/>Attempt/deliverables/"]
    Engine -- "POSIX 原子双写" --> Rec["规范运行记录<br/>.runtime/runs/<run_id>/record.json"]
    Rec --> Obs["05 只读观测与轨迹<br/>inspect --list / --view tools / --discard-local"]
    Rec --> Arch["06 PG 归档服务<br/>archive save / list / read / cleanup"]
    WinCore --> Arch
    Arch --> PG[("PostgreSQL<br/>run_archive + archive_content")]
```

### 源码模块地图（7 大子系统）

| 层次 | 子系统 | 源码模块 | 详细设计文档 |
| --- | --- | --- | --- |
| **入口与配置层** | **07 环境准备与 CLI 网关** | `__init__.py`, `cli.py`, `setup.py`, `foundation/*`, `skills/*` | [07-setup-and-cli.md](modules/07-setup-and-cli.md) |
| **核心领域层** | **01 任务定义与注册表** | `definitions.py`, `task_store.py`, `legacy.py` | [01-task-registry.md](modules/01-task-registry.md) |
| | **02 单次执行引擎** | `runtime.py` | [02-execution-engine.md](modules/02-execution-engine.md) |
| | **03 Provider 原生适配层** | `providers.py`, `launch.py`, `invocation/invocation_schema_projection.py` | [03-provider-adapters.md](modules/03-provider-adapters.md) |
| | **05 交付物、观测与轨迹** | `deliverables.py`, `run_records.py`, `trace.py` | [05-deliverables-observability.md](modules/05-deliverables-observability.md) |
| | **06 PostgreSQL 归档** | `archive.py` | [06-postgres-archive.md](modules/06-postgres-archive.md) |
| **宿主机底座层** | **04 Windows 原生底座** | `invocation/`（主机分发、Job 进程创建、流采集、目录与文件句柄原语、工作区租约封存） | [04-windows-runtime-core.md](modules/04-windows-runtime-core.md) |

---

## 2. 单次调用全链路时序

```mermaid
sequenceDiagram
    participant C as 调用方 (CLI / API)
    participant R as runtime.run_task
    participant L as Attempt 租约 (.lock)
    participant W as Windows Job + 原生 CLI
    participant D as deliverables 采集
    participant F as record.json (POSIX 替换)

    C->>R: 校验任务定义 / input_schema / 路径 / 参数四层解析与来源记录
    R->>R: 获取 request_id 排他锁，校验幂等复用或冲突拒绝
    R->>L: prepare_attempt_workspace + 获取连续租约 (lease_scope=record_lifetime)
    R->>F: 原子发布初始 record.json (status=running, 含参数来源与超时预算) 与 request 索引
    R->>W: 探测 --version / 组装 CLI 参数与 MCP 配置哈希 / 更新 configuration
    R->>W: 创建含 kill-on-close Job 的原生 .exe（显式句柄白名单 + 最小环境）
    W-->>R: 流式采集 stdout/stderr 原始字节，节流推送进程事实到 progress_observer
    W-->>R: 自然退出 / 超时 / 主动取消 → 终止整个 Job 并确认 active_processes == 0
    alt 确认停止 (stop_confirmed == True)
        R->>R: 校验只读材料未变更 + 解析原生事件与标准用量 + 校验 output_schema
        opt 声明了 deliverables 且未取消
            R->>D: 句柄锚定只读分块复制到 Attempt/deliverables/（不覆盖模型结果）
        end
        R->>L: 在同一租约内写入封存标记 (_seal_attempt_workspace_locked)
    end
    R->>F: 原子双写最终快照（Attempt/archive/execution_record.json 与 .runtime/runs/<run_id>/record.json）
    R->>L: 释放连续租约
    R-->>C: 返回完整 runtime_run_record_v1
```

---

## 3. 本地目录布局规范

每个受管项目根目录 `<root>` 下的标准目录结构如下（除 `.agents/skills/`、`.claude/skills/` 中的 3 个内置操作 Skill 和 `.runtime/` 外，Runtime 绝不修改项目内其他目录）：

```text
<root>/
├── .agents/skills/agent-runtime-{usage,registration,test-run}/SKILL.md
├── .claude/skills/agent-runtime-{usage,registration,test-run}/SKILL.md
└── .runtime/
    ├── setup.json                                   # 内置 Skill 的 SHA-256 托管记录
    ├── config.json                                  # CLI 路径、MCP 连接、Attempt 根、release_stores、run_archive
    ├── execution_parameters/
    │   ├── workspace.json                           # 可选：工作区级默认 transport/model/effort/timeout
    │   └── workflows/<task_id>.json                 # 可选：任务级默认参数
    ├── tasks/<task_id>/v_<urlquoted_version>.json   # 本地不可变任务定义 + SHA-256 + registration_order
    ├── requests/<request_id>.json (+ .lock)         # 幂等请求指纹与指向的 record_path
    ├── runs/<run_id>/
    │   ├── record.json                              # 规范本地运行记录 (runtime_run_record_v1)
    │   └── archive_receipt_<hex>.json               # test-run --archive 默认回执路径
    └── attempt_workspaces/                          # 可在 config.json 中重定向
        ├── .agent_runtime_attempt_leases/<attempt_id>.lock
        └── <attempt_id>/
            ├── .agent_runtime_attempt.json          # 归属标记 (attempt_id / run_id / task_id)
            ├── .agent_runtime_attempt_seal.json     # 封存标记 (attempt_id / effective_at_utc)
            ├── input.json / prompt.txt / output.json
            ├── materials/                           # 只读材料副本（执行后复核字节与属性不变）
            ├── scratch/                             # file_review 默认可写工作目录
            ├── deliverables/<relpath>               # 声明交付物的停止后只读快照
            └── archive/execution_record.json        # 与 runs/<run_id>/record.json 一致的副本
```

---

## 4. 核心 JSON Schema 契约

| Schema 标识 | 产出入口 | 核心字段与语义 |
| --- | --- | --- |
| `runtime_task_definition_v1` | `register_task` | `definition`（`TaskDefinition` 字典）、`definition_sha256`、`registration_order` |
| `runtime_task_selection_v1` | `task_selection` | `root`、`task_id`、`version`、`definition_sha256`（绑定本机项目根） |
| `runtime_postgres_task_selection_v1` | `postgres_task_selection` | `store`、`task_id`、`version`、`definition_sha256`（可跨项目复用，不绑定本机根） |
| `runtime_run_record_v1` | `run_task` / `record.json` | 身份字段（`run_id`/`task_id`/`task_version`/`definition_sha256`/`request_id`/`attempt_id`/`runtime_version`）、执行状态（`status`/`persistence="local"`/`lease_scope="record_lifetime"`/`started_at_utc`/`ended_at_utc`）、配置与来源（`transport`/`model`/`effort`/`observed_model`/`run_timeout_seconds`/`execution_parameter_sources`/`configuration` 含 `mcp_connection_sha256`）、宿主与标签（`execution_host`/`context_refs`）、结果与证据（`output`/`failure_detail`/`usage`/`usage_format`/`process`/`execution_log`/`attempt_workspaces`/`deliverables`/`deliverable_limits`） |
| `runtime_test_run_inspection_v1` | `inspect_test_run_record` | `view`、`record_path`、`outcome`、`persistence`、`identity`、`attempts`、`usage`、`execution_host`、`context_refs`、`deliverables`、`deliverable_limits`、`execution_parameter_sources`、`run_timeout_seconds`、`configuration` 及按视图附加的 `output`/`failure_detail`/`execution_log`/`files`/`tools` |
| `runtime_local_runs_v1` | `list_local_runs` | `root`、`observed_at_utc`、`scanned`、`matched`、`has_more`、`runs`（含 `live_state` 与 `observation_reason`）、`unreadable`、`without_record` |
| `runtime_local_discard_v1` | `discard_local_attempts` | `policy="discard_after_retention"`、`intent`（`query`/`discard`）、`retention_seconds`、`observed_at_utc`、`archive_check="not_performed"`、`attempts`、`unreadable`、`without_record`、`status` |
| `runtime_tool_trace_v1` | `extract_tool_trace` | `calls`（按 `(attempt_index, session_id, call_id)` 去重合并）、`denied_actions`、`diagnostics`、`parse_warnings`、`truncated`、`attempts`、`interpretation_incomplete`、`summary` |
| `runtime_tool_trace_v2` | 新执行封存前生成 `record.tool_trace`；现有 tools 入口只读 | 完整请求可读性、关联冲突、MCP 名称、初始化、模型/用量事件与双流诊断；[字段合同](reference/tool-trace.md)。历史记录不补填 |
| `runtime_run_archive_receipt_v1` | `save_test_run_archive` | `archive_id`、`archive_status`（`verified`/`write_failed`/`readback_failed`）、`error`、`run_status`、`run_id`、`attempt_ids`、`scene_complete`、`manifest_sha256`、`content_count`、`content_bytes`、`saved_at_utc` |
| `runtime_archive_list_v1` | `list_test_run_archives` | `latest_per_run`、`has_more`、`archives`（仅元数据列，不含正文与文件体） |
| `runtime_run_archive_reading_v1` | `read_test_run_archive` | `archive_id`、`reference_kind`（`receipt`/`archive_id`）、`verified=true`、`archived_at_utc`、`run_status`、`archive`、`record_inspection`、`extracted_to` |
| `runtime_run_archive_cleanup_v1` | `cleanup_test_run_archive` | `archive_id`、`reference_kind`、`intent`、`archive_verified`、`run_status`、`attempts`、`complete` |

---

## 5. 标准用量口径（`normalized_tokens_v1`）

缺失的原生观测保持 `null`，绝不猜零；原始用量对象完整保存在 `provider_log.raw_usage`。

| 计数器 | 语义 | Claude Code | Codex | Antigravity |
| --- | --- | --- | --- | --- |
| `input_tokens` | 总输入（含缓存） | `ordinary + cache_read + cache_creation`（缺任一项则 `null`） | 原生 `input_tokens` | 原生 `input_tokens` |
| `ordinary_input_tokens` | 非缓存普通输入 | 原生 `input_tokens` | `input_tokens - cached - cache_write` | `input_tokens - cache_read` |
| `cache_read_tokens` | 缓存命中输入 | `cache_read_input_tokens` | `cached_input_tokens` | `cache_read_tokens` |
| `cache_creation_tokens` | 缓存写入输入 | `cache_creation_input_tokens` | `cache_write_input_tokens` | `null`（原生不报告） |
| `output_tokens` | 输出 token | `output_tokens` | `output_tokens` | `output_tokens` |

> 若 Antigravity 原生返回 `cache_read_tokens > input_tokens`（已知 CLI 计数口径矛盾），Runtime 将相关归一化输入计数置为 `null`、在 `provider_log.usage_diagnostics` 记录诊断信息，保留 `output_tokens` 与 `raw_usage`，不将已成功的模型结果改判失败。

---

## 6. PostgreSQL 数据模型

两套数据库 Schema 相互独立，均遵守**只插入、应用角色最小权限（仅 `USAGE` + `SELECT, INSERT`）、普通命令不执行 DDL**原则：

1. **运行归档 Schema（默认 `runtime_archive`）**：
   - **`run_archive`**：主键 `archive_id`（`^run_archive_[0-9a-f]{32}$`），存 `archive_format`、`archived_at_utc`、`run_status`、`workflow_execution_id`、`manifest_json`、`manifest_sha256`，以及 11 个可空查询列（`run_id`, `task_id`, `task_version`, `request_id`, `transport`, `model`, `effort`, `started_at_utc`, `ended_at_utc`, `input_tokens`, `output_tokens`）和 3 条复合索引。
   - **`archive_content`**：联合主键 `(archive_id, content_path)`，外键引用 `run_archive`，存 `size_bytes`（`CHECK (octet_length(body) = size_bytes)`）、`sha256`、`body BYTEA`。
2. **任务定义 Schema（默认 `runtime_definitions`）**：
   - **`task_definition`**：联合主键 `(task_id, task_version)`，存 `definition_json`、`definition_sha256`（64 位小写 hex 约束）、`registration_order BIGINT GENERATED ALWAYS AS IDENTITY`，并建复合索引 `(task_id, registration_order DESC)`。

---

## 7. 全局安全限额与退出码总览

| 维度 | 默认上限／范围 | 越界行为 |
| --- | --- | --- |
| 任务超时 `--run-timeout-seconds` | 默认 `1200s`（smoke `120s`），范围 `1..86400` | 启动前拒绝（`setup --smoke` 返回 exit `2`；`test-run` 在解析参数阶段返回 exit `1`） |
| CLI 单次流采集 `DEFAULT_PROCESS_OUTPUT_BYTES` | `16 MiB`（`probe` 为 `1 MiB`） | 终止进程树并记录 `CliProcessError` |
| 本地运行列表 `list_local_runs` | `10,000` 条目录 / `256 MiB` 总读取 | 显式抛 `ValueError`，不静默截断 |
| 工作区文件视图 `inspect --view files` | `10,000` 项 / `256 MiB` / 深度 `64` | 显式抛 `ValueError`；链接仅标注不跟随 |
| 工具轨迹投影 / 读取 | v2 生成默认 `64 MiB` 解码双流 / `100,000` 行；最终投影最多 64 MiB。历史 v1 仍只解码 stdout | 生成截断显式标志；已保存 v2 超出读取限额直接失败，不重新解释 |
| 交付物快照 `deliverables` | 最多 `64` 文件 / `30` 层 / 单文件 `64 MiB` / 总尝试 `256 MiB` | 声明违规在调用前拒绝；采集超限记 `too_large`（`DeliverableSizeLimitError`），不覆盖模型输出，阻止自动清理 |
| 调用方上下文 `context_refs` | 最多 `32` 键 / 键长 `64` / 字符串 `1024 B` / 总 JSON `16 KiB` | 拒绝嵌套对象、非有限浮点与常见明文凭据键名 |
| PG 归档列表 `archive list` | `limit` 范围 `1..1000`（默认 `50`） | 越界返回 exit `2` |
| 命令行退出码 | `0` 成功 · `1` 运行／采集／归档／清理失败 · `2` 参数错误 · `130` 主动取消或中断 | 详见 [运维排障手册 §1](runbook.md#1-退出码速查表) |
