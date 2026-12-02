# Agent Runtime 中文文档导航（`0.3.0.dev3`）

dev3 为待审候选；已发布版本仍为 `0.3.0.dev2`。

本目录与仓库内配套文档共同构成 **Agent Runtime for Windows（v0.3）** 的权威说明体系。英文源码 docstring 与公共 Python/CLI API 保持英文原样，设计说明、运维手册与业务样例均以中文提供。

## 核心文档索引

| 文档 | 用途 | 适用角色 |
| --- | --- | --- |
| [产品边界宪章（英文原文）](the_charter.md) | 产品边界与核心不变量（单一任务调用、禁止猜测未知外部副作用、职责切分） | 全部成员 |
| [架构与设计说明书（中文）](architecture_zh.md) | v0.3 分层架构、三家 CLI 适配矩阵、Windows 原生锁／进程／快照机制、数据契约与 PG 表结构 | 研发、架构评审 |
| [部署与运维手册 Runbook（中文）](../docs/runbook.md) | 首次安装、显式烟测、中央 PG 升级 DDL、日常调用、历史检索、故障排查与纯存储恢复 SOP | 一线业务接入、运维 |
| [v0.3 交付与验收计划（中文）](../docs/runtime_v03_delivery_plan.md) | D1–D4 架构决策、Batch 1–5 实施说明与主线冻结门禁 | 项目负责人、评审 |
| [Batch 5 操作与边界（中文）](../docs/runtime_batch5.md) | 本地到期丢弃、单表 PG 任务定义、AGY 原生项目、Provider 能力查询及尚未开放的 AGY MCP | 研发、操作员 |
| [可运行业务样例与真实测试指南（中文）](../examples/README.md) | 4 类 Preset + 原生项目 + 交付物快照 + PG 归档的照抄样例、Python 端到端示例与 `tests/real` 用例对照 | 业务研发、测试 |

## 仓库根目录英文参考文档

| 文档 | 说明 |
| --- | --- |
| [README.md](../README.md) | 英文快速上手与 CLI/Python 契约总览（随 wheel 发布） |
| [MIGRATION.md](../MIGRATION.md) | 从 `0.2.0.dev24`（基线提交 `86eb0d3`）迁移的保留与退役边界 |
| [REWRITE.md](../REWRITE.md) | 最小重写范围与各批次验收记录摘要 |
| [tests/real/README.md](../tests/real/README.md) / [RESULTS.md](../tests/real/RESULTS.md) | 真实原生 CLI + 隔离 PostgreSQL 验收套件运行方式与历史实测证据 |

> 提示：`docs/proposals/` 下的文件为重写前的历史设计提案与过程证据归档，不再作为 v0.3 现行契约。
