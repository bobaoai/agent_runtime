# Agent Runtime for Windows

> 中文文档：[文档总目录](designDoc/README.md) · [架构与设计说明书](designDoc/architecture_zh.md) · [部署与运维手册（Runbook）](docs/runbook.md) · [可运行业务样例与真实测试指南](examples/README.md)

`agent-runtime-core 0.3.0.dev3` (unreleased candidate) runs one versioned task through Claude Code, Codex or
Antigravity and saves its result and execution evidence. The task owner supplies
instructions, schemas, business resources and acceptance criteria.

The runtime has four responsibilities:

1. Register and load exact versions of task instructions, input/output schemas and execution presets.
2. Prepare a Windows CLI invocation, its environment, materials, work directory, timeout and cancellation.
3. Validate the returned result; preserve raw logs, reported usage and a local run record; inspect and archive it.
4. Run native projects with their existing instructions, Skills, Python and selected MCP connections.

There is no Workflow engine, authorization service, event ledger, HMAC claim chain,
Temporal scheduler or automatic model retry in this version. Python APIs are intentionally
incompatible with dev24; existing single-task definitions and run archives remain readable.
See [migration details](MIGRATION.md) and [product boundary](designDoc/the_charter.md).

## Install and prepare a project

Windows 11 and Python 3.11+ are supported. Install and sign into each native CLI through
its own supported setup. Runtime never accepts credentials in task input.

```powershell
python -m pip install ".[cli_tools,postgres]"
agent-runtime-setup --root C:\work\my_project --provider both
```

`setup` maintains `.runtime/config.json` and the three operator Skills in `.agents/skills`
and `.claude/skills`. Existing business Skills and project instructions stay with the project.
Use `--provider claude`, `codex` or `antigravity` to prepare one CLI. Explicit native paths
are `--claude-path`, `--codex-path` and `--antigravity-path`. A `.cmd`/`.bat` launcher is not
accepted as the native executable.

To select an existing MCP connection, use `--mcp NAME`; an explicit source can be supplied
with `--mcp-config FILE`. Setup preserves the selected connection's native configuration.
Provider authentication and service authorization remain owned by the CLI and service.

Ordinary setup does not call a model. To explicitly verify one signed-in provider,
use the installed smoke check with a model and effort you have selected:

```powershell
agent-runtime-setup --root C:\work\my_project --provider claude --smoke --model claude-sonnet-5-5 --effort low --run-timeout-seconds 120
```

Use `codex` or `antigravity` with its model for another provider. Smoke accepts one
provider at a time, makes one tool-free call, checks an exact random nonce, and keeps
the ordinary run record at the returned `smoke.record_path`. It does not register a
task, retry the model, or verify MCP/business tasks. Model calls use normal account
quota. Setup and smoke results are reported separately; a failed check exits nonzero,
and cancellation exits 130. Setup's generated command templates explicitly mark
the model/effort placeholders that must be replaced.

Setup reports `incomplete` for missing preparation, `failed` for a failed smoke or
setup error, and `cancelled` for interruption. Smoke always includes `transport`,
`run_status`, `run_id`, `record_path` and `failure_detail`; unavailable run facts are
null when no record was returned. A successful check is not suggested again in
`next_steps`. Smoke timeouts accept 1 through 86400 seconds.

## Register a task

The small Python API accepts a complete task definition:

```python
from pathlib import Path
from agent_runtime import TaskDefinition, register_task

root = Path(r"C:\work\my_project")
task = TaskDefinition(
    task_id="summarize_note", version="v1",
    prompt="Summarize the supplied text. Return a JSON object with a summary string.",
    input_schema={"type": "object", "properties": {"text": {"type": "string"}},
                  "required": ["text"], "additionalProperties": False},
    output_schema={"type": "object", "properties": {"summary": {"type": "string"}},
                   "required": ["summary"], "additionalProperties": False},
    preset="structured_output",
)
registration = register_task(root, task)
print(registration["selection"])
```

New definitions live under `.runtime/tasks/<task_id>/`. Repeating the same version with
identical content is a no-op; changed content requires a new version. Registration never
selects a model or invokes a provider.

Existing `module_registration.json` sources (v2/v3/v4 with `prompt.md` and schema files)
can still be registered with the familiar command:

```powershell
agent-runtime-registry register-module --root C:\work\my_project --source C:\work\source\module_registration.json --version v1 --preset structured_output --selection-out C:\work\selection.json
agent-runtime-registry load --root C:\work\my_project --id summarize_note --version v1
```

`register-reviewer` defaults to `file_review`. `--workflow-id` is retained as the task's
registration name; it does not create an execution graph. A dev24 single-target compiled
bundle can be imported with `register --bundle FILE`.

## Choose resources and execute

| Preset | Resources | Supported CLI |
| --- | --- | --- |
| `structured_output` | JSON input, no task tools | Claude, Codex, Antigravity |
| `file_review` | Selected materials and an owned scratch directory | Claude, Codex, Antigravity |
| `code_change` | Caller-owned project directory | Claude, Codex, Antigravity (requires `--native-project`) |
| `mcp_data` | Caller-owned project plus explicitly named MCP connections | Claude, Codex |

All presets validate a structured result. `mcp_connections` belongs in the task definition
for `mcp_data`. Runtime passes only those selected connections; it does not inspect a
service's hidden authorization or own the business database.

```powershell
agent-runtime-test-run --root C:\work\my_project --selection C:\work\selection.json --input C:\work\input.json --transport claude_cli --model "claude-opus-5[1m]" --effort xhigh --record-out C:\work\run.json
agent-runtime-inspect --test-run-record C:\work\run.json --view output
agent-runtime-inspect --test-run-record C:\work\run.json --view log
```

`--workflow NAME --version VERSION` remains an alias for selecting a registered task.
`--task NAME` is equivalent. Without a version, the latest registered task version is
selected once. Saved selections bind an exact version and content hash.

Add `--progress` to see the native PID, elapsed time and captured stdout/stderr byte
counts on stderr. Stdout remains one result JSON document. Progress shows process
facts, not model reasoning or tool arguments; quiet output does not imply a stalled
model. The final record is authoritative even if a display update is dropped.

Model, effort and `--run-timeout-seconds` resolve from explicit call arguments, then
`.runtime/execution_parameters/workflows/<task_id>.json`, then `workspace.json` in the same
folder. Existing parameter-file formats v1/v2 remain supported. Claude's compatibility
default is `claude-opus-5[1m]` / `xhigh`; Codex and Antigravity require explicit model and effort.

File tasks accept `--material-root DIR` with repeated `--material FILE`, or `--all-materials`.
Material bytes are copied and checked after execution. Project tasks require
`--project-directory DIR`; Runtime does not delete that directory.

**All providers default to no OS sandbox.** Codex uses `--codex-execution-mode host`
for every preset, including tool-free and file_review; Claude sets `sandbox.enabled=false`,
and Antigravity sets `enableTerminalSandbox=false`. Runtime does not infer isolation from
a preset. Existing CLI tool-approval rules and MCP service authorization still apply.
Codex's `configured` mode is an explicit opt-in, never the default.

For native project instructions and Skills, add `--native-project`. Shell uses the host
account's permissions, and the project folder expresses task scope, not an OS isolation boundary. Default calls suppress native
project instructions and Skills. Native tool rules differ by provider:

| Provider | Tools and command execution |
| --- | --- |
| Codex | `structured_output` disables shell tools. Other presets default to host shell permissions without interactive approval; per-call `--command-permit` is unsupported. Host execpolicy still applies. |
| Claude | Ordinary calls use native file scope rules. Bash is exposed only with `--command-permit` or `--native-project`; without either, use file tools directly. |
| Antigravity | `file_review` and native-project `code_change` use native file tools. Commands are off and explicitly denied unless `--command-permit` is supplied. Headless calls cannot request interactive permission. |

`--command-permit` is repeatable and uses the selected CLI's native rule syntax.
Claude accepts patterns such as `--command-permit 'python *'`. For Antigravity use
an anchored regex, for example `--command-permit 'regex:^python script\.py$'`,
matching the complete command including quotes and spaces. Escape regex metacharacters;
the Claude pattern `python *` is not translated into an Antigravity wildcard rule.
These are tool rules; OS sandbox remains disabled by default.

In the tested Antigravity 1.5.20 CLI, agent `tools:` frontmatter did not limit the
advertised tool inventory. Runtime also sets native permissions and command policy;
the frontmatter is not a verified tool isolation boundary. A denied action without
structured output is recorded as a failure with the native `denied_actions` details.

The Python entry is `run_task(root, task, input_payload, ...)`. It returns the same record
shape as the CLI. `cancel_requested` and `progress_observer` are optional local callbacks.

## Keep declared project outputs

For project tasks, repeat `--deliverable RELPATH` for the exact files to keep, for example
`--deliverable out/report.md --context-tag project=research --context-tag business_schema=analysis`.
Python callers use `deliverables=("out/report.md",)` and a flat `context_refs` map of
nonsecret JSON scalars. CLI tag values are strings, stored verbatim; these labels do not
configure a database, enter the model prompt, or prove a Git/schema fact. Runtime does
not inspect business databases or run Git to infer them.

After confirmed process stop and before sealing, each declared file is copied read-only
from the project to `attempt/deliverables/<relative path>`. File handles anchor the read
within the selected directory tree; links and path escapes are refused. Windows reads
hold the selected source against ordinary writes/replacement during copying. Files are
captured individually, not as an atomic project snapshot or proof that the model created
them. Defaults: at most 64 files, 64 MiB per file and 256 MiB total attempted copy bytes.
The two byte limits can be changed with `--max-deliverable-bytes` and
`--max-deliverable-total-bytes`. Declared paths, limits and context participate in request
comparison; replay returns the original capture and never recopies a changed project.

Each `deliverables` row reports captured/missing/too_large/capture_failed/not_captured or
cancelled, with actual size/hash/time only when captured. The execution `status` and
model output stay unchanged. The CLI exits nonzero if requested captures are incomplete,
or 130 on cancellation. Cancellation skips automatic archive/cleanup. Otherwise archive
can retain failed-capture evidence, but incomplete declarations prevent automatic cleanup;
a captured snapshot that was later changed or lost fails archive verification.

Existing archive save/read/extract includes the snapshots without another store or table.
Restore uses `attempts/<attempt_id>/deliverables/...` in a new extraction directory and
never writes back to the original project. Local inspection and archive reads expose
the capture rows and caller context. `execution_host` records Runtime's Python and OS
at execution time, not the project's interpreter. Runtime version remains in the existing
record field and CLI version in the existing provider log; `archive_host` separately
describes the machine performing the save. Old records remain readable with unknown
host/context and no declared deliverables.

## Find local runs and inspect tool activity

```powershell
agent-runtime-inspect --list --root C:\work\my_project --task summarize_note --limit 20
agent-runtime-inspect --record C:\work\run.json --view tools
agent-runtime-archive read --root C:\work\my_project --receipt C:\work\receipt.json --view tools
```

The local list reads existing `.runtime/runs/*/record.json` files without setup or a
new index. Optional filters are `--task`, `--status` and `--transport`. It returns
newest matching rows, `has_more`, and a separate `unreadable` list. Python
`list_local_runs(root, ...)` defaults to a 10,000-entry / 256 MiB total read budget;
exceeding either fails explicitly. The list covers the new local run directory;
legacy records at other locations remain accessible through `--record`.

`live_state=terminal` means the saved status is terminal; it is not an independent
process-stop check. Nonterminal new records carry `lease_scope=record_lifetime`,
meaning the owner acquired the lease before the record became visible and retains it
through sealing and final publication. Their list state is `lease_held`,
`lease_available_unknown_outcome` or `unknown`. Occupancy does not identify a process
or prove the model is working. Old records without that scope are not lock-probed.
Queries never repair statuses or retry tasks. Windows observation reads the mandatory
lock byte without acquiring any lock, so observers cannot block a real lease owner.
Other hosts without a non-acquiring primitive report unknown. Cloud file tags are
accepted for observation; symlinks/junctions remain refused. Physical OneDrive sync
is not part of the tested host coverage.
Windows snapshot readers share delete access and writers use
[POSIX replacement semantics](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntifs/ns-ntifs-_file_rename_information)
so existing handles finish reading the old bytes. Unsupported volumes/APIs fall back
to classic replacement, which may still report a sharing failure. Single-record
inspection uses the same snapshot reader. Missing record files are listed separately
under `without_record`; corrupt JSON is isolated under `unreadable`, and broken config
only makes affected lease observations unknown. Ordering uses parsed UTC instants.

The tools view, also available as `extract_tool_trace(record)`, derives one row per
observed native call ID in its Attempt/session. It shows tool/category, abbreviated
command or file target, native result facts and source line positions. Full bodies
remain in the raw log. Missing results, exit codes and durations stay unknown; generic
tool failures are not counted as permission denials. Native denial entries and provider
diagnostics are separate. An empty list means no calls were observed in the available
events, not proof that no hidden tools executed. `interpretation_incomplete`,
`parse_warnings`, `truncated` and per-Attempt capture facts expose missing or unsupported
evidence. Default trace budgets are 64 MiB decoded stdout and 100,000 input lines.
This view writes nothing and leaves raw bytes unchanged; live `--progress` still
prints only process facts, never these command/argument summaries.

## Results, failures and repeat requests

Each invocation records its start under `.runtime/runs/<run_id>/record.json` before the
provider starts. Input, prompt and output bytes are retained in its owned Attempt folder.
The record includes actual provider output, raw stdout/stderr bytes (base64), reported
usage, configuration, exit/stop facts and failure details. Business correctness remains
with the task owner; technical `completed` is not a business approval.

The dev3 candidate also records `execution_parameter_sources` for transport/model/effort/
timeout at resolution time, plus `run_timeout_seconds` and
`configuration.mcp_connection_sha256` for the selected native connection objects actually
passed to the CLI. Inspect and archive read preserve these facts. Old records remain
unknown and are never backfilled during replay. See [evidence semantics](docs/runtime_batch5.md)
for canonical JSON hashing, Codex's enforced `enabled=true`, and the environment-value boundary.

New records label `usage_format=normalized_tokens_v1`. `usage` has five counters:
`input_tokens` (total input, including caches), `ordinary_input_tokens`,
`cache_read_tokens`, `cache_creation_tokens`, and `output_tokens`. Missing observations
remain `null`; cache creation is not reported by Antigravity. Claude's input total is the
sum of its ordinary, cache-read and cache-creation counters; Codex and Antigravity already
report inclusive input totals. Nested iteration/thinking details are not added again.
Original usage is retained in `provider_log.raw_usage`. `model_observation_source` distinguishes
an assistant-response observation from an initialization report. Historical records without
`usage_format` retain their original provider-specific usage, rather than being rewritten.

The files inspection view requires an Attempt ownership marker and rejects symlink/junction
roots. Its default limits are 10,000 entries, 256 MiB read and depth 64; the Python inspector
accepts `max_entries`, `max_bytes` and `max_depth` to explicitly adjust them.

An optional `--request-id` makes an identical request reusable. A completed/failed/cancelled
record with confirmed stop is returned without another provider call. Reusing the ID with
different input or configuration fails. An existing running or stop-uncertain record is
never automatically re-executed. Inspect it and choose an explicit new request if repeating
its external effects is intended.

On Windows the CLI is created inside its own Job with an explicit inherited-handle list.
Runtime ends the owned Job on timeout, cancellation, stream failure **and natural root
exit**. Closing the Runtime owner also closes the Job. This prevents invocation-owned
background processes from outliving the invocation; persistent daemons need their own
host lifecycle. See [the Windows creation API](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-updateprocthreadattribute).

Raw bytes and protocol events are separate: undecodable lines remain in the record but
cannot become fabricated JSON events. Native structured output never falls back to prompt
text. Codex's schema-only optional null placeholders are removed before canonical validation.

## Archive and read existing evidence

The existing PostgreSQL `runtime_run_archive_v1` manifest/content format and receipts remain
supported. Saving and independently reading back an archive do not change the run's outcome.
The business schema and external project files remain outside Runtime cleanup ownership.

The database owner upgrades an existing archive with `run_archive_upgrade_ddl(schema)`
before using new indexed saves or lists. It returns one atomic upgrade statement, including
under autocommit, with conflict checks before and after adding columns;
ordinary save/list/read never run DDL. Fresh `run_archive_ddl` includes the query columns
and indexes. Existing archives stay readable before upgrade; existing rows' added columns
remain null, and no automatic historical backfill runs. Applications still need only
SELECT/INSERT on the same two tables. Missing query columns produce an explicit upgrade
error instead of silently saving an unindexed new run.

```powershell
agent-runtime-archive save --root C:\work\my_project --record C:\work\run.json --receipt-out C:\work\receipt.json
agent-runtime-archive read --root C:\work\my_project --receipt C:\work\receipt.json --view log
agent-runtime-archive cleanup --root C:\work\my_project --receipt C:\work\receipt.json --query
```

Find archives without a local receipt:

```powershell
$catalog = agent-runtime-archive list --root C:\work\my_project --task summarize_note --latest-per-run --limit 20 | ConvertFrom-Json
agent-runtime-archive read --root C:\work\my_project --archive-id $catalog.archives[0].archive_id --view tools
```

Filters include `--run-id`, `--request-id`, `--task`, `--status`, `--transport`, `--model`,
`--since` and `--until`. Times require an explicit timezone and refer to archive time:
since is inclusive, until exclusive. Model is the requested model; observed-model facts
remain in the full record. Lists query only metadata, not manifest text or content bytes.
Token columns contain normalized totals when reported; unknown/legacy counts remain null.
The root supplies the DB binding, not an implicit project filter or authorization boundary.

`--latest-per-run` chooses the latest archive for each known run_id before applying filters,
with archive_id breaking time ties. Old rows without run_id remain separate. This does not
promise deduplication of unidentified historical runs. `has_more` indicates more matching
rows beyond the limit (1..1000). `read --archive-id` verifies stored manifest/content hashes
and sizes; `--receipt` additionally checks the receipt's manifest digest. `reference_kind`
reports the chosen entry. Cleanup also accepts `--archive-id` and keeps all ownership,
root, stop, seal and fresh-readback checks.

To explicitly archive after execution, add `--archive` to `agent-runtime-test-run`.
`--archive-receipt-out FILE` selects a new receipt file; by default it is created beside
the local run record. `--archive-cleanup` additionally requests owned-Attempt cleanup.
With these options stdout is an envelope containing `run`, `archive`, `cleanup`,
`receipt_path`, `recovery` and overall `status`. Without --archive, output stays unchanged.
Static archive configuration is checked before model execution, without contacting the
database or credential service. `receipt_path` is null when no receipt file exists.
Cancelled runs skip automatic archive and cleanup; recovery offers a separate manual save.
The run record is never rewritten with archive results. A failed requested stage exits
nonzero; cancellation exits 130. Failed runs can still be archived successfully.

Recovery commands only read/save/clean storage; they never execute a model. A readback
failure points to the original receipt. A write error first checks the generated archive
ID because a commit may have succeeded despite a connection error. If no receipt was
returned, the outcome is unknown and recovery lists the run's archives. Fix the storage
problem and establish whether an archive exists before making another save. All failures
retain the local scene unless cleanup was separately verified and completed.

These commands use the root's existing `run_archive` binding. The workstation's wscred
binding remains available for existing installations. Other hosts can supply
`PostgresTestRunArchiveStore(connection_factory)` or `from_dsn(...)` through the Python API.
The archive schema is created by its owner with `run_archive_ddl`; save never performs DDL.

Cleanup operates only on the receipt's Runtime-owned Attempt folders after fresh readback,
identity, stop, lease and retention checks. `--query` performs no deletion. Older dev24 local
record JSON and existing database archives are read without executing legacy code.

Legacy PostgreSQL task definitions can be selected read-only using a saved definition
selection, or `--workflow-ref`, `--workflow-sha256`, `--release-database-url-env` and
`--release-schema`. The legacy reader takes one consistent snapshot and performs no migration.

Batch 5 adds explicit local expiry discard, single-table PostgreSQL task definitions,
AGY native-project code_change, and `agent-runtime-inspect --providers`. Usage, retention
semantics, database setup and the remaining AGY MCP limitation are in
[Batch 5 operations](docs/runtime_batch5.md).

## Build and verify

```powershell
python -m pip install ".[test]"
python -B -m pytest -q
python -m build
```

The tests cover native Windows process/directory controls, all three Provider protocols,
version identity, duplicate/uncertain requests, retained resources, actual dev24 definition
and archive fixtures, CLI operations and installed-wheel behavior. Live model calls are
reported separately from substituted provider tests. Retired platform APIs and their tests
remain recoverable at the pre-rewrite Git snapshot recorded in [REWRITE.md](REWRITE.md).
