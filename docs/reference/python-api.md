# Python API 权威参考手册

`agent_runtime` 顶层包通过惰性 `__getattr__` 导出 **26 个**公共符号（`__all__`）。直接 `import agent_runtime` 仅依赖 Python 标准库，不会提前加载 `jsonschema` 或可选依赖 `psycopg`。源码内全部公共函数与类的 docstring 保持英文原样。

---

## 1. 任务定义与注册（本地 + PostgreSQL）

### 1.1 本地定义与选择（`agent_runtime.definitions`）

| 符号 | 签名概要 | 返回值与关键异常 |
| --- | --- | --- |
| `TaskDefinition` | `@dataclass(frozen=True) TaskDefinition(task_id, version, prompt, input_schema, output_schema, preset="structured_output", mcp_connections=(), output_mode="native_structured_output", metadata={})` | 提供 `.validate()`、`.as_dict()`、`.sha256`、`TaskDefinition.from_dict(doc)`；Schema 违规或 Preset/MCP 不匹配抛 `ValueError` |
| `register_task` | `register_task(root: Path, task: TaskDefinition) -> dict` | 返回 `{"task", "path", "selection"}`；同版本同内容幂等，同版本不同内容抛 `ValueError` |
| `load_task` | `load_task(root: Path, task_id: str, version: str \| None = None) -> TaskDefinition` | 优先读 `.runtime/tasks/`，回退只读兼容 `dev24` 定义；缺失抛 `FileNotFoundError`，哈希失配抛 `ValueError` |
| `task_from_source` | `task_from_source(source: Path, *, version: str, preset=None, task_id=None, mcp_connections=None) -> TaskDefinition` | 目录/registration 来源省略 preset 时仍用 file_review；原生定义先验封套/声明摘要，再应用版本。其他显式参数必须与文件一致，否则拒绝；None 与显式空连接分开。 |
| `task_selection` | `task_selection(root, task) -> dict` | 生成绑定本机 `root` 的 `runtime_task_selection_v1` 字典 |
| `load_selection` | `load_selection(root, selection) -> TaskDefinition` | 接收路径或字典，支持本地 Selection、PG Selection 与历史 dev24 Selection，强制核验内容摘要 |

### 1.2 PostgreSQL 单表任务定义（`agent_runtime.task_store`，需 `[postgres]`）

| 符号 | 签名概要 | 返回值与关键异常 |
| --- | --- | --- |
| `task_definition_ddl` | `task_definition_ddl(schema="runtime_definitions", *, grant_role=None) -> tuple[str, ...]` | 返回由数据库 Owner 执行的建表、索引与最小权限（`USAGE` + `SELECT, INSERT`）SQL 元组 |
| `PostgresTaskDefinitionStore` | `PostgresTaskDefinitionStore(connection_factory, *, schema="runtime_definitions")` / `.from_dsn(dsn, *, schema=...)` | 提供 `.register(task) -> TaskDefinition`（并发幂等，内容变化抛 `ValueError`）与 `.load(task_id, version=None) -> TaskDefinition`（缺失抛 `FileNotFoundError`，篡改抛 `ValueError`） |
| `open_task_store` | `open_task_store(root, name) -> PostgresTaskDefinitionStore` | 解析 `config.json` 的 `release_stores[name]`（`^[a-z0-9_-]{1,64}$`），拦截会透传给 Provider/MCP 的环境变量 |
| `postgres_task_selection` | `postgres_task_selection(store_name, task) -> dict` | 生成不绑定本机根的跨项目 `runtime_postgres_task_selection_v1` |

---

## 2. 环境准备与配置（`agent_runtime.foundation.foundation_environment_setup`）

| 符号 | 签名概要 | 返回值与关键异常 |
| --- | --- | --- |
| `setup_runtime` | `setup_runtime(root: Path) -> tuple[Path, ...]` | 幂等安装／升级 3 个内置操作 Skills 并写入 `.runtime/setup.json`；发现未受管的同名本地改写抛 `ValueError` 且不写入；返回实际变更路径元组 |
| `load_runtime_config` | `load_runtime_config(root: Path) -> dict[str, object]` | 只读解析 `root/.runtime/config.json`（缺失时返回默认结构），返回 `provider_cli_paths`、`read_only_dependencies`、`attempt_workspace_root`、`mcp_servers`、`release_stores`、`run_archive` |

`setup_runtime()` 只负责 Runtime 根的操作 Skills 与托管文件，**不发现原生程序、不探测登录，也不返回 setup CLI 的 providers 报告**。需要准备/登录事实时，调用同一安装环境的 `agent-runtime-setup`；不要把 Python 函数返回的路径元组当作登录门禁。版本、账号环境、准备与执行的衔接见 [外部接入合同](call-inputs.md)。

---

## 3. 单次任务执行与 Provider 能力（`agent_runtime.runtime` / `agent_runtime.providers`）

### `run_task`

```python
run_task(
    root: Path,
    task: TaskDefinition,
    input_payload: dict,
    *,
    transport=None,
    model=None,
    effort=None,
    timeout=None,
    cli_path=None,
    project_directory=None,
    native_project=False,
    codex_execution_mode=None,
    command_permits=(),
    material_root=None,
    materials=(),
    read_only_dependencies=(),
    request_id=None,
    cancel_requested=None,
    progress_observer=None,
    deliverables=(),
    context_refs=None,
    max_deliverable_bytes=64 * 1024 * 1024,
    max_deliverable_total_bytes=256 * 1024 * 1024,
    agent_environment=None,
    process_runner=run_cli_process,
) -> dict
```

- **返回值**：权威 `runtime_run_record_v1` 字典（同时落盘在 `record["record_path"]` 与 Attempt 副本中），包含 `status`、`output`、`failure_detail`、`usage`、`usage_format`、`run_timeout_seconds`、`execution_parameter_sources`、`configuration`（含 `mcp_connection_sha256`）、完成最终组装时的 `launch`（[启动内容契约](launch.md)）、`execution_host`、`context_refs`、`process`、`execution_log`、`attempt_workspaces` 及声明时的 `deliverables` / `deliverable_limits`。
- **关键异常**：前置参数／Schema／路径／`request_id` 冲突抛 `ValueError`；`request_id` 对应前次运行仍在执行或停止未确认抛 `RuntimeError`；进程运行期失败、超时与取消被记录在返回字典中而非直接上抛。

`agent_environment` 是显式字符串映射；新记录的 `environment_selection` 只保存名字、来源和选择者。Codex 执行模式省略时仍为 host，其他 Provider 不接受显式 Codex 专属选项。

`CLAUDE_CONFIG_DIR` / `CODEX_HOME` 从 Runtime 进程的系统环境绑定，不是 `agent_environment` 的业务键；不同账号并发时由宿主隔离进程环境。原始记录还保存 `runtime_version` 与原生 CLI 版本；各项准备/执行事实的准确字段路径见 [运行事实字段表](call-inputs.md#运行事实的公开字段)。

本次候选新运行还返回并持久化 `tool_trace`（v2），包括失败和取消时的已捕获事实。投影失败只在该字段中标为解释不完整，不替换原运行 status/failure_detail；完整字段见 [执行事实合同](tool-trace.md)。

### `check_task`

`check_task(root, task, input_payload, ...)` 接收上述执行输入参数，但不接收执行器、取消回调或进度回调。它与 run_task 共用校验，返回 `runtime_call_check_v1` 的 `valid/errors/environment_selection`，不创建运行现场或调用 Provider；登录仍由调用方先确认。selection 通过现有 `load_selection` 加载。完整字段和限制见 [调用输入与静态检查](call-inputs.md)。

### `provider_capabilities`

```python
provider_capabilities() -> dict[str, dict]
```

- 返回 `claude_cli`、`codex_cli`、`antigravity_cli` 各自支持的 `presets`、`native_project_presets`、`output_modes`、`command_permit_syntax`、`sandbox_default`（及 `antigravity_cli` 的 `limitations`），与 `validate_provider_request` 保持单一真相源。

---

## 4. 本地观测、工具轨迹与到期丢弃（`agent_runtime.run_records` / `agent_runtime.trace`）

| 符号 | 签名概要 | 说明 |
| --- | --- | --- |
| `inspect_test_run_record` | `inspect_test_run_record(record, *, view="summary", max_entries=10000, max_bytes=256*1024*1024, max_depth=64) -> dict` | `record` 可为字典或文件路径；`view` 取 `summary`/`output`/`log`/`files`/`tools`/`launch`；返回 `runtime_test_run_inspection_v1` |
| `list_local_runs` | `list_local_runs(root, *, task_id=None, status=None, transport=None, limit=50, max_records=10000, max_bytes=256*1024*1024) -> dict` | 只读扫描 `.runtime/runs/*/record.json`，返回 `runtime_local_runs_v1`（Windows 非抢占探测连续租约） |
| `extract_tool_trace` | `extract_tool_trace(record, *, max_bytes=64*1024*1024, max_events=100000) -> dict` | 新记录只读已保存 `tool_trace`（v2）；历史缺字段记录沿原 v1 只读提取。损坏/未知保存字段明确失败，不回退。字段见 [执行事实合同](tool-trace.md) |
| `discard_local_attempts` | `discard_local_attempts(root, *, retention_seconds, query=True, retention_hold=False, task_id=None, max_records=10000, max_bytes=256*1024*1024) -> dict` | 显式本地到期丢弃（`archive_check="not_performed"`）；默认 `query=True` 只读预览，`query=False` 在排他租约内复核完整归属后清理过期自有 Attempt |

---

## 5. PostgreSQL 运行归档与恢复（`agent_runtime.archive`，需 `[postgres]`）

| 符号 | 签名概要 | 说明 |
| --- | --- | --- |
| `run_archive_ddl` | `run_archive_ddl(schema="runtime_archive", *, grant_role=None) -> tuple[str, ...]` | Owner 执行的新建两表、索引与最小权限 SQL |
| `run_archive_upgrade_ddl` | `run_archive_upgrade_ddl(schema="runtime_archive") -> tuple[str, ...]` | Owner 执行的**单语句原子升级** `DO` 块（加锁 + 类型/可空性双检 + 加 11 列 + 建 3 索引） |
| `PostgresTestRunArchiveStore` | `PostgresTestRunArchiveStore(connection_factory, *, schema="runtime_archive")` / `.from_dsn(database_url, *, schema=..., connect_timeout=8)` | 提供 `.write_archive(...)`、`.read_archive(archive_id)`、`.list_archives(...)`；每次调用独立开连接 |
| `save_test_run_archive` | `save_test_run_archive(root, record, *, receipt_out, store=None) -> dict` | 校验交付物与 Attempt 现场，写入 PG 后用新连接全量验签回读并独占写回执 |
| `list_test_run_archives` | `list_test_run_archives(root, *, store=None, run_id=None, request_id=None, task_id=None, status=None, transport=None, model=None, since=None, until=None, limit=50, latest_per_run=False) -> dict` | 仅查元数据索引列，返回 `runtime_archive_list_v1` |
| `read_test_run_archive` | `read_test_run_archive(root, receipt=None, *, archive_id=None, view="summary", extract_to=None, store=None) -> dict` | 凭 `receipt` 或 `archive_id` 验签回读，支持 `extract_to` 字节级恢复至新目录 |
| `cleanup_test_run_archive` | `cleanup_test_run_archive(root, receipt=None, *, archive_id=None, query=False, retention_hold=False, store=None) -> dict` | 每次重新从 PG 验签并校验现场与交付物未变更，仅清理自有 Attempt |

> **自定义异常（可从 `agent_runtime.archive` 导入）**：`RunArchiveVerificationError`（归档哈希／大小／交付物校验失败）、`RunArchiveCredentialError`（`wscred` 客户端错误，携带 `.error_code`）、`RunArchiveSchemaUpgradeRequired`（老库缺索引列，需 Owner 升级）。另：`open_configured_run_archive` 也可从 `agent_runtime.archive` 直接导入。
