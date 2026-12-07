# 持久化执行事实：runtime_tool_trace_v2

本次 dev7 候选的新执行在进程收尾后、运行记录最终封存前生成一次 `record.tool_trace`。成功、失败与取消都保留可提取的事实；投影失败不会改写运行的实际 status、failure_detail 或 process 状态。此接口负责事实，不决定额度暂停、重试或成绩。

同号历史候选并不具备 v2。安装时核对交付提交/wheel SHA，读取时检查 `schema_version`，不按版本字符串或当前配置补认能力。

## 读取与历史规则

| 入口 | 返回位置 |
| --- | --- |
| `run_task` / `agent-runtime-test-run` 的原始记录 | `tool_trace` |
| `extract_tool_trace(record)` | 直接返回投影对象的副本 |
| `inspect_test_run_record(record, view="tools")` / `agent-runtime-inspect --record FILE --view tools` | `tools` |
| `read_test_run_archive(..., view="tools")` / `agent-runtime-archive read ... --view tools` | `record_inspection.tools` |

带 tool_trace 的记录读取已保存投影，不重新解码日志。字段存在但为 null、结构损坏或 schema 未知时明确失败，不回退。没有该字段的历史记录沿用现有 `runtime_tool_trace_v1` 只读提取，不写回、不补成 v2。要求 v2 的新消费者必须拒绝缺失/v1/未知 schema，不能回退到自行解析原始流。运行尚未收尾时也可能没有该字段。

`extract_tool_trace` 的 max_bytes/max_events 对历史记录限制读取/解释预算；对已保存 v2 则拒绝超过请求预算的整份投影，不生成另一份截断结果。默认值为 64 MiB / 100,000 行。

## 顶层结构

| 字段 | 类型、含义 |
| --- | --- |
| `schema_version` | 固定 `runtime_tool_trace_v2` |
| `calls` | 按 attempt/session/native ID 关联的调用事实列表；关联冲突时保留分开的观测，不以最后一条覆盖 |
| `attempts` | 每个 Attempt 的捕获、初始化、模型和用量事件 |
| `denied_actions` | 原生明确报告的拒绝条目；通用工具失败不等于拒绝 |
| `diagnostics` | 原生错误、rate-limit 事件、stderr 文本及解释缺口；不包含暂停/重试决定 |
| `parse_warnings` | 非负整数，解释问题计数 |
| `truncated` | 布尔，投影读取预算不足；不是原始流是否完整的结论 |
| `interpretation_incomplete` | 布尔；空/缺失/损坏流、非精确捕获、未闭合流、未知影响事实的事件、未闭合/无法关联调用及不可读请求等为 true |
| `events_read` / `bytes_read` | 本次投影检查的原始行数和解码字节数，含 stdout/stderr；不声称上游总输出量 |
| `summary` | total_calls、error_calls、unresolved_calls、denied_action_entries、by_category。冲突行是不同观测，不能在不检查 association 时当作唯一实际调用数 |

所有 `source` / `sources[]` 位置为 `{stream, line, pointer}`。stream 是 stdout/stderr，line 从 1 开始，pointer 是行内 JSON Pointer；纯文本为 null。调用来源指向 tool_use/tool_result 块或 Codex item，不是读取当前文件的路径。关联索引 attempt_index 从 0 开始。

## calls：请求、身份与结果

每行保留 `attempt_index`、`attempt_id`、`session_id`、`call_id`、`tool_name`、`category`、`target_summary`、`status`、`is_error`、`exit_code`、`duration_seconds`、`error_summary`、`call_observed`、`first_line`、`last_line`、`sources`。

- 原生标识缺失为 null，不生成假 call_id。`association` 为 identified / unidentified / conflict。没有明确 session 的事件不强行合并；不同 Attempt 或 session 的相同 ID 相互独立。
- Claude 从本条事件的 session_id 关联；Codex 从 thread.started 的 thread_id 或事件显式 thread_id 关联；AGY 使用原生 conversation_id。未知归属保持未知。
- status 为 unknown / started / returned / completed / failed；is_error 仅为原生可判断的布尔或 null；exit_code/duration 未报告时为 null，不填零。
- `mcp_server` / `mcp_tool` 为原生服务器名/工具名或 null。Codex 保留 tool_name=mcp_tool_call，同时单列 server/tool；Claude 名称可明确拆分时提取，多个分隔位置无法确定时给诊断，不查配置猜测。

`request` 固定为 `{state, value, redactions, reason}`：

| state | 含义 |
| --- | --- |
| available | 已报告可读取 JSON。value 为原值；明确的 `{}` 与 null 都是实际报告，不能混同缺失 |
| redacted | 已报告，明确秘密位置被遮盖；value 为可见结构，redactions 给出相对 value 的 JSON Pointer 与原值规范 JSON SHA-256 |
| unreported | 原生事件未报告请求；value=null、redactions=[]、reason=null |
| unreadable | 无法作为有限、有效 JSON 值读取；value=null，reason 说明原因 |
| withheld | 顶层不透明字符串请求或超出单项预算；value=null，reason 为 opaque_request/size_limit，并保留原值摘要 |

Codex command_execution 的 request 是 `{command: 原生命令}`；file_change 是 `{changes: 原生更改列表}`；web_search 有 query 时为 `{query: 原生值}`；MCP 取原生 arguments，Claude 取 input。顶层字符串形式的 arguments 不擅自二次解释成业务 JSON，按 opaque_request 处理。工具结果正文不复制进请求；错误结果可进入 diagnostics。

## attempts：初始化、模型、用量与捕获

| 字段 | 含义 |
| --- | --- |
| attempt_index / attempt_id / transport | 本条归属；身份不跨 Attempt 合并 |
| capture.stdout / capture.stderr | `{origin, byte_count, inspected_bytes}`；origin 为 raw_bytes / legacy_text / missing / invalid。byte_count 是已解码保存字节数，预算不足或未知为 null；inspected_bytes 是本次实际检查字节数 |
| capture.byte_capture_exact / output_streams_closed | 复制原日志的布尔或未知值。精确捕获、管道关闭与完整语义分别判断 |
| parsed_lines | 成功解码为 stdout JSON 对象的行数，不等于全部事件已支持 |
| initializations[] | session_id、source、model、tools、mcp_servers、skills、plugins、redactions。未上报字段为 null，明确空列表为 []；无 init 则列表为空，不表示“什么也没加载” |
| model_observations[] | `{session_id, model, source}`，只收原生报告，也保留失败前已出现的报告，不从请求 model 补算 |
| usage_events[] | `{session_id, usage, model_usage, source, redactions}`；保留原生对象及单位，Claude modelUsage 放在 model_usage。未上报为 null，不填零、不在此重复求和 |

initializations 的 MCP 条目保留原生 name/status；plugins 保留原生条目。加载/可见 Skill、发起 Skill 工具调用、读到 SKILL.md 和业务成功是不同事实。Codex 没有报告 init 或 modelUsage 时保持未知。

已有 `record.usage/usage_format`、`observed_model`、`provider_log.cli_version/raw_usage/model_observation_source/usage_diagnostics` 继续可用；它们不是每条原生事件的替代品。v2 的初始化与用量提取不以整体执行成功为前提。

## diagnostics：错误事实与可读性

每条包含 attempt_index/attempt_id/session_id、source、kind、code、native_type、message、message_state、redactions、reason、http_status、retry_after、reset_at、details。

- message 是原生字符串或 JSON 值，未知/不可读时为 null；message_state 与 request.state 使用相同可读性枚举。消费方可对可读 JSON 做普通 JSON 编码以使用自己的文本判断，不需要再懂 Provider 流。
- code/native_type/http_status/retry_after/reset_at 只复制原生标量；不换单位、不补当前时间。details 保留受支持的 rate-limit 状态字段。原生 rate_limit_event 可以是 allowed，不代表本次被限流。
- Claude error、失败 result/errors、rate_limit_event，Codex error/turn.failed/item error，AGY 错误 result/tool error，以及 stderr 行均可定位。无法解析的 UTF-8 stdout 文字保留为 invalid_stdout_event 并标解释不完整；坏 UTF-8 给编码诊断，不冒充可读消息。
- 成功业务输出中提到 quota/429 不自动成为错误；原生未报告额度/限流代码时，Runtime 不按文本替消费方决定调度。
- 不带可靠 session 归属的 stderr 使用 session_id=null，不归给最后一次工具调用。

## 秘密、限额与故障边界

此投影仍是私有运行证据，不进入 progress。明确 credential 键、凭据 URL/参数以及 credential 赋值文本被遮盖；不按父环境变量值全局替换，不宣称任意业务字符串都能自动识别秘密。redactions 中 path 相对对应 value/message（结构化消息按其 JSON 结构解释）；摘要不等于明文可见。初始化及用量对象的遮盖位置相对该条目。

读取默认 64 MiB 双流、100,000 原始行；请求/单个初始化或用量对象最多 256 KiB、诊断消息最多 16 KiB、嵌套深度最多 32、原生标识最多 512 字符。最终投影最多 64 MiB。超限或坏形状明确产生不可读/解释失败，不无限膨胀记录。

无法生成投影时保存 schema=v2、interpretation_incomplete=true、kind=projection_error 的最小结果，只记录异常类型。既有运行失败/取消/停止状态保持原事实。当前重点验收 Claude/Codex；AGY 已有调用形状继续提取，未验证的新事件不推定已支持。
