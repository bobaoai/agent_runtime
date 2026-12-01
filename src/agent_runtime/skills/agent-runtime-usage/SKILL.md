---
name: agent-runtime-usage
description: 选择并使用 Agent Runtime 的四种任务预设，接入原生项目、已有 MCP 和业务 Python；运行、检查或归档用户指定的任务。
metadata:
  skill_class: primary_agent_development
  primary_agent_entry_role: operator
  runtime_distribution: agent-runtime-core
---

# 使用 Agent Runtime

Runtime 0.3 直接执行一个有版本的任务，保存结构化结果和运行记录。
业务 prompt、输入内容、输出标准和项目资源由用户或业务项目提供。

按需要选择 preset：
- `structured_output`：JSON 输入，无任务工具。
- `file_review`：读取选定材料，在 Runtime scratch 中写草稿。
- `code_change`：在调用者指定的项目中读写文件、运行命令。
- `mcp_data`：项目工作区加任务声明的 MCP 连接。

先使用 `agent-runtime-registry load --root ROOT --id TASK --version VERSION` 查现有定义。
注册新定义使用 `register-module --source SOURCE --preset PRESET --version VERSION --selection-out FILE`。
`register-reviewer` 默认使用 file_review；不要因为任务叫审核就替换业务判断规则。

执行使用 `agent-runtime-test-run --root ROOT --selection FILE --input INPUT --transport TRANSPORT
--model MODEL --effort EFFORT --record-out RECORD`。`--workflow TASK` / `--task TASK` 是按名称选择的形式。
Codex 和 Antigravity 要求明确模型及 effort。不要从任务名称猜测模型。

项目已有指令和 Skills 时，使用 code_change 或 mcp_data，加 `--project-directory PROJECT
--native-project`。所有 preset 默认不启用 OS sandbox，Codex 默认使用 host 模式，项目目录表示任务范围。
`native_project` 负责加载项目上下文，不是默认退出 sandbox 的开关；仅明确传 configured 才选择 Codex sandbox。
业务解释器由项目指令指定；Runtime 不安装业务依赖，不接管业务数据库。

先用 `agent-runtime-inspect --providers` 看 Runtime 支持范围。三家许可语法不互相转换。
AGY 支持 code_change + native_project；命令须显式给原生规则，如
`--command-permit 'regex:^python make_proof\.py$'`。没有 permit 仍拒绝命令。
AGY mcp_data 尚未支持，不能为了接入而修改全局或业务项目的 MCP 配置。

普通 setup 不调用模型。用户要求验证已登录 CLI 时，用
`agent-runtime-setup --root ROOT --provider PROVIDER --smoke --model MODEL --effort EFFORT`，
一次选一家 Provider，使用已选定的模型；这会消耗一次真实模型调用并保留运行记录。
检查报告中的 `smoke.status` 和 `smoke.record_path`；烟测不证明 MCP 或业务验收通过。

Claude/Codex 已有 MCP 连接通过 `agent-runtime-setup --root ROOT --provider PROVIDER --mcp NAME` 导入，
任务注册时以 `--mcp-connection NAME` 选择。只传选定连接，不检查 MCP 内部授权或登录文件。

保存返回的 record_path 或 --record-out。用 inspect 的 summary/output/log 查看真实执行结果。
任务成功、业务结论正确、归档成功分别判断。未知结果或停止未确认时先检查现场，不自动重跑。
