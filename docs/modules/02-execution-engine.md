# 模块 02：单次执行引擎与幂等控制

- **对应源码**：`src/agent_runtime/runtime.py`、`src/agent_runtime/call_inputs.py`
- **对外导出**：`run_task`、`check_task`（参数解析仍可经 runtime.execution_options 读取）

---

## 1. 模块定位与边界

`runtime.py` 是单次任务调用的总控编排器，负责将“一份已校验的 `TaskDefinition` + 一份输入 JSON + 执行参数”转化为一次完整、可中断、不可重复执行未知副作用的原生 CLI 运行，并产出权威的 `runtime_run_record_v1`。

- **拥有**：四层参数解析与来源记录、前置资源与路径重叠校验、`request_id` 排他锁与幂等复用、连续 Attempt 租约生命周期管理、最小子进程环境构造、双阶段（初始 `running` → 终态）记录发布与封存调度。
- **不拥有**：具体 CLI 参数拼接与事件解析（委托给模块 03 `providers.py`）、底层 OS Job/文件锁实现（委托给模块 04 `invocation/`）、交付物逐文件复制算法（委托给模块 05 `deliverables.py`）。

---

## 2. 执行参数四层解析与来源取证（`execution_options`）

解析 `transport_kind`、`model_id`、`reasoning_profile`、`run_timeout_seconds` 四项参数，并同步记录每项的来源 `{layer, file}`：

```mermaid
flowchart LR
    L4["4. default<br/>claude_cli / opus-5[1m] / xhigh / 1200s"] --> L3["3. workspace<br/>.runtime/execution_parameters/workspace.json"]
    L3 --> L2["2. workflow<br/>.runtime/execution_parameters/workflows/<task_id>.json"]
    L2 --> L1["1. call<br/>本次 CLI / API 显式实参"]
    L1 --> Out["有效参数值 + execution_parameter_sources"]
```

**关键校验不变量**：
1. 配置文件仅接受 `schema_version` 为 `runtime_execution_parameters_v1` 或 `v2`，且拒绝任何未知字段与显式 `null`。
2. **防跨 Provider 张冠李戴**：如果某层配置文件声明了不同的 `transport_kind` 及其 `model_id`/`reasoning_profile`，在较高层切换了 `transport_kind` 但未同步覆盖模型或 effort 时，直接抛 `ValueError`（超时 `run_timeout_seconds` 与 Provider 无关，允许跨层继承）。
3. `codex_cli` 与 `antigravity_cli` 无内置默认模型与 effort，必须显式提供；`run_timeout_seconds` 必须为 `1..86400` 的整数。
4. `_sources` 仅在全部校验通过后填充；写入初始 `running` 记录的 `execution_parameter_sources` 与 `run_timeout_seconds`，因此即便后续执行失败或取消，也能还原本次解析来源与超时预算。

---

## 3. 前置校验与 `request_id` 幂等状态机

dev5 的 `prepare_inputs` 供 run/check 共用，在触碰 Attempt 或拉起 Provider 前完成以下输入校验；`check_task` 还会执行只读的 `resolve_startup`，不占用请求锁：
1. 校验 `deliverables`（含父目录大小写冲突）、`context_refs`、交付物字节上限与 `project_directory` 存在性；
2. 深拷贝并校验 `TaskDefinition` 与 `Draft202012Validator(task.input_schema).validate(input_payload)`；
3. 执行 `execution_options` 与 `validate_provider_request`（确保 Preset、输出模式、原生项目与命令许可合法）；
4. 校验资源合法性：项目类 Preset 必有 `project_directory`、非项目类拒绝 `project_directory`、原生项目拒绝材料包与额外依赖、`structured_output` 拒绝一切文件／命令资源；
5. 只读加载 config，校验项目与依赖目录边界，以及显式业务环境的类型、保留名与定义库 DSN 约束；
6. 构造请求指纹 `identity`（含 `definition_sha256`、`input_sha256`、`options`、`project_directory`、`native_project`、`codex_execution_mode`、`command_permits`、`material_files` 哈希列表、`read_only_dependencies`、`cli_path`，以及存在时的 `context_refs`、`deliverables`、`deliverable_limits`），经 `json_bytes` 往返确保跨进程可精确比对。

显式业务环境非空时，值的规范化摘要加入请求指纹，原值不写入索引。已有终态请求仍直接重放；新调用在建 Attempt 前解析 MCP/必需环境/原生程序并做 setup 写前检查，通过后才应用 setup。静态检查只执行读前检查，不能替代登录门禁或预占执行条件。

### `request_id` 幂等判定规则（在 `.runtime/requests/<request_id>.lock` 排他锁内执行）

| 现有状态 | 判定行为 |
| --- | --- |
| `<request_id>.json` 不存在 | 分配全新 `run_id` 与 `attempt_id`，进入新执行流程 |
| 存在，但 `previous["request"] != identity` | 抛 `ValueError`（拒绝以同一 `request_id` 复用不同输入或配置） |
| 存在，指向记录的 `request_id` 或 `definition_sha256` 不匹配 | 抛 `ValueError`（拒绝损坏或篡改的索引） |
| 存在，但记录为 `running` 或 `process.stop_confirmed != True` | 抛 `RuntimeError`（前次结果未知，**绝不自动重试**） |
| 存在，且终态 + `stop_confirmed == True` | **直接返回已保存的原记录**（不启动 CLI，不重抓交付物，不追填缺失的新版字段） |

---

## 4. 连续租约与单次调用编排

一旦通过幂等检查，`run_task` 进入单次执行主循环，全程由 `with lease_attempt_workspace(attempt):` 持有连续排他租约（并在记录中写入 `lease_scope="record_lifetime"`）：

1. **前置持久化**：先原子写入初始 `record.json`（`status="running"`、`process={"stop_confirmed": False}`），再写入 `request_path` 索引，确保外部观察者绝不会看到悬空索引。
2. **临时目录与材料准备**：
   - 创建两个受 ACL 保护的私有临时目录：`runtime_cli_`（绑定为子进程 `TEMP`/`TMP`/`TMPDIR`/`CLAUDE_CODE_TMPDIR`）与 `runtime_control_`（存放私有 `mcp.json` / `schema.json` / `settings.json`）；若子进程未确认停止（`retain=lambda: not log["stop_confirmed"]`），退出时自动保留而非删除。
   - 创建 `attempt/scratch/`，将只读材料写入 `attempt/materials/` 并记录 `before_materials`（哈希＋属性快照）。
3. **最小化子进程环境构建**：
   - 与 setup 探针共用 `provider_environment`：按 `PROVIDER_ENVIRONMENT_KEYS` 过滤基础环境，Claude 保留 CLAUDE_CONFIG_DIR，Codex 保留 CODEX_HOME/CODEX_CA_CERTIFICATE；所选 Provider 的显式账号目录须非空绝对路径，Codex 未设时统一固定默认值；
   - 使用启动前已经校验的业务显式变量与所选 MCP environment_keys；缺值/冲突已被拒绝，environment_selection 记录名字和来源；
   - 强制将当前 Runtime Python 所在目录置于 `PATH` 首位，并设 `PYTHONDONTWRITEBYTECODE=1`；
   - **绝不透传**未声明的宿主密钥、`release_stores` DSN 变量或业务凭据。
4. **可执行文件解析与探活**：
   - 优先级：调用显式 `cli_path` → `config.provider_cli_paths` → `HOST_PLATFORM.resolve_cli_program`（仅查找原生 `.exe`）→ Antigravity 额外检查 `%LOCALAPPDATA%\agy\bin\agy.exe`。
   - 先运行 `[program, "--version"]` 记录 `cli_version`（受共享 `deadline` 与 `cancel_requested` 约束）；Codex 另在启动前执行两轮 `mcp list --json` 核验并显式禁用未声明的宿主 MCP。
5. **写入配置与提示词现场**：更新 `record["configuration"] = call.configuration`（含 `mcp_connection_sha256`），将 `input.json`、`prompt.txt` 与更新后的 `record.json` 落盘，随后拉起原生 CLI。
6. **结果校验与异常归因**：
   - 校验子进程退出码为 `0`；
   - 复核 `HOST_PLATFORM.material_tree_state(material_dir) == before_materials`，防止只读材料被意外篡改或解除只读位；
   - 调用 `parse_response` 解析原生输出与 `normalized_tokens_v1` 用量（Codex 经 `normalize_codex_native_output` 还原可选空值字段），再用 `Draft202012Validator(task.output_schema).validate(output)` 严格校验最终结果；
   - 任何异常或 `KeyboardInterrupt` / `CliProcessInterrupted` 均被捕获转为 `failed` 或 `cancelled`，精确记录 `stop_confirmed`、`cleanup_error`、`exit_code`、`stop_reason` 与 `raw_streams`。
7. **停止后交付物采集、封存与双写发布**：
   - 若声明了 `deliverables`：当未取消且 `stop_confirmed == True` 时调用 `capture_deliverables`（取消或停止未确认时跳过并记明 `skip_reason`）；采集失败不影响模型输出。
   - 若 `stop_confirmed == True`：在**同一把锁内**调用 `_seal_attempt_workspace_locked` 写入 `.agent_runtime_attempt_seal.json`（冲突时记 `seal_error` 但仍继续发布终态记录，绝不丢失终态事实）。
   - 序列化最终 `snapshot = json_bytes(record)`，先后原子写入 `attempt/archive/execution_record.json` 与 `.runtime/runs/<run_id>/record.json`，最后释放连续租约。
