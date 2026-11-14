# Windows host platform batch 3: Codex private authentication copy

## Result and authority

Implement the Windows credential-mount decision in Design 08 §6.5, independently reviewed with Astra and committed at 5360b9a. The existing Windows host program selected a private per-invocation copy on Windows, deletion after confirmed process completion even when refreshed, and no source writeback. The user now requires infrastructure repair before Ingestion cutover. Batch 2 directory preparation is accepted at 2fde360 with an exact independent implementation review; the current baseline includes the separate approved Design commit.

Invocation owns this change. The existing HostPlatform selection keeps platform behavior in separate implementations. This batch makes Codex file authentication work without Windows symlink privilege. It does not yet claim complete Windows tool execution or permit Ingestion cutover before the other required batches pass.

~~~mermaid
flowchart LR
  S[Host-selected single regular authentication file] --> H[HostPlatform credential mounting]
  H --> P[POSIX reference with current retention behavior]
  H --> W[Windows opaque copy in verified private state]
  P --> E[Private provider environment]
  W --> E
  E --> C[Trusted Codex invocation]
  C --> T[Actual completion or cleanup evidence]
  T --> D[Host-owned cleanup or explicit retained-state failure]
~~~

## Interfaces and implementation

prepare_codex_environment keeps its existing source selection order: explicit auth_file, otherwise explicit CODEX_HOME/auth.json, otherwise the standard host location. Missing, invalid or refused sources never trigger another source or another credential backend. No real login value is needed in tests.

Extend HostPlatform with mounting and cleanup operations for the selected source and private target. POSIX performs its current symlink and exact-target cleanup; a replaced authentication entry retains the current private state. Windows performs opaque bounded copying and safe copy removal. Host implementations do not import the shared selection module. A Windows-private native helper may own file-handle operations and must be registered as an Invocation source.

The existing environment context yields a dict-compatible private environment object. Its mapping contains only allowed child environment values. Metadata outside that mapping keeps the selected source locator and process-stop confirmation; neither source bytes nor new secret environment variables are added. The Adapter uses the source locator to protect original authentication directories instead of deriving them with readlink from the mounted entry. Directory/context cleanup verifies the originally allocated state directory identity before removing it.

On Windows, open and hold ordinary ancestor directories without following reparse points; open the source as a regular non-reparse disk file, deny concurrent write/delete while copying, and use its handle identity for checks. Create the target exclusively in the already protected private directory. Copy at most 1 MiB as opaque bytes, without JSON parsing, text decoding, provider interpretation or output. Verify the opened source still has the same identity/size/write time, and verify target identity, size and copied content before releasing handles. A changed, linked, oversized, unreadable or conflicting input fails before Provider launch. Partial copies are owned private state and cleaned only after their handles close; failure never retries against a different source or switches to symlinks.

After confirmed Provider termination, Windows deletes the ordinary target and owned private directory. A refreshed ordinary target remains this invocation's private copy and is removed, without copying its contents back. Missing target after a CLI removed it is acceptable; a directory, symlink, reparse entry or replaced private root is retained and reported through the existing CodexEnvironmentCleanupError/private recovery path. No chmod, permission widening or source deletion is used to force cleanup.

The Adapter marks process-stop status unknown immediately before invoking the trusted CLI invoker, then confirmed after its valid completed result or a Runtime process exception that explicitly has no cleanup_error. A process exception with cleanup_error, or an unrecognized invoker failure, retains Windows private state. Code must use actual process evidence, not model text or the presence of a final answer. Pre-invocation refusals still clean state because no provider was started. POSIX keeps the existing reference/refresh contract; Windows-only copy retention decisions remain in its host implementation. If local command cleanup leaves a process unconfirmed, propagate that state before disposing provider credentials.

The default process runner remains responsible for actual process cleanup. This batch consumes its current cleanup result and refuses a successful disposal claim when it reports uncertainty. Complete Windows tree ownership and termination is the separately required batch 4; no full Windows release or real production workflow is accepted before that batch. A tool-free fake CLI and native copy/cleanup tests can establish this batch independently.

## Scope, compatibility and exclusions

Change the host interface/implementations, Windows credential helper, Codex environment preparation, original-auth directory protection, cleanup-state propagation and affected tests. Update architecture/source registration and generated API documentation only through their existing generators where the public reference observes changed docstrings.

No Windows Credential Manager, OpenBao, source-cookie import, CLI login, business database or authentication JSON schema is introduced. Codex continues to own the authentication format and refresh. No implicit runtime implementation selection by module name, model change, scope weakening, OS-sandbox claim, registry version rewrite or shared-environment installation. The Windows isolation and local IPC gaps remain separate required work before cutover.

## Verification and completion

Use only synthetic source bytes to test actual Windows copy, original byte preservation, a fresh state on each call, source/destination identity, refusal of reparse ancestors and leaf entries, size cap, partial-read/write failure, and absence of credential bytes from environment/argv/error/trace. Assert both original and resolved source directories remain available to the trusted permission builder.

Test Windows normal, failed, timed-out and cancelled invocations through a controlled real child process: a refreshed private copy is removed after confirmed stop, original source remains byte-exact, and cleanup-unknown state is retained with an explicit diagnostic. Test source selection, missing source, changed source, target conflicts, replaced private root, missing target, read-only removal failure and no fallback. Use a Windows junction negative where symlink creation is unavailable; preserve honest skips for POSIX-only enforcement.

Adapt existing POSIX-symlink tests to assert that platform's contract rather than mislabeling Windows copies. Preserve their assertions on POSIX; add native Windows assertions for the changed contract. Run the formerly blocked Codex adapter lease tests and targeted Codex provider/environment tests, plus accepted host-directory, architecture, naming and package checks. Expected native positives must pass; do not treat an unrelated baseline failure as proof of this batch. A remaining IPC/isolation refusal is reported by actual stage, not hidden by fabricated provider results.

Freeze the exact implementation, obtain independent engineering review with actual commands, and record the achieved scope. Public registered Reviewer execution and Ingestion environment switch remain whole-program acceptance after batches 4 and 5 and any actually required Windows IPC/file-resource plumbing. The current batch does not grant an earlier cutover.

