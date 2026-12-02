# 发布说明（样例材料）

- 版本号：`v2026.12-rc1`
- 发布负责人：平台研发组

## 变更概要
1. 新增 PostgreSQL 归档目录索引列与无回执查询接口。
2. Windows 并发查询改用 POSIX 替换语义与零抢占锁观察。

## 风险与上线前检查项
1. 【阻断】中央库需由 DB owner 先行执行原子升级 DDL，未升级前新索引写入会报 `RunArchiveSchemaUpgradeRequired`。
2. 【提示】共享环境需升级 wheel 并用真实 `wscred` 凭据完成一次端到端联调。
