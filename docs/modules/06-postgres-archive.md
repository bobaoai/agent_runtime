# 模块 06：PostgreSQL 只插入归档与恢复

- **对应源码**：`src/agent_runtime/archive.py`
- **对外导出**：`PostgresTestRunArchiveStore`、`RUN_ARCHIVE_FORMAT`、`RunArchiveCredentialError`、`RunArchiveVerificationError`、`RunArchiveSchemaUpgradeRequired`、`run_archive_ddl`、`run_archive_upgrade_ddl`、`open_configured_run_archive`、`save_test_run_archive`、`list_test_run_archives`、`read_test_run_archive`、`cleanup_test_run_archive`

---

## 1. 模块定位与安全不变量

`archive.py` 是独立于业务库与执行引擎的**只插入证据归档层**，同时提供 CLI 入口 `agent-runtime-archive`（`save` / `list` / `read` / `cleanup`）。

**五条核心不变量**：
1. **运行结果与归档结果分离**：归档成功不改变失败运行的 `run_status`；归档失败也绝不触发重新执行模型。
2. **写后独立连接全量回读**：`save` 提交后必须通过 `connection_factory` 打开全新连接重新拉取 manifest 与全部文件内容并逐字节核验 SHA-256，全部通过才标 `verified`。
3. **只插入、最小权限、零运行时 DDL**：应用角色仅需 `USAGE ON SCHEMA` 与两表 `SELECT, INSERT`；所有业务入口绝不执行 DDL。
4. **错误脱敏**：`_safe_error` 屏蔽所有 `psycopg` 异常正文（`detail=None`，仅保留 `error_type` 与 `sqlstate`），防止数据库消息回显连接串或凭据细节。
5. **只清理已核验的自有 Attempt**：`cleanup` 永不信任本地回执状态，每次均从 PG 重新全量校验归档，并比对现场文件集与交付物完整性后，才把自有 Attempt 目录交给 `maintain_attempt_workspaces`。

---

## 2. 数据库表结构与原子升级 DDL

### 2.1 两表模型（`run_archive_ddl`）

- **`<schema>.run_archive`**（一档一行）：
  - 主键 `archive_id TEXT`（约束 `^run_archive_[0-9a-f]{32}$`）；
  - 核心列：`archive_format`、`archived_at_utc TIMESTAMPTZ DEFAULT now()`、`run_status`、`workflow_execution_id`（历史兼容列）、`manifest_json`、`manifest_sha256 CHAR(64)`；
  - 11 个可空元数据查询列：`run_id`, `task_id`, `task_version`, `request_id`, `transport`, `model`, `effort`, `started_at_utc`, `ended_at_utc`, `input_tokens`, `output_tokens`；
  - 3 条复合索引：`(task_id, archived_at_utc DESC, archive_id DESC)`、`(run_status, archived_at_utc DESC, archive_id DESC)`、`(run_id, archived_at_utc DESC, archive_id DESC)`。
- **`<schema>.archive_content`**（一文件一行）：
  - 联合主键 `(archive_id, content_path)`，外键引用 `run_archive(archive_id)`；
  - `size_bytes BIGINT CHECK (size_bytes >= 0)`、`sha256 CHAR(64)`、`body BYTEA`，且 `CHECK (octet_length(body) = size_bytes)`。

### 2.2 单语句原子升级（`run_archive_upgrade_ddl`）

为兼容旧版无索引列库并防止 `autocommit` 下的半升级状态，返回**单条** `DO $runtime_archive_upgrade$ BEGIN ... END` 匿名块：
1. `LOCK TABLE <schema>.run_archive IN ACCESS EXCLUSIVE MODE`；
2. 核对 `information_schema.columns` 中已有同名列的 `udt_name` 与 `is_nullable='YES'`（类型或非空冲突立即 `RAISE EXCEPTION` 回滚）；
3. `ALTER TABLE ... ADD COLUMN IF NOT EXISTS ...`（老行保留 `NULL`）；
4. 再次核对全部 11 列类型与可空性；
5. `CREATE INDEX IF NOT EXISTS` 创建 3 条复合索引。

应用侧在执行索引写／查询时捕获 PostgreSQL SQLSTATE `42703`（未定义列），明确抛出 `RunArchiveSchemaUpgradeRequired`。

---

## 3. 中央凭据绑定（`open_configured_run_archive`）

- 从 `root/.runtime/config.json` 读取已校验的 `run_archive`（`host`, `port`, `database`, `user`, `schema`, `password_credential`）。
- 每次建立连接时，以隐藏窗口子进程调用已安装的 `wscred.exe get <password_credential>`，仅将密码直接传给 `psycopg.connect(..., options="-c client_encoding=UTF8 -c timezone=UTC")`，绝不落盘、绝不写入回执或 stderr；失败仅抛出携带标准错误码（`LOGIN_REQUIRED` / `SERVICE_UNAVAILABLE` / `NOT_FOUND` / `INVALID_REQUEST` / `STORAGE_ERROR`）的 `RunArchiveCredentialError`。
- 另保留 `PostgresTestRunArchiveStore.from_dsn` 与 `PostgresTestRunArchiveStore(connection_factory)`，支持隔离测试与自定义宿主连接池。

---

## 4. 四大核心操作流程

### 4.1 归档保存与回执签发（`save_test_run_archive`）

1. 校验 `receipt_out` 是已存在目录中的新文件、记录包含 `status` 且 `persistence in {"local", "not_requested"}`。
2. 采集 Attempt 现场（`_capture_attempts`）：核验每个 `attempt_id` 位于本根 `attempt_workspace_root` 下且归属标记匹配；排除 `.agent_runtime_attempt.json` / `.agent_runtime_attempt_seal.json` 两个控制文件；不跟随符号链接／重解析点（发现时记入 `unarchived_entries` 并置 `scene="incomplete"`）。
3. 调用 `verify_deliverables(document, files)` 确认全部 `captured` 交付物快照与记录哈希一致（缺损或被篡改则直接拒绝写入 PG）。
4. 单事务写入 `run_archive` 与全部 `archive_content`（含 `record/execution_record.json` 与 `attempts/<attempt_id>/...`），失败记 `archive_status="write_failed"`。
5. 写入提交后用全新连接调用 `store.read_archive(archive_id)` + `_verified(...)`（核对 manifest SHA-256、全部文件路径集、每文件字节长与 SHA-256 及交付物一致性），失败记 `archive_status="readback_failed"`，成功记 `verified`。
6. 独占写入（`"x"` 模式）JSON 回执文件并记录 `archive_host`（归档机环境，区别于原运行机的 `execution_host`）。

### 4.2 元数据目录查询（`list_test_run_archives`）

- 仅查询 `run_archive` 的元数据列，**绝不读取 `manifest_json` 或 `archive_content.body`**；分页采用 `LIMIT limit + 1` 精确判定 `has_more`。
- `--latest-per-run` 语义：先按 `((NULLIF(run_id, '') IS NULL), COALESCE(NULLIF(run_id, ''), archive_id))` 分区，取 `(archived_at_utc DESC, archive_id DESC)` 第一条（无 `run_id` 的老档案各自独立保留），**再**在其结果上施加 `--task` / `--status` / `--since` / `--until` 等过滤条件（指定精确 `--run-id` 时安全下推至内层）；时间过滤统一针对 `archived_at_utc`（`since` 闭区间，`until` 开区间，强制带时区）。

### 4.3 验签回读与字节级恢复（`read_test_run_archive`）

- 接受互斥的 `receipt`（额外校验 `manifest_sha256`）或 `archive_id`（无回执恢复）。
- 每次必经 `_verified` 完整哈希验签；调用 `inspect_test_run_record(record, view=view)` 返回 `summary`/`output`/`log`/`tools`/`launch` 视图。
- 指定 `extract_to` 时（必须是全新目录，绝不覆盖现有目录或项目），经 `_relative_parts` 严防路径穿越，以独占 `"xb"` 模式精确写出全部目录、`record/execution_record.json` 与 `attempts/<attempt_id>/...`（含 `deliverables/`）。

### 4.4 验签后安全清理（`cleanup_test_run_archive`）

1. 重新连接 PG 并完成全量 `_verified`（不可用时全部保留为 `archive_unavailable`）。
2. 核验 `manifest["root"]` 与 `manifest["attempt_workspace_root"]` 与当前 `root` 一致。
3. 逐个 Attempt 核查阻塞条件：
   - 记录存在未捕获成功的交付物 → `deliverable_capture_incomplete`；
   - `scene != "complete"` → `scene_not_fully_archived`；
   - 目标与 `project_directory` 重叠 → `project_directory_overlap`；
   - 实时重算目录内普通文件索引与已归档清单比对，新增／改动／出现链接 → `scene_changed_since_archive`。
4. 仅将无阻塞条件的 Attempt 交给 `maintain_attempt_workspaces(..., retention_seconds=0, intent=intent)` 在排他租约与 Windows 句柄绑定下演练（`query`）或删除（`cleanup`）。
