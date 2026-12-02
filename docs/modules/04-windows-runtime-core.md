# 模块 04：Windows 原生运行时底座

- **对应源码**：`src/agent_runtime/invocation/` 全部 8 个宿主机与执行底座模块
  - `invocation_host_platform_selection.py`（平台抽象与分发）
  - `invocation_windows_process.py`（创建期 Job 绑定与句柄白名单）
  - `invocation_process_execution.py`（有界流采集、超时／取消与进度通道）
  - `invocation_cli_logging.py`（原始字节 base64 留存）
  - `invocation_windows_directory_preparation.py`（NTFS ACL、POSIX 替换、句柄锚定读写与删目录）
  - `invocation_windows_host_operation.py`（Windows 锁、Job、材料树与 `.exe` 解析）
  - `invocation_workspace_preparation.py`（Attempt 准备、租约、封存与维护）
  - `invocation_posix_host_operation.py`（POSIX 宿主机实现，保持接口对称）

---

## 1. 模块定位与平台分发原则

所有操作系统差异统一封装在 `HostPlatform` 协议之后，在模块导入时由 `select_host_platform(sys.platform)` 一次性选定 `HOST_PLATFORM`；上层业务代码不含平台分支。任何不支持的宿主机均退回到 `UnsupportedHostPlatform`，所有操作 **fail-closed** 拒绝执行，绝不静默降级。

---

## 2. 创建期 Windows Job 绑定与进程树清理（`invocation_windows_process.py`）

### 核心机制

1. **拒绝脚本启动器（`native_program`）**：仅启动原生 `.exe`，拒绝 `.cmd`/`.bat`/`.ps1`/`.vbs`/`.js`/`.py` 等二次解析启动器；校验命令行长度 ≤ `32,766` 字符。
2. **创建期原子入 Job**：
   - 创建独占 Job Object 并设置 `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (0x2000)`；
   - 通过 `InitializeProcThreadAttributeList` / `UpdateProcThreadAttribute` 同时配置：
     - `PROC_THREAD_ATTRIBUTE_HANDLE_LIST (0x20002)`：仅显式继承 stdin/stdout/stderr 3 个管道句柄，杜绝锁文件或父进程私有句柄泄漏给子进程；
     - `PROC_THREAD_ATTRIBUTE_JOB_LIST (0x2000D)`：在 `CreateProcessW`（带 `EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP`）创建瞬间即将子进程放入 Job，无启动后竞态窗口。
   - 环境变量块按大写排序去重构造 UTF-16LE 双空终止块，满足 Windows 大小写不敏感契约。
3. **全路径进程树清理（`WindowsCliProcessJob.stop`）**：
   - 无论发生超时、用户中断、流上限超限，还是**根进程自然退出**，均调用 `TerminateJobObject` 并轮询 `QueryInformationJobObject(JobObjectBasicAccountingInformation)` 确认 `active_processes == 0`（最长等待 `_STOP_SECONDS = 3.0s`）；
   - 若无法确认清空，置 `cleanup_error` 并使 `stop_confirmed = False`，进而阻止临时目录删除、阻止 Attempt 封存，并禁止后续自动复用。

---

## 3. 有界流采集、中断协同与进度通道（`invocation_process_execution.py`）

- **有界流采集**：后台线程并发读取 stdout / stderr 原始字节，总采集上限默认 `DEFAULT_PROCESS_OUTPUT_BYTES = 16 MiB`（探活为 `1 MiB`）。超出上限立即触发 Job 终止并抛出 `CliProcessError`（保留已采集字节、退出码与 `stop_reason`）。
- **精确时间预算**：同时支持单步 `timeout_seconds` 与跨步共享单调时钟 `deadline_monotonic`，确保预探测（`--version`、`codex mcp list`）与主执行共享同一总预算。
- **协同取消**：支持 `user_cancel_requested` 轮询回调与主线程 `SIGINT` 捕获（`_capture_cli_interrupts`），抛出 `CliProcessInterrupted` 时仍完整保留已采集的 `stdout_bytes`/`stderr_bytes` 与 `prior_stop_reason`。
- **非阻塞进度通道（`CliProgressChannel`）**：
  - 仅发布易失的进程事实（`process_id`、`process_running`、`elapsed_seconds`、`stdout_byte_count`、`stderr_byte_count`、`update_trigger`），**绝不传递或解析模型正文或工具参数**；
  - 队列上限 16 条，超出丢弃最旧一条并在下次交付报告 `updates_dropped`；静默满 10 秒发送 `heartbeat`；
  - 独立守护线程在锁外调用回调，回调抛异常立即静默禁用通道，绝不影响主进程执行、截止时间或结果采集。

---

## 4. 连续租约与零抢占观察（`invocation_workspace_preparation.py`）

- **锁文件隔离**：锁文件存放在 Attempt 目录的**兄弟目录** `<attempt_workspace_root>/.agent_runtime_attempt_leases/<attempt_id>.lock`，不位于模型可写目录内，也不跟随末级路径解析，防止被替换目录绕过。
- **高偏移强制字节锁**：Windows 下通过 `msvcrt.locking` 在偏移 `WINDOWS_LEASE_LOCK_OFFSET = 1 << 30`（1 GiB）加 1 字节非阻塞排他锁（`LK_NBLCK`），同时在偏移 `0` 写入当前持有者 PID，因此 PID 文本可读而不触及锁字节；进程崩溃时由 Windows 内核自动释放锁。
- **零抢占观察（`observe_lease_lock`）**：只读查询（`list_local_runs`、`discard_local_attempts` 预览）以只读句柄打开已有锁文件（不创建、不截断、不申请共享锁或排他锁），直接调用 Win32 `SetFilePointerEx` + `ReadFile` 读 `1 << 30` 处的 1 字节：
  - 返回 `ERROR_LOCK_VIOLATION (33)` → `"held"`；
  - 读取成功或返回 `ERROR_HANDLE_EOF (38)` → `"available"`；
  - 其他错误或非 Windows 宿主 → `"unknown"`。
  该设计确保高频并发查询**永远不会阻挡真实租约持有者**。

---

## 5. Windows 原生文件系统安全原语（`invocation_windows_directory_preparation.py`）

| 能力 | Win32 / NT 原语 | 解决的核心工程问题 |
| --- | --- | --- |
| **私有临时目录 ACL** (`protect_directory`) | `ConvertStringSecurityDescriptorToSecurityDescriptorW` + `SetSecurityInfo`（`D:P` 仅授权当前用户 SID、`SYSTEM`、`Administrators`）并读回核验 | 保护 `runtime_control_`（含 `mcp.json`/`settings.json`）与 `runtime_cli_` 临时目录不被本机其他非特权账号读取 |
| **并发安全原子替换** (`replace_file`) | `SetFileInformationByHandle(FileRenameInfoEx=22)` + `REPLACE_IF_EXISTS \| POSIX_SEMANTICS (3)` | 允许并发读句柄（打开时带 `FILE_SHARE_DELETE`）完整读完旧快照，新打开的句柄立即看到新快照，避免 `os.replace` 报 `WinError 5` |
| **句柄锚定只读读取** (`held_read_file`) | 根目录 `CreateFileW(FILE_FLAG_BACKUP_SEMANTICS \| FILE_FLAG_OPEN_REPARSE_POINT)` → 逐级 `NtCreateFile(FILE_OPEN_REPARSE_POINT)` → `ReOpenFile` + 核对 128 位 `FileId` | 用于交付物复制：全程在目录句柄内解析，拒绝一切中间 symlink/junction（兼容 OneDrive 云标签 `0x9000001A`），并阻止读取期间被改写或改名 |
| **两遍句柄绑定目录清理** (`remove_held_directory`) | `held_private_directory` 锁住目录对象并校验 `(volume, FileId)` → 第一遍只读验证整棵树无重解析点、无多硬链接、深度 ≤ 32 → 第二遍 `FileDispositionInfoEx(21)` 逐级删除（可选忽略只读位） | 用于 Attempt 清理与临时目录回收：若树内存在非法链接或被占用文件，第一遍即中止，保留现场（含标记文件）绝不半删或误删外部目录 |

---

## 6. Attempt 目录生命周期状态机

```mermaid
stateDiagram-v2
    [*] --> Prepared: prepare_attempt_workspace (排他租约下原子写入 .agent_runtime_attempt.json)
    Prepared --> Leased: lease_attempt_workspace (检查未封存 + 持连续租约)
    Leased --> Sealed: _seal_attempt_workspace_locked (确认停止后写 .agent_runtime_attempt_seal.json)
    Leased --> UnsealedRetained: stop_confirmed=False 或进程崩溃 (不封存，拒绝自动清理)
    Sealed --> CleanableOrExpired: 满足归档校验(archive cleanup) 或保留期到期(discard-local)
    CleanableOrExpired --> Deleted: 排他租约 + 完整归属复核 + remove_held_directory
```
