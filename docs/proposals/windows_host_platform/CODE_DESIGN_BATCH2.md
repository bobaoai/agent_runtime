# Windows host platform batch 2: private directories and host locations

## Result and basis

Continue the Runtime owner's Windows host program in this directory, starting at commit 0e46922 on feat/windows-attempt-workspace-lease. The user now prioritizes infrastructure and explicitly requires Ingestion to consume the Windows Runtime after its required repairs and acceptance. This batch makes Runtime-owned temporary state and protected-location selection valid on native Windows. It does not yet claim complete Windows provider execution or authorize early cutover.

Invocation owns these operations under agent_runtime_08_agent_execution_adapter_contract and the Runtime T1/T0. The existing host program assigns temporary directories and protected locations to engineering batch 2. Keep the owner-selected structure: one HostPlatform interface, separate POSIX and Windows implementations, one platform-selection point. No agent-specific credential policy, source-cookie custody or ingestion logic enters Runtime.

## Flow

~~~mermaid
flowchart LR
  I[Provider or local tool prepares private state] --> H[Selected HostPlatform]
  H --> P[POSIX private temporary directory and existing locations]
  H --> W[Windows private directory with verified DACL and native locations]
  P --> C[Caller receives ready directory before any private material is written]
  W --> C
  H --> E[Allowlisted provider environment]
  C --> X[Existing provider lifecycle and cleanup]
~~~

## Current gaps and change surface

Codex state and the provider tool bridge use tempfile directly; Claude control state and LocalCommandSession force /tmp. These calls do not establish Windows directory access control before writing private state. Codex protected roots and keychain locations are Mac-specific. The provider environment allowlists omit Windows startup variables.

Extend HostPlatform only with operations needed here:

- create_private_directory(prefix, short_path=False, parent=None): return an existing absolute directory owned by this allocation, or fail before the caller writes material.
- protected_read_roots(): return host-specific broad roots used in permission descriptions and overlap refusal.
- credential_locations(): return the fixed known provider/OS credential locations for this host.
- provider_environment(source, allowed_keys): retain the caller's existing allowed keys, adding only required host startup/path variables on Windows. Never inherit arbitrary provider/API key variables.

POSIX implements directory creation with the existing tempfile behavior, preserving /tmp for callers that request short_path. Existing POSIX protected roots and keychain location remain unchanged. Windows uses tempfile's native temp root and establishes a protected DACL allowing only the current user's SID, SYSTEM and Administrators, inherited by descendants. Directory creation returns only after verification of actual access control. Directory access control protects against other ordinary OS users; it is not isolation from another process under the same user.

Put native Windows directory operations in an Invocation-owned helper if needed, imported only by WindowsHostPlatform. Use standard-library ctypes Win32 calls: open the directory itself with reparse rejection, hold a handle, assign the protected DACL through that handle, then read back and verify its protection flag and exact allowed SID/access set. No secret is present before verification. On setup failure remove only the newly allocated empty directory, preserving an explicit failure if cleanup is unsuccessful. No permission widening, alternate temp-root search or elevation. UnsupportedHostPlatform refuses the new operations.

Wire existing private state allocation in invocation_codex_environment, invocation_claude_cli_execution, invocation_local_command_execution and invocation_provider_tool_execution to the selected host API. For Claude's context-manager allocation preserve caller-owned cleanup with a small common context manager that delegates allocation and removes the owned directory. Codex's existing credential-mount and retention behavior remains unchanged for now. Native schema directories are also created through the selected helper before output schema writes. A supplied parent remains a parent locator, not a grant or a credential identity.

Codex permission descriptions use the selected host's broad roots and credential locations. Windows derives the user-profile container and native temporary roots from the running host, plus the selected provider directories and native OS credential-storage locations. Do not include POSIX pseudo-paths. Existing per-invocation exact protected locations and overlap checks still apply. This batch changes the paths used by those checks, not the enforced capability claim: local-resource execution continues to reject unsupported Windows bindings until the later isolation batch.

Provider environment filtering on Windows adds SystemRoot, WINDIR, USERPROFILE, APPDATA, LOCALAPPDATA, TEMP, TMP, COMSPEC, PATHEXT and SYSTEMDRIVE by case-insensitive key matching. It does not pass arbitrary secrets, change the selected CODEX_HOME or change Claude's authentication contract. Existing model, effort, context, output and network policy are unchanged.

Register any new production module through the existing architecture registration. Update the affected tests, generated documentation only if its owner generator observes an actual public change, and exact source inventories required by existing repository checks. Do not hand-edit generated projections to hide drift.

## Exclusions and compatibility

No credential migration or Windows auth.json copy in this batch. That is batch 3 and requires its Design revision. No process-tree redesign (batch 4), tool-isolation relaxation (batch 5), Runtime default-model change, ledger/schema change, CLI login or production-host package installation. Keep existing POSIX behavior and public interfaces. Preserve the dirty Ingestion work lane; no checkout or stash is used to make that work appear clean.

Use the existing private-state cleanup behavior rather than treating a prepared directory as proof of successful provider execution. Retained or replaced provider state still follows its current failure contract. Credentials themselves are not read in directory tests.

## Verification and delivery

Use native Windows directories and synthetic files to verify the protected, non-inherited DACL contains exactly the allowed trustees and full-control inheritance, that a child inherits restricted access, that a reparse target is rejected before DACL mutation, and that a simulated assignment/readback failure leaves no claimed-ready directory. Verify explicit parent and native temp-root selection, plus cleanup on success/failure.

Test both host mappings and refusal using deterministic fake dispatch on this Windows host; actual POSIX access-control execution is a stated host gap. Test environment inclusion of required Windows variables and exclusion of unrelated secret sentinel variables. Verify native protected paths are absolute, use the host's real locations, and preserve per-invocation overlap refusal.

Run focused host/lease/environment/tool-bridge tests plus architecture, naming and package inventory checks. Compare failures by node identity to the existing baseline when an unchanged later-batch mechanism fails; new or changed behavior must pass. The two Codex adapter lease tests already stop at the separate credential-symlink gap. Do not label these as batch-2 passes.

Freeze an exact commit and obtain independent engineering implementation review against this basis and actual command evidence. Whole-program acceptance and Ingestion cutover wait for the remaining required Windows repairs and a real registered Reviewer execution with correct cleanup and truthful isolation evidence. This batch is an intermediate infrastructure result.

