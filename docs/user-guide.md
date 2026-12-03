# 用户使用指南

本指南按日常业务开发的完整工作流组织：**任务注册（本地／PG） → 执行 4 类 Preset → 原生项目与命令许可 → 交付物快照与上下文标签 → 本地观测与工具轨迹 → PG 归档与恢复 → 存储清理与到期丢弃**。全部 CLI 参数完整定义见 [CLI 命令参考](reference/cli.md)，Python 导出接口见 [Python API 参考](reference/python-api.md)。

---

## 1. 注册版本化任务定义

任务定义（`TaskDefinition`）保存 Prompt、输入／输出 JSON Schema Draft 2020-12、Preset 与可选的 `mcp_connections`。**定义绝不包含模型名、effort、超时或凭据**，且同一 `(task_id, version)` 一旦注册即不可变：
- 同内容重复注册是无害幂等操作；
- 修改 Prompt、Schema 或 Preset 必须升级 `version`，否则拒绝写入。

### 1.1 本地注册（默认写入 `root/.runtime/tasks/<task_id>/`）

**方式 A：通过 CLI 从任务 JSON 或 `module_registration.json` 注册**

```powershell
# 从完整 TaskDefinition JSON 注册
agent-runtime-registry register `
  --root C:\work\my_project `
  --bundle C:\work\task.json `
  --selection-out C:\work\selection.json

# 从 module_registration.json（兼容 v2/v3/v4）注册
agent-runtime-registry register-module `
  --root C:\work\my_project `
  --source C:\work\modules\review_doc\module_registration.json `
  --version v1 `
  --preset file_review `
  --selection-out C:\work\selection.json

# 按版本或最新注册顺序读取任务定义
agent-runtime-registry load --root C:\work\my_project --id review_doc --version v1
```

**方式 B：通过 Python API 注册**

```python
from pathlib import Path
from agent_runtime import TaskDefinition, register_task

root = Path(r"C:\work\my_project")
task = TaskDefinition(
    task_id="summarize_note",
    version="v1",
    prompt="Summarize the supplied text and return a JSON object with a concise summary.",
    input_schema={
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {"summary": {"type": "string"}},
        "required": ["summary"],
        "additionalProperties": False,
    },
    preset="structured_output",
)
reg = register_task(root, task)
print(reg["selection"])  # 可保存为 selection.json 供后续精确调用
```

### 1.2 共享 PostgreSQL 任务定义（跨项目复用，不写本地镜像）

在各项目 `root/.runtime/config.json` 配置同名 `release_stores` 绑定（见 [安装手册 §5.4](installation.md#54-部署共享任务定义库task_definition可选)）并设置宿主机 DSN 环境变量后，在 `register` / `register-module` / `register-reviewer` / `load` / `select` 命令追加 `--store NAME`：

```powershell
# 在项目 A 注册到共享库并导出可移植 Selection（不绑定本机 root）
agent-runtime-registry register --root C:\work\project_a --store shared --bundle C:\work\task.json --selection-out C:\work\shared_selection.json

# 在项目 B 直接用该 Selection 执行（自动校验 version 与 definition_sha256）
agent-runtime-test-run --root C:\work\project_b --selection C:\work\shared_selection.json --input C:\work\input.json --transport claude_cli --model claude-sonnet-5-5 --effort low

# 或直接指定命名库与任务名执行（省略 --version 时取当前可见最大 registration_order）
agent-runtime-test-run --root C:\work\project_b --task summarize_note --definition-store shared --version v1 --input C:\work\input.json --transport claude_cli --model claude-sonnet-5-5 --effort low
```

> 传入显式空串 `--store ""` 或 `--definition-store ""` 会立即返回 exit `2` 报错，**绝不静默回退到本地 `.runtime/tasks/`**。

---

## 2. 执行四类 Preset 实战

### 2.1 `structured_output`（无工具结构化抽取／判断）

拒绝一切材料、目录、命令许可与 MCP 连接，只接收 JSON 输入并返回校验通过的结构化 JSON：

```powershell
agent-runtime-test-run `
  --root C:\work\my_project `
  --task summarize_note --version v1 `
  --input C:\work\input.json `
  --transport codex_cli --model gpt-6-astra --effort low `
  --request-id req_summary_001 --progress
```

### 2.2 `file_review`（只读材料分析与独立草稿产出）

将选定材料复制到 `attempt/materials/`（只读，执行后校验字节与属性未被篡改），允许模型在 `attempt/scratch/` 中写入草稿：

```powershell
agent-runtime-test-run `
  --root C:\work\my_project `
  --selection C:\work\selection.json `
  --input C:\work\input.json `
  --material-root C:\work\docs_to_review --all-materials `
  --transport claude_cli --model claude-sonnet-5-5 --effort low `
  --progress
```

> 也可只选择部分文件：用多个 `--material sub/doc1.md --material sub/doc2.md` 替代 `--all-materials`；若需共享只读依赖目录可追加 `--read-only-dependency DIR`。

依赖目录须在调用时显式传入；仅写入 `.runtime/config.json` 的 `read_only_dependencies` 不会自动加入本次调用。

### 2.3 `code_change`（业务项目读写与交付物采集）

必填 `--project-directory`（Runtime 绝不删除或清理该目录），按需开启 `--native-project` 与 `--deliverable`：

```powershell
agent-runtime-test-run `
  --root C:\work\my_project `
  --task fix_bug --version v1 `
  --input C:\work\input.json `
  --project-directory C:\work\target_repo `
  --native-project `
  --deliverable out/report.md `
  --context-tag project=target_repo --context-tag ticket=JIRA-1024 `
  --transport claude_cli --model claude-sonnet-5-5 --effort low `
  --request-id req_fix_1024 --progress
```

### 2.4 `mcp_data`（业务项目 + 声明的 MCP 连接）

注册任务时通过 `--mcp-connection NAME`（或 `TaskDefinition(..., preset="mcp_data", mcp_connections=("NAME",))`）声明所需连接，并提前用 `agent-runtime-setup --mcp NAME` 写入项目 `config.json`：

```powershell
agent-runtime-test-run `
  --root C:\work\my_project `
  --task query_positions --version v1 `
  --input C:\work\input.json `
  --project-directory C:\work\analytics_repo `
  --native-project `
  --deliverable out/positions_summary.json `
  --transport claude_cli --model claude-sonnet-5-5 --effort low `
  --progress
```

---

## 3. 原生项目、命令许可与执行参数优先级

### 3.1 `--native-project` 与 `--command-permit` 组合规则

| Provider | 普通调用（无 `--native-project`） | 原生项目调用（`--native-project`） |
| --- | --- | --- |
| **Claude Code** | 屏蔽 `CLAUDE.md` 与业务 Skills；默认无 `Bash`，传 `--command-permit 'python *'` 后才暴露 `Bash` 并放行对应规则 | 加载 `CLAUDE.md` 与 `.claude/skills/`，开放 `Bash`/`PowerShell`/`Skill`；**不接受** per-call `--command-permit` |
| **Codex** | 屏蔽 `AGENTS.md` 与宿主 Skills；默认 `host` 宿主 Shell 权限；**不支持** `--command-permit` | 加载 `AGENTS.md` 与 `.agents/skills/`；仅支持 `host` 模式；**不支持** `--command-permit` |
| **Antigravity** | 仅支持 `structured_output` 与 `file_review`；命令默认 `deny: ["command(*)"]`，需传 `--command-permit 'regex:^...$'` 放行 | `code_change` **必须**开启 `--native-project`，加载 `AGENTS.md` 与 `.agents/skills/`，保护 `.agents/` 不被写入；命令仍须显式传 `--command-permit 'regex:^...$'` |

- Antigravity 的 `--command-permit` 是**完整命令行的锚定正则表达式**（如 `'regex:^python make_proof\.py$'`），须自行转义正则元字符；Runtime 绝不把 Claude 的 shell glob 翻译为正则。
- 随时可用 `agent-runtime-inspect --providers` 核对当前支持规则。

### 3.2 执行参数四层优先级与来源取证

`transport_kind`、`model_id`、`reasoning_profile` 与 `run_timeout_seconds` 按从高到低顺序合并：
1. **`call`**：本次 CLI 参数或 Python `run_task(...)` 实参；
2. **`workflow`**：`root/.runtime/execution_parameters/workflows/<task_id>.json`；
3. **`workspace`**：`root/.runtime/execution_parameters/workspace.json`；
4. **`default`**：内置默认值（`claude_cli` 默认 `claude-opus-5[1m]` / `xhigh`，`run_timeout_seconds=1200`；Codex 与 Antigravity 必须显式指定模型与 effort）。

每次运行都会在记录中持久化 `execution_parameter_sources`（每项参数的 `{layer, file}`）与 `run_timeout_seconds`，事后即使配置文件被修改也能准确还原本次生效来源。

### 3.3 `--request-id` 幂等与防重放

- 相同 `request_id`、相同输入与配置（含参数、材料、交付物声明与上下文标签）重复调用时，若前次记录已达终态且 `stop_confirmed == true`，直接返回原记录，**绝不重新调用模型或重抓交付物**。
- 相同 `request_id` 但输入／配置不同 → 抛 `ValueError` 拒绝。
- 前次记录仍处于 `running` 或 `stop_confirmed == false` → 抛 `RuntimeError` 拒绝，绝不自动重跑。

---

## 4. 交付物快照与调用方上下文标签

- **`--deliverable RELPATH`**（可重复，最多 64 个文件、30 层目录、默认单文件 64 MiB、总尝试复制 256 MiB，可通过 `--max-deliverable-bytes` / `--max-deliverable-total-bytes` 调整）：
  - 仅在进程**确认停止后**、Attempt 封存前，以句柄锚定只读复制到 `attempt/deliverables/<relpath>`；
  - 拒绝绝对路径、路径穿越、Windows 保留设备名、链接／Junction 与同一父目录大小写混写（如 `Out/a.txt` 与 `out/b.txt`）；
  - 单文件缺失（`missing`）、超限（`too_large`）或读时被改写（`capture_failed`）会单独记入 `deliverables[]`，**不覆盖模型已返回的结构化输出**，但 CLI 返回 exit `1` 且归档清理会被自动阻止以保留现场。
- **`--context-tag KEY=VALUE`**（或 Python `context_refs`）：保存调用方声明的非秘密上下文标签（如工单号、业务批次号，最多 32 项、总 JSON ≤ 16 KiB，拒绝常见凭据键名），不进入模型 Prompt，也不触发 Git 或业务数据库探测。

---

## 5. 本地观测与工具轨迹查看

所有观测命令均**严格只读**，不执行 setup、不修改状态、不连接 PostgreSQL、不阻塞运行中的写入者。

```powershell
# 按条件列出最近本地运行（支持 --task / --status / --transport / --limit）
agent-runtime-inspect --list --root C:\work\my_project --task fix_bug --limit 20

# 查看单次运行的 6 种视图
agent-runtime-inspect --record C:\work\my_project\.runtime\runs\run_xxx\record.json --view summary
agent-runtime-inspect --record C:\work\my_project\.runtime\runs\run_xxx\record.json --view output
agent-runtime-inspect --record C:\work\my_project\.runtime\runs\run_xxx\record.json --view log
agent-runtime-inspect --record C:\work\my_project\.runtime\runs\run_xxx\record.json --view files
agent-runtime-inspect --record C:\work\my_project\.runtime\runs\run_xxx\record.json --view tools
agent-runtime-inspect --record C:\work\my_project\.runtime\runs\run_xxx\record.json --view launch
```

- **`--list` 的 `live_state`**：
  - `terminal`：记录已落终态；
  - `lease_held`：新版连续租约字节当前被内核锁占用（仅表示租约被持有，不代表一定在推理）；
  - `lease_available_unknown_outcome`：记录仍非终态但租约已空闲（常见于异常崩溃），**结果未知，严禁自动重跑**；
  - `unknown`：旧版无 `lease_scope` 记录、缺锁文件、坏配置或非 Windows 宿主。
- **`--view launch`**：读取同次运行的最终启动参数、控制文件、解析结果与内部差异；旧记录返回 `launch=null`。详见 [启动内容契约](reference/launch.md)。
- **`--view tools`**：按 `(attempt_index, session_id, call_id)` 归并三家原生工具调用，分别列出 `calls`、`denied_actions`（仅原生结构化拒绝）与 `diagnostics`（Provider 启动／顶层错误）；若 `interpretation_incomplete == true`，不能将空 `calls` 解释为“确定未调用过工具”。

---

## 6. PostgreSQL 归档、检索与恢复

### 6.1 执行后一站式归档（推荐）

在 `agent-runtime-test-run` 追加 `--archive`（可选 `--archive-receipt-out FILE` 与 `--archive-cleanup`）：

```powershell
agent-runtime-test-run `
  --root C:\work\my_project --task fix_bug --version v1 `
  --input C:\work\input.json --project-directory C:\work\target_repo `
  --deliverable out/report.md `
  --transport claude_cli --model claude-sonnet-5-5 --effort low `
  --archive --archive-cleanup
```

- 执行前静态检查 `root/.runtime/config.json` 是否存在 `run_archive` 绑定，缺失时在消耗模型额度前立即报错。
- 执行结果（`run`）、归档结果（`archive`）与清理结果（`cleanup`）分别报告；若运行或采集被取消（Ctrl+C），自动跳过归档与清理并返回 exit `130`。

### 6.2 独立归档、目录查询与无回执恢复

```powershell
# 独立归档已有运行记录
agent-runtime-archive save --root C:\work\my_project --record C:\work\run.json --receipt-out C:\work\receipt.json

# 按元数据检索归档目录（只读索引列，不拉取大块日志和文件体；时间过滤按 archived_at_utc）
agent-runtime-archive list --root C:\work\my_project --task fix_bug --since 2026-12-01T00:00:00Z --latest-per-run --limit 20

# 凭回执或 archive_id 回读工具轨迹
agent-runtime-archive read --root C:\work\my_project --archive-id run_archive_0123456789abcdef0123456789abcdef --view tools

# 字节级恢复全部归档文件（含交付物快照）到全新目录，绝不覆盖原项目
agent-runtime-archive read --root C:\work\my_project --archive-id run_archive_0123456789abcdef0123456789abcdef --extract-to C:\work\restored_run_01
```

---

## 7. 本地 Attempt 清理的两种策略

Runtime 提供两种职责清晰的本地 Attempt 目录清理方式，**两者均只删除 Runtime 自有 Attempt 目录，绝不触碰规范运行记录（`.runtime/runs/`）、任务定义或业务项目目录**：

| 策略 | 命令入口 | 是否核验 PG 归档 | 适用场景 |
| --- | --- | --- | --- |
| **归档验证后清理** | `agent-runtime-archive cleanup --root ROOT (--receipt FILE \| --archive-id ID) [--query] [--hold]` | **是**（每次重新从 PG 校验 manifest、全部文件与交付物字节一致） | 需要确保所有证据已安全入库后再释放本地磁盘空间 |
| **显式本地到期丢弃** | `agent-runtime-inspect --discard-local --root ROOT --retention-seconds N [--task ID] [--hold] [--apply]` | **否**（返回 `archive_check="not_performed"`） | 未启用 PG 归档、调用方明确接受过期本地现场按保留期丢弃的场景 |

```powershell
# 1) 归档后安全清理：先 --query 演练，确认 cleanable 再执行
agent-runtime-archive cleanup --root C:\work\my_project --archive-id run_archive_0123456789abcdef0123456789abcdef --query
agent-runtime-archive cleanup --root C:\work\my_project --archive-id run_archive_0123456789abcdef0123456789abcdef

# 2) 本地到期丢弃（例如封存后保留 7 天 = 604800 秒）：默认只读预览，不拿锁
agent-runtime-inspect --discard-local --root C:\work\my_project --retention-seconds 604800
# 确认无误后显式加 --apply 执行（Runtime 不自带后台定时任务，可由外部任务计划程序按需调度）
agent-runtime-inspect --discard-local --root C:\work\my_project --retention-seconds 604800 --apply
```

> 本地到期丢弃在 `--apply` 阶段会重新获取排他租约并在同一租约内复核完整归属（`attempt_id`、`run_id`、`task_id`）、终态、停止确认、封存时间与保留期；运行中、停止未确认、未封存、活跃或不可观察租约及 `--hold` 一律保留。清理后规范记录 `record.json` 仍保留，`request_id` 幂等复用继续有效。
