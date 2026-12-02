# Agent Runtime v0.3 架构与设计说明书

- 适用版本：`agent-runtime-core 0.3.0.dev3`（Windows 11 / Python 3.11+）
- 实现基线：已发布 dev2 源树 `6ab6422`，加 dev3 运行证据候选补丁；尚未发布。更新于 2026-12-02。
- 产品宪章：[the_charter.md](the_charter.md)
- 迁移与退役边界：[MIGRATION.md](../MIGRATION.md)
- 运维操作手册：[docs/runbook.md](../docs/runbook.md)
- 业务样例集：[examples/README.md](../examples/README.md)

---

## 1. 产品定位与四方职责边界

Agent Runtime 是一个面向 Windows 环境的**轻量级单任务原生 CLI 执行器与证据层**。它负责将一份版本化的任务定义稳定地交给本地已登录的原生 CLI（Claude Code、Codex、Antigravity）执行一次，校验结构化返回值，并将原始日志、用量、宿主事实与声明的交付物快照保存为可审计的本地记录与可选的 PostgreSQL 归档。

核心边界明确划分为四方，互不越权：

| 责任方 | 拥有什么 | 绝不越界做什么 |
| --- | --- | --- |
| **Agent Runtime** | 版本化任务注册与哈希校验；单次调用的目录／环境／参数组装；Windows Job 进程生命周期；结构化输出校验；本地运行记录、非抢占观测、原生工具摘要；声明交付物停止后快照；可选 PG 归档与**仅限自有 Attempt 目录**的清理 | 不做多节点 Workflow 调度；不自动重试未知结果；不托管 Provider 登录／OAuth／业务密钥；不修改或清理 `project_directory` 与业务数据库；普通命令不执行 DDL |
| **任务所有者（业务项目）** | 业务 Prompt、输入／输出 JSON Schema、业务验收标准、项目源码与业务数据库、`--deliverable` 清单与 `--context-tag` 标签 | 不依赖 Runtime 技术状态 `completed` 代替业务质量验收 |
| **Provider 原生 CLI** | 模型推理、内部工具调用、本地登录态、自身 MCP 协议与服务端授权 | Runtime 不绕过其原生鉴权，不对其输出做二次宽容解析来掩盖格式违规 |
| **数据库 Owner / 运维** | 中央 PG `runtime_archive` Schema 创建与原子升级 DDL、最小权限应用角色授予、本机 `wscred` 凭据配置 | 应用角色仅持有 `SELECT` / `INSERT`，无 `UPDATE` / `DELETE` / `ALTER` 权限 |

```mermaid
flowchart LR
    Caller["业务调用方 / Agent<br/>(CLI 或 Python API)"] --> Reg["任务注册表<br/>本地 .runtime/tasks 或 PG task_definition"]
    Caller --> Run["单次执行引擎<br/>runtime.run_task"]
    Reg --> Run
    Run --> Lease["Attempt 工作区 + 连续租约<br/>.runtime/attempt_workspaces"]
    Run --> Job["Windows Job Object<br/>原生 .exe 进程树"]
    Job --> CLI["Claude / Codex / Antigravity<br/>(默认无 OS Sandbox)"]
    CLI -. "按需读写" .-> Proj["业务项目目录 / 声明 MCP<br/>(Runtime 不清理)"]
    Run -- "确认停止后<br/>句柄锚定只读复制" --> Deliv["Attempt/deliverables/<br/>逐文件快照"]
    Run -- "POSIX 原子替换" --> Rec["本地运行记录<br/>.runtime/runs/<run_id>/record.json"]
    Rec --> Inspect["只读观测<br/>inspect --list / --view tools"]
    Rec --> Arch["PG 归档服务<br/>archive save / list / read / cleanup"]
    Lease --> Arch
    Arch --> PG[("PostgreSQL<br/>run_archive + archive_content")]
```

### 明确退役的能力（相对 `0.2.0.dev24`）

为保持核心可维护，以下历史平台面已明确退役，代码冻结保留在 Git 基线 `86eb0d3`：
- 多节点 Workflow 编排图、Evaluation/Selection 评审图、Temporal 持久调度接口；
- Product Authorization / Gateway / HMAC 凭据声明链；
- 旧版执行 Ledger 表及其迁移（与现有的 PG `runtime_archive` 归档表相互独立）；
- Live Inspector HTTP 服务、SDK 回调／Unix 命令扩展、手工维护的架构能力注册表；
- 自动模型重试（`--max-attempts != 1` 在注册时即拒绝）。

旧版 dev24 的单模块冻结定义（本地 `.runtime/workflow`、`.runtime/module` 及 PG 5 表只读快照）、本地旧记录和旧 PG 归档仍保持**只读兼容**，不做静默迁移。

---

## 2. 代码分层与模块地图

核心包 `src/agent_runtime/` 采用三层扁平结构，且顶层 `__init__.py` 使用惰性导入（`import agent_runtime` 仅依赖 Python 标准库，访问具体 API 时才按需加载 `jsonschema` 或可选依赖 `psycopg`）：

| 层级 | 模块路径 | 核心职责 |
| --- | --- | --- |
| **公共入口与 CLI** | `__init__.py`, `cli.py`, `setup.py` | 公开 Python 导出；5 个控制台命令（`agent-runtime-setup`、`agent-runtime-registry`、`agent-runtime-test-run`、`agent-runtime-inspect`、`agent-runtime-archive`）；显式 `--smoke` 烟测与 `--archive` 执行后归档编排 |
| **核心业务领域** | `definitions.py`, `legacy.py` | 不可变 `TaskDefinition`、本地版本注册表、Selection 哈希校验、POSIX 文件原子替换、安全路径检查 `ordinary_path`、dev24 冻结定义与 PG 只读快照读取 |
| | `task_store.py` | 新版任务定义的单表 PG 注册与读取；复用 release_stores 命名绑定；跨项目 selection 仍核验版本内容摘要，不写本地镜像 |
| | `runtime.py`, `providers.py` | 执行参数多层解析、单次任务生命周期编排、`request_id` 幂等与防重放、三家原生 CLI 参数与 JSONL 响应协议转换、5 计数器标准用量 `normalized_tokens_v1` |
| | `deliverables.py` | `context_refs` 校验、`deliverables` 路径归一化（含父目录大小写一致性）、确认停止后逐文件分块快照与归档前哈希复核 |
| | `run_records.py`, `trace.py` | 单记录多视图检查（`summary`/`output`/`log`/`files`/`tools`）、只读本地运行列表、显式到期丢弃、三家原生工具调用流离线归并与诊断分类 |
| | `archive.py` | PG 两表 DDL 与单语句原子升级 DDL、`wscred` 中央凭据读取、归档写入与独立连接回读校验、元数据目录查询、`--archive-id` 回读恢复与安全清理 |
| **基础与宿主机层** | `foundation/` | ID 契约校验、`config.json` 与 3 个内置 operator Skills 的幂等安装（`setup_runtime`）、安全 JSON/CLI 事件解码、JSON Schema 遍历 |
| | `invocation/` | 宿主平台分发（Windows / POSIX / Unsupported fail-closed）、Windows Job 进程创建与树清理、管道流采集与节流进度通道、Attempt 目录准备／租约／封存／维护、Windows 句柄锚定目录删除与文件读取、Codex/Claude 输出 Schema 投影与还原 |

内置的 3 个中文操作员 Skill 随 wheel 打包在 `src/agent_runtime/skills/` 下，由 `setup_runtime` 自动同步到目标项目的 `.agents/skills/` 与 `.claude/skills/`：
- `agent-runtime-usage`
- `agent-runtime-registration`
- `agent-runtime-test-run`

---

## 3. 四类 Preset 与三家 Provider 适配矩阵

### 3.1 四类执行 Preset

| Preset | 适用场景 | 必需资源 | 支持的 CLI |
| --- | --- | --- | --- |
| `structured_output` | 纯文本／JSON 输入的结构化推理、分类、抽取（无任何任务工具） | 仅 JSON 输入（拒绝材料、目录、命令许可、MCP） | Claude、Codex、Antigravity |
| `file_review` | 阅读只读材料并在 Runtime 自有 `scratch/` 产出草稿或分析 | 可选 `--material-root` / `--material` / `--all-materials` / `--read-only-dependency` | Claude、Codex、Antigravity |
| `code_change` | 在调用方指定的业务项目目录内读写代码、运行命令或生成交付物 | 必填 `--project-directory`；AGY 必须 `--native-project`；可选 `--deliverable` | Claude、Codex、Antigravity |
| `mcp_data` | 在业务项目目录内结合显式声明的 MCP 数据服务完成任务 | 必填 `--project-directory` 与任务定义中的 `mcp_connections`；可选 `--native-project`、`--deliverable` | Claude、Codex |

> Antigravity 已支持 `code_change + --native-project`，`mcp_data` 仍未开放。`agent-runtime-inspect --providers` 可查询当前 Runtime 支持范围与命令许可语法，不调用模型。

### 3.2 三家原生 CLI 边界与策略差异

**全局共同边界：全部 Preset 默认关闭 OS Sandbox。** Runtime 绝不根据 Preset 悄悄开启 OS 沙箱；Windows Job 仅管理进程生命周期，不提供文件系统或网络沙箱隔离。

| 维度 | `claude_cli`（`claude.exe`） | `codex_cli`（`codex.exe`） | `antigravity_cli`（`agy.exe`） |
| --- | --- | --- | --- |
| **OS Sandbox 默认值** | `settings.sandbox.enabled = false` | `--codex-execution-mode host`（`-s danger-full-access`，`approval_policy="never"`）；`configured` 需显式开启 | `enableTerminalSandbox = false` |
| **模型与 Effort 默认值** | 兼容默认 `claude-opus-5[1m]` / `xhigh` | 必须显式指定 `--model` 与 `--effort` | 必须显式指定 `--model` 与 `--effort` |
| **原生项目上下文（`--native-project`）** | 开启后允许项目 `CLAUDE.md`、项目 Skill、PowerShell/Bash；关闭时通过 `claudeMdExcludes: ["**"]`、`--disable-slash-commands` 屏蔽 | 仅支持 `host` 模式；关闭时通过 `project_doc_max_bytes=0`、`skills.include_instructions=false`、`skip_host_skill_discovery=true` 屏蔽 | code_change 使用原生默认 agent，允许项目指令与 Skills；Runtime 不写项目 agent 文件；命令仍须显式 permit |
| **Shell / 命令执行规则** | 普通调用不暴露 `Bash`；仅在传入 `--command-permit` 或 `--native-project` 时暴露 `Bash`，语法为原生规则如 `'python *'` | `structured_output` 禁用 shell；其他 Preset 默认本机宿主权限且受本机 execpolicy 约束；不支持按次 `--command-permit` | 无许可时显式 `deny: ["command(*)"]`，普通 scratch agent 另设置 `commandExecutionPolicy: "off"`；有许可时使用原生规则，如锚定正则 `'regex:^...$'` |
| **MCP 暴露与凭据安全** | `--strict-mcp-config` 仅注入任务声明的连接；仅转发 `environment_keys` | 启动前执行 `codex mcp list --json` 校验并显式禁用未声明的宿主 MCP；拒绝配置中的明文 `env`/`http_headers`/`bearer_token` | 不支持 MCP（显式 `deny: ["mcp(*)"]`） |
| **结构化输出模式** | 支持 `native_structured_output` 与 `prompt_only_json` | 仅 `native_structured_output`（通过 `codex_native_output_schema` 投影并还原可选字段） | 仅 `native_structured_output`；无输出且有原生 `denied_actions` 时明确报错并携带拒绝细节 |
| **模型观测来源** | 区分 `assistant` 响应模型与 `initialization` 初始化模型，核验与请求一致 | 原生事件不返回响应模型名，`observed_model` 留空 | 初始化 model 必须匹配；普通调用另核验 Runtime agent，原生项目仅记录 observed_agent（原生未报告时为 null） |

### 3.3 执行参数优先级

`execution_options` 按以下顺序（从高到低）合并 `transport_kind`、`model_id`、`reasoning_profile`、`run_timeout_seconds`：
1. 本次调用显式传入的 CLI 参数／Python 关键字参数；
2. `root/.runtime/execution_parameters/workflows/<task_id>.json`（支持 `v1` / `v2` 格式）；
3. `root/.runtime/execution_parameters/workspace.json`；
4. 内置默认值（`transport_kind="claude_cli"`，`run_timeout_seconds=1200`，有效范围 `1..86400`）。

> 若某一层为不同 `transport` 配置了 `model_id` 或 `reasoning_profile`，切换 `transport` 时会显式报错，防止张冠李戴。

---

## 4. 单次调用生命周期与 Windows 原生工程机制

### 4.1 端到端执行与持锁时序

```mermaid
sequenceDiagram
    participant C as 调用方 (CLI / API)
    participant R as runtime.run_task
    participant L as Attempt 租约 (.lock)
    participant W as Windows Job + 原生 CLI
    participant D as deliverables 采集
    participant F as record.json (POSIX 替换)

    C->>R: 校验 Schema / 路径 / 参数 / request_id 锁
    alt request_id 已存在
        R-->>C: 核对请求指纹一致：终态且确认停止直接复用；running/停止未知直接拒绝
    end
    R->>L: prepare_attempt_workspace + 获取连续租约 (lease_scope=record_lifetime)
    R->>F: 原子发布初始 record.json (status=running) 与 request 索引
    R->>W: 创建含 kill-on-close Job 的原生 .exe 进程（显式句柄白名单 + 最小环境）
    W-->>R: 流式采集 stdout/stderr 原始字节，节流推送进程事实到 progress_observer
    W-->>R: 自然退出 / 超时 / 主动取消 -> 终止整个 Job 并确认 active_processes == 0
    alt 确认停止 (stop_confirmed == True)
        R->>R: 校验只读材料未被修改 + 解析响应与标准用量 + 校验 output_schema
        opt 声明了 deliverables 且未取消
            R->>D: 句柄锚定只读分块复制到 Attempt/deliverables/（不改写模型结果）
        end
        R->>L: _seal_attempt_workspace_locked（写封存标记；冲突时记 seal_error 但仍发布终态）
    end
    R->>F: 原子发布两份最终一致快照（Attempt/archive/execution_record.json 与 .runtime/runs/<run_id>/record.json）
    R->>L: 释放连续租约
    R-->>C: 返回完整 runtime_run_record_v1
```

### 4.2 五项关键 Windows 原生设计

1. **进程创建与 Job 归属（`invocation_windows_process.py`）**
   - 直接调用 `CreateProcessW`（拒绝 `.cmd`/`.bat`/`.ps1` 启动器，避免二次参数解析），通过 `UpdateProcThreadAttribute` 指定显式继承句柄白名单。
   - 进程以挂起态创建并立即绑定到带 `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` 的独占 Job Object 后恢复运行。
   - **重要语义**：无论超时、主动取消、流读取异常，还是**根进程自然退出**，Runtime 都会终止整个 Job 并轮询确认 `active_processes == 0` 才置 `stop_confirmed = True`。因此调用内派生的子进程／MCP 服务器绝不会遗留为孤儿进程；长期后台服务必须由宿主自行管理。
2. **连续租约与零抢占观察（`invocation_workspace_preparation.py` + `invocation_windows_host_operation.py`）**
   - 锁文件位于 Attempt 兄弟目录 `.agent_runtime_attempt_leases/<attempt_id>.lock`，通过 `msvcrt.locking` 在偏移 `1 << 30`（1 GiB 远超文件尾）锁 1 字节强制锁。
   - `run_task` 在首次发布 `record.json` 前持锁，一直维持到封存及两份最终记录全部写完后才释放，并在记录中标记 `lease_scope = "record_lifetime"`。
   - 只读观测（`list_local_runs`）绝不创建、截断或写入锁文件，也**不申请任何排他锁或共享锁**；Windows 下直接 `SetFilePointerEx` + `ReadFile` 读该偏移字节，由内核返回 `ERROR_LOCK_VIOLATION (33)` 判为 `lease_held`，返回成功或 `ERROR_HANDLE_EOF (38)` 判为 `lease_available_unknown_outcome`。没有该原语的平台（如 POSIX `flock`）如实报 `unknown`。
   - 租约仅是**占用证据**，不证明模型仍在推进；非终态且租约可用仍属结果未知，绝不自动改状态或重跑。无 `lease_scope` 的旧版非终态记录绝不探测。
3. **POSIX 快照替换与并发无撕裂读取（`invocation_windows_directory_preparation.py` + `run_records.py`）**
   - Windows 上普通 `MoveFileExW`（`os.replace`）会被任意读句柄阻塞报 `WinError 5`。写入侧 `atomic_write` 在 Windows 上使用 `SetFileInformationByHandle(FileRenameInfoEx=22)` 配合 `FILE_RENAME_FLAG_REPLACE_IF_EXISTS | FILE_RENAME_FLAG_POSIX_SEMANTICS`（旧卷不支持时回退 `os.replace` + 重试）。
   - 读取侧（`list_local_runs` 与 `inspect_test_run_record`）通过 `CreateFileW` 以 `FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE` 打开原路径（不重新 `.resolve()` 避免误触 NTFS `$Deleted` tombstone），确保高频并发查询既不阻断写入，也不会读到半截 JSON。
4. **安全路径边界与云同步兼容（`definitions.py`）**
   - `ordinary_path` 在选定根目录下逐段检查 `lstat`，拒绝一切 symlink（`0xA000000C`）与 Windows junction（`0xA0000003`），同时允许 OneDrive 云同步重解析标签（`0x9000001A`）。（注：物理 OneDrive 环境尚未实机验证。）
5. **句柄锚定的交付物快照与目录清理（`invocation_windows_directory_preparation.py` + `deliverables.py`）**
   - 交付物采集通过 `held_read_file` 先以 `FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT` 锚定 `project_directory`，再逐级调用 `NtCreateFile(..., FILE_OPEN_REPARSE_POINT)` 拒绝中间 symlink/junction，最后 `ReOpenFile` 校验 `_identity` 一致并以 `FILE_SHARE_READ` 读取，阻止读取期间被改写或改名，并在读完前后复核 `fstat`（size、mtime、ino）。
   - Attempt 清理通过 `remove_held_directory` 绑定卷号与 128 位 FileId，拒绝重解析点与硬链接，两遍遍历验证后才逐个标记删除，避免竞态删错外部目录。

---

## 5. 本地目录布局与数据契约

### 5.1 项目根下的 `.runtime/` 布局

```text
<root>/
├── .agents/skills/agent-runtime-{usage,registration,test-run}/SKILL.md
├── .claude/skills/agent-runtime-{usage,registration,test-run}/SKILL.md
└── .runtime/
    ├── setup.json                                   # 已安装内置 Skill 的 SHA-256 记录
    ├── config.json                                  # provider_cli_paths / mcp_servers / attempt_workspace_root / release_stores / run_archive
    ├── execution_parameters/
    │   ├── workspace.json                           # 可选：工作区级默认 transport/model/effort/timeout
    │   └── workflows/<task_id>.json                 # 可选：任务级默认参数
    ├── tasks/<task_id>/v_<urlquoted_version>.json   # 不可变任务定义 + definition_sha256 + registration_order
    ├── requests/<request_id>.json (+ .lock)         # 幂等请求指纹与指向的 record_path
    ├── runs/<run_id>/
    │   ├── record.json                              # 规范本地运行记录 (runtime_run_record_v1)
    │   └── archive_receipt_<hex>.json               # test-run --archive 默认生成的回执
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

### 5.2 核心 JSON Schema 契约

| Schema 版本 | 来源 | 核心字段与语义约束 |
| --- | --- | --- |
| `runtime_run_record_v1` | `run_task` / `record.json` | `run_id`, `task_id`, `task_version`, `definition_sha256`, `request_id`, `status`（`running`/`completed`/`failed`/`cancelled`）, `persistence`（`"local"`）, `lease_scope`（`"record_lifetime"`）, `started_at_utc`, `ended_at_utc`, `model`, `effort`, `transport`, `observed_model`, `runtime_version`, `execution_host`（Runtime 自身 Python/OS）, `context_refs`（平面非秘密标量）, `usage`（`normalized_tokens_v1` 五计数器，缺失为 `null` 不猜零）, `output`, `failure_detail`, `process`, `execution_log`（含原始 base64 `raw_streams` 与 `model_observation_source`）, `attempt_workspaces`, `deliverables`, `deliverable_limits` |
| `runtime_local_runs_v1` | `inspect --list` / `list_local_runs` | `root`, `observed_at_utc`, `scanned`, `matched`, `has_more`, `runs`（含 `live_state`：`terminal`/`lease_held`/`lease_available_unknown_outcome`/`unknown` 及 `observation_reason`）, `unreadable`（损坏／非有限浮点隔离）, `without_record`（目录存在但暂无 `record.json`） |
| `runtime_tool_trace_v1` | `inspect --view tools` / `archive read --view tools` | `calls`（按 `(attempt_index, session_id, call_id)` 去重合并，含 `category`/`target_summary`/`status`/`is_error`/`exit_code`/`duration_seconds`/`call_observed`）, `denied_actions`（仅原生结构化拒绝）, `diagnostics`（Provider 启动／顶层错误）, `parse_warnings`, `truncated`, `attempts`, `interpretation_incomplete`, `summary` |
| `runtime_run_archive_receipt_v1` | `archive save` | `archive_id`, `archive_status`（`verified`/`write_failed`/`readback_failed`）, `error`, `run_status`, `run_id`, `workflow_execution_id`, `attempt_ids`, `scene_complete`（Attempt 与交付物全部完整才为 `true`）, `manifest_sha256`, `content_count`, `content_bytes`, `saved_at_utc` |
| `runtime_archive_list_v1` | `archive list` | `latest_per_run`, `has_more`, `archives`（只读元数据列，绝不读取 `manifest_json` 或 `archive_content.body`） |
| `runtime_run_archive_reading_v1` | `archive read` | `archive_id`, `reference_kind`（`receipt`/`archive_id`）, `verified: true`, `archived_at_utc`, `run_status`, `archive`, `record_inspection`, `extracted_to` |
| `runtime_run_archive_cleanup_v1` | `archive cleanup` | `archive_id`, `reference_kind`, `intent`（`query`/`cleanup`）, `archive_verified`, `run_status`, `attempts`（`deleted`/`cleanable`/`retained`/`deletion_failed`/`absent` + `retained_reasons`）, `complete` |

### 5.3 标准用量口径（`normalized_tokens_v1`）

| 计数器 | 含义 | Claude 计算方式 | Codex 计算方式 | Antigravity 计算方式 |
| --- | --- | --- | --- | --- |
| `input_tokens` | 总输入 token（含缓存） | `ordinary + cache_read + cache_creation`（缺任一项则为 `null`） | 原生 `input_tokens`（已含缓存） | 原生 `input_tokens`（已含缓存） |
| `ordinary_input_tokens` | 非缓存普通输入 | 原生 `input_tokens` | `input_tokens - cached - cache_write` | `input_tokens - cache_read` |
| `cache_read_tokens` | 缓存命中输入 | `cache_read_input_tokens` | `cached_input_tokens` | `cache_read_tokens` |
| `cache_creation_tokens` | 缓存写入输入 | `cache_creation_input_tokens` | `cache_write_input_tokens` | `null`（原生不报告） |
| `output_tokens` | 输出 token | `output_tokens` | `output_tokens` | `output_tokens` |

AGY 1.5.21 实测曾返回缓存读取数大于总输入数。遇到该矛盾时，归一化输入计数留 `null`，
原始 usage 与 `usage_diagnostics` 保留在 provider_log，输出计数仍保留；不猜测真实计费量，
也不因此丢弃已成功的模型结果。具体证据见 [Batch 5 说明](../docs/runtime_batch5.md)。

---

## 6. PostgreSQL 归档表结构与查询设计

保持**只插入、两表、最小权限**设计：应用角色仅需 `USAGE ON SCHEMA` 与两表上的 `SELECT, INSERT`。

### 6.1 表结构

1. **`<schema>.run_archive`**（一次归档一行）
   - 基础列：`archive_id`（PK，`^run_archive_[0-9a-f]{32}$`）、`archive_format`、`archived_at_utc`（`TIMESTAMPTZ`）、`run_status`、`workflow_execution_id`（历史 dev24 保留列，不与 `run_id` 混用）、`manifest_json`、`manifest_sha256`。
   - v0.3 新增 11 个可空查询列（原始记录的可重建投影，老行留 `NULL` 不自动回填）：
     `run_id TEXT`, `task_id TEXT`, `task_version TEXT`, `request_id TEXT`, `transport TEXT`, `model TEXT`, `effort TEXT`, `started_at_utc TIMESTAMPTZ`, `ended_at_utc TIMESTAMPTZ`, `input_tokens BIGINT`, `output_tokens BIGINT`。
   - 3 条复合索引：
     - `run_archive_task_time_idx (task_id, archived_at_utc DESC, archive_id DESC)`
     - `run_archive_status_time_idx (run_status, archived_at_utc DESC, archive_id DESC)`
     - `run_archive_run_id_idx (run_id, archived_at_utc DESC, archive_id DESC)`
2. **`<schema>.archive_content`**（每个归档文件一行）
   - `archive_id`（FK）、`content_path`（PK 组成：`record/execution_record.json` 与 `attempts/<attempt_id>/...`）、`size_bytes`（`CHECK (octet_length(body) = size_bytes)`）、`sha256`、`body BYTEA`。

### 6.2 升级兼容性与去重语义

- **原子升级**：`run_archive_upgrade_ddl(schema)` 返回**单条** `DO $runtime_archive_upgrade$ ... END` 语句：先 `LOCK TABLE ... IN ACCESS EXCLUSIVE MODE`，再加列前后两次核对 `information_schema.columns` 的 `udt_name` 与 `is_nullable='YES'`，最后 `CREATE INDEX IF NOT EXISTS`。即使在 autocommit 模式下执行也能保证全有或全无。
- **老库兼容**：老库升级前，`archive read` 仍可正常回读历史档案；执行新索引 `list` / `save` 遇到 PG `42703`（缺列）时，明确抛出 `RunArchiveSchemaUpgradeRequired` 提示由 owner 升级，绝不静默丢弃索引列。
- **`--latest-per-run` 语义**：先按 `((NULLIF(run_id, '') IS NULL), COALESCE(NULLIF(run_id, ''), archive_id))` 分组、按 `(archived_at_utc DESC, archive_id DESC)` 选出每个已知 `run_id` 的最新归档（历史无 `run_id` 行各自保留，不猜测身份），再在其上施加 `--task` / `--status` / `--since` / `--until` 等过滤条件；若指定了精确 `--run-id`，会安全下推到内层分组查询中。时间过滤均作用于**归档时间 `archived_at_utc`**（`since` 闭区间，`until` 开区间）。

---

## 7. 安全与上限预算一览

| 边界项 | 默认上限 | 越界或违规行为 |
| --- | --- | --- |
| 任务超时 `--run-timeout-seconds` | `1200s`（smoke `120s`），范围 `1..86400` | 启动前拒绝；setup --smoke 越界为 exit 2，test-run 取到有效定义后的越界校验为 exit 1 |
| 本地运行列表 `list_local_runs` | `10,000` 条目录 / `256 MiB` 总读取 | 显式抛 `ValueError`，不返回静默截断结果 |
| 工作区文件视图 `inspect --view files` | `10,000` 项 / `256 MiB` / 深度 `64` | 显式抛 `ValueError`；链接仅标注不跟随 |
| 工具轨迹视图 `extract_tool_trace` | `64 MiB` 解码 stdout / `100,000` 行 | 置 `truncated=true`、`interpretation_incomplete=true` |
| 交付物快照 `deliverables` | 最多 `64` 文件 / `30` 层路径 / 单文件 `64 MiB` / 总尝试 `256 MiB` | 声明违规在调用前拒绝；采集超限记 `DeliverableSizeLimitError` 且预算钳位在 `>=0`，不覆盖模型结果，阻止自动清理 |
| 调用方上下文 `context_refs` | 最多 `32` 键 / 键长 `64` / 字符串 `1024 B` / 总 JSON `16 KiB` | 拒绝嵌套对象、非有限浮点与常见明文凭据键名 |
| PG 归档列表 `archive list` | `limit` 范围 `1..1000`（默认 `50`） | 越界返回 exit 2；仅返回元数据，不读内容体 |
| CLI 退出码约定 | `0` 成功；`1` 执行／归档／清理／采集失败；`2` 参数错误；`130` 取消中断 | 详见 [docs/runbook.md](../docs/runbook.md) |

---

## 8. Batch 5 实施状态与剩余边界

- 已实现本地到期丢弃：默认只读预览，显式 `--apply` 后才清理停止、封存且到期的自有 Attempt。
  这项政策不验证归档，保留 canonical record 和项目；Runtime 不创建后台定时任务。
- 已实现新版任务定义单表 PG 存储，与两表运行归档分开。owner 执行 DDL，应用仅 SELECT/INSERT；
  同版本内容不可替换，selection 固定版本和摘要，latest 按可见 registration_order 选择。
- 已实现 AGY 原生项目 code_change；`mcp_data` 仍缺少验证通过的单次连接选择入口，不修改全局或项目配置绕过。
- 已实现 `inspect --providers` 与统一前置校验；保持三家现有许可范围，规则仍使用各家原生语法。

操作命令与数据格式集中在 [Batch 5 操作与边界](../docs/runtime_batch5.md)，实测记录见
[RESULTS.md](../tests/real/RESULTS.md)。不把尚未开放的 AGY MCP 标成已完成。
