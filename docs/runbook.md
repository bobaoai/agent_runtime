# Agent Runtime 部署与运维手册（Runbook）

- 适用版本：`agent-runtime-core 0.3.0.dev3`（Windows 11 / PowerShell / Python 3.11+）
- 架构设计参考：[designDoc/architecture_zh.md](../designDoc/architecture_zh.md)
- 业务样例集：[examples/README.md](../examples/README.md)
- Batch 5 操作与限制：[本地到期丢弃、PG 任务定义、AGY 原生项目](runtime_batch5.md)

dev3 为待审候选，尚未更新共享安装；当前发布版本为 `0.3.0.dev2`。

本手册面向业务接入人员、操作员和数据库管理员，按 **安装接入 → PG 归档部署与升级 → 日常执行 → 本地观测与检索 → 故障排查与纯存储恢复** 顺序组织，所有命令均为 Windows PowerShell 可直接复用形态。

---

## 1. 环境准备与安装

### 1.1 前置要求

1. **宿主机**：Windows 11，Python 3.11+（推荐独立业务 venv 或共享 Runtime venv）。
2. **原生 CLI（按实际使用的 Provider 安装并在终端自行完成原生登录）**：
   - Claude Code：原生 `claude.exe`（登录：`claude auth login`）
   - Codex：原生独立 `codex.exe`（登录：`codex login`；**注意**：禁止传 `.cmd`/`.bat`/`.ps1` 启动器，桌面版 alpha 尚未实测）
   - Antigravity：原生 `agy.exe`，默认安装位 `%LOCALAPPDATA%\agy\bin\agy.exe`（在终端启动 `agy`，按原生提示完成登录；setup 不探测其登录状态，显式 smoke 才验证调用）
3. **可选中央归档依赖**：PostgreSQL 14+（本仓库实测 PG 18.6）及本机中央凭据服务 `wscred`（参见项目根目录 `AGENTS.md` 中的 `credential-access` Skill）。

### 1.2 安装 Runtime 包

从本地 wheel 安装（生产／共享环境推荐）：

```powershell
# 仅本地执行与检查
python -m pip install .\dist\agent_runtime_core-0.3.0.dev3-py3-none-any.whl

# 需要 PostgreSQL 归档能力
python -m pip install ".\dist\agent_runtime_core-0.3.0.dev3-py3-none-any.whl[postgres]"

# 需要本地 MCP 工具与 PostgreSQL 归档
python -m pip install ".[cli_tools,postgres]"
```

验证 5 个 CLI 入口可用：

```powershell
agent-runtime-test-run --version-info
agent-runtime-registry --version-info
agent-runtime-inspect --version-info
agent-runtime-setup --help
agent-runtime-archive --help
```

---

## 2. 项目初始化与显式烟测（Setup & Smoke）

### 2.1 初始化项目根目录（不调模型）

```powershell
# 同时准备 Claude 与 Codex（自动发现原生 .exe，安装 3 个内置 operator Skills，更新 .runtime/config.json）
agent-runtime-setup --root C:\work\my_project --provider both

# 仅准备单家或显式指定原生 .exe 路径
agent-runtime-setup --root C:\work\my_project --provider codex --codex-path C:\tools\codex\codex.exe
agent-runtime-setup --root C:\work\my_project --provider antigravity

# 按需导入指定 MCP 连接（不扫描未声明的连接，绝不写入明文凭据）
agent-runtime-setup --root C:\work\my_project --provider claude --mcp my_db --mcp-config C:\work\mcp_source.json
```

**核对要点**：
- `status` 为 `"prepared"` 且 `missing` 为 `[]` 时退出码为 `0`；有缺项时 `status` 为 `"incomplete"`、退出码 `1`。
- 重复执行完全相同的 `setup` 命令是幂等操作（`changed_paths` 为 `[]`）。
- 若 `.runtime/config.json` 中原本存的是相对路径，未传 `--*-path` 时会被原样保留。

### 2.2 显式模型烟测（消耗少量账号额度）

`setup` 默认不调用模型。拿到 `next_steps` 里的烟测模板后，替换 `<model>` 和 `<effort>` 显式验证（一次只能测一家 Provider）：

```powershell
# Claude 烟测
agent-runtime-setup --root C:\work\my_project --provider claude --smoke --model claude-sonnet-5-5 --effort low --run-timeout-seconds 120

# Codex 烟测
agent-runtime-setup --root C:\work\my_project --provider codex --smoke --model gpt-6-astra --effort low --run-timeout-seconds 120

# Antigravity 烟测（先用 agy models 核对本机当前可用模型目录）
agent-runtime-setup --root C:\work\my_project --provider antigravity --smoke --model gemini-4-carbon-low --effort low --run-timeout-seconds 120
```

**烟测判读**：
- 烟测发送一次无工具 `structured_output` 请求，严格校验随机 32 位 hex `nonce` 原样返回，并把正常运行记录留在 `smoke.record_path`；**不注册业务任务，不重试，也不代表 MCP 或业务项目验收通过**。
- 通过后 `status == "prepared"`、`smoke.status == "passed"`（exit `0`），且 `next_steps` 不再重复建议 `--smoke`。
- 中断返回 exit `130`（`status == "cancelled"`），失败返回 exit `1`，参数非法（如超时超出 `1..86400`）在写盘前返回 exit `2`。

---

## 3. 中央 PostgreSQL 归档部署与升级（DBA / Owner 操作）

> **铁律**：普通业务命令（`save` / `list` / `read` / `cleanup` / `test-run --archive`）**绝不执行 DDL**，应用角色也**不应拥有** `UPDATE` / `DELETE` / `ALTER` 权限。

### 3.1 新建归档 Schema（首次部署）

由数据库 owner 生成并审阅 DDL 后用管理员连接执行：

```powershell
python -c "from agent_runtime import run_archive_ddl; print(';\n\n'.join(run_archive_ddl('runtime_archive', grant_role='runtime_archive_app')) + ';')"
```

该脚本创建：
- `runtime_archive.run_archive`（含 11 个可空查询列与 3 条复合索引）
- `runtime_archive.archive_content`
- 授予 `runtime_archive_app`：`USAGE ON SCHEMA` + 两表仅 `SELECT, INSERT`。

### 3.2 已有旧版归档库升级（dev24 / Batch 2 → Batch 3+）

由数据库 owner 生成**单条原子升级语句**（即便在 autocommit 下也能保证全有或全无）：

```powershell
python -c "from agent_runtime import run_archive_upgrade_ddl; print(run_archive_upgrade_ddl('runtime_archive')[0] + ';')" > .\runtime_archive_upgrade.sql
```

升级语句内部依次执行：
1. `LOCK TABLE runtime_archive.run_archive IN ACCESS EXCLUSIVE MODE`；
2. 校验已有同名列的类型与可空性（冲突立即报错回滚）；
3. `ALTER TABLE ... ADD COLUMN IF NOT EXISTS ...`（新增 11 个可空查询列，老行保持 `NULL`，不做自动回填）；
4. 再次校验 11 列类型与可空性；
5. `CREATE INDEX IF NOT EXISTS` 创建 3 条复合索引。

> 老库未升级前，`archive read` 仍可正常读取历史档案；执行新索引 `list` 或 `save` 会明确报 `RunArchiveSchemaUpgradeRequired` 提示升级。

### 3.3 配置项目的 `run_archive` 绑定

在 `C:\work\my_project\.runtime\config.json` 中加入 `run_archive`（只填凭据名，**绝不写明文密码**）：

```json
{
  "run_archive": {
    "host": "127.0.0.1",
    "port": 5432,
    "database": "central_runtime",
    "user": "runtime_archive_app",
    "schema": "runtime_archive",
    "password_credential": "runtime-archive-app-password"
  }
}
```

确保已通过本机 `wscred` 存入对应 `password_credential` 并完成登录。

### 3.4 上线部署期最终联调门禁清单（Deploy Acceptance Gate）

升级中央库并在共享环境装完新 wheel 后，按顺序验证一次完整闭环：
1. `agent-runtime-setup --root <tmp_root> --provider <p> --smoke --model <m> --effort low` 通过（exit `0`）。
2. 注册并运行一次带 `--deliverable out/report.txt --context-tag env=deploy_gate --progress --archive` 的真实任务（exit `0`）。
3. 检查本地 `agent-runtime-inspect --list --root <tmp_root>` 与 `--view tools`。
4. 修改项目中的 `out/report.txt`（模拟后续编辑），**删除本地回执文件**。
5. 运行 `agent-runtime-archive list --root <tmp_root> --run-id <run_id> --latest-per-run` 找回 `archive_id`。
6. 运行 `agent-runtime-archive cleanup --root <tmp_root> --archive-id <archive_id> --query` 核对 `cleanable`，再去掉 `--query` 清理自有 Attempt。
7. 运行 `agent-runtime-archive read --root <tmp_root> --archive-id <archive_id> --extract-to <new_dir>` 确认恢复出的是**原始快照字节**，且项目原件未被覆盖。

---

## 4. 日常任务注册与执行

### 4.1 注册任务

- **方式 A（Python API）**：构造 `TaskDefinition(...)` 并调用 `register_task(root, task)`（完整示例见 [examples/05_python_e2e_archive.py](../examples/05_python_e2e_archive.py)）。
- **方式 B（CLI 从 `module_registration.json` 或任务 JSON 注册）**：

```powershell
# 从 module_registration.json 注册
agent-runtime-registry register-module `
  --root C:\work\my_project `
  --source C:\work\my_project\modules\summarize\module_registration.json `
  --version v1 `
  --preset file_review `
  --selection-out C:\work\selection.json

# 从 TaskDefinition JSON 注册
agent-runtime-registry register `
  --root C:\work\my_project `
  --bundle C:\work\task.json `
  --selection-out C:\work\selection.json
```

> 同名同版本内容完全一致重复注册为无害 no-op；修改 Prompt 或 Schema 必须升版本号。

### 4.2 执行任务常用组合

```powershell
# 1) 纯结构化任务（无工具）
agent-runtime-test-run `
  --root C:\work\my_project --task summarize_note --version v1 `
  --input C:\work\input.json `
  --transport codex_cli --model gpt-6-astra --effort low `
  --request-id req_20261201_001 --progress

# 2) 材料审查（file_review）
agent-runtime-test-run `
  --root C:\work\my_project --selection C:\work\selection.json `
  --input C:\work\input.json `
  --material-root C:\work\materials --all-materials `
  --transport claude_cli --model claude-sonnet-5-5 --effort low `
  --progress

# 3) 业务项目修改 + 声明交付物快照 + 上下文标签 + 执行后归档与自动清理
agent-runtime-test-run `
  --root C:\work\my_project --task code_audit --version v1 `
  --input C:\work\input.json `
  --project-directory C:\work\target_repo --native-project `
  --deliverable out/audit_report.md `
  --context-tag project=target_repo --context-tag ticket=JIRA-1024 `
  --transport claude_cli --model claude-sonnet-5-5 --effort low `
  --request-id req_audit_1024 --progress `
  --archive --archive-cleanup
```

### 4.3 关键参数注意事项

- **`--request-id`**：相同输入与配置再次调用会直接复用已保存的终态（已确认停止）记录，**不会重调模型，也不会重抓交付物**；改动任何输入、上下文标签或交付物声明会直接报错拒绝；若前次运行仍在 `running` 或 `stop_confirmed=false`，Runtime 拒绝自动重跑。
- **`--command-permit`**：仅对 Claude 与 Antigravity 生效（Codex 拒绝该参数），使用各自原生语法：
  - Claude：`--command-permit 'python *'`
  - Antigravity：`--command-permit 'regex:^python script\.py$'`（锚定正则，须转义正则元字符，不会把 shell glob 翻译成正则）
  - 原生项目中，Claude 不混用 per-call permit；AGY 的 code_change 必须加 `--native-project`，命令仍需显式 permit。AGY mcp_data 尚未支持。
- **`--deliverable`**：仅用于带 `--project-directory` 的项目任务；默认最多 64 个文件、单文件 64 MiB、总尝试复制 256 MiB（可通过 `--max-deliverable-bytes` / `--max-deliverable-total-bytes` 调整）；同一父目录不允许混用大小写（如 `Out/a.txt` 与 `out/b.txt`）。
- **`--progress`**：只向 `stderr` 节流打印 `pid`、`elapsed`、`stdout/stderr` 字节数和运行状态，绝不泄露模型正文或工具参数；`stdout` 始终保持单个合法 JSON。

---

## 5. 本地观测与历史归档检索

### 5.1 本地运行列表与多视图检查（不连 PG，只读不改状态）

```powershell
# 查找最近本地运行
agent-runtime-inspect --list --root C:\work\my_project --task code_audit --limit 20

# 查看单次运行的结果、原始日志、工作区文件哈希或原生工具调用摘要
agent-runtime-inspect --record C:\work\my_project\.runtime\runs\run_xxx\record.json --view output
agent-runtime-inspect --record C:\work\my_project\.runtime\runs\run_xxx\record.json --view log
agent-runtime-inspect --record C:\work\my_project\.runtime\runs\run_xxx\record.json --view files
agent-runtime-inspect --record C:\work\my_project\.runtime\runs\run_xxx\record.json --view tools
```

**`--list` 的 `live_state` 含义速查**：

| `live_state` | 含义 | 操作建议 |
| --- | --- | --- |
| `terminal` | 记录中已写入终态（`completed`/`failed`/`cancelled`） | 用 `--record --view output/tools` 查看结果 |
| `lease_held` | 新版 `record_lifetime` 记录的租约字节此刻被内核锁占用 | 仅说明租约被占用（可能在准备、执行、封存或清理），不要并发清理或换 ID 重跑 |
| `lease_available_unknown_outcome` | 记录仍非终态，但租约此刻未被占用（常见于进程异常崩溃或断电） | **结果未知！** 绝不能假定失败或自动重跑；检查日志与外部副作用后再决定是否发起新 `request_id` |
| `unknown` | 旧版无 `lease_scope` 非终态记录、坏配置、缺失锁文件或非 Windows 宿主 | 查看 `observation_reason` 并人工核对 |
| `unreadable`（在 `unreadable` 列表中） | 该目录的 `record.json` 损坏或含非有限数字（如 `NaN`） | 已自动隔离，不影响其余记录展示 |

### 5.2 PG 历史检索、无回执恢复与清理

```powershell
# 按任务查每个已知 run_id 的最新归档（时间过滤均要求带时区，按归档时间 archived_at_utc 过滤）
agent-runtime-archive list `
  --root C:\work\my_project `
  --task code_audit `
  --since 2026-12-01T00:00:00Z `
  --latest-per-run --limit 20

# 本地回执丢失后，直接凭 archive_id 查工具视图或字节级恢复到新目录
agent-runtime-archive read `
  --root C:\work\my_project `
  --archive-id run_archive_0123456789abcdef0123456789abcdef `
  --view tools

agent-runtime-archive read `
  --root C:\work\my_project `
  --archive-id run_archive_0123456789abcdef0123456789abcdef `
  --extract-to C:\work\restored_audit_01

# 清理前先 --query 演练，再真正删除（只删 Runtime 自有 Attempt 目录，不动项目和业务库）
agent-runtime-archive cleanup --root C:\work\my_project --archive-id run_archive_0123456789abcdef0123456789abcdef --query
agent-runtime-archive cleanup --root C:\work\my_project --archive-id run_archive_0123456789abcdef0123456789abcdef
```

---

## 6. 故障排查与纯存储恢复 SOP

### 6.1 退出码速查表

| 退出码 | 含义 | 典型场景 |
| --- | --- | --- |
| `0` | 所请求的全部阶段均成功 | 执行成功（且若指定了交付物全部 `captured`、指定了 `--archive` 已 `verified`、指定了 `--archive-cleanup` 已 `complete`） |
| `1` | 运行失败、交付物不完整、归档／清理失败、或运行时校验／配置／环境错误 | 模型执行失败、交付物 `missing`/`too_large`/`capture_failed`、PG `write_failed`/`readback_failed`、缺少静态 `run_archive` 配置；test-run 取到有效定义后检查超时越界也返回 1 |
| `2` | argparse 参数解析或显式 parser.error 校验失败 | setup --smoke 超时越界、`--since >= --until`、非法 `--archive-id`、`--deliverable` 缺 `--project-directory`、重复 `--context-tag`；不要假定所有参数问题都返回 2 |
| `130` | 主动取消或 `KeyboardInterrupt`（Ctrl+C） | 执行期中断、采集期中断、或归档期中断；取消后自动跳过 `--archive` 与 `--archive-cleanup` |

### 6.2 常见故障处理决策表

| 现象／错误 | 根因说明 | 标准处置步骤（严禁盲目重跑模型） |
| --- | --- | --- |
| `archive_status == "readback_failed"` | 写入可能已提交，但独立新连接回读校验失败（如临时网络抖动、角色缺 `archive_content` 的 `SELECT` 权限） | 1. 保留原回执与本地 Attempt 现场。<br>2. 修复连接或权限。<br>3. 直接执行 `recovery` 中的 `agent-runtime-archive read --root ... --receipt <原回执>`（或 `--archive-id`）核验**原档案**。<br>4. 核验通过后再单独执行 `cleanup`，**不要再 `save` 制造重复归档**。 |
| `archive_status == "write_failed"` | 写入事务报错或连接中断（断连场景下事务可能已在服务端提交） | 1. 若报错为 `RunArchiveSchemaUpgradeRequired`，先让 DB owner 执行原子升级 DDL。<br>2. 修复故障后，先按 `recovery` 提示运行 `agent-runtime-archive read --root ... --archive-id <id>` 确认是否其实已提交。<br>3. 确认缺失后再用**新的 `--receipt-out`** 执行 `agent-runtime-archive save --record <原record.json>`。 |
| `archive_status == "unknown"` 且 `receipt_path == null` | 写回执前异常或中断，无回执文件落盘 | 1. 先执行 `agent-runtime-archive list --root ... --run-id <run_id>` 排查是否已落库。<br>2. 确认无记录且修复故障后，执行 `recovery` 中的 `agent-runtime-archive save` 命令。 |
| `deliverables` 出现 `missing` / `too_large` / `capture_failed` | 模型已完成（`run.status == "completed"` 与 `output` 均原样保留），但声明文件未生成、超上限或读时被改写／为链接 | 1. CLI 返回 exit `1`，但业务输出未丢失。<br>2. `archive save` 仍可保存失败证据，但 `scene_complete` 为 `false`，且 `cleanup` 会以 `deliverable_capture_incomplete` **自动阻止清理**，保住现场供排查。<br>3. 排查原项目文件后决定是否调整上限或发起新请求。 |
| `archive save` 报 `declared deliverable snapshot is missing or changed` | 采集完成后 Attempt 内的快照文件被手工改动或删除 | 拒绝伪造归档是刻意保护；核查 Attempt 目录被谁改动，切勿手工篡改已封存记录。 |
| `test-run --archive` 启动前报 `requires a run_archive binding` | `root/.runtime/config.json` 未配置 `run_archive` | 静态预检已帮你在烧模型额度前拦住；按第 3.3 节补齐配置后再运行。 |
| Antigravity 报 `denied_actions` 且无结构化输出 | 无 `--command-permit` 时模型尝试调用 `run_command` 被原生策略拒绝 | 若任务只需读写文件，在 Prompt 明确要求使用原生文件工具；若确实需跑特定命令，补上精确锚定正则 `--command-permit 'regex:^...$'`。 |
| Antigravity 报 `--effort is not supported for model ...` | 原生模型目录已下线旧模型（如 `gemini-3.8-flash-low`） | 运行 `agy models` 查看当前本机目录，显式切换新模型（如 `gemini-4-carbon-low`）；Runtime 绝不静默替换模型。 |
| Codex MCP 调用被拒或不可用 | Codex 默认 `approval_policy="never"`，需确认的服务端工具会被拒绝 | 检查 `codex mcp list --json` 确认服务启用；由负责人按需在原生 Codex 配置或项目 `mcp_servers` 中设置 `default_tools_approval_mode = "approve"`（setup 永不自动开启）。 |
| `--view tools` 显示 `interpretation_incomplete: true` | 原始流缺失、截断、流未正常关闭、有未结束调用、孤立结果或解析告警 | 检查 `attempts[].capture`、`attempts[].streams_closed`、`parse_warnings`、`truncated` 与 `diagnostics`；**不能把空 `calls` 解释为“确定没调用过工具”**。 |

### 6.3 运维红线（绝不执行）

1. **绝不**为了绕过 `request_id` 冲突或未知状态而擅自换新 `request_id` 重跑带外部副作用的任务。
2. **绝不**在 `archive save` 失败后重新运行模型；一律只做纯存储恢复。
3. **绝不**把明文密码、API key、token、DSN 写入 `config.json`、任务定义或 `--context-tag`。
4. **绝不**把隔离测试环境变量 `AGENT_RUNTIME_TEST_DATABASE_URL` 指向生产或业务数据库。
5. **绝不**把 `archive read --extract-to` 指向原业务项目目录（Runtime 本身也会拒绝已存在的目录）。
