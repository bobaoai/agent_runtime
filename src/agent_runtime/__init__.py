"""A small Windows task runtime. Public APIs load only when requested."""
from importlib import import_module

__version__ = "0.3.0.dev1"
_EXPORTS = {
    "TaskDefinition": "definitions", "register_task": "definitions", "load_task": "definitions",
    "task_from_source": "definitions", "load_selection": "definitions", "task_selection": "definitions",
    "run_task": "runtime", "inspect_test_run_record": "run_records",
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
