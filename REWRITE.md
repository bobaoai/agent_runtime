# Runtime rewrite — first review commit

Scope confirmed by the user on 2026-11-30: preserve common CLI operations,
read existing task definitions and archives, allow incompatible Python APIs and
internal models. The user requested this minimum implementation be committed for review
before further expansion. This is a review snapshot, not a published release.

Rollback/base commit: `86eb0d3` on `codex/runtime-rewrite` contains the Track 0
changes and evidence. Unrelated untracked project files have been preserved.

## Implemented scope

- Versioned TaskDefinition, immutable registration, exact selection and legacy data reader.
- Direct Claude/Codex/Antigravity CLI translation and a one-call runner.
- Native Windows creation-time Job assignment, explicit inherited handles, bounded raw streams,
  timeout/cancellation and invocation-owned descendant cleanup, including natural exit.
- Durable local run records and explicit request IDs; unknown outcomes are not automatically rerun.
- Common registration/run/inspect/setup/archive commands and three operator Skills.
- Existing dev24 definition and archive fixtures remain readable; PostgreSQL definition reading
  is read-only, and the established run-archive format is retained.
- Small package exports/build; retired Workflow/authorization/Ledger/Temporal/manual-registry code
  and its feature-specific tests removed. Native host, process, directory, workspace and schema
  behavior tests have been retained in the new test suite.

At `d986937`, Python source count (including __init__.py): **121 files / 56,627 lines → 24 files / 6,629 lines**.
This is measured source size, not an assertion that the rewrite preserves all retired features.

## Suggested review order

1. `src/agent_runtime/definitions.py` and `legacy.py`: version identity and old-definition conversion.
2. `src/agent_runtime/runtime.py`: preparation, one invocation, record persistence and repeat requests.
3. `src/agent_runtime/providers.py`: actual CLI flags, MCP selection and native result formats.
4. `src/agent_runtime/invocation/invocation_windows_process.py`: creation-time Job/handle ownership.
5. `src/agent_runtime/run_records.py` and `archive.py`: new/old record reading and archive compatibility.
6. `MIGRATION.md`: deliberately retired interfaces and behavior changes.

## Verification at review handoff

- Full new test suite: **114 passed, 3 skipped**; the three skips are PostgreSQL cases.
- Those PostgreSQL cases run separately on a new isolated PostgreSQL 18.6 instance: **3 passed**.
  The test server was stopped after validation; no business database was used.
- Wheel built and tested outside the checkout; cold `python -I -S` import, entry points, packaged
  Skills and old-definition/record reading passed.
- All three operator Skills passed skill-creator quick_validate.
- Real tool-free model calls: Claude Code 2.1.332 / claude-sonnet-5-5,
  standalone Codex 0.166.0 / gpt-6-astra, Antigravity 1.5.20 / gemini-3.8-flash-low:
  each returned and recorded `{"value":"ok"}`.
- Real Codex native-project acceptance passed: project Skill instructions, a synthetic local
  MCP tool invocation (server-side audit), written file and returned value all matched.

Private live records and test XML remain under `.scratch/runtime-rewrite/` and
`.scratch/runtime-rewrite-final.xml`; they are not included in the public package.

## Known review items / incomplete acceptance

- Claude native-project acceptance did call the local MCP tool and write the correct proof file,
  but its final `value` contained a serialized JSON object rather than the expected plain text.
- Antigravity file acceptance read the material and wrote the correct copy, but had the same
  final-value wrapping issue. These runs were technically completed/schema-valid; strict business
  fixture checks did **not** pass. No second JSON parse was added to hide that discrepancy.
- Model outputs are preserved exactly after Provider-specific schema normalization; business
  acceptance remains outside the Runtime. Review the prompt/output contract before extending it.
- Native probes exposed and fixed the Antigravity `.agents/agents/` path and Codex MCP inventory
  configuration mismatch. Codex live execution was verified with the standalone 0.166.0 binary;
  the desktop-bundled alpha binary was not reverified after those fixes.
- Multi-node Workflows, old execution-Ledger APIs, Temporal, Unix callbacks and Live Inspector
  HTTP are retired. Raw old local definition JSON remains inspectable with registry load --raw.
- No production migration, package publication, remote push or business task execution was performed.

## Review follow-up after d986937

The first minimal-core review was handled as a separate correction, without restoring
retired platform models or adding a new service layer.

- Correct the Antigravity fallback import; remove unused provider declarations and CLI setup wrapper.
- Bound path checks to the selected scope, accept cloud hydration tags and retain symlink/junction checks.
  Native junction and metadata-tag tests passed; an actual OneDrive sync client was not used for validation.
- Keep normalized model names with their observation source; retain raw usage and publish five normalized counters.
- Merge Windows environment variables case-insensitively while preserving spelling; reject invalid native-block
  entries, omit empty PATH entries and resolve quoted Windows PATH components.
- Preserve the original process-start failure even when pipe cleanup fails; still release the Job and other handles.
- Publish matching final canonical/Attempt archive records, including archive_path and the final seal state.
- Check replay paths, report request-lock contention and missing MCP configuration clearly; bound legacy PG connections
  and refuse a definition-store DSN variable that is also forwarded to MCP.
- Restrict files inspection to owned workspaces and explicit traversal/read budgets.
- Fix the schema-node iteration to reject actual external $ref nodes without confusing property names with schemas.

Validation: 142 passed, 3 skipped; the three PostgreSQL tests separately passed on the isolated local test server.
The server was stopped after use. A final wheel build/check is included in the test suite.

The two previously failing live fixtures now use an explicit plain-text value description and matching instructions.
The strict expected value, actual file-content checks and MCP audit checks are unchanged. Runtime still performs no
second JSON parse. Both checks passed:

- Claude native project: Skill-derived suffix, actual local MCP read (1 call), proof file and returned plain value.
- Antigravity file task: material read, exact copied text and returned plain value.

The repeatable explicit probe is `tests/runtime/live_acceptance.py`; it is not part of automatic pytest collection.
Private records: `.scratch/runtime-review-fixes/live/`. Test evidence: `.scratch/runtime-review-fixes.xml` and
`.scratch/runtime-review-fixes-postgres.xml`. The original failed records remain under `.scratch/runtime-rewrite/`.

Usage definitions follow the provider documentation:
[Claude caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching),
[OpenAI usage](https://developers.openai.com/api/docs/guides/agents-api/observability), and
[Gemini UsageMetadata](https://aistudio.google.com/api-reference/generate-content).

The existing optional workstation wscred archive binding remains unchanged; alternate hosts still use the existing
connection_factory / from_dsn interfaces. No package publication, remote push or business data migration was performed.

## Default-permission correction

The user clarified that all presets must default to no OS sandbox. The rewrite had
incorrectly retained Codex's old configured/read-only default. API and CLI now default
to host for all presets; Claude explicitly disables its OS sandbox and Antigravity
continues to disable its terminal sandbox. Native project context loading is independent
of that default. Codex configured mode requires an explicit caller choice.

The earlier real R-04 and R-15 Codex failures were caused by that incorrect Runtime default:
material read declarations did not grant the sandbox identity access to private test
folders. No host ACL was changed. Both cases passed after correcting the default.
Windows Jobs remain process-lifetime management, not filesystem/network isolation.

## Complete real CLI acceptance

On 2026-12-01, production baseline `0b89a6c` completed the colleague's 38-case native
CLI suite: **37 passed, 1 failed, 0 unverified**. The Antigravity R-15 failure was a
native command approval denial followed by a terminal event without structured
output. An unchanged diagnostic rerun passed; the intermittent failure remains
reported rather than relabeling the full run as green. Both Codex material/path
cases passed with the corrected default. The regular suite passed 153 tests with
3 PostgreSQL skips; those 3 cases separately passed after the review fixes.

See [real acceptance results](tests/real/RESULTS.md) for environment, coverage,
evidence locations and remaining limitations, and [running the suite](tests/real/README.md)
for explicit commands. The real suite is separate from default pytest collection.

## Native command-policy review follow-up

The R-15 review identified a fixable adapter mismatch: Antigravity advertised command
tools and auto execution without a command permit. Unpermitted file tasks now disable
command execution, deny commands explicitly and request native file tools; permitted
commands remain available. Claude exposes Bash only with a permit or native project.
Antigravity missing-output errors include native denied_actions. OS sandbox defaults
are unchanged. R-07/R-16 now exercise default execution parameters; README/CLI help
explain provider-specific permit syntax.

Validation on 2026-12-01: **158 passed, 3 PostgreSQL skips** in the regular suite;
**23 passed, 15 deselected** in one real CLI run. The raw-record audit confirmed file
tools for Antigravity R-04/R-15, actual command execution for R-04b, and the intended
Claude Bash exposure. Antigravity still advertises all 60 tools despite its frontmatter;
this is documented rather than treated as verified tool isolation. Details and original
full-run evidence remain in [real acceptance results](tests/real/RESULTS.md).

## Batch 1 installation and observation

The framework review and D1-D4 choices are recorded in
[the delivery plan](docs/runtime_v03_delivery_plan.md). Lease occupancy is not proof
of a live CLI; trace failures are not automatically permission denials; latest-per-run
deduplication must state its historical coverage; end-of-run file capture is not an
atomic project snapshot. These corrections govern subsequent batches.

Batch 1 adds explicit `agent-runtime-setup --smoke` with a caller-selected provider,
model and effort. It makes one nonce-checked structured call through run_task and
keeps the ordinary record, without registration or retries. Default setup remains
model-free and now emits valid installed smoke templates. `test-run --progress` uses
the existing channel for throttled PID/time/byte facts on stderr; stdout stays JSON.
It does not parse or print provider tool arguments. Operator Skills and README agree.

Validation: 169 passed, 3 PostgreSQL skips. Installed/native run: 6 passed, 1 failed
because the former Antigravity model/effort selection was rejected. A separate smoke
using its current native catalogue's gemini-4-carbon-low / low passed; the test default
now names that model. Claude/Codex installed smoke and real wheel-only CLI progress
passed. Evidence and the initial test-venv dependency correction are retained in
[RESULTS.md](tests/real/RESULTS.md). Subsequent delivery is recorded below.

Batch 1 review follow-up: smoke pre-record exceptions and interrupts now retain the same
result keys with unknown run fields null; cancellation is distinct from incomplete setup.
Timeouts reject values outside 1..86400 before writes. Successful smoke removes its next
step, and configured paths are reused. Installed tests now execute generated templates
and actual console entry points. Validation: 174 passed / 3 PostgreSQL skips; installed
native suite 7/7 passed with console evidence under `.scratch/real_evidence/batch1_followup/`.

## Batch 2 local run and tool inspection

`inspect --list --root` lists existing local runs with filters, bounded scanning and
separate unreadable rows. New executions hold one lease before publishing their first
record through sealing and final snapshot publication. Their lease_scope marks that
contract; older nonterminal records are not lock-probed. Queries observe occupancy only,
never infer process identity, repair a status, create a lease or retry a task. Windows
list reads permit atomic record replacement, including under concurrent readers.

`inspect --view tools` and `archive read --view tools` derive call rows from retained
native streams through trace.py. Repeated start/completion events share one row; missing
facts stay null. Confirmed denial entries and provider diagnostics are separate from
tool failures. Unsupported/truncated evidence is visible and raw bytes stay unchanged.
The Python exports are list_local_runs and extract_tool_trace.

Validation: 185 regular passes / 3 PostgreSQL skips; the 3 isolated PG checks passed;
14 final focused inspection/wheel checks passed. Native batch: 6/8 initially, followed
by 2/2 Codex checks after fixing diagnostic classification and one unchanged MCP-timeout
recheck. The original intermittent MCP availability failure remains visible in RESULTS.md.
Batch 3 PG indexing and Batch 4 deliverable capture remain planned.

Batch 2 review correction: Windows atomic replacement now uses FileRenameInfoEx POSIX
semantics; observation reads the mandatory lock byte without acquiring a competing lock.
Stress tests cover persistent readers, 150 writes, 800 concurrent observers and 200
exclusive acquisitions. Single-record reads share the snapshot mechanism. Bad local
records/config, timestamp ordering, sealing conflict reporting and native trace edge
cases were corrected. Validation: 192 regular passes / 3 PG skips and 3/3 real concurrent
inspection cases; see RESULTS.md for evidence and filesystem coverage limits.

## Batch 3 archive lookup and execution handoff

The existing two-table archive now stores queryable run/task/request/provider/model/time
and normalized token metadata in the same transaction as content. Existing rows remain
nullable until an owner chooses a separate backfill. run_archive_upgrade_ddl returns
additive, type-checked SQL for explicit owner use; old archive reads work before upgrade,
while new indexed writes/queries report that an upgrade is required.

archive list filters metadata without reading blobs, and latest-per-run picks the newest
known run_id before filters with stable archive_id tie ordering. read and cleanup accept
archive_id directly while retaining content verification and cleanup ownership checks.
test-run --archive returns separate run/archive/cleanup outcomes; readback failures retry
the original reference, and write errors are checked for a possible committed archive
before resaving. None of these recovery paths reruns a model or alters the run record.

Validation: 199 regular passes / 8 PostgreSQL skips; all 8 isolated PostgreSQL tests passed;
real R-13 passed including receipt loss, catalog lookup, byte restoration and cleanup.
The database server was stopped. Production DDL and shared installation remain separate
deployment actions; the generated upgrade preview is under `.scratch/batch3/`.
Batch 4 declared deliverables/context capture remains planned.

Batch 3 review follow-up: static configuration is checked before a paid invocation;
unwritten receipt paths are null, unknown writes have conditional storage-only recovery,
and cancellation skips automatic storage/cleanup. Archive usage errors are consistently
exit 2. Upgrade DDL is one atomic statement even under autocommit, tested with failures
both before and after ALTER. Nine isolated PG tests passed; no production schema changed.

## Batch 4 declared project snapshots

The implementation adds execution-time Runtime Python/OS facts, explicit flat context
labels and bounded copies of declared project files after confirmed stop. Snapshots
remain inside the existing Attempt and use the existing archive/readback/extraction
path. It adds no database structure or connection settings. Capture failures do not
replace model results; CLI success requires requested captures, cancellation skips
automatic storage, incomplete captures retain the scene, and modified captured bytes
are refused by archive verification. No whole-project or Git/environment scan occurs.

Validation: 217 regular passes / 9 PostgreSQL skips, 14 focused capture/wheel passes,
and a real installed native-project capture followed by real PG archive/cleanup/restore.
The restored snapshot remained unchanged after a later edit to the source project file.
See RESULTS.md for evidence and the remaining central-binding deployment gate.

Batch 4 review closeout: shared parent-directory casing is validated before invocation;
the attempted-copy budget is clamped at zero without hiding over-limit reads; null
deliverables remain compatible across CLI/archive/cleanup; and capture argument errors
are usage errors before task lookup. The size-limit diagnostic now has a semantic name.
Validation: 39 focused checks and 225 regular passes / 9 PostgreSQL skips, including wheel
checks. No storage or permission surface was expanded.
