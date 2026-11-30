# Real CLI acceptance results

Validation date: 2026-12-01, Asia/Shanghai.
Production baseline: `0b89a6c` (no OS sandbox by default), following review fixes
in `6d99bfe` and the minimal rewrite in `d986937`.

## Result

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

## Remaining intermittent failure

During R-15 Antigravity selected `run_command` to enumerate the supplied material
directory with `Get-ChildItem`. No command permit was requested by this file-only
fixture. The native CLI reported a denied command and then returned a SUCCESS
terminal event with no structured output. Runtime correctly recorded a failed run.
The OS sandbox was disabled; this was native tool approval, not an ACL denial.

One unchanged diagnostic rerun passed in 15.84 seconds, including the exact nonce,
actual file contents, normalized usage and persisted record parity assertions.
Both records are preserved. No retries, permissive parsing, extra command grants,
ACL changes or relaxed assertions were added to mask the original failure.
The current Antigravity tool selection/approval combination remains a reliability
limitation for this file-only task.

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
