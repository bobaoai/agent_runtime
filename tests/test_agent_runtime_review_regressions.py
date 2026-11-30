"""Contract regressions from the dev24 review; no live Provider or host credentials."""

from dataclasses import replace
import errno
import hashlib
import os
import sys
import threading

import pytest

from agent_runtime.contracts.ledger_record_definition import (
    ExecutionInputRef, RuntimeExecutionTrace, WorkflowModuleExecutionVariantRecord,
)
from agent_runtime.ledger.ledger_postgres_persistence import _referenced_content_hashes
from agent_runtime.invocation import invocation_process_execution as process_runner
from test_agent_runtime_postgres_release_store import postgres_release_test_schema
from test_agent_runtime_postgres_execution_ledger import postgres_test_schema


def _content_records():
    from test_agent_runtime_lifecycle import _bootstrap, EXECUTION_ID, START
    from agent_runtime.ledger import InMemoryRuntimeExecutionRecordStore
    store = InMemoryRuntimeExecutionRecordStore()
    _bootstrap(store)
    variant = store.load_trace(EXECUTION_ID).records_of_type(WorkflowModuleExecutionVariantRecord)[0]
    variant = replace(variant, prompt_envelope_ref="content:shared")
    content = ExecutionInputRef(
        execution_input_id="review_input", workflow_execution_id=EXECUTION_ID,
        input_type_id="input_bundle", schema_version="v1", input_ref="content:shared",
        input_sha256=variant.prompt_sha256, byte_size=0, media_type="text/plain", recorded_at_utc=START,
    )
    return content, variant


@pytest.mark.deterministic
@pytest.mark.parametrize("reverse", [False, True])
def test_content_hash_binding_is_order_independent(reverse):
    content, variant = _content_records()
    records = (content, variant) if not reverse else (variant, content)
    hashes = _referenced_content_hashes(RuntimeExecutionTrace(content.workflow_execution_id, records, ()))
    assert hashes[content.input_ref] == content.input_sha256


@pytest.mark.deterministic
def test_prompt_reference_uses_the_declared_prompt_hash():
    content, variant = _content_records()
    hashes = _referenced_content_hashes(RuntimeExecutionTrace(content.workflow_execution_id, (variant,), ()))
    assert hashes[variant.prompt_envelope_ref] == variant.prompt_sha256


@pytest.mark.deterministic
@pytest.mark.parametrize("reverse", [False, True])
def test_unhashed_reference_never_erases_an_existing_content_hash(reverse):
    from test_agent_runtime_postgres_execution_ledger import _execution
    content, _ = _content_records()
    # execution_release_ref deliberately has no companion digest in this record.
    unhashed = replace(_execution(content), execution_release_ref=content.input_ref)
    records = (content, unhashed) if not reverse else (unhashed, content)
    hashes = _referenced_content_hashes(RuntimeExecutionTrace(content.workflow_execution_id, records, ()))
    assert hashes[content.input_ref] == content.input_sha256


@pytest.mark.deterministic
@pytest.mark.parametrize("reverse", [False, True])
def test_conflicting_content_hashes_fail_closed(reverse):
    content, variant = _content_records()
    variant = replace(variant, prompt_sha256="f" * 64)
    records = (content, variant) if not reverse else (variant, content)
    with pytest.raises(ValueError, match="conflicting.*hash"):
        _referenced_content_hashes(RuntimeExecutionTrace(content.workflow_execution_id, records, ()))


@pytest.mark.deterministic
def test_execution_contract_exports_are_importable():
    from agent_runtime.contracts import execution_module_definition as contract
    assert all(hasattr(contract, name) for name in contract.__all__)


@pytest.mark.fake_run
def test_release_catalog_read_uses_one_read_only_snapshot():
    from test_agent_runtime_postgres_release_store import _RecordingConnection, _RecordingCursor
    from agent_runtime.registry import PostgresRuntimeReleaseStore
    cursor = _RecordingCursor(ready_schema=True)
    connection = _RecordingConnection(cursor)
    PostgresRuntimeReleaseStore(lambda: connection).load_release_registry()
    assert cursor.statements[0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
    assert connection.committed and connection.closed and cursor.closed


@pytest.mark.fake_run
@pytest.mark.parametrize("newline", [True, False])
def test_non_utf8_diagnostics_preserve_bytes_without_becoming_protocol_events(tmp_path, newline):
    # Even a JSON-looking corrupt line must not become a successful result with
    # replacement characters. Valid protocol events are still delivered.
    raw = b'valid event\n{"result":"\xff"}' + (b"\n" if newline else b"")
    observed = []
    result = process_runner.run_cli_process(
        argv=[sys.executable, "-c", f"import sys;sys.stdout.buffer.write({raw!r})"],
        prompt="", cwd=tmp_path, timeout_seconds=5, environment=dict(os.environ),
        on_stdout_line=lambda line: observed.append(line) or True,
    )
    assert result.returncode == 0 and result.stdout_bytes == raw
    assert observed == ["valid event"]


@pytest.mark.fake_run
def test_early_stdin_close_error_does_not_escape_worker(tmp_path, monkeypatch):
    create = process_runner.HOST_PLATFORM.create_cli_process
    failures = []
    monkeypatch.setattr(threading, "excepthook", failures.append)

    class ClosingPipe:
        def __init__(self, pipe):
            self.pipe = pipe

        def write(self, data):
            raise OSError(errno.EINVAL, "child already exited")

        def flush(self):
            self.pipe.flush()

        def close(self):
            self.pipe.close()
            raise OSError(errno.EINVAL, "buffered close after child exit")

    def launch(*args, **kwargs):
        process = create(*args, **kwargs)
        process.stdin = ClosingPipe(process.stdin)
        return process

    monkeypatch.setattr(process_runner.HOST_PLATFORM, "create_cli_process", launch)
    result = process_runner.run_cli_process(
        argv=[sys.executable, "-c", "print('diagnostic')"], prompt="task", cwd=tmp_path,
        timeout_seconds=5, environment=dict(os.environ),
    )
    assert result.returncode == 0 and "diagnostic" in result.stdout
    assert not failures


@pytest.mark.fake_run
@pytest.mark.parametrize("interruption,stop_raises", [(KeyboardInterrupt, False), (SystemExit, False), (SystemExit, True)])
def test_handoff_interruption_releases_container_and_finishes_progress(tmp_path, monkeypatch, interruption, stop_raises):
    locks = []
    events = []

    class InterruptedFence:
        def __init__(self):
            self.lock = threading.Lock()

        def __enter__(self):
            self.lock.acquire()

        def __exit__(self, *exc):
            self.lock.release()

        def acquire(self, **kwargs):
            raise interruption("handoff interrupted")

    def make_lock():
        lock = InterruptedFence() if len(locks) == 1 else threading.Lock()
        locks.append(lock)
        return lock

    class Container:
        def stop(self, process):
            events.append("stop")
            process_runner.HOST_PLATFORM.stop_cli_process(process)
            if stop_raises:
                raise SystemExit("stop interrupted")

        def close(self):
            events.append("close")

    # Build the channel before replacing only the runner's locks.
    channel = process_runner.CliProgressChannel(lambda snapshot: None)
    finish = channel._finish

    def finished():
        events.append("finish")
        finish()

    monkeypatch.setattr(channel, "_finish", finished)
    monkeypatch.setattr(process_runner, "Lock", make_lock)
    monkeypatch.setattr(process_runner.HOST_PLATFORM, "contain_cli_process", lambda process: Container())
    expected = process_runner.CliProcessInterrupted if interruption is KeyboardInterrupt else SystemExit
    with pytest.raises(BaseException) as raised:
        process_runner.run_cli_process(
            argv=[sys.executable, "-c", "print('finished')"], prompt="", cwd=tmp_path,
            timeout_seconds=5, environment=dict(os.environ), contain_process_tree=True,
            progress_channel=channel,
        )
    assert isinstance(raised.value, expected)
    assert events == ["stop", "close", "finish"]


@pytest.mark.fake_run
def test_native_structured_output_does_not_fall_back_to_text(tmp_path):
    from test_agent_runtime_claude_native_tools import _environment, _run, _init, _result

    def events(call):
        yield _init(())
        yield _result(structured_output=None, result='{"value":"checked"}')

    run, _ = _run(_environment(tmp_path, tools=(), mode="tool_free", workspace="none",
                              output_mode="native_structured_output"), tmp_path, events)
    assert run.attempts[0].status == "failed"
    assert run.attempts[0].failure_class == "schema"


@pytest.mark.fake_run
@pytest.mark.parametrize("boundary", ["host", "recorder"])
def test_repeated_tool_authorization_still_commits_one_observed_call(tmp_path, boundary):
    from test_agent_runtime_native_structured_output import _workflow_gateway_setup, _TEST_TIME
    from agent_runtime.execution.execution_module_invocation import run_workflow_module
    from agent_runtime.ledger import WorkflowModuleLedgerRecorder
    from agent_runtime.ledger.ledger_lineage_recording import InMemoryModuleExecutionLedger
    from agent_runtime.contracts.ledger_record_definition import ToolCallRecord
    options, binding, adapter = _workflow_gateway_setup(tmp_path)
    recorder = WorkflowModuleLedgerRecorder(binding)

    def twice(operation):
        def replay(*args, **kwargs):
            first = operation(*args, **kwargs)
            assert operation(*args, **kwargs) == first
            return first
        return replay

    if boundary == "recorder":
        recorder.authorize_tool_call = twice(recorder.authorize_tool_call)
    else:
        callback = adapter._on_execute

        def repeating_callback(request, host):
            host.authorize_operation = twice(host.authorize_operation)
            return callback(request, host)

        adapter._on_execute = repeating_callback
    run = run_workflow_module(**options, ledger=InMemoryModuleExecutionLedger(),
                              workflow_ledger=recorder, clock=lambda: _TEST_TIME)
    assert run.attempts[0].status == "completed"
    assert len(run.attempts[0].tool_calls) == 1
    trace = binding.record_store.load_trace(options["request"].workflow_execution_id)
    assert len(trace.records_of_type(ToolCallRecord)) == 1


@pytest.mark.fake_run
def test_registered_promptless_module_completes_and_replays(tmp_path):
    from test_agent_runtime_registered_module_execution import _environment, _Host, _Contents
    from test_agent_runtime_native_structured_output import _operation_free_release, _StubInlineAdapter, _TEST_TIME
    from agent_runtime import run_registered_workflow_module
    from agent_runtime.execution import AgentExecutionAdapterRegistry, InMemoryCellArtifactStore
    from agent_runtime.ledger import InMemoryRuntimeExecutionRecordStore
    from agent_runtime.registry import (
        RuntimeReleaseBundle, compile_workflow_release, compile_execution_variant_policy_release,
        ExecutionVariantPolicyReleaseCandidate, ExecutionVariantProfileBindingCandidate,
    )
    base = _environment(tmp_path)
    registry, module, profile = _operation_free_release(
        transport_kind="in_process_test", executor_adapter_id="stub_inline_executor", executor_adapter_revision="v1")
    node = replace(base.workflow_candidate.nodes[0], module_release_ref=module.release_ref,
                   module_release_sha256=module.release_sha256)
    workflow = compile_workflow_release(replace(base.workflow_candidate, nodes=(node,)))
    policy = compile_execution_variant_policy_release(ExecutionVariantPolicyReleaseCandidate(
        policy_id="review_promptless", policy_version="v1", origin_kind="workflow",
        origin_release_ref=workflow.release_ref, origin_release_sha256=workflow.release_sha256,
        bindings=(ExecutionVariantProfileBindingCandidate(node.node_id, profile.release_ref, profile.release_sha256),),
    ))
    registry.register_bundle(RuntimeReleaseBundle(workflows=(workflow,), execution_variant_policies=(policy,)))
    cell, contents = InMemoryCellArtifactStore(), _Contents()
    host = _Host(cell, workflow)
    class DeterministicAdapter(_StubInlineAdapter):
        def execute(self, request, host):
            # This callable performs no model operation and reports no model usage.
            return replace(super().execute(request, host), input_tokens=None, output_tokens=None)

    adapter = DeterministicAdapter(release_registry=registry, artifact_host=cell)
    adapters = AgentExecutionAdapterRegistry()
    adapters.register(adapter)
    options = dict(module_id=module.module_id, input_payload={"value": "input"}, idempotency_key="promptless",
        release_registry=registry, workflow=workflow, variant_policy=policy, authorize=host.authorize,
        context_client=host, operation_client=host, enforcing_gateway_id="agent_runtime_module_kernel",
        environment_id="development", adapters=adapters, artifact_host=cell,
        record_store=InMemoryRuntimeExecutionRecordStore(execution_output_integrity_check=contents.contains),
        content_store=contents, claim_token_secret=b"review-stable-claim-secret-at-least-32-bytes", clock=lambda: _TEST_TIME)
    result = run_registered_workflow_module(**options)
    assert result.attempts[0].status == "completed"
    assert result.variants[0].prompt_envelope_ref is None
    assert run_registered_workflow_module(**options) == result
    assert adapter.calls == 1


@pytest.mark.real_run
def test_concurrent_registry_publish_does_not_tear_reader_snapshot(tmp_path, postgres_release_test_schema):
    import psycopg
    from dataclasses import fields
    from test_agent_runtime_registered_module_execution import _environment
    from agent_runtime.registry import PostgresRuntimeReleaseStore, RuntimeReleaseBundle
    from agent_runtime.contracts.registry_release_definition import ReleaseSubjectKind
    url = os.environ["AGENT_RUNTIME_TEST_DATABASE_URL"]
    writer = PostgresRuntimeReleaseStore.from_dsn(url, schema=postgres_release_test_schema)
    writer.create_schema(installed_at_utc="2026-11-30T00:00:00Z")
    env = _environment(tmp_path)
    snapshot = env.registry.snapshot()
    bundle = RuntimeReleaseBundle(**{field.name: getattr(snapshot, field.name) for field in fields(RuntimeReleaseBundle)})
    published = []

    class InterleavedCursor:
        def __init__(self, cursor):
            self.cursor = cursor

        def __getattr__(self, name):
            return getattr(self.cursor, name)

        def execute(self, statement, parameters=None):
            self.cursor.execute(statement, parameters)
            if f"FROM {postgres_release_test_schema}.schema_asset_release" in statement and not published:
                # Commit through another real connection after the first release
                # SELECT but before this reader reaches Module and active pointers.
                writer.register_bundle(bundle)
                writer.set_active_release(ReleaseSubjectKind.RUNTIME_MODULE, env.module.module_id,
                                          env.module.release_ref, env.module.release_sha256)
                published.append(True)

    class InterleavedConnection:
        def __init__(self):
            self.connection = psycopg.connect(url, options="-c client_encoding=UTF8 -c timezone=UTC")

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def cursor(self):
            return InterleavedCursor(self.connection.cursor())

    reader = PostgresRuntimeReleaseStore(InterleavedConnection, schema=postgres_release_test_schema)
    assert reader.load_release_registry().snapshot().modules == ()
    assert published == [True]
    assert writer.load_release_registry().get_module(env.module.release_ref, env.module.release_sha256) == env.module


@pytest.mark.real_run
def test_postgres_content_commit_enforces_prompt_hash_after_input_reference(postgres_test_schema):
    from test_agent_runtime_lifecycle import _bootstrap, EXECUTION_ID, START
    from agent_runtime.ledger import InMemoryRuntimeExecutionRecordStore, PostgresRuntimeExecutionRecordStore, RuntimeExecutionContent
    from agent_runtime.contracts.ledger_record_definition import LegacyRuntimeRecordBatch
    memory = InMemoryRuntimeExecutionRecordStore()
    _bootstrap(memory)
    records = list(memory.load_trace(EXECUTION_ID).records)
    good = b"frozen input and prompt"
    digest = hashlib.sha256(good).hexdigest()
    content_ref = next(record.input_ref for record in records if isinstance(record, ExecutionInputRef))
    for index, record in enumerate(records):
        if isinstance(record, ExecutionInputRef):
            records[index] = replace(record, input_sha256=digest, byte_size=len(good))
        elif isinstance(record, WorkflowModuleExecutionVariantRecord):
            records[index] = replace(record, prompt_envelope_ref=content_ref, prompt_sha256=digest)
    store = PostgresRuntimeExecutionRecordStore.from_dsn(os.environ["AGENT_RUNTIME_TEST_DATABASE_URL"], schema=postgres_test_schema)
    store.initialize_schema()
    store.commit(LegacyRuntimeRecordBatch(workflow_execution_id=EXECUTION_ID,
        transaction_id="review_hash_binding", records=tuple(records)))
    bad = b"unrelated content"
    with pytest.raises(ValueError, match="content hash differs"):
        store.commit_content(RuntimeExecutionContent(EXECUTION_ID, content_ref, hashlib.sha256(bad).hexdigest(),
                                                     "text/plain", bad, START))
    content = RuntimeExecutionContent(EXECUTION_ID, content_ref, digest, "text/plain", good, START)
    assert store.commit_content(content) == content
