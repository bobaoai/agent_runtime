# 模块 01：任务定义与版本注册表

- **对应源码**：`src/agent_runtime/definitions.py`、`src/agent_runtime/task_store.py`、`src/agent_runtime/legacy.py`
- **对外导出**：`TaskDefinition`、`register_task`、`load_task`、`task_from_source`、`task_selection`、`load_selection`、`PostgresTaskDefinitionStore`、`task_definition_ddl`、`open_task_store`、`postgres_task_selection`

---

## 1. 模块定位与边界

本子系统负责任务合同的**定义校验、不可变版本持久化、精确摘要选择与历史冻结定义只读兼容**。

- **拥有**：`TaskDefinition` 校验规则、规范 JSON 与 SHA-256 摘要计算、安全路径与文件名校验（`safe_name` / `ordinary_path`）、本地原子文件写入与锁（`atomic_write` / `exclusive_file`）、本地 `.runtime/tasks/` 注册表、PostgreSQL 单表 `task_definition` 存储，以及 `0.2.0.dev24` 单模块定义的只读转换。
- **不拥有**：模型／effort／超时选择（属于执行引擎 `runtime.py`）、自动版本迁移、数据库 DDL 自动执行或本地与 PG 之间的静默镜像同步。

---

## 2. 核心数据模型：`TaskDefinition`

`TaskDefinition` 是不可变（`frozen=True`）数据类，字段及强校验规则如下：

| 字段 | 类型 | 校验约束 |
| --- | --- | --- |
| `task_id` | `str` | `safe_name`：`^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$`，禁止尾点／尾空格及 Windows 保留设备名（`CON`/`PRN`/`AUX`/`NUL`/`COM0-9`/`LPT0-9`） |
| `version` | `str` | 非空、去空白后非空、长度 `1..128`、禁止 `\x00`/`\r`/`\n` |
| `prompt` | `str` | 非空、去空白后非空 |
| `input_schema` / `output_schema` | `dict` | 必须为 `type == "object"` 的合法 JSON Schema Draft 2020-12；经 `iter_json_schema_nodes` 遍历禁止任何非本地 `$ref`（必须以 `#` 开头） |
| `preset` | `str` | 必须是 `structured_output`、`file_review`、`code_change`、`mcp_data` 之一 |
| `mcp_connections` | `tuple[str, ...]` | 与 `preset == "mcp_data"` 互为充要条件；每项匹配 `^[A-Za-z0-9_-]{1,128}$` |
| `output_mode` | `str` | `native_structured_output` 或 `prompt_only_json` |
| `metadata` | `dict` | 可严格 JSON 序列化（拒绝 `NaN`/`Infinity`） |

**规范哈希计算**：`json_bytes(task.as_dict())` 使用 `ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False` 编码为 UTF-8 字节后取 SHA-256 十六进制小写摘要（`task.sha256`）。

---

## 3. 双存储后端设计

### 3.1 本地不可变注册表（`definitions.py`）

- **存储布局**：`root/.runtime/tasks/<task_id>/v_<urlquote(version)>.json`，并发写入通过兄弟锁文件 `.runtime/tasks/<task_id>.lock`（`exclusive_file` 持有 OS 排他锁）串行化。
- **不可变语义**：
  - 若目标文件已存在，读取后比对 `definition_sha256` 与 `definition` 内容：完全一致则幂等返回；存在任何差异则抛 `ValueError("task version already exists with different content")`。
  - 首次写入时计算 `registration_order = max(已有顺序) + 1`，通过 `atomic_write`（临时文件 + `fsync` + Windows POSIX 替换）落盘。
- **读取顺序（`load_task`）**：优先读取 `.runtime/tasks/<task_id>/`（指定 `version` 精确加载，未指定时按最大 `registration_order` 取最新），核验 `schema_version`、`task_id`、`version` 与 `definition_sha256`；若未命中，则按只读顺序回退查找冻结的 `dev24` `.runtime/workflow/` 与 `.runtime/module/`。

### 3.2 PostgreSQL 单表任务库（`task_store.py`）

- **表结构（由数据库 Owner 通过 `task_definition_ddl` 创建）**：
  - 单表 `<schema>.task_definition`：联合主键 `(task_id, task_version)`、`definition_json TEXT NOT NULL`、`definition_sha256 TEXT NOT NULL CHECK (~ '^[0-9a-f]{64}$')`、`registration_order BIGINT GENERATED ALWAYS AS IDENTITY`；
  - 复合索引 `task_definition_latest (task_id, registration_order DESC)`；
  - 应用角色仅授予 `USAGE ON SCHEMA` 与 `SELECT, INSERT`（`GENERATED ALWAYS AS IDENTITY` 序列由表 Owner 权限推进，应用角色无需序列授权，亦无 `UPDATE`/`DELETE`/`ALTER` 权限）。
- **并发幂等注册（`PostgresTaskDefinitionStore.register`）**：
  1. 在单个事务内执行 `INSERT INTO ... ON CONFLICT (task_id, task_version) DO NOTHING`；
  2. 紧随执行 `SELECT definition_json, definition_sha256 WHERE task_id=%s AND task_version=%s`；
  3. 在 PostgreSQL 默认 `READ COMMITTED` 下，并发同键写入会等待先写事务提交／回滚；比对 `(definition_json, definition_sha256)` 完全一致则幂等返回，不一致则抛 `ValueError` 且不执行 `UPDATE`。
- **`latest` 语义（`PostgresTaskDefinitionStore.load`）**：省略 `version` 时按 `ORDER BY registration_order DESC LIMIT 1` 返回当前事务快照可见的最大分配序号记录——不按语义化版本字符串排序，也不等价于事务提交先后。
- **命名绑定与密钥防泄漏（`open_task_store`）**：
  - 复用 `root/.runtime/config.json` 中的 `release_stores.<name>`，store 名称校验规则统一为 `^[a-z0-9_-]{1,64}$`（逻辑绑定键，不套用 Windows 文件名保留字限制，因此允许 `aux`、`-shared` 等配置合法名称）；
  - 启动前检查 `database_url_env` 绝不与 `HOST_PLATFORM.provider_environment(...)` 或任意 `mcp_servers.*.*.environment_keys` 大小写不敏感重叠，杜绝数据库连接串透传给模型或 MCP 子进程；
  - 绝不向本地 `.runtime/tasks/` 写镜像。

---

## 4. 精确选择文件（Selection）与源导入

| 类型 | Schema 版本 | 绑定字段 | 跨项目便携性 |
| --- | --- | --- | --- |
| 本地 Selection | `runtime_task_selection_v1` | `root` + `task_id` + `version` + `definition_sha256` | 绑定本机 `root`（大小写归一化校验），防跨根误读 |
| PG Selection | `runtime_postgres_task_selection_v1` | `store` + `task_id` + `version` + `definition_sha256` | 不绑定 `root`；任意配置了同名 `release_stores` 的项目均可读取并校验内容摘要 |
| 历史 dev24 Selection | `runtime_definition_selection_v1` | `workflow_release_ref/sha256` + `module_release_ref/sha256`（可选 `release_store`） | 只读兼容，不自动升级 |

`task_from_source` 支持从已保存的 `runtime_task_definition_v1` 或历史 `module_registration.json`（`v2`/`v3`/`v4`，配合同目录 `prompt.md` 与 Schema 文件，经 `ordinary_path` 防止路径逃逸）构造并校验 `TaskDefinition`。

---

## 5. 历史 `0.2.0.dev24` 只读兼容（`legacy.py`）

- **`read_legacy_task`**：逐级验签 `workflows` → `modules` → `prompt_bundles` → `schema_assets` 的内容哈希，明确拒绝多节点 Workflow，按旧版 `execution_requirements` 推导对应 Preset 与 `mcp_connections` 并生成通过校验的 `TaskDefinition`。
- **`load_postgres_task`**：在单个 `SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY` 事务中一次性读取旧版 5 张发布表快照，校验 `database_url_env` 同样不透传给 Provider/MCP，并在内存中验签转换，绝不修改或迁移旧库。
- **`load_raw_definition`**：供 `agent-runtime-registry load --raw` 以纯数据形式检视已退役的多节点 Workflow 或 Module 原始 JSON。

---

## 6. 公共安全原语（供全包复用）

- **`parse_json`**：自定义 `parse_constant` 与 `parse_float`，拒绝一切 `NaN`/`Infinity` 非有限数字，防止非法 JSON 污染记录或跨语言解析。
- **`ordinary_path(path, root=...)`**：对选定路径或 `root` 下每一级目录调用 `lstat`，拒绝一切符号链接（`0xA000000C`）与 Windows Junction（`0xA0000003`），同时兼容 OneDrive 云同步重解析标签，最后校验 `resolve(strict=True)` 仍在 `root` 内。
- **`atomic_write(path, body)`**：同目录 `mkstemp` → 完整写入 + `flush` + `os.fsync` → Windows 调用 `replace_file`（`FileRenameInfoEx` POSIX 替换语义），遇杀毒／索引器短暂占用最多重试 6 次（每次 20 ms），异常时清理临时文件，保证磁盘上永远只有完整旧版本或完整新版本。
