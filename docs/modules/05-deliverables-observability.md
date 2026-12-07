# 模块 05：交付物快照、本地观测与轨迹分析

- **对应源码**：`src/agent_runtime/deliverables.py`、`src/agent_runtime/run_records.py`、`src/agent_runtime/trace.py`、`src/agent_runtime/trace_observation.py`
- **对外导出**：`inspect_test_run_record`、`list_local_runs`、`discard_local_attempts`、`extract_tool_trace`

---

## 1. 模块定位与职责

本子系统承担单次调用结束后的**产物留证、只读检查、本地检索、离线工具轨迹归并**以及**显式到期清理**，与数据库完全解耦（不依赖 `psycopg`，不执行 `setup_runtime`）。

---

## 2. 交付物快照与调用方上下文（`deliverables.py`）

### 2.1 上下文标签归一化（`normalize_context`）

- 接受 `None` 或扁平 `dict`，最多 **32** 个键，键名匹配 `^[A-Za-z0-9_.-]{1,64}$`；
- 拒绝常见凭据键名（大小写不敏感）：`password`、`token`、`secret`、`dsn`、`api_key`、`authorization`、`cookie`；
- 值仅限 JSON 标量（`None`/`str`/`bool`/`int`/`float`，拒绝嵌套结构、非有限浮点与 `\x00`，单字符串 UTF-8 字节 ≤ `1024 B`）；总序列化 JSON ≤ `16 KiB`。

### 2.2 交付物路径声明校验（`normalize_deliverables`）

- 最多 **64** 个相对路径，每个路径最多 **30** 级；反斜杠统一转 `/`；
- 拒绝盘符、空段、`.`/`..`、尾点／尾空格、Windows 非法字符（`<>:"|?*` 与控制字符）及保留设备名；
- **父目录大小写一致性校验**：在模型调用前即拒绝同一父目录不同大小写拼写（如 `Out/a.txt` 与 `out/b.txt`），防止归档路径在跨平台或大小写不敏感文件系统上歧义；
- 拒绝重复、大小写碰撞或目录/文件互相包含的重叠路径。

### 2.3 停止后逐文件快照（`capture_deliverables`）

1. 若 `skip_reason` 非空（运行被取消或 `stop_confirmed == False`），全部条目保持 `status="not_captured"` 并记录 `skip_reason`，直接返回。
2. 独占创建 `attempt/deliverables/`（拒绝预先存在的同名目录）。
3. 逐文件处理：
   - 轮询 `cancel_requested`，若取消立即置当前项 `cancelled`、余项附带 `CaptureCancelled` 并中止；
   - Windows 通过 `held_read_file`（POSIX 通过逐级 `O_NOFOLLOW` `dir_fd`）打开源文件，拒绝一切符号链接／Junction；
   - 先校验普通文件及初始 `st_size <= min(max_file_bytes, remaining)`，不满足抛 `DeliverableSizeLimitError`（`status="too_large"`）；
   - 分块（每块 ≤ 1 MiB）写入同目录临时文件并同步计算 SHA-256；超限读取仍扣减总尝试预算但将 `remaining` 钳位在 `>= 0`（避免后续 0 字节文件被误拒）；
   - `flush + fsync` 后再次对比 `fstat` 的 `(st_size, st_mtime_ns, st_ino)` 与实际读取字节数，若读时文件被改写抛 `OSError`（`capture_failed`），否则原子 `os.rename` 到目标位置并置 `captured`；
   - 缺失文件记 `missing`，所有异常按条目隔离，**绝不覆盖模型输出**。
4. **归档前复核（`verify_deliverables`）**：`save_test_run_archive` 与 `_verified` 都会对照归档文件索引验证每条 `captured` 交付物的 `snapshot_path`、`size_bytes` 与 `sha256`，一旦快照事后丢失或被篡改即拒绝归档或验签失败。

---

## 3. 本地记录观测、列表与显式到期丢弃（`run_records.py`）

### 3.1 共享快照读取（`_read_list_record`）

- 在 Windows 上通过 `CreateFileW(GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, OPEN_EXISTING)` 打开请求路径（先 `lstat` 拒绝链接／Junction，**绝不重新 `.resolve()`** 以防并发替换时撞上 NTFS `$Deleted` tombstone），与写侧 `FileRenameInfoEx` POSIX 替换语义配对，确保高频并发读绝不阻塞写盘、也绝不读到半截 JSON。

### 3.2 单记录多视图检查（`inspect_test_run_record`）

支持 6 种只读视图，兼容 v0.3（`persistence="local"`）、历史 dev24（`persistence="not_requested"`）及无记录错误文档（`outcome="no_record"`）：

| 视图 | 返回附加内容 | 安全边界 |
| --- | --- | --- |
| `summary` | 基础摘要：`outcome`, `identity`, `attempts`, `usage`, `execution_host`, `context_refs`, `deliverables`, `deliverable_limits`, `execution_parameter_sources`, `run_timeout_seconds`, `configuration` | 零额外文件遍历 |
| `output` | `output`, `failure_detail` | 只读原记录 |
| `log` | `execution_log`（含原始 base64 流与 `provider_log`） | 只读原记录 |
| `files` | 每个现存 Attempt 目录的有序文件列表（`path`, `kind`, `size`, `sha256`） | 核验 `.agent_runtime_attempt.json` 归属；链接仅标 `kind="link"` 不跟随；默认预算 10,000 项 / 256 MiB / 深度 64，越界抛 `ValueError` |
| `launch` | 保存的 `launch`，旧记录为 `null` | 不重新读取临时配置或推算旧记录；见 [启动内容契约](../reference/launch.md) |
| `tools` | 委托 `extract_tool_trace(document)` | 离线只读归并，不改写原始日志 |

### 3.3 本地运行列表（`list_local_runs`）

- 直接扫描 `root/.runtime/runs/*/record.json`（无需外部索引，预算默认 `max_records=10000` / `max_bytes=256 MiB`），按解析后的 UTC `started_at_utc` 降序再按 `run_id` 降序排列。
- 损坏 JSON、非有限浮点或 `run_id` 不匹配的目录自动隔离到 `unreadable`；缺 `record.json` 的目录列入 `without_record`，不影响其余正常记录返回。
- **非抢占状态观测**：仅对非终态且 `lease_scope == "record_lifetime"` 的记录读取 `config.json` 定位 Attempt 并核验归属标记后调用 `_observe_attempt_lease`；坏配置仅将受影响条目标为 `unknown`（`attempt_unavailable_or_ownership_unknown`），不阻塞终态记录列表。

### 3.4 显式本地到期丢弃（`discard_local_attempts`）

- 强制要求正整数 `retention_seconds`（≥ 1）与布尔 `query`/`retention_hold`，固定返回 `archive_check="not_performed"`。
- **预览（`query=True`）**：完全只读，不申请排他锁，不触碰锁文件字节或时间戳。
- **执行（`query=False`）**：
  1. 重新以共享快照方式刷新每条记录，校验规范路径一致、无重复或重定位 Attempt、与 `project_directory` 无重叠；
  2. 先做非抢占租约观测（活跃标 `lease_active`，缺锁或不可观察标 `lease_unconfirmed`）；
  3. 仅在观测为 `available` 后进入 `with _hold_lease(target):`，**在同一排他租约内**再次校验 `ordinary_path`、完整归属标记（`attempt_id` + `run_id` + `task_id`）、终态、确认停止、封存时间与保留期，再调用 `_maintain_one(..., intent="cleanup", discard_unarchived=True)` 经 Windows 句柄绑定删除目录；
  4. 遇到竞争捕获 `AttemptWorkspaceConflictError` 转为 `retained/lease_active`；损坏或归属冲突记入 `unreadable` 并使整体 `status="failed"`。

---

## 4. 持久化 v2 与历史 v1 轨迹（`trace.py` / `trace_observation.py`）

新执行在成功/失败/取消收尾、最终封存前由 trace_observation 一次性读取双流，保存 `record.tool_trace`。`extract_tool_trace`、inspect 和 archive 的 tools 视图只读该快照，不另建索引。请求、初始化、模型用量和错误位置见 [v2 合同](../reference/tool-trace.md)；投影错误明确记录，执行状态不被替换。

仅对没有 tool_trace 的历史记录，`extract_tool_trace` 沿 v1 从 `execution_log.attempts[].provider_log` 解码原始 stdout 字节（优先 base64 `raw_streams.stdout`，兼容历史纯文本 `stdout`），在 `max_bytes=64 MiB` 与 `max_events=100,000` 预算内逐行归并：

- **三家事件映射**：
  - **Claude**：合并 `message.content` 中的 `tool_use`（`id`）与 `tool_result`（`tool_use_id`），从 `result.permission_denials` 提取结构化拒绝；
  - **Codex**：合并 `item.started` / `item.completed`（`command_execution`, `mcp_tool_call`, `file_change`, `web_search`），将顶层 `error` / `turn.failed` 及 `item.type == "error"` 归入 `diagnostics`；
  - **Antigravity**：按 `(conversation_id, step_index)` 合并 `step_update`（`step_type == "tool"`），提取 `duration_seconds` 与 `tool_info.error`，从 `result.denied_actions` 提取结构化拒绝。
- **保守可信原则**：
  - 未观测到的退出码、耗时或结果一律保持 `None`/`unknown`；普通工具报错绝不自动归类为权限拒绝；
  - `interpretation_incomplete` 在存在任意解析告警、预算截断、流未正常关闭、缺少原始字节流、孤立结果或未结束调用时置 `True`，防止调用方误判。
