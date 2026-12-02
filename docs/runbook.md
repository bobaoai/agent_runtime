# 运维排障与纯存储恢复手册（Runbook）

本手册面向一线运维人员与值班工程师，聚焦 **退出码判读 → 常见故障决策表 → 纯存储恢复 SOP → 运维红线**。首次安装、PG 建库／升级与上线门禁请参见 [统一安装与部署手册](installation.md)；日常业务命令请参见 [用户使用指南](user-guide.md)。

---

## 1. 退出码速查表

| 退出码 | 含义 | 典型场景 |
| --- | --- | --- |
| **`0`** | 所请求的全部阶段均成功 | 执行成功（且若声明交付物全部 `captured`、若指定 `--archive` 已 `verified`、若指定 `--archive-cleanup` 已 `complete`） |
| **`1`** | 运行失败、交付物不完整、归档／清理失败，或运行时配置／校验／数据库错误 | 模型失败、交付物 `missing`/`too_large`/`capture_failed`、PG `write_failed`/`readback_failed`、缺 `run_archive` 绑定、PG 数据库异常（stderr 脱敏返回 `error_type` 与 `sqlstate`，`detail` 为 `null`）、`test-run` 读取参数文件后发现超时越界 |
| **`2`** | CLI 参数语法错误或显式 `parser.error` 前置校验失败 | 空 `--store ""` / `--definition-store ""`、互斥参数冲突、`setup --smoke` 超时越界、`--since >= --until`、非法 `--archive-id`、`--deliverable` 缺少 `--project-directory`、重复 `--context-tag` |
| **`130`** | 主动取消或 `KeyboardInterrupt`（Ctrl+C） | 执行期中断、交付物采集期中断或归档期中断；取消后自动跳过 `--archive` 与 `--archive-cleanup` |

> 注意：不要在自动化脚本中假定“所有参数类错误都一定是 exit 2”——跨文件校验（如 `execution_parameters/*.json` 中的超时越界）发生在定义加载之后，返回 exit `1`。脚本应统一检查 `$LASTEXITCODE -ne 0`。

---

## 2. 常见故障处理决策表

| 现象／错误 | 根因说明 | 标准处置步骤（严禁盲目重跑模型） |
| --- | --- | --- |
| `archive_status == "readback_failed"` | 写入事务可能已提交，但独立新连接回读校验失败（如网络抖动或角色缺少 `archive_content` 的 `SELECT` 权限） | 1. 保留原回执与本地 Attempt 目录。<br>2. 修复连接或角色权限。<br>3. 执行 `recovery` 提示中的 `agent-runtime-archive read --root <ROOT> --receipt <原回执>`（或 `--archive-id <ID>`）核验**原档案**。<br>4. 核验通过后再单独执行 `cleanup`，**禁止重新 `save` 制造重复归档**。 |
| `archive_status == "write_failed"` | 写入事务报错或连接中途断开（断连时服务端可能已实际提交） | 1. 若报 `RunArchiveSchemaUpgradeRequired`，先由数据库 Owner 执行 `run_archive_upgrade_ddl`。<br>2. 修复故障后，先运行 `agent-runtime-archive read --root <ROOT> --archive-id <ID>` 核查是否其实已落库。<br>3. 确认未入库后，再用**新的 `--receipt-out`** 执行 `agent-runtime-archive save --record <原 record.json>`。 |
| `archive_status == "unknown"` 且 `receipt_path == null` | 写回执前异常或中断，本地未生成回执文件 | 1. 先执行 `agent-runtime-archive list --root <ROOT> --run-id <run_id>` 排查是否已落库。<br>2. 确认无记录且修复故障后，执行 `recovery` 中的 `agent-runtime-archive save`。 |
| `deliverables` 出现 `missing` / `too_large` / `capture_failed` | 模型已完成（`status == "completed"` 与 `output` 均原样保留），但声明文件未生成、超出字节上限、为链接或读取时被改写 | 1. CLI 返回 exit `1`，但业务结构化输出未丢失。<br>2. `archive save` 仍可归档失败现场，`scene_complete` 为 `false`，`cleanup` 会以 `deliverable_capture_incomplete` **自动阻止清理**。<br>3. 核查原项目文件后决定是否调整字节上限或发起新请求。 |
| `archive save` 报 `declared deliverable snapshot is missing or changed` | 采集完成后 Attempt 内的快照文件被外部手工改动或删除 | 拒绝伪造归档是刻意安全防线；排查 Attempt 目录被谁修改，切勿手工篡改已封存现场。 |
| `test-run --archive` 启动前报错 `requires a run_archive binding` | `root/.runtime/config.json` 未配置 `run_archive` | 静态预检在消耗模型额度前已拦住；按 [安装手册 §5.3](installation.md#53-配置运行归档绑定与-wscred-凭据) 补齐配置后重跑。 |
| `inspect --list` 报 `lease_available_unknown_outcome` | 记录仍为 `running`，但内核租约已未被占用（常见于宿主机断电或进程异常终止） | **结果未知！** 先用 `--view log` / `--view tools` 与业务系统核对外部副作用，严禁直接假定失败或自动换 ID 重跑。 |
| `registry` / `test-run` 报 PG `error_type` 且 `detail: null` | 数据库解析、连接或权限失败，为防止泄漏 DSN 密码已脱敏隐藏异常正文 | 根据 `error_type` 与 `sqlstate` 排查：核对宿主机 DSN 环境变量格式（特殊字符如空格须 URL 编码 `%20`）、网络连通性与角色权限。 |
| Antigravity 报 `denied_actions` 或 `Matches user-configured deny rule.` | 未提供匹配的 `--command-permit` 时模型尝试调用 `run_command` 被原生策略拒绝 | 若任务只需读写文件，在 Prompt 中明确要求使用原生文件工具；若确需执行脚本，补上精确锚定正则 `--command-permit 'regex:^...$'`。 |
| Antigravity 报 `--effort is not supported for model ...` | 本机 CLI 模型目录已变更或下线旧模型 | 运行 `agy models` 查看本机当前可用模型目录并显式切换；Runtime 绝不静默替换模型。 |
| Codex MCP 工具调用被拒或超时 | Codex 默认 `approval_policy="never"`，需要人工确认的工具会被拒绝 | 运行 `codex mcp list --json` 确认连接状态；由负责人按需在原生 Codex 配置或项目 `mcp_servers` 中显式设置 `default_tools_approval_mode = "approve"`。 |
| `--view tools` 显示 `interpretation_incomplete: true` | 原始流缺失、截断、流未正常关闭、存在未结束调用、孤立结果或解析告警 | 核对 `attempts[].capture`、`attempts[].streams_closed`、`parse_warnings`、`truncated` 与 `diagnostics`；**不能把空 `calls` 当作“确定没调过工具”的证明**。 |
| `wscred` 返回 `LOGIN_REQUIRED` / `SERVICE_UNAVAILABLE` / `NOT_FOUND` | 本机中央凭据服务未登录、未启动或凭据名不存在 | 排查本机 `wscred` 登录状态与 `config.json` 中的 `password_credential` 名称，恢复后重试纯存储命令。 |

---

## 3. 纯存储恢复 SOP

当执行已完成（本地已落盘 `record.json`）但归档或清理中断时，严格遵守**“绝不重跑模型，仅恢复存储”**原则：

```powershell
# 步骤 1：先确认本地规范记录状态与 run_id
agent-runtime-inspect --record C:\work\my_project\.runtime\runs\<run_id>\record.json --view summary

# 步骤 2：查询中央 PG 是否已有该 run_id 的有效归档
agent-runtime-archive list --root C:\work\my_project --run-id <run_id> --latest-per-run

# 步骤 3A：若已存在 archive_id，直接做独立读回校验（不重新 save）
agent-runtime-archive read --root C:\work\my_project --archive-id <archive_id> --view summary

# 步骤 3B：若确认未入库，用新的回执路径执行一次独立 save
agent-runtime-archive save --root C:\work\my_project --record C:\work\my_project\.runtime\runs\<run_id>\record.json --receipt-out C:\work\my_project\.runtime\runs\<run_id>\archive_receipt_recovery.json

# 步骤 4：归档 verified 后，先 --query 演练清理，再正式清理自有 Attempt 目录
agent-runtime-archive cleanup --root C:\work\my_project --archive-id <archive_id> --query
agent-runtime-archive cleanup --root C:\work\my_project --archive-id <archive_id>
```

---

## 4. 运维红线（绝不执行）

1. **绝不**为绕过 `request_id` 冲突或 `lease_available_unknown_outcome` 擅自更换 `request_id` 重跑带外部副作用的任务。
2. **绝不**在 `archive save` 或 `cleanup` 失败后重新执行模型；一律只走纯存储恢复流程。
3. **绝不**将明文密码、API key、Token 或数据库连接串写入 `config.json`、任务定义、`Selection` 或 `--context-tag`。
4. **绝不**将隔离测试环境变量 `AGENT_RUNTIME_TEST_DATABASE_URL` 指向任何生产或业务数据库。
5. **绝不**将 `archive read --extract-to` 指向现有业务项目目录（Runtime 本身也会拒绝已存在的目录）。
6. **绝不**在业务运行角色上授予 `UPDATE`、`DELETE`、`TRUNCATE` 或 `ALTER` 权限。
