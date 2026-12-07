# 调用输入与静态检查（dev5 起）

本地候选接口。登录门禁属于调用方：Eval Kit 必须在实际 CLI、账号和 CODEX_HOME 下确认登录并明确给齐所有适用控制，缺项/冲突不回退或降级。静态检查不证明登录、模型可用、MCP 授权或未来资源状态。Runtime 通用 API 保留已公开的缺省解析，但不能用这些缺省替代 Eval Kit 缺失的请求。

## 显式业务环境

CLI 重复 `--agent-env NAME`，只传名字，从本次 Runtime 进程环境读取值。Python 使用 `run_task(..., agent_environment={"NAME": "value"})`，不需要修改全局 os.environ。省略或 None/空字典表示不额外选择。键为 ASCII 环境标识符；Windows 大小写冲突拒绝。值必须是无 NUL 字符串，空字符串合法，不做模板或 shell 展开。

选中但缺失、保留名、与所选 MCP 父环境值不一致均报错；不删键继续运行。多个 MCP 同名选择合并。业务显式值可以满足父环境没有的 MCP 同名选择；上游若规定必须来自某个宿主引用，则由上游先检查，不以别处值补位。保留集合与来源规则见 [维护合同](../maintenance.md)。

新记录的 `environment_selection` 只含名字、`source`（`call` / `runtime_process_environment`）及 `selected_by`（`agent` / `mcp:<name>`），不包含值。变量值只在内存中传递；显式业务值的摘要参与已有 request_id 比较，不把原值写进请求索引。旧记录不回填。

## 完整调用检查

在同一条 `agent-runtime-test-run` 命令加 `--check`。任务选择、输入、项目/材料、模型/effort/超时、MCP、许可、业务环境与输出声明与正式执行共用校验。缺失输入文件、坏 selection、错误 schema、非法组合、缺失环境值均返回失败；不用模拟 Provider 来检查。

```powershell
agent-runtime-test-run --root C:\work\host --selection C:\work\selection.json --input C:\work\input.json --transport claude_cli --model claude-sonnet-5-5 --effort low --cli-path C:\tools\claude.exe --agent-env RESEARCH_REGION --check
```

```python
from agent_runtime import load_selection, check_task, run_task

task = load_selection(root, selection)
options = dict(transport="claude_cli", model="claude-sonnet-5-5", effort="low",
               timeout=600, cli_path=claude_exe,
               agent_environment={"RESEARCH_REGION": "APAC"})
report = check_task(root, task, complete_input, **options)
if report["valid"] is not True:
    raise ValueError(report["errors"])
record = run_task(root, task, complete_input, **options)
```

返回 `schema_version="runtime_call_check_v1"`、`valid`、`errors`（`field/code/message`）、`environment_selection`。有效结果 errors=[]；无效结果至少一个字段错误且 environment_selection=[]。CLI valid/invalid 分别 exit 0/1，语法错误 2，中断 130，内部异常沿现有 stderr JSON 返回 1。消费方不能把缺字段、未知结果或错误码当作成功。

检查不启动任何 Provider/MCP 进程，不初始化/更新 Skills，不创建 run/Attempt/请求索引/回执，不执行 record-out/archive/cleanup/progress。PG selection 可能只读访问数据库。它检查新启动的当前输入条件，不预占请求锁，也不承诺后续重放或资源仍然可用。run 继续保留原有幂等与最终启动核对；真正启动时复用同一组校验。

`codex_execution_mode` 缺省为 None：Codex 解析为 host，其他 Provider 不能显式接收该选项。`--material` 与 `--all-materials` 互斥；全选必须有材料根；显式材料项必须是文件；空依赖路径拒绝。选择文件已经固定版本时，不再接受无效的 --version 覆盖或无目标的 release-reference 参数。

输入文件无法读取或解析时错误定位 `/input`；已读取 JSON 的对象类型/Schema 错误定位 `/input_payload` 及其子路径。交付物最多 64 个，context_refs 最多 32 项、单字符串最多 1024 UTF-8 字节、整份规范 JSON 最多 16 KiB；context 的保留凭据键拒绝。单文件和总量字节限额分别为正整数（拒绝 bool），是独立预算，允许总量小于单文件上限；采集时两者都生效。消费方可以要求更严格的预算关系，但那不是 Runtime 的通用约束。

## 注册与启动证据修复

register --bundle 验证原生封套 schema_version、definition、已声明的 definition_sha256 及源 registration_order 类型。错误声明在写入前失败；无旧摘要声明时生成新摘要。task_from_source 在合法版本变更前先验证源摘要，对原生文件显式 preset/task_id/MCP 参数的冲突报错；省略与空序列分开。目录来源仍按原有 CLI/API 缺省注册。

launch 不再接收或扫描转发环境值；模型、摘要及变量引用名保持原样。只有原生 MCP 的明确秘密字段、凭据 URL/参数等位置被遮盖；环境引用字段按其语义保留。合法 `${VAR}`、`Bearer ${VAR}`、`Basic ${VAR}` 模板保留，未知混写字面量在这些敏感位置保留摘要。解析失败不留下半份快照；嵌套秘密差异保持 mismatch。记录与 CLI 内容的逐项核对仍由 `--view launch` 提供。
