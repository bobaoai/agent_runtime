---
name: agent-runtime-registration
description: 注册、选择和回读 Agent Runtime 任务定义；支持已有 module_registration.json 和单任务 bundle，不执行模型。
metadata:
  skill_class: primary_agent_development
  primary_agent_entry_role: operator
  runtime_distribution: agent-runtime-core
---

# 注册任务

使用业务项目提供的 task source，不在注册时选择模型或生成 Workflow/授权对象。
旧 source v2/v3/v4（module_registration.json、prompt.md 和 schema 文件）仍可读。

普通任务：
`agent-runtime-registry register-module --root ROOT --source SOURCE --version VERSION
--preset PRESET --selection-out SELECTION`

Reviewer：`register-reviewer` 使用同样参数，默认 preset 为 file_review。
MCP 任务用 mcp_data，并重复 `--mcp-connection NAME` 声明所需连接。
`--workflow-id NAME` 可以保留已有调用名称；它只命名一个任务，不创建图。

同版本同内容注册可重复；内容变化须使用新版本。回读：
`agent-runtime-registry load --root ROOT --id TASK --version VERSION`
已有版本的选择文件：`agent-runtime-registry select --root ROOT --workflow TASK
--version VERSION --selection-out SELECTION`。

选择文件由代码生成，不手写或修补 hash/ref。现有 dev24 选择文件继续可读。
多节点 Workflow 和自动重试已退役；不要删除原数据或假装完成了迁移。

需要共享 v0.3 定义时，register/load/select 加 `--store NAME`，使用现有 release_stores 绑定。
先由 owner 执行 task_definition_ddl；普通注册只 INSERT，不执行 DDL 或写本地镜像。
生成的 PG selection 可供具有同名绑定的其他项目使用，读取仍核验版本内容摘要。
执行可用该 selection，或 `--task TASK --definition-store NAME --version VERSION`。
