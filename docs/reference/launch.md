# 最终启动内容与内部核对

`runtime_run_record_v1.launch` 保存 Runtime 最后准备交给执行器的命令、引用文件和解析结果。消费方可以独立读取这些内容，与自己的实验要求比较。`launch.check` 只报告 Runtime 自身的组装核对，不替代消费方判断，也不表示模型实际调用过某个工具。

## 1. 两个取值来源

1. **请求侧**：任务定义、按优先级解析的执行参数、单次调用参数及选中的 MCP 连接，经现有 Provider 规则生成预期原生配置。在调用渲染器前复制冻结。
2. **启动侧**：解析最终 `PreparedCall.argv`，读回实际引用的 JSON 文件及 Runtime 生成的 AGY Agent 文件，并计算最终 stdin 的摘要。Codex 使用宿主 MCP 清单处理、第二次组装和最终 MCP 核验之后的内容。
3. **比较与执行**：逐项比较原生选项、文件内容、程序、工作目录、超时和 stdin 摘要。不一致或无法解析时，保存失败证据并返回 `LaunchConfigurationMismatch`，不调用模型。通过后交给现有执行器。

现有 `configuration` 保留请求侧的原生配置映射；dev4 的实际启动观察值读取 `launch.parsed`。原有 `execution_parameter_sources` 继续说明参数来源。这里沿用已有 TaskDefinition、JSON 执行参数和 Provider 规则，不新增通用 YAML/profile 系统；AGY YAML 解析限于 Runtime 自己生成的固定 frontmatter。

## 2. 读取入口

```powershell
# 本地记录：不需要原来的临时配置目录仍然存在
agent-runtime-inspect --record C:\work\run.json --view launch

# 已归档记录：从同一次归档读回
agent-runtime-archive read --root C:\work\host --archive-id run_archive_0123456789abcdef0123456789abcdef --view launch
```

```python
from agent_runtime import inspect_test_run_record, read_test_run_archive

launch = inspect_test_run_record(record_path, view="launch")["launch"]
archived_launch = read_test_run_archive(
    root, archive_id=archive_id, view="launch"
)["record_inspection"]["launch"]
```

旧记录没有此字段时返回 `launch=None`；不会重新解析当前配置、重新执行或按 preset 补算。普通 summary 不包含这份较大的快照。

## 3. `runtime_launch_v1` 字段

| 字段 | 含义 |
| --- | --- |
| `schema_version` / `transport` | 固定 `runtime_launch_v1`，以及本次 Provider。 |
| `dispatch` | `not_called`：未到模型执行器交接点；`attempted`：已到交接点，并在调用前发布记录。它不是 OS 已创建进程或 Provider 已接受参数的证明；进程结果读取原有 `process` 与原始日志。 |
| `argv` | 有序参数数组，保留参数边界与未脱敏值的原始拼写。需要脱敏的结构化值会重新编码，位置见 `redactions`。无法安全解析时为 `null`。不是需要再经 shell 执行的命令字符串。 |
| `argv_sha256` | 原始 argv 数组按 Runtime 规范 JSON 编码后的 SHA-256；不包含环境变量块。脱敏后不能用保存的 argv 反算这个原始摘要。 |
| `files[]` | 每个直接引用控制文件的 `role`、原 `path`、`format`（`json`/`text`）、原始字节 `sha256`、`redacted` 与文本 `content`。未脱敏时保留 UTF-8 内容及换行；脱敏 JSON 重新编码。读取 `content`，不要重新打开已经清理的 `path`。 |
| `parsed.program` / `cwd` / `timeout_seconds` | 程序参数与交给执行器的工作目录、超时预算。程序标识不证明 OS 最后解析的二进制身份。 |
| `parsed.positionals` | Codex 为 `['exec', '-']`；其他 Provider 为空。 |
| `parsed.options` | 从 argv 解析的原生选项：无值开关为 `true`；单值为字符串；Claude `--allowedTools` / `--add-dir` 为数组；Claude 内联 JSON 为对象；Codex `-c` 为保留原生点号键的对象。 |
| `parsed.files` | 从文件读回的内容，按 `mcp`、`settings`、`schema`、`agent` 分类。JSON 为对象；AGY `agent` 为 `frontmatter` 对象和 `instructions` 字符串，换行统一为 LF。 |
| `parsed.stdin_sha256` | 最后交给执行器的 UTF-8 stdin 摘要。Claude/Codex 是 prompt；AGY 是原生 stream-json 用户消息。输入与 prompt 文件继续沿用 Attempt 的现有留档。 |
| `check.status` | `matched`、`mismatch` 或 `invalid`。比较在脱敏前进行；两个不同秘密都显示为 `<redacted>` 时也不会误判一致。 |
| `check.differences[]` | `path` 是相对于 parsed 结构的 JSON Pointer；`kind` 为 `missing`、`unexpected`、`different` 或 `unreadable_or_invalid`。可解析的差异保留脱敏后的 expected/actual，解析失败只记录位置与异常类型。 |
| `redactions[]` | 脱敏位置描述及该原始值的规范 JSON 摘要；替换值为 `<redacted>`。位置可以指向 argv 中的结构化配置内部。 |

每个控制文件的读取上限为 16 MiB。重复选项、重复 `-c` 键、未知开关、非法 JSON/TOML、非有限数字和缺失文件都会使核对失败。解析器覆盖 Runtime 实际生成的原生语法；扩展渲染器时也必须更新相应语法与请求映射。

## 4. 三家对应关系与样例

以下 JSON 只列关键字段，路径与模型名用于展示对应关系；完整实际记录由 [真实 CLI 套件](../../tests/real/README.md) 的 R03/R04/R06 留证。

### Claude

请求 `transport=claude_cli, model=claude-sonnet-5-5, effort=low, preset=structured_output`，对应启动选项 `--model claude-sonnet-5-5 --effort low --tools "" --allowedTools "" --permission-mode dontAsk`：

```json
{
  "--model": "claude-sonnet-5-5",
  "--effort": "low",
  "--tools": "",
  "--allowedTools": [],
  "--permission-mode": "dontAsk",
  "--mcp-config": "C:\\private\\control\\mcp.json"
}
```

这些字段来自 `launch.parsed.options`；`--settings` 和 `--json-schema` 也从内联 JSON 解析。所选 MCP 配置在 `launch.parsed.files.mcp.mcpServers`，原文本在 `files[role=mcp].content`。空连接集为 `{}`。

### Codex

请求 `transport=codex_cli, model=gpt-6-astra, effort=low, preset=structured_output, codex_execution_mode=host`，对应 `exec -m gpt-6-astra -c model_reasoning_effort="low" -c features.shell_tool=false -s danger-full-access`：

```json
{
  "-m": "gpt-6-astra",
  "-s": "danger-full-access",
  "-c": {
    "model_reasoning_effort": "low",
    "features.shell_tool": false,
    "approval_policy": "never",
    "web_search": "disabled"
  }
}
```

MCP 直接来自 `parsed.options['-c']['mcp_servers.<name>']`，包含实际传出的 `enabled`、工具过滤、审批规则及可读取的连接内容；未选中的宿主连接以 `mcp_servers.<name>.enabled=false` 记录。输出 Schema 位于 `files[role=schema]`。`shell_tool` 与 OS sandbox 是不同开关。

### Antigravity

请求 `transport=antigravity_cli, model=gemini-4-carbon-low, effort=low, preset=file_review`，对应 `--model ... --effort low --agent agent-runtime-task --settings C:\private\control\settings.json`：

```json
{
  "settings": {
    "enableTerminalSandbox": false,
    "toolPermission": "request-review"
  },
  "agent": {
    "frontmatter": {
      "tools": ["view_file", "write_to_file", "replace_file_content", "finish"],
      "commandExecutionPolicy": "off"
    }
  }
}
```

以上是 `launch.parsed.files` 的节选；`settings.permissions` 还包含实际原生读写／命令规则。Agent frontmatter 是传入的声明，不证明 AGY 的实际工具暴露集合。原生项目省略 `--agent`，不生成或读取项目的 Agent 文件快照；实际 Agent 继续读取日志里的 `observed_agent`。AGY `mcp_data` 仍在前置校验中明确拒绝。

### 错配失败

请求模型为 `test-model`，但最终 Codex 参数被改为 `-m wrong` 时，运行返回 `status=failed`、`failure_detail.error_type=LaunchConfigurationMismatch`，不调用模型：

```json
{
  "dispatch": "not_called",
  "check": {
    "status": "mismatch",
    "differences": [
      {"path": "/options/-m", "kind": "different", "expected": "test-model", "actual": "wrong"}
    ]
  }
}
```

测试还覆盖工具开关、Schema、AGY 权限与 Agent 文件、重复参数、未知选项和 stdin 错配。失败记录同样可以 inspect/归档。若尚未完成最终组装，运行记录可以没有 launch；消费方应报告证据缺失。

## 5. 脱敏与支持边界

dev5 只在原生 MCP 的明确秘密位置处理内容：环境变量/Header 的字面量、已知秘密字段、带凭据的 URL 与命令行秘密参数。环境引用名及完整 `${VAR}`、`Bearer ${VAR}`、`Basic ${VAR}` 模板保留；敏感位置的未知混写字面量保留摘要。`env_http_headers`、`env_vars`、`bearer_token_env_var` 按变量名处理，不把名字误当秘密值。

不读取环境值做全局子串匹配；模型、程序、摘要及其他公开元数据不因此改变。redactions 的位置对键名做 JSON Pointer 转义；files/content 与 argv 项内部路径指向其解码后的原生内容。差异里的 expected/actual 若隐藏，会记录在实际保存的 `/check/differences/...` 位置，不输出虚构的 `/expected/...`。解析失败清空 argv/parsed/files/redactions，仅保留可计算的原始 argv 摘要和错误类型/位置。调用方仍须通过环境引用提供秘密，不能把任意秘密嵌入 Prompt、路径或普通文本并期待自动识别；Provider 自身的原始流保持原有语义。

快照覆盖 Runtime 显式交给执行器的输入，不覆盖 Provider 自动发现的宿主配置、项目 Skills、服务端授权或内部默认值。文件读回发生在启动前；它不是对其他同账号进程并发修改的事务性保证。已配置工具是否真的被使用，继续读取 `--view tools` 与原始流。Runtime 的内部核对与消费方按实验要求做的独立比较各自保留。
