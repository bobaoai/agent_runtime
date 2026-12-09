# Real CLI acceptance results

Latest validation date: 2026-12-08, Asia/Shanghai. Earlier sections retain their original evidence.
Original full-run baseline: `0b89a6c` (no OS sandbox by default), following review fixes
in `6d99bfe` and the minimal rewrite in `d986937`.

## dev7 tool-trace v2 candidate (2026-12-08)

New executions persist `record.tool_trace` with schema `runtime_tool_trace_v2`
before final sealing. It covers scoped call identities/requests/MCP names, native
initialization/model/usage events, stdout errors and stderr diagnostics. Reading
through API/inspect/archive returns the saved facts; historical records keep v1.
Projection failure does not replace execution or stop results. The public field
contract is [tool-trace.md](../../docs/reference/tool-trace.md).

Validation retained under `.scratch/`:

- **488 passed, 0 failed, 0 skipped**, including **15 real isolated PostgreSQL
  cases** and distribution checks (`trace-v2-delivery-full.xml`). Both new v2
  snapshots and old dev24 records/archive fixtures were covered. The server stopped.
- **45 focused cases passed** (`trace-v2-final-focused.xml`) before the final full
  run: conflicting/missing identities, explicit sessions and Attempt boundaries,
  reported empty versus missing requests/init fields, credential/URL/argument
  redaction, non-UTF-8 data, malformed/unknown events, finite budgets, failure usage,
  cancellation, snapshot faults, immutable replay and old-record reads. A named
  native fixture also exercised an actual nonzero subprocess exit with stderr and
  reported modelUsage; it is not counted as a real model call.
- **Four real installed calls passed** (`trace-v2-real.xml`, 58.31s): Claude/Codex
  each ran non-native code_change and selected-MCP tasks after actual native login
  gates. Business file changes and independent MCP server audit checks remained.
  The saved v2 MCP request `{}`, server/tool, identity/status and source locations
  were checked; Claude initialization fields and modelUsage were compared directly
  to raw native events. The real runner was not replaced (MCP tests retain the
  existing pass-through launch observer).
- The final byte-budget review found one bug: a discarded, incomplete stdout line
  did not consume the shared budget, leaving bytes available for stderr. Its red
  regression is `trace-v2-budget-red.xml`. The correction is in the final full run.
  The four live calls preceded this bounded-input correction; all fields of their
  saved projections compare equal when recomputed by the final implementation
  (`trace-v2-candidate/final-projection-equivalence.json`). No additional model
  calls were made for that correction.
- The **final wheel's installed inspect.exe** read all four records identically.
  Its installed Python archive API saved them to real isolated PG and read the
  same v2 objects by both receipt and archive_id; legacy inspect stayed v1.
  Evidence: `trace-v2-final-candidate/installed-readback/proof.json`. Owned schemas
  were dropped and the server stopped; no central database or archive.exe/wscred
  acceptance is implied.
- First run `trace-v2-first.xml` retains 29 passes / 3 fixture failures: the new
  lifecycle tests omitted an explicit native program path. The fixtures now pass
  the test interpreter, retaining normal validation. Earlier full runs (485/487)
  remain separately recorded rather than replacing the final 488-case result.

Final local wheel:
`.scratch/trace-v2-final-candidate/agent_runtime_core-0.3.0.dev7-py3-none-any.whl`.
SHA-256: `5312ff70c9526ed80e772963c3048132e7b87ce7fcb695ddc1f7c388a3657b74`.
Version remains dev7 at the user's request; all prior same-version wheels are
unchanged. Use the exact delivery commit/SHA and v2 schema to identify capability.

Not covered: a new AGY model invocation, a full three-provider/preset/tool matrix,
authenticated account identity, central deployment, or Eval Kit's independent
Worker/Relay acceptance. Model billing/usage and scheduler pause/retry decisions
remain consumer responsibilities. No push, merge, shared upgrade or release.

## dev7 revised candidate: version retained at user request (2026-12-07)

The user requested dev7 directly. This candidate retains all fixes from `bba76db`
and changes only the package version constant in production source, from dev8 to
**0.3.0.dev7**. It does not revert execution behavior. The earlier dev7/dev8 wheels
remain unchanged; identify this revision by its delivery commit and SHA, not the
version string alone.

- **3 distribution checks passed** (`dev7-revised-distribution.xml`). Installed
  static check, filtered host environment and invalid Codex-home rejection were
  checked again (`dev7-revised-candidate/installed-proof.json`). No model was called.
- Production module comparison with `bba76db` confirms only `__version__` changed.
  The previous 464-case/full-PG and two-model-call validation below remains evidence
  for that identical execution logic; it was not rerun under the new version label.
- Wheel: `.scratch/dev7-revised-candidate/agent_runtime_core-0.3.0.dev7-py3-none-any.whl`.
  SHA-256: `82373faf9851b58b88b7119eec964aaa40c8dfd40947628bb1d4b27beb5a6538`.

The proposed `runtime_tool_trace_v2` in the maintenance design is **not implemented
or included**. Current tools inspection remains v1. No shared installation or
publication occurred.

## dev8 local revision: shared setup/execution host environment (2026-12-07)

Review of `7dc04eb` found that dev7's account-variable fix did not close the whole
boundary: setup probes still inherited every parent environment variable while
execution used a whitelist. Codex account validation also differed between setup
and execution, and both PG task readers omitted the newly forwarded Claude name.
The earlier assessment that only documentation needed changing was incomplete.

Setup version/login/Codex-MCP probes and fresh execution now share the same
Provider-scoped host-environment function. Explicit business/MCP selections and
private execution temporary directories remain separate additions. Both explicit
CLAUDE_CONFIG_DIR and CODEX_HOME must be absolute and nonempty for their selected
provider; absent CODEX_HOME uses the same existing default in both paths. PG task
readers use the union of the same Provider key table before DSN construction or
connection. No new public API, credential forwarding permission or account store
was added.

Validation:

- **10 failures before the fix** (`dev8-review-red.xml`), using named substitute
  probes for API-key-dependent login, cross-provider filtering, Codex default and
  invalid directory cases, and both PG collision paths. **151 focused cases
  passed** after the fix (`dev8-focused.xml`).
- **464 passed, 0 failed, 0 skipped**, including **15 real isolated PostgreSQL
  cases** and distribution checks (`dev8-full.xml`). The test server was stopped.
- **Actual native Claude login false positive reproduced in installed dev7:**
  setup pointed at an empty owned account directory while its parent contained
  a synthetic, unusable ANTHROPIC_API_KEY and Worker canary. It returned prepared,
  logged_in, auth_method=api_key and exit 0. With the same directory and synthetic
  parent, installed dev8 returned incomplete, not_logged_in, auth_method=none,
  nonempty missing and exit 1. Native auth using dev8's final execution environment
  also returned loggedIn=false/exit 1. This involved **zero model calls and no real
  API key**. Both installed PG reader paths rejected a CLAUDE_CONFIG_DIR/DSN name
  collision before connecting. Evidence: `dev8-candidate/installed-audit/proof.json`.
- Installed dev8 setup confirmed actual Codex login using the explicitly bound
  existing directory even with synthetic, unselected parent API keys present.
  Four invalid CODEX_HOME values (empty, whitespace, relative, drive-relative)
  failed setup before writes; public check named `/config/CODEX_HOME` and created
  no root. Evidence: `dev8-candidate/installed-audit/codex-proof.json`.
- **Two actual installed model calls passed** (`dev8-real.xml`): Codex R-22 API
  environment/nonce and Claude R-23 account/Git Bash/script. Native login was
  confirmed first, the real runner was used, OS process environment observations
  and business output assertions remained intact. Records under `dev8-real/`.

Wheel: `.scratch/dev8-candidate/agent_runtime_core-0.3.0.dev8-py3-none-any.whl`.
SHA-256: `c2a276ba61a8e7b17735b2075f0cd5ad4a85622fc94663d65f2a867ae18df8df`.
It was built from a clean copy and installed in a new private venv. Earlier
candidate wheels remain unchanged; shared Runtime remains dev2. No push, merge,
release, central deployment or consumer source change was performed.

Not covered: a new AGY model call, full provider/tool matrix, authenticated account
identity attestation, or consumer Worker acceptance. CLI version text was not
changed: setup retains its first-line limit, execution retains full trimmed text;
the public documentation now specifies consistent comparison by consumers.

## dev7 local revision: Claude account-directory binding (2026-12-07)

Fable's external report tested dev5, not dev6. Runtime independently reproduced
the missing `CLAUDE_CONFIG_DIR` in the **installed dev6** startup environment
without model calls (`dev7-candidate/dev6-binding-reproduction.json`). Setup used
the parent environment while execution filtered this system binding out.

The fix adds that name only to Claude's host environment and to Runtime's reserved
names, rejecting business/MCP selection overrides. Shared setup/check/run validation
requires an explicitly set directory to be nonempty and absolute; relative paths
would otherwise depend on setup versus execution cwd. An omitted binding still
follows the native default; no fallback account, credential copy or login attempt
is introduced. Existing `CLAUDE_CODE_GIT_BASH_PATH` forwarding and permissions are
unchanged; deployment owns the actual Git installation binding.

Validation:

- Nine new regressions failed before implementation (`dev7-binding-red.xml`).
  The first focused run retained four failures from an overbroad test assertion
  that rejected even run's existing request lock directory. The assertion now
  distinguishes zero-write setup/check from run's no-Provider/no-run-record
  failure. **93 focused cases passed** (`dev7-focused-final.xml`).
- **454 passed, 0 failed, 0 skipped**, including **15 real isolated PG cases**
  and distribution checks (`dev7-full.xml`). The test server was stopped.
- **Installed dev7, empty account directory, zero model calls:** actual setup
  reported not_logged_in/exit 1; the native auth status command using the final
  run environment also returned loggedIn=false/exit 1. The directory binding
  remained present. Public static check correctly stayed valid: it does not
  attest login. Evidence: `dev7-candidate/account-rejection/proof.json`.
- **One actual installed Claude call passed** (R-23, `dev7-real.xml`, 17.25s).
  The test explicitly bound the already-used default Claude directory and the
  installed Git for Windows `bin/bash.exe`, confirmed actual setup login, then
  ran a non-native code_change task with `python *` permission. It observed both
  bindings in the native PID's OS environment, found Bash in the raw Claude init
  tool list, verified an actual Bash tool-use event, and checked the unchanged
  script's nonce and environment output. No runner replacement or account retry
  was used. Evidence: `dev7-real/claude-host-binding-proof.json` and its record.

Wheel: `.scratch/dev7-candidate/agent_runtime_core-0.3.0.dev7-py3-none-any.whl`.
SHA-256: `e212a02c9dedf85f79f391586451f221b9712b8e1baf7ba4bdbff3a327772154`.
Built from a clean source copy and installed in a separate venv; previously
delivered dev5/dev6 wheels remain unchanged. No shared installation, consumer
source, publishing or central database change occurred.

Limits: this proves directory propagation and observed native behavior, **not the
identity of the account that authenticated the model request**. It does not newly
repeat Fable's Git Bash-versus-PowerShell Worker comparison or establish Claude's
internal Git discovery algorithm. Launch matched remains an assembly statement;
actual tool availability/use requires native events and task evidence. Full
cross-provider/tool acceptance and consumer review remain separate.

## dev6 local revision: setup status and consumer-boundary audit (2026-12-07)

The consumer's protocol/linter review requested a Runtime-only audit of setup,
shared input checks, limits, static-call side effects and provider scope. Exactly
one product defect was reproduced: Claude `auth status --json` could exit nonzero
while printing `loggedIn: true`, and setup incorrectly reported a ready login.
Two production lines now return `login=unknown` for that contradictory result;
the existing caller reports `status=incomplete`, nonempty `missing` and exit 1.
No new API, consumer adapter, permission range or fallback was added.

Validation:

- Before the fix, **2 failed / 4 passed** in `dev6-auth-red.xml`, using named
  synthetic native CLI responses (exit 1 and 7 with true). After the fix,
  **102 focused cases passed** in `dev6-boundaries.xml`.
- **444 passed, 0 failed, 0 skipped**, including **15 real isolated PostgreSQL
  cases** and distribution checks (`dev6-full.xml`). The server was stopped.
- Built a new **0.3.0.dev6** wheel from a clean copy and installed it in a fresh
  private venv. Installed setup.exe probed the actual bound Claude/Codex programs
  and login status (explicit Codex home); both returned prepared, logged_in and
  empty missing. Synthetic direct-MCP references were imported without data
  calls. Their normalized environment_keys matched both the saved public config
  and installed `load_runtime_config` readback. A missing selected connection
  still returned incomplete/exit 1 despite valid login. A separate synthetic
  native launcher returning exit 7 plus true returned unknown/exit 1 through the
  installed console. Evidence: `dev6-candidate/installed-audit/proof.json`.
  These are setup/login checks, **zero model and zero MCP data calls**.

Audit disposition:

| Item | Result and existing public contract |
| --- | --- |
| Setup failure/login/MCP readback | Login exit-code defect fixed above. Check exit/status/missing/providers; read selected `environment_keys` from `root/.runtime/config.json` or `load_runtime_config(root)`. The setup MCP report describes actions, not the final config. |
| Common check/run validation | Already shared through `prepare_inputs` and fresh-start `resolve_startup`. CLI check identifies unreadable/malformed input at `/input`; parsed content/schema errors at `/input_payload/...`, with JSON Pointer escaping. New regressions check these paths. |
| Counts and byte limits | Already enforced: 64 deliverables, 32 context entries, 1024 UTF-8 bytes per context string, 16 KiB canonical context JSON, reserved credential keys and positive non-bool capture budgets. Added boundary acceptance/rejection and check/run parity tests. Total capture budget may be smaller than per-file budget; they are independent upper bounds. |
| Static side effects and execution evidence | Static checks of selected Claude/Codex MCP configurations run with process creation forbidden and unchanged filesystem. Final argv/files/environment selection code is unchanged from dev5, whose actual API/CLI calls, inspect and PG readback remain documented below. |
| AGY versus consumer scope | Existing Runtime capability endpoint remains `inspect --providers` / `provider_capabilities()`. AGY MCP remains rejected; its login status is not_verified. Eval Kit's narrower Claude/Codex scope does not remove Runtime capability or require a new adapter here. |

Wheel: `.scratch/dev6-candidate/agent_runtime_core-0.3.0.dev6-py3-none-any.whl`.
SHA-256: `e8d073625d3ef913b67b081926b303cec399b86f36c5c634bc5570b322df02ee`.
The previously delivered dev5 wheel remains byte-for-byte unchanged. Both are
local candidates; no push, merge, release, shared upgrade or consumer edit occurred.

Not reverified on dev6: model invocations (unchanged execution code), full real
provider/tool matrix, AGY login/model behavior, MCP endpoint authorization, or
central deployment. Consumer protocol/schema/linter and lease-state defects stay
with Eval Kit. Its independent acceptance is not implied by this Runtime audit.

## dev5 candidate: explicit business environment and shared static checks (2026-12-07)

Code candidate: `cc572fb70fb1469c6900c2089f1c146ded2f7252`, version
`0.3.0.dev5`. This is local delivery only: no push, merge, release or shared
installation upgrade. Shared Python was independently checked with `-I` and
remains `0.3.0.dev2`. No consumer or governance source was changed.

The candidate fixes launch snapshot redaction/fidelity and registration argument
consumption, validates native definition envelopes, and adds `--agent-env` /
`agent_environment` and `--check` / `check_task`. The static check and execution
share validation; `valid=true` does not attest login, future availability, model
execution or tool use. See [call inputs](../../docs/reference/call-inputs.md).

Validation retained under `.scratch/`:

- **424 passed, 0 failed, 0 skipped**, including **15 real isolated PostgreSQL
  cases** and all distribution tests (`dev5-full-final.xml`, 72.84s). The isolated
  server was stopped; no central database was touched.
- **96 focused checks passed** (`dev5-candidate-focused.xml`): input checks,
  envelope/explicit argument rejection, scoped secret handling, snapshot fidelity,
  Windows environment identity, setup preflight and provider capabilities.
  The earlier `dev5-red.xml` retains **26 failures / 7 passes** before the fixes;
  `dev5-input-edge-red.xml` retains four additional boundary failures. The final
  suite includes their regressions. Initial compatibility fixture failures are
  retained in `dev5-shared-initial.xml`; the fixtures now supply required MCP
  variables and omit Codex-only mode for other providers, without relaxing checks.
- Fresh installed console entrypoints registered a validated envelope and returned
  `runtime_call_check_v1`, rejected reserved `PATH` with exit 1, and created no
  run/Attempt. This made zero model calls. Evidence:
  `dev5-candidate/installed-check/proof.json`.
- **Four real installed calls passed**, Claude and Codex through both the Python
  API and native `agent-runtime-test-run.exe`: `dev5-real-env.xml` (2 API cases)
  and `dev5-real-cli.xml` (2 CLI cases). The real tests are retained as R-22 in
  `test_real_call_inputs.py`. Native login status was checked in the same bound
  account/home environment before each model call. The runner was not replaced.
  `psutil` read the native CLI PID's actual OS environment: a short value `1`, an
  empty value, a synthetic canary and Unicode/newline/literal `${...}` values all
  arrived unchanged; an unselected parent variable was absent. Evidence retains
  only match booleans. Nonce output, completion/seal, usage, selection metadata,
  intact stdin digest and absence of the canary in the record were checked.
  Raw records and OS observations: `dev5-real/` and `dev5-real-cli/`.
- Installed `agent-runtime-inspect.exe --view launch` read all four real records
  and returned identical launch and environment-selection fields, without model
  calls (`dev5-candidate/installed-inspect.json`).
- Installed registry/test-run console entrypoints loaded a task from real
  isolated PG and passed `--definition-store ... --check` without creating a run.
  The installed **Python archive API** then saved the two actual API-run records
  and read their unchanged `launch` and `environment_selection` by both receipt
  and archive_id. Evidence: `dev5-candidate/pg-installed/proof.json`.
  This is not a claim of archive.exe/wscred/central-PG acceptance. Temporary test
  schemas were dropped and the isolated server stopped.

Immutable candidate wheel:
`.scratch/dev5-candidate/agent_runtime_core-0.3.0.dev5-py3-none-any.whl`, SHA-256
`744dc14ca99804afd3cfa1b08c9974b3d3e376275ea8f746160bc8cb949f0b53`.
It was built from a clean source copy; the first in-repo preview build was rejected
because stale `build/lib` included removed legacy modules. That preview was never
handed off or installed. The delivered wheel excludes those directories and its
Python modules match the code candidate after newline normalization. Later test
and documentation commits do not replace this wheel.

Eval Kit independently reports 1,653 inputs passing its preparation path and a
real Claude startup workflow passing with its nonempty skill, business Python,
explicit environment and final-launch checks. Its evidence is owned by that
project; these reports are not added to Runtime's test counts.

Not covered by this delivery: a new AGY model invocation or a full rerun of the
three-provider real matrix, physical OneDrive hydration, desktop Codex alpha,
central deployment, and Eval Kit's own full Codex/tool checks. R-22 covers actual
process environment delivery, not every business tool's behavior. Existing AGY
unit/PG coverage and its explicit MCP rejection remain; static validation is not
used to substitute for a confirmed login.

## dev4 candidate: parse and check the final launch input (2026-12-04)

Runtime now freezes request-derived native requirements before rendering, then parses
the final argv and reads its referenced configuration files after Codex's final MCP
inventory. It saves `runtime_launch_v1` in the same run record. Local inspection and
archive reads expose it through `view=launch`; historical records return null.
Assembly mismatches fail before model execution. This does not attest inherited host
policy, provider-internal effective permissions, or actual tool usage. Consumer-side
experimental checks remain independent. The interface, redaction rules and provider
examples are documented in [Final launch input](../../docs/reference/launch.md).

Validation:

- **340 passed, 0 failed, 0 skipped**, including **15 real isolated PostgreSQL
  cases** and all wheel distribution checks (`.scratch/launch-full-delivery.xml`,
  71.21s). The archive roundtrip checks the same launch evidence for all three
  providers. The isolated server was stopped; no central database was changed.
- **35 focused launch checks passed** (`.scratch/launch-boundary-redaction.xml`):
  supported native/configured/prompt-only combinations; actual executor argv and
  file bytes versus the stored facts; corruption of model/effort even when the
  renderer also changes its configuration copy; tool/schema/agent/settings/stdin
  mismatches; missing files, unknown flags, duplicate overrides; secret-safe
  differences; archive readback and old-record replay without inferred fields.
  A JSON enum containing true is distinguished from one containing integer 1.
  Environment-variable and tool-name lists are not mistaken for secret CLI args;
  only the MCP args list uses the paired secret-flag rule.
- **7 real CLI cases passed** (`.scratch/launch-real.xml`, 99.47s): R03 on Claude,
  Codex and AGY; R04 on Codex and AGY; R06 selected MCP on Claude and Codex. A
  pass-through observer captured parameters and control bytes at the real runner
  boundary, then invoked the real Windows runner unchanged. Saved argv, file
  text/hash and stdin digest match; business nonce/file/MCP audit assertions remain.
- After structured parsing of the generated AGY frontmatter was added, its R03
  and R04 were explicitly rerun: **2 passed, 0 failed, 0 unverified**
  (`.scratch/launch-real-final.xml`). The original seven records remain under
  `.scratch/launch-real/`; final AGY records are under `.scratch/launch-real-final/`.
- Native preparation comparison with `27ccf2a`: **38 equivalent valid combinations,
  58 equivalent rejections, 0 differences** (`.scratch/launch-policy-differential.json`).
  This compares arguments/stdin, not 96 model calls. Existing permission ranges,
  OS sandbox defaults and AGY MCP rejection are unchanged.
- First focused runs are retained: `.scratch/launch-initial.xml` had **58 passed /
  1 failed** because the first AGY text comparison did not normalize CRLF. The raw
  bytes remain preserved, while parsed YAML normalizes line endings. The next
  `.scratch/launch-focused.xml` had **92 passed / 1 failed** because the MCP inventory
  test double parsed unrelated duplicate feature overrides before reaching the
  final-launch rejection. The double now reads only MCP entries. Its corrected
  run had **93 passed**; the final suite additionally covers the enum-type edge.

- Installed the final dev4 wheel with its dependencies into a fresh isolated venv.
  Its native inspect.exe read all three real provider samples and the injected
  mismatch sample identically; historical dev24 launch stayed null and archive
  CLI help exposes launch. All 28 packaged Python module contents match source
  after newline normalization. Results: `.scratch/launch-handoff/installed-validation.json`.
  The one-off metadata checker initially expected LF only; changing that check
  to compare header lines accepted the wheel's valid CRLF metadata.
- Documentation validation: **34 tracked/candidate Markdown files, 95 local
  links/anchors**, no errors (`.scratch/launch-doc-checks.json`).

This is an unpublished **0.3.0.dev4** candidate; shared Runtime remains
0.3.0.dev2. No Eval Kit or public governance source was changed.

## dev3 candidate: persist emitted CLI controls (2026-12-02)

Runtime already passed Codex's shell_tool and other native controls to the CLI,
but did not retain all of them in configuration. The candidate now shares values
between CLI assembly and saved configuration: Codex non-MCP -c settings, shell_tool
and sandbox mode; Claude allowedTools and permission mode; all providers' program,
output mode and standalone flags; and AGY's explicit agent selection. The existing
input digest is copied to the record and inspect identity. No new authorization
layer, permission expansion, database schema or old-record backfill was added.
These are emitted controls, not a claim about inherited policy or actual tool use.

Validation:

- **304 passed, 0 failed, 0 skipped** (`.scratch/tool-evidence-full.xml`, 91.78s),
  including all **14 isolated PostgreSQL cases** and the distribution tests.
  The PG roundtrip preserves configuration and input_sha256 for Claude and Codex;
  the test server was stopped. No central database was used.
- The final **12 boundary tests passed** (`.scratch/tool-evidence-boundary.xml`),
  comparing persisted settings with parsed actual CLI arguments and AGY's control
  JSON read during execution. They include failed execution and old-record replay.
- A comparison against providers.py at `1fc5335` found **38 valid combinations
  with identical native argument semantics/stdin**, **58 identical rejections**,
  and **0 differences** (`.scratch/tool-policy-differential.json`). This is a
  preparation-level comparison, not 96 model calls.
- Real Codex structured output, Claude prompt-only JSON and Claude selected-MCP
  calls passed. The initial Codex file-review call returned the correct output,
  but its global temporary-directory census failed while other Runtime tests
  were running (**3 passed, 1 failed**, `.scratch/tool-evidence-real.xml`).
  The census could not establish ownership of those directories. R04 now uses
  a private temporary parent and retains its no-leak assertion; its explicit
  Codex rerun **passed** (`.scratch/tool-evidence-real-isolated.xml`, 19.79s).
  Both original and rerun evidence are retained. No model assertion was relaxed.

Shared installed Runtime remains **0.3.0.dev2**; this is an unpublished dev3
candidate. AGY has boundary coverage in this change, not a new real-CLI rerun.

## dev3 candidate: execution evidence required by a real consumer (2026-12-02)

Samaya/elsai-eval's existing acceptance checks need Runtime-resolved parameter origins
and per-connection MCP hashes. These facts have no substitute in the published dev2
record: re-reading configuration or copying caller arguments would not establish them.
The dev3 candidate adds only execution_parameter_sources, the resolved timeout budget,
and configuration.mcp_connection_sha256 at the existing resolution/CLI assembly points.
Inspect and archive read return the stored facts. No registry/service/schema or old
Workflow compatibility layer was added; request_id fingerprints and old replay records
are unchanged. Connection hashes cover the native per-server object, including Codex's
forced enabled=true, not environment values or Provider-internal defaults.

Validation:

- **27 focused checks passed** (`.scratch/evidence-dev3-focused.xml`), covering CLI
  parameter precedence, mutation of configuration after completion, default origins,
  old-record replay with no fabricated evidence, and hashes compared with the actual
  Claude control JSON / parsed Codex TOML observed at the process launch seam.
- **291 passed, 0 failed, 0 skipped** with the isolated PG suite included
  (`.scratch/evidence-dev3-full.xml`, 66.51s). The real PG roundtrip also checks that
  inspect returns the saved sources, timeout and configuration. Test server stopped.
- Real R06 MCP calls on Claude and Codex: **2 passed**, 24.57s
  (`.scratch/evidence-dev3-real-fixed.xml`). Actual server audit logs contain the
  selected nonce; the unselected server has no calls. Persisted hashes match the native
  connection objects, and all four explicit parameters retain layer=call after cleanup.
- The first real R06 run completed both model/MCP calls but the newly added assertion
  raised NameError due to a missing json import (**2 failed**,
  `.scratch/evidence-dev3-real.xml`). The test import was fixed and the two cases rerun
  explicitly. Original records remain under `.scratch/evidence-dev3-real/`; final
  records are under `.scratch/evidence-dev3-real-fixed/`. No production workaround,
  relaxed business assertion or automatic model retry was introduced.

This is an unpushed candidate for review; shared Runtime remains 0.3.0.dev2. Public
governance-runner migration belongs to its governing source/installation workflow.
Cross-project CI_JOB_TOKEN access from consumer project 831 to Runtime project 785
has not been established or changed; local installation is not proof of that access.

## PG task-store CLI review closeout (2026-12-02)

An independent reviewer found two CLI-boundary gaps missed by the previous library-level
checks: psycopg error text could echo a password from a malformed DSN, and an explicit
empty --store / --definition-store silently selected local storage through truthiness
checks. Previous passing counts did not establish these CLI error-path guarantees.

The production change is confined to cli.py: reuse archive._safe_error for exception
output; validate explicit store arguments with the existing store-name validator;
distinguish omitted arguments (None) from supplied values. Invalid names fail before
definition loading or registration. Database errors retain their type/sqlstate but
never emit their message body. Non-database errors retain useful detail.

Verification targets observable CLI outcomes and side effects:

- New public-entry regression cases reproduced **10 failures before the fix**
  (`.scratch/batch5-cli-before.xml`). Seven cases cover explicit empty store values
  across register/register-module/register-reviewer/load/select and execution by task
  or selection. Local definitions are present in read/execution cases, so a silent
  fallback cannot be hidden by a missing-task error. Three cases use actual psycopg
  malformed-DSN parsing through register/load/run with a synthetic password canary.
- After the fix, related CLI/config/archive checks: **32 passed**
  (`.scratch/batch5-cli-focused.xml`). Checks require exit 2 for empty stores, exit 1
  for database parsing failure, empty stdout, no canary in stderr, no local write and
  no call to the model-execution entry. Only model execution is guarded by a test seam;
  the database exception is generated by real psycopg, not a mock.
- Built and installed the wheel into the existing isolated test venv, cleared
  PYTHONPATH and ran the actual Windows registry/test-run .exe entry points from a
  temporary directory. **The same 10 scenarios passed** with process exit codes,
  captured stdout/stderr and before/after filesystem checks
  (`.scratch/batch5-cli/installed-results.json`). No database server or model was
  contacted in this installed-error-path verification.
- The complete regular suite and real isolated PG cases ran together:
  **287 passed, 0 failed, 0 skipped**, 66.54s (`.scratch/batch5-cli-full.xml`). This
  includes all 13 PG tests; the temporary server was stopped in finally. Shared
  installation and central database were unchanged. No live Provider rerun was
  needed for these CLI argument/error-output changes.

## Independent Batch 5 implementation review (2026-12-02)

Reviewed `f1b8d6d` separately from the documentation-only `dbfbe22`, focusing on local
discard, PostgreSQL task definitions and AGY native-project permissions/parsing.
Two concrete problems were reproduced and fixed:

- Local discard checked the complete Attempt marker before acquiring its cleanup lease;
  the lower-level maintenance then checked only attempt_id. A controlled interleaving
  replaced the directory at that boundary with the same attempt_id but another run_id /
  task_id, and the old implementation deleted its sentinel file. Apply now checks the
  complete marker under the same exclusive lease as disposal. Preview remains read-only
  and non-acquiring. Existing Windows handle-bound deletion is reused unchanged.
- Task stores used the Windows-file-name validator for logical release_stores keys.
  Valid configured names such as `aux` and `-shared` were rejected, while some names
  that configuration cannot represent were accepted by the selection builder. Both PG
  entry points now use the binding contract `[a-z0-9_-]{1,64}`. No table/API format changed.

Evidence and verification:

- Before-fix regression run: **6 failed, 3 passed**
  (`.scratch/batch5-review-before.xml`), demonstrating the replaced-owner deletion and
  both directions of the store-name mismatch. All filesystem mutations used owned
  pytest temporary directories.
- Focused local/config/provider checks after the fix: **23 passed**
  (`.scratch/batch5-review-focused.xml`). An additional regression then verified that
  a stale available observation cannot override an actually held kernel lease or change
  its contents/mtime; this is included in the full suite below.
- Real isolated PostgreSQL + binding checks: **21 passed**, 27.74s
  (`.scratch/batch5-review-pg.xml`): 13 database checks and 8 configuration checks.
  Covers concurrent same/different-content registration, SELECT/INSERT-only roles,
  exact selection shared between roots under the name `aux`, and a deliberately later
  commit of an earlier allocation. Latest stays the greatest visible registration_order,
  as documented, rather than changing to commit-time order. Test server stopped in finally.
- Regular suite: **264 passed, 13 PostgreSQL skipped**, 51.41s
  (`.scratch/batch5-review-runtime.xml`). All 13 skipped database cases passed in the
  isolated run above. No central database or shared installation changed.
- Real AGY 1.5.21 / gemini-4-carbon-low / low: existing R20 permitted-script project
  proof passed (26.6s); both new command-refusal cases passed on their final run
  (**2 passed**, 27.14s, `.scratch/batch5-review-agy-denial.xml`). Each refusal verifies
  an actual run_command attempt, native permission failure, and absence of the execution
  sentinel. Cases cover no permit and a permit for a different command. Provider
  configuration, response parsing and usage normalization needed no production changes.

The initial AGY review run was **2 passed, 1 failed** (`.scratch/batch5-review-agy.xml`):
the new no-permit test incorrectly required terminal denied_actions. The captured native
tool error instead explicitly reported a configured deny rule; the command did not run
and the model returned permitted=false. The test now distinguishes that native tool
error from the terminal headless-Ask refusal, requiring native call evidence in both
cases. Original evidence is retained under `.scratch/batch5-review-real/`; the explicit
post-correction refusal rerun is under `.scratch/batch5-review-real-denial/`. No production
denial heuristic or automatic model retry was introduced. Other live Provider suites
were not rerun because this review changed only discard and store-name validation.

## Documentation and runnable example review closeout (2026-12-02)

Delivered the previously uncommitted Chinese architecture/navigation/runbook, five
examples and English public API docstrings, corrected against Batch 5 `f1b8d6d`.
All 11 changed `src` Python files have identical executable ASTs after stripping
docstrings and empty-class pass placeholders; Runtime behavior is unchanged.

The four PowerShell examples now stop immediately after a required native command
fails. Example 03 requires a preconfigured run_archive binding before registration
when -Archive is selected, and treats a failed Python business assertion as failure.
Example 05 checks model output, capture status, project bytes and snapshot bytes;
only verified archives enter the lost-receipt demonstration. Failed archive receipts
and the isolated test schema remain available for inspection. Successful restoration
uses exact bytes and requires a successful cleanup query before dropping its own schema.

Validation:

- **15 focused checks passed**: missing output file, wrong output nonce, differing file
  bytes, write_failed/readback_failed receipt preservation, PowerShell registration /
  replay / inspection / business assertion / Python discovery failures, and archive
  binding preflight (`.scratch/docs-review/examples-fixed.xml`). These use explicit
  test substitutes and do not count as live Provider acceptance.
- **256 passed, 12 PostgreSQL skipped**, 50.72s in the regular suite, including those
  15 checks (`.scratch/docs-review/runtime-fixed.xml`). The optional store suite was
  not rerun; the actual isolated PG example below was run.
- **All five examples passed** against the installed wheel in a temporary venv,
  from temporary directories outside the repository, using real Claude
  `claude-sonnet-5-5` / `low`. No FakeCLI or Provider mocks in these executions:

| Example | Observed result | Elapsed |
| --- | --- | --- |
| 01 structured_output | Registered, returned valid structured output, inspected, replayed same request/run without another invocation | 10.66s |
| 02 file_review | Read material, produced scratch checklist, files/tools inspection completed | 15.25s |
| 03 code_change | Both deliverables captured; actual Python business check returned 17.5; local list completed | 17.62s |
| 04 native_project MCP | Real local synthetic MCP task completed; report captured and tools view readable | 20.12s |
| 05 Python + PG | Exact nonce output/project/snapshot; verified real PG archive, receipt deletion, ID lookup, byte-exact restore, successful cleanup query | 11.48s |

Logs and work-directory locations: `.scratch/docs-review/real-installed/summary.json`
and adjacent stdout/stderr files. Example 05 used an isolated localhost PostgreSQL
instance, dropped only its generated test schema on success, and the harness stopped
the server in finally. Example 03's central-binding -Archive success path and other
Provider/example combinations were not exercised; no central DB or shared install changed.

Initial harness setup stalled on inherited pg_ctl output pipes, before example execution;
after correcting that launcher, the first install attempt exposed missing jsonschema
because the temporary wheel was installed with --no-deps. All five then failed before
model execution and stopped correctly (`.scratch/docs-review/real/`). Dependencies were
installed, imports verified, and the five real examples above run explicitly. Those
environment failures were not relabeled as passes and no automatic model retry was added.

Offline example validation, all four PowerShell syntax checks, Python example compilation,
Markdown relative-link checks and staged whitespace checks also passed. Batch 5 state,
AGY login instructions, usage diagnostics and command-specific exit-code differences
are reflected in the documents; fixed test-count inventories were removed.

## Batch 5 implementation and acceptance

Implemented explicit Windows local expiry discard (preview by default), one-table PG
task definitions, AGY native-project code_change, and `inspect --providers` backed by
the same preflight rules used for execution. Existing permission ranges and default
OS-sandbox-off behavior remain. Details: [user guide](../../docs/user-guide.md) and [architecture](../../docs/architecture.md).

Validation on 2026-12-01:

- Regular suite: **241 passed, 12 PostgreSQL skipped**, 40.48s
  (`.scratch/batch5/runtime-final.xml`). After bounding the fresh-read pass during
  discard, **14 focused checks passed** (`.scratch/batch5/final-focused.xml`).
- Isolated PostgreSQL + binding checks: **14 passed**, including all 12 real database
  cases (3 new definition-store cases and 9 existing archive cases). Concurrent same
  and conflicting registrations, exact/shared selections, hash corruption, latest
  registration semantics, and SELECT/INSERT-only role verified
  (`.scratch/batch5/postgres.xml`). Isolated server stopped in finally; central DB untouched.
- R20 real AGY project Skill → explicitly permitted script → random proof file → native
  structured result → deliverable snapshot: **1 passed**, 42.24s
  (`.scratch/batch5/agy-project-fixed.xml`, evidence under `.scratch/batch5/real-fixed/`).
  Project instructions/Skill unchanged and no Runtime agent file created in the project.
- Installed-wheel R17 smoke on **Claude, Codex, AGY**, plus existing R04 AGY material
  read/scratch write: **4 passed**, 113.93s (`.scratch/batch5/installed-real.xml`).
  All use selected real models, nonce/file checks and native binaries; no FakeCLI.
- Three packaged operator Skills passed quick_validate; git diff whitespace check passed.

The initial R20 **failed**, despite native SUCCESS and correct proof, because AGY 1.5.21
reported input_tokens=14507 and cache_read_tokens=16164. The raw result remains under
`.scratch/batch5/real/` and `.scratch/batch5/agy-project.xml`. The parser now preserves
successful output and raw usage, records usage_diagnostics and leaves contradictory
normalized input counts null; output_tokens remains observed. Regression coverage uses
these exact counters. No automatic model retry was added; R20 was rerun explicitly after
the fix. The earlier direct project probe used AGY 1.5.20; suite runs observed 1.5.21.

**AGY MCP remains unsupported.** A separate 1.5.21 probe rejects session `--settings`
containing mcpServers with `unknown setting "mcpServers"`. The installed help offers no
per-call MCP-config/strict-inventory flags. We have not established selected-only MCP
injection without changing project/global configuration; no such writes or config
restore framework were introduced. The unrelated `mcp list` probe in a temporary
project returned no configured servers, which is not evidence of MCP execution support.

The complete historical real suite was not rerun. Shared installation, central PG
upgrade and the deployment-specific central-credential archive chain remain deployment
checks; the results above do not claim those have run.

## Batch 4 review closeout

Mixed spelling of a shared parent directory (Out/a versus out/b, including nested
prefixes) is rejected before invocation. Failed growing reads consume the attempted
byte budget without making it negative, so a later empty file remains capturable;
the recorded size-limit error is DeliverableSizeLimitError. Explicit null deliverables
are treated like absence throughout CLI output, archive handoff, save and cleanup.
Missing project directories in capture arguments and nonpositive limits return exit 2
before task lookup. CLI outcome validation precedes stdout emission.

Validation: **39 focused checks passed**, then **225 passed, 9 PostgreSQL skips** in
39.01 seconds (`.scratch/runtime-batch4-followup.xml`), including wheel checks. Tests
cover pre-invocation casing rejection, actual Windows capture/archive with consistent
parents, growth followed by an empty file, null records through archive/cleanup, and
argument ordering. No new live model or PostgreSQL run was needed for this small repair;
the earlier R-19 evidence remains historical, not relabeled as a new run.

## Batch 4 minimal declared-output capture

Delivered: Runtime Python/OS execution_host facts, a bounded flat caller-declared
context_refs map, and explicit project-relative deliverables copied after confirmed
stop. Runtime/CLI versions reuse existing fields. Snapshots use the existing Attempt
and archive format; no database table, connection configuration or permission model
was added. Each file has its own capture result, time, size and content hash. Model
status/output are preserved, incomplete captures fail the requested CLI operation and
block automatic cleanup, and changed/missing captured bytes fail archive verification.

Validation: **217 passed, 9 PostgreSQL skips** in the regular suite
(`.scratch/runtime-batch4.xml`); **14 focused capture/wheel checks passed** after the
final documentation update (`.scratch/runtime-batch4-focused.xml`). Checks include
Unicode paths, replay without recapture, declaration/context conflicts, missing and
oversized files, aggregate byte limits, cancellation, unconfirmed stop, junction
refusal, held-source replacement/write refusal, tamper detection and legacy readers.

Real R-19 passed using the installed CLI and a native Claude project call. A declared
file and context were captured in a path containing Chinese characters/spaces. After
editing the project file, a real PostgreSQL archive retained the original snapshot.
The local receipt was removed; catalog lookup, owned-Attempt cleanup and byte-exact
restore succeeded, preserving the later project edit and the original execution-host
facts. Evidence is under `.scratch/real_evidence/batch4/`. The PG server was stopped.

This test uses the installed test-run CLI for execution/capture and the existing public
PG store API for storage. A real central-binding `test-run --archive` deployment gate
has not been claimed; no extra configuration layer was added merely for that test.
Physical OneDrive hydration remains unverified. Captures are per-file observations,
not an atomic snapshot of an entire project or proof that the model created each file.

## Batch 3 review follow-up

Static archive configuration is required before model invocation. A missing receipt file
is reported as null, unknown storage outcomes include conditional storage-only resave
instructions, and cancelled executions skip automatic archive and cleanup. Archive CLI
range/ID errors return 2 before binding access. Cleanup includes reference_kind, empty
record timestamps index as unknown, list stores validate their actual read capability,
and exact run_id selection is pushed into latest-per-run grouping.

Upgrade DDL is now one locked, atomic DO statement, with checks before and after ALTER.
This closes partial upgrades under autocommit even if a later operation fails; simply
moving the first check would not provide that guarantee. Nine isolated PostgreSQL tests
passed, including both an incompatible existing column and an injected post-ALTER failure
under autocommit, with no partial columns left behind.
Evidence: `.scratch/runtime-batch3-followup-postgres.xml` and
`.scratch/real_evidence/batch3_followup/`.
The final regular regression for that correction was 206 passed / 9 PostgreSQL skips
(`.scratch/runtime-batch3-followup-final.xml`), committed as `e6d984a`.

## Batch 3 archive catalog after cc0a51e

Delivered: nullable metadata columns in the existing run_archive table; explicit owner
upgrade DDL; indexed list filters and latest-per-run selection; read/cleanup by archive ID;
and opt-in test-run --archive with separate run/archive/cleanup results and storage-only
recovery commands. Historical rows are not automatically backfilled. Application code
never executes DDL and does not require UPDATE/DELETE/ALTER privileges.

Validation:
- Regular suite: **199 passed, 8 PostgreSQL skips** in 39.43 seconds, including the rebuilt
  wheel and CLI storage outcome/replay tests (`.scratch/runtime-batch3-final.xml`).
- Isolated PostgreSQL suite: **8 passed** in 8.87 seconds. It covers new indexes, filters,
  stable tie ordering, filtering after deduplication, unknown historical identities,
  pre-upgrade historical reads, idempotent upgrades and incompatible-column refusal.
  Restricted-role tests prove SELECT/INSERT is sufficient, UPDATE/DELETE/ALTER are refused,
  and metadata listing still works without permission to read archive_content.
- A CLI composition test used real PostgreSQL with a deterministic model runner. Revoked
  content SELECT permission caused a genuine post-commit readback failure; restoring the
  permission and reading the same receipt recovered without another model execution or
  another archive insert. The local scene remained until separately verified cleanup.
- Real R-13: **1 passed** in 13.76 seconds. A native model file task was archived to real
  PostgreSQL, its local receipt deleted, then located via metadata. The archive ID alone
  supported byte-exact restore, cleanup query, owned-Attempt cleanup and log readback.
  The original material file and canonical local record were preserved.

Evidence: `.scratch/runtime-batch3-postgres-final.xml`,
`.scratch/real_evidence/batch3/` and `.scratch/batch3/runtime_archive_upgrade.sql` (generated
SQL preview for the database owner). The test server was stopped. No production schema,
central credential binding or shared Runtime installation was changed. The real provider
and PG test uses the public Python store API; the CLI composition test supplies its actual
test-database binding. This does not claim a live deployment of the workstation credential
binding, nor a full rerun of all 44 native cases.

## Batch 2 concurrency and parser follow-up

Windows writers now use FileRenameInfoEx POSIX replacement, in addition to shared-delete
snapshot readers. Observation uses ReadFile on the existing mandatory-lock byte and
never acquires a shared/exclusive lock. A shared probe alone would still conflict with
an exclusive writer. Hosts without a non-acquiring observation primitive report unknown.

Deterministic Windows checks passed: a continuously held reader retains old bytes after
replacement; four readers coexist with 150 atomic writes; 800 concurrent unheld probes
all return available; held probes return held; 200 real lease acquisitions succeed under
four continuous observers. The reader keeps the requested filename rather than reopening
an NTFS $Deleted tombstone during a replacement. Cloud hydration is not disabled by an
OPEN_REPARSE_POINT flag; physical OneDrive remains unverified.

List queries reject non-finite numbers per record, tolerate bad config for terminal rows,
separate missing records, and sort actual timestamp instants. Seal conflicts preserve
the terminal record with seal_error. Trace fixes cover Path targets, top-level Codex
errors, orphan results, null denial lists, normalized IDs, Claude sessions and capture
truncation labels. An offline audit of 120 real records had zero parser warnings.

Validation: **192 passed, 3 PostgreSQL skips** in the regular suite; **3/3** real concurrent
file-task/list/tool-view cases passed in 80.29 seconds. Evidence:
`.scratch/runtime-batch2-followup.xml` and `.scratch/real_evidence/batch2_followup/`.

## Batch 2 local inspection after 00aee31

Delivered: local run listing, non-mutating lease observation for new continuously
leased records, and native tool views for local records and archive reads. Old
nonterminal records without the new lease_scope are reported unknown without probing.
No statuses are repaired and no model is restarted by inspection.

Validation:
- Regular suite: **185 passed, 3 PostgreSQL skips** in 34.00 seconds
  (`.scratch/runtime-batch2-final.xml`).
- Isolated PostgreSQL suite: **3 passed**, including tools view through an independent
  archive read (`.scratch/runtime-batch2-postgres.xml`). The test server was stopped.
- Final focused inspection and rebuilt-wheel checks: **14 passed**, including public
  list/trace imports from the installed wheel (`.scratch/runtime-batch2-focused-final.xml`).
- An offline audit of **23 historical native records** produced zero parse warnings
  after the Codex diagnostic fix; original files were unchanged. Native event-shape
  fixtures with synthetic arguments/bodies are included in tests/runtime/fixtures.

The eight-case native run was **6 passed, 2 failed**, not a clean eight-case pass.
All three R-18 model/file tasks completed with exact file proof while list queries ran
concurrently. Codex R-18 then failed its view assertion because the first parser treated
an item-level startup diagnostic as an unknown event. The parser now preserves these
under diagnostics without counting a tool or denial; its follow-up real R-18 passed.

Codex R-08 also failed once: the MCP server process started, but no grandchild was
created and the model returned that the tool was unavailable. One unchanged diagnostic
rerun did call the slow tool, reached the timeout, and confirmed CLI/server/grandchild
termination. This intermittent tool-availability outcome remains recorded; no retry or
permission widening was added. Claude R-08, both active-cancellation cases and real PG
archive/readback/cleanup passed in the original run. The two Codex follow-up cases both
passed in 39.76 seconds. Native versions/models match the Batch 1 follow-up selection.

Concurrent deterministic tests also exposed Windows read handles blocking record
replacement; local-list reads now share delete/rename access and read a bounded snapshot.
Four concurrent readers complete alongside a run; initial publication, sealing and final
publication are all checked under one lease. Killing a synthetic holder releases its
kernel lock, while the query retains the recorded unknown outcome. Queries leave record
bytes and lease content/mtime unchanged. This does not claim that a held lease proves
the model is actively working.

Evidence: `.scratch/real_evidence/batch2/` holds the original eight-case run, records,
PG logs and `historical_trace_audit.json`; `.scratch/real_evidence/batch2_codex_followup/`
holds the two follow-up records, XML and summary. These are focused checks, not a rerun
of the now 44-case full real suite. No shared package install or production DB was changed.

## Batch 1 report follow-up

The review correction distinguishes incomplete preparation, smoke failure and cancellation,
keeps a consistent smoke result shape before a record exists, validates timeouts before
setup writes, and removes redundant smoke prompts after success. Configured relative CLI
paths remain unchanged when following the suggested command.

Validation: **174 passed, 3 PostgreSQL skips** (`.scratch/runtime-batch1-followup.xml`).
The strengthened installed/native suite passed **7/7 in 92.65 seconds**, with no retries:
R-17 actually executes the generated shell command for all three providers; R-02 calls
installed console executables and verifies PID/time/byte-count stderr plus standalone JSON
stdout. Console streams, original templates and records are retained under
`.scratch/real_evidence/batch1_followup/`. Earlier failures remain recorded below.

## Batch 1 after 77bdb0a

The revised engineering decisions and later-batch gates are consolidated in
[architecture](../../docs/architecture.md) and [CHANGELOG](../../CHANGELOG.md). Batch 1 delivers
installed `setup --smoke`, valid setup next-step templates and stderr-only
`test-run --progress`, without a new parser or service.

Regular regression: **169 passed, 3 PostgreSQL skips** in 33.04 seconds, including
wheel packaging/compatibility, smoke mismatch/failure/cancellation, CLI progress
throttling, and a real Windows child completing even when its progress sink fails.
Both updated packaged operator Skills passed validation.

Installed/native acceptance initially found a test-environment defect: the new venv
used --no-deps and did not inherit jsonschema from the parent venv. Those three
smoke failures happened before model execution. The fixture now installs the wheel
and its declared dependencies normally into a fresh venv, with no system packages.

With the correct installation, the seven-case run finished **6 passed, 1 failed**
in 75.81 seconds. Claude/Codex installed smoke passed, all three setup/idempotence
checks passed, and the wheel-only registry/run/inspect flow passed with real progress
on stderr and valid JSON on stdout. Antigravity rejected the previously tested
gemini-3.8-flash-low / low combination before generating output. Its native catalogue
no longer listed that model; it listed gemini-4-carbon-low. An explicit separate
installed smoke with gemini-4-carbon-low / low passed in 50.11 seconds including
venv setup. The fixture default was updated to that verified choice; Runtime has
no model fallback or automatic retry. The seven-case run remains recorded as 6/7.

Observed native versions: Claude Code **2.1.333**, standalone Codex **0.166.0**,
Antigravity **1.5.20**. Claude used claude-sonnet-5-5 / low and Codex gpt-6-astra / low.
The new Antigravity model was smoke-tested; the rest of its previous preset matrix
was not rerun for this Batch 1 change. The suite now collects 41 cases; this is not
a new full-suite acceptance claim.

Private evidence:
- `.scratch/runtime-batch1.xml`: regular regressions.
- `.scratch/real_evidence/batch1/`: original missing-dependency fixture failures.
- `.scratch/real_evidence/batch1_installed/`: seven-case 6/7 run and preserved failed
  Antigravity record `r17_antigravity_failed.json`.
- `.scratch/real_evidence/batch1_agy_catalog/`: explicit current-model installed
  smoke, record, XML and summary.

The new smoke test preserves returned run records before asserting success, including
future failures. No shared Runtime installation, production database, package release
or remote branch was changed by this acceptance.

## Command-policy follow-up after f6657bc

On the same date, the adapter correction passed **23 real cases, 0 failed,
0 unverified**, with 15 unrelated cases deselected, in 296.64 seconds. Each case
ran once; no retries or fixture-prompt changes were added. The regular suite passed
**158 tests, 3 PostgreSQL skips**, including the wheel build/install checks.
PostgreSQL was not restarted for this provider-only correction.

The correction disables Antigravity command policy and explicitly denies commands
when no permit is supplied, removes command tools from its agent declaration, and
instructs file tasks to use file tools directly. Claude no longer advertises Bash
without a permit or native project mode. Missing Antigravity structured output now
reports native denied_actions when present. R-07/R-16 no longer specify an execution
mode, so both test the default. README and CLI help document native permit syntax.

The 23 raw records were separately checked: all record OS sandbox disabled. Claude's
actual init tools omit Bash for ordinary unpermitted calls and retain it for permitted
or native project calls. Antigravity R-04/R-15 use only read_file/write_file; R-04b
uses run_command and produces the expected script output. All five Antigravity
records have no denied_actions. The original failed R-15 stdout, parsed without
executing it again, now produces an error naming the denied command action.

Antigravity still advertises all 60 built-in tools in init, even when frontmatter
lists fewer tools. This change corrects the command policy; it does not establish
tool-inventory isolation or guarantee every future model choice. The original
38-case result below is historical and has not been relabeled as 38/38 passed.

Follow-up evidence: `.scratch/real_evidence/command_policy/` contains `run.log`,
`results.xml`, `real_summary.json`, `policy_audit.json` and the per-case records.
The record audit is reproducible with `.scratch/real_evidence/audit_command_policy.py`
and the checkout's `src` on PYTHONPATH. Regular suite XML:
`.scratch/runtime-command-policy.xml`. CLI/model versions remain as listed below.

## Original full-suite result

The complete 38-case run finished with **37 passed, 1 failed, 0 unverified** in
416.40 seconds. The failed Antigravity R-15 case passed one subsequent diagnostic
rerun with unchanged source, test, prompt and configuration. This is an intermittent
failure, not a clean 38/38 full-suite pass.

The regular Runtime suite passed **153 tests, with 3 PostgreSQL cases skipped**.
Those three PostgreSQL tests had separately passed on the isolated local server
after the review fixes. The complete real suite also exercised and passed real
PostgreSQL archive/restore/cleanup and dev24 PostgreSQL definition loading.

| Coverage | Complete run |
| --- | --- |
| Setup discovery, authentication probes, idempotent Skill installation | Passed, all three CLIs |
| Built wheel, clean installation, registry/run/inspect entry points | Passed |
| Structured output and Claude prompt-only JSON | Passed |
| File materials, scratch output, explicit command permits | Passed |
| Code changes and exclusion of unrelated project instructions | Passed, Claude and Codex |
| Declared MCP selection, native project Skill/MCP/script/file proof | Passed, Claude and Codex |
| Timeout of CLI/MCP/grandchild tree and active cancellation | Passed, Claude and Codex |
| Request replay/conflict/unknown outcome, invalid model, complex schema | Passed |
| PostgreSQL archive and frozen dev24 local/PostgreSQL definitions | Passed |
| Chinese characters, spaces and parentheses in paths | Claude/Codex passed; Antigravity intermittent |
| Secret environment canary absent from real child process and output | Passed, Claude and Codex |

## R-15 failure in the original baseline

During R-15 Antigravity selected `run_command` to enumerate the supplied material
directory with `Get-ChildItem`. No command permit was requested by this file-only
fixture. The native CLI reported a denied command and then returned a SUCCESS
terminal event with no structured output. Runtime correctly recorded a failed run.
The OS sandbox was disabled; this was native tool approval, not an ACL denial.

One unchanged diagnostic rerun passed in 15.84 seconds, including the exact nonce,
actual file contents, normalized usage and persisted record parity assertions.
Both records are preserved. No retries, permissive parsing, extra command grants,
ACL changes or relaxed assertions were added to mask the original failure.
Review traced this intermittent outcome to a configuration mismatch: Runtime
advertised command tools and set command execution to auto without any command
permit. It was a fixable adapter defect, not merely model instability. The follow-up
below records the correction and its separate verification; the original full-suite
result remains unchanged.

## Corrections made during acceptance

- The initial Codex R-04 and R-15 calls failed under the incorrectly retained
  configured/read-only default. The user clarified the intended default: no OS
  sandbox for any preset. API, CLI, provider arguments and operator Skills now
  agree. Both cases passed after that correction and again in the complete run.
- Claude explicitly sets `sandbox.enabled=false`; Antigravity sets
  `enableTerminalSandbox=false`; Codex defaults to `-s danger-full-access` with
  `approval_policy="never"`. Explicit Codex configured mode remains opt-in.
  Native tool rules still apply where configured. Windows Jobs manage process
  lifetime and do not impose filesystem/network sandboxing.
- Antigravity R-04b originally supplied shell-wildcard command permits. Its native
  CLI required a matching permission expression; the fixture now uses one exact
  escaped regex for its synthetic Python command. The original script and digest
  assertions are unchanged. The corrected case passed separately and in the full run.
- The test harness now tracks Windows PID creation times before cleanup, requires
  actual grandchild creation for process-tree acceptance, distinguishes a timeout
  from invalid-model fast exit, and counts teardown failures as failures.

## Environment and evidence

- Windows, Python 3.12.10, pytest 9.2.0; each model used effort `low`.
- Claude Code 2.1.332: `claude-sonnet-5-5`.
- Standalone Codex 0.166.0: `gpt-6-astra`; selected explicitly through
  `AGENT_RUNTIME_CODEX_BIN`. The desktop alpha executable was not execution-tested.
- Antigravity 1.5.20: `gemini-3.8-flash-low`.
- PostgreSQL 18.6: isolated temporary loopback test instance, synthetic data and
  separate test schemas. The server was stopped after the run.

Private evidence paths relative to the checkout:

- `.scratch/real_evidence/final/run.log`, `results.xml`, `real_summary.json` and
  per-case record JSON: complete 38-case run, including the failed R-15 record.
- `.scratch/real_evidence/r15_unchanged_recheck/`: unchanged R-15 diagnostic rerun.
- `.scratch/real_evidence/host_default/`: two corrected Codex default-mode cases.
- `.scratch/real_evidence/permit_recheck/`: corrected Antigravity command fixture.
- `.scratch/real_evidence/smoke/` and `full/`: earlier runs before these corrections.
- `.scratch/runtime-host-default-final.xml`: regular Runtime regression suite.
- `.scratch/runtime-review-fixes-postgres.xml`: separate PostgreSQL regression run.

These are synthetic acceptance tasks, not business database/task executions.
Physical OneDrive synchronization and the desktop-bundled Codex alpha execution
remain unverified. No package publication or remote push was performed.
