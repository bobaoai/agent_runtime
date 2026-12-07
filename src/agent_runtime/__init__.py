"""Agent Runtime Core (Windows): run one versioned CLI task and keep its evidence.

Public symbols are imported lazily so ``import agent_runtime`` stays standard-library
only until an API is accessed:

- Definitions & registration: ``TaskDefinition``, ``register_task``, ``load_task``,
  ``task_from_source``, ``task_selection``, ``load_selection``.
- Setup & configuration: ``setup_runtime``, ``load_runtime_config``.
- Execution: ``run_task``.
- Local inspection & tool trace: ``inspect_test_run_record``, ``list_local_runs``,
  ``extract_tool_trace``, ``provider_capabilities``. Explicit local expiry:
  ``discard_local_attempts``.
- PostgreSQL task definitions: ``PostgresTaskDefinitionStore``, ``task_definition_ddl``,
  ``open_task_store``, ``postgres_task_selection`` (named store, exact version/hash).
- PostgreSQL run archive: ``PostgresTestRunArchiveStore``, ``run_archive_ddl``,
  ``run_archive_upgrade_ddl``, ``save_test_run_archive``, ``list_test_run_archives``,
  ``read_test_run_archive``, ``cleanup_test_run_archive``.
"""
from importlib import import_module

__version__ = "0.3.0.dev8"
_EXPORTS = {
    "TaskDefinition": "definitions", "register_task": "definitions", "load_task": "definitions",
    "task_from_source": "definitions", "load_selection": "definitions", "task_selection": "definitions",
    "run_task": "runtime", "check_task": "call_inputs", "inspect_test_run_record": "run_records",
    "list_local_runs": "run_records", "extract_tool_trace": "trace",
    "discard_local_attempts": "run_records",
    "PostgresTaskDefinitionStore": "task_store", "task_definition_ddl": "task_store",
    "postgres_task_selection": "task_store", "open_task_store": "task_store",
    "provider_capabilities": "providers",
    "setup_runtime": "foundation.foundation_environment_setup", "load_runtime_config": "foundation.foundation_environment_setup",
    "PostgresTestRunArchiveStore": "archive", "save_test_run_archive": "archive", "read_test_run_archive": "archive",
    "cleanup_test_run_archive": "archive", "run_archive_ddl": "archive",
    "list_test_run_archives": "archive", "run_archive_upgrade_ddl": "archive",
}
__all__ = list(_EXPORTS)


def __getattr__(name):
    if name not in _EXPORTS:
        raise AttributeError(name)
    value = getattr(import_module("." + _EXPORTS[name], __name__), name)
    globals()[name] = value
    return value
