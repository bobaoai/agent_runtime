# Track 0 验证记录

日期：2026-11-30（Asia/Shanghai）。基线：`d6db556616301006108ef96e61edff3e37b8966e`。
实施范围与后续合同决定见 [CODE_DESIGN.md](CODE_DESIGN.md)。

## 环境与边界

- Windows 原生宿主；测试解释器为 `C:/Users/bokan.bao/rt-fix24/venv/Scripts/python.exe`，CPython 3.12.10 / pytest 9.2.0。
- MCP 环境复核使用依赖完整的 `C:/Users/bokan.bao/Documents/github/.venv/Scripts/python.exe`（同为 CPython 3.12.10 / pytest 9.2.0）；它能正确加载 pywin32 的 site 初始化。
- PostgreSQL 18.6；为本次验证新建临时 cluster，仅监听 loopback，使用独立测试角色。每个测试创建并清理唯一 schema。
- 未使用宿主业务数据库、中央凭据或真实模型调用。真实 Provider 与 Temporal 集成保持未验证。
- 基线检查使用已有、无源码修改的 `C:/Users/bokan.bao/rt-fix24/astra-core`；通过 pytest `pythonpath` 指向该 checkout 的 src，仅复用当前新增的测试。
- skip 不计为通过；数据库集成在临时实例上另行执行。

## 新增回归的前后对照

新增测试文件：`tests/test_agent_runtime_review_regressions.py`，21 个参数化用例。

| 执行 | 结果 | 原始证据 |
| --- | --- | --- |
| 基线代码，新回归，未配置 PG | 17 failed，2 passed，2 skipped | [BASELINE_REGRESSIONS.log](BASELINE_REGRESSIONS.log)、[JUnit](BASELINE_REGRESSIONS.xml) |
| 基线代码，两个真实 PG 回归 | 2 failed，19 deselected | [BASELINE_POSTGRES.log](BASELINE_POSTGRES.log)、[JUnit](BASELINE_POSTGRES.xml) |
| 修复代码，新回归及 PG Ledger / Registry / registered Module 相关套件 | 97 passed，无 skip | [POSTGRES.log](POSTGRES.log)、[JUnit](POSTGRES.xml) |
| Adapter / Windows runner / execution / cutover 相关回归 | 292 passed，15 skipped | 本次执行输出；最终全量结果另见下节 |
| API 文档生成一致性 | 通过，两个生成文件均无需修改 | `tools/build_agent_runtime_api_reference.py --check` |
| 完整环境中的 MCP 两项失败复核及新增本地回归 | 21 passed，2 个 PG 用例因该次未配置数据库而 skipped | [MCP_ENV_RECHECK.log](MCP_ENV_RECHECK.log)、[JUnit](MCP_ENV_RECHECK.xml) |

真实数据库负例：

1. Reader 完成第一张 release 表的 SELECT 后，另一个连接注册依赖闭包并激活 Module。基线随后读取新 Prompt / Module，抛出 `KeyError: unknown Schema Asset release: schema:native_output@v1`。修复后该 Reader 保持旧快照，下一次读取可得到完整新版本。
2. 同一内容引用先由 Input 声明正确哈希，后由 Prompt Variant 引用。基线接受了哈希不同但自身 bytes/hash 一致的内容；修复后拒绝错误内容，随后正确内容仍可提交。

回归还覆盖：无 Prompt 公共入口及一次执行后的重放、两个授权边界的重复请求、包含非法 UTF-8 字节的协议形状、stdin 关闭异常、结果交接和停止期间的 BaseException、native structured output 不回退、悬空导出。

## 可复跑命令

以下 PowerShell 命令从仓库根目录运行。`$ReviewPython` 指向已安装项目 test extras 的 Python。
数据库用例仅在调用者明确准备的测试实例上设置 `AGENT_RUNTIME_TEST_DATABASE_URL`，fixture 会创建并删除随机测试 schema。

```powershell
$ReviewPython = 'C:/Users/bokan.bao/rt-fix24/venv/Scripts/python.exe'
& $ReviewPython -B -m pytest -q -p no:cacheprovider --tb=short tests/test_agent_runtime_review_regressions.py
& $ReviewPython -B -m pytest -q -p no:cacheprovider --tb=short tests/test_agent_runtime_review_regressions.py tests/test_agent_runtime_postgres_execution_ledger.py tests/test_agent_runtime_postgres_release_store.py tests/test_agent_runtime_registered_module_execution.py
& $ReviewPython -B tools/build_agent_runtime_api_reference.py --check
& $ReviewPython -B -m pytest -q -p no:cacheprovider --tb=short
```

基线命令在同样测试参数前增加：

```powershell
-o 'pythonpath=C:/Users/bokan.bao/rt-fix24/astra-core/src'
```

## 全量测试

共收集 2412 项；结果 **2199 passed，210 skipped，3 failed**，耗时 507.49 秒。
日志：[FULL_SUITE.log](FULL_SUITE.log)；JUnit：[FULL_SUITE.xml](FULL_SUITE.xml)。
本次未将已分类的失败改写为全量通过。

已确认的基线失败：

- `test_agent_runtime_cli_boundary.py::test_attempt_task_folders_keep_inherited_host_access_and_host_readback`：宿主实际 ACL 含显式 ACE，未满足测试的“完全继承”断言。未修改的基线上复现同一断言失败。见 [BASELINE_HOST_ACL.log](BASELINE_HOST_ACL.log) / [JUnit](BASELINE_HOST_ACL.xml)。本批没有修改目录 ACL 行为或放宽断言。
  使用依赖完整的解释器再次复核仍失败，见 [HOST_ACL_RECHECK.log](HOST_ACL_RECHECK.log)。
- MCP 两项：`test_registered_test_run_with_a_claude_double_passes_only_with_actual_effects[actual_effects-mcp_data]` 与 `test_packaged_fixture_serves_a_standard_mcp_client_and_audits_what_it_returned`。原测试解释器导入了共享环境的 mcp，但未完成该环境的 pywin32 初始化，报 `No module named 'pywintypes'`。同一环境的基线同样失败，见 [BASELINE_MCP_ENV.log](BASELINE_MCP_ENV.log)。换用完整环境后两项及全部新增本地回归通过，未修改业务代码绕过依赖。

实现、回归和设计文件的内容 SHA-256 见 [SOURCE_HASHES.json](SOURCE_HASHES.json)。

## 临时资源

临时 PostgreSQL 在测试后已通过 `pg_ctl -m fast -w stop` 确认停止。
数据目录 `C:/Users/bokan.bao/AppData/Local/Temp/agent_runtime_review_pg_zpec45r9` 的清理操作被自动审批机制以 `blocked by policy` 拒绝，未给出更具体原因；目录保留，未绕过审批尝试删除。
