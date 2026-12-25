import re
from pathlib import Path

import yaml
from ansible_task_cases import walk_tasks
from jinja2 import StrictUndefined
from jinja2.nativetypes import NativeEnvironment

REPO_ROOT = Path(__file__).resolve().parents[2]
TASKS_DIR = REPO_ROOT / "ansible" / "roles" / "podman_services" / "tasks"
MAIN_TASKS = (TASKS_DIR / "main.yml").read_text()
PREPARE_TASKS = (TASKS_DIR / "sub_tasks" / "quadlets.yml").read_text()
SECRET_TASKS = (TASKS_DIR / "sub_tasks" / "secrets" / "manage.yml").read_text()
REMOVE_TASKS = (TASKS_DIR / "sub_tasks" / "remove.yml").read_text()
DRIFT_TASKS = (TASKS_DIR / "sub_tasks" / "image_drift.yml").read_text()
EXECUTION_PREPARE_TASKS = (TASKS_DIR / "sub_tasks" / "execution.yml").read_text()
EXECUTION_TRANSITION_TASKS = (TASKS_DIR / "sub_tasks" / "switch_execution.yml").read_text()
LIFECYCLE_TASKS = (TASKS_DIR / "sub_tasks" / "service_state.yml").read_text()
STOP_SHARED_NETWORK_TASKS = (TASKS_DIR / "sub_tasks" / "stop_shared_network_services.yml").read_text()
RESTORE_SHARED_NETWORK_TASKS = (TASKS_DIR / "sub_tasks" / "restore_shared_network_services.yml").read_text()
CLEANUP_STOPPED_CONTAINER_TASKS = (TASKS_DIR / "sub_tasks" / "cleanup_stopped_rootful_container.yml").read_text()
SUB_TASK_FILES = (
    "init.yml",
    "execution.yml",
    "quadlets.yml",
    "image.yml",
    "network_changes.yml",
    "service_state.yml",
    "remove.yml",
    "image_drift.yml",
)
TASKS = (
    "\n".join((TASKS_DIR / "sub_tasks" / name).read_text() for name in SUB_TASK_FILES)
    + "\n"
    + SECRET_TASKS
    + "\n"
    + STOP_SHARED_NETWORK_TASKS
    + "\n"
    + RESTORE_SHARED_NETWORK_TASKS
    + "\n"
    + CLEANUP_STOPPED_CONTAINER_TASKS
)
NETWORK_TEMPLATE = (REPO_ROOT / "ansible/roles/podman_services/templates/network.network.j2").read_text()
CONTAINER_TEMPLATE = (REPO_ROOT / "ansible/roles/podman_services/templates/container.container.j2").read_text()
PODMAN_HANDLERS = (REPO_ROOT / "ansible/roles/podman_services/handlers/main.yml").read_text()
PODMAN_SERVICES_DEFAULTS = (REPO_ROOT / "ansible/roles/podman_services/defaults/main.yml").read_text()
ROOTLESS_NETWORK_TEMPLATE = (REPO_ROOT / "ansible/roles/podman_services/templates/rootless-network.conf.j2").read_text()
COMMON_COPIES = yaml.safe_load((REPO_ROOT / "ansible/roles/service_common/tasks/copies.yml").read_text())
COMMON_TEMPLATES = yaml.safe_load((REPO_ROOT / "ansible/roles/service_common/tasks/templates.yml").read_text())


def grouped_tasks(source):
    def walk(tasks):
        for task in tasks:
            yield task
            for branch in ["block", "rescue", "always"]:
                yield from walk(task.get(branch, []))

    return list(walk(yaml.safe_load(source)))


MAIN_TASK_LIST = grouped_tasks(MAIN_TASKS)
PREPARE_TASK_LIST = yaml.safe_load(PREPARE_TASKS)
REMOVE_TASK_LIST = yaml.safe_load(REMOVE_TASKS)
EXECUTION_PREPARE_TASK_LIST = yaml.safe_load(EXECUTION_PREPARE_TASKS)
EXECUTION_TRANSITION_TASK_LIST = yaml.safe_load(EXECUTION_TRANSITION_TASKS)
LIFECYCLE_TASK_LIST = yaml.safe_load(LIFECYCLE_TASKS)
STOP_SHARED_NETWORK_TASK_LIST = yaml.safe_load(STOP_SHARED_NETWORK_TASKS)
RESTORE_SHARED_NETWORK_TASK_LIST = yaml.safe_load(RESTORE_SHARED_NETWORK_TASKS)
CLEANUP_STOPPED_CONTAINER_TASK_LIST = yaml.safe_load(CLEANUP_STOPPED_CONTAINER_TASKS)
ALL_TASK_LIST = [task for name in SUB_TASK_FILES for task in yaml.safe_load((TASKS_DIR / "sub_tasks" / name).read_text())]
MAIN_TASK_NAMES = [task["name"] for task in MAIN_TASK_LIST]
PREPARE_TASK_NAMES = [task["name"] for task in PREPARE_TASK_LIST]
REMOVE_TASK_NAMES = [task["name"] for task in REMOVE_TASK_LIST]
ALL_TASK_NAMES = [task["name"] for task in ALL_TASK_LIST]
EXECUTION_TRANSITION_TASK_NAMES = [task["name"] for task in EXECUTION_TRANSITION_TASK_LIST]
LIFECYCLE_TASK_NAMES = [task["name"] for task in LIFECYCLE_TASK_LIST]


def test_rootless_data_transition_is_gated_without_recursive_chown():
    execution = next(task for task in MAIN_TASK_LIST if task["name"] == "Podman services | Prepare execution environment")
    common = next(task for task in MAIN_TASK_LIST if task["name"] == "Podman services | Prepare service files and directories")
    init = yaml.safe_load((TASKS_DIR / "sub_tasks/init.yml").read_text())
    ownership = next(task for task in init if task["name"] == "Init | Enforce effective operational requirements")
    prepare = next(task for task in MAIN_TASK_LIST if task["name"] == "Podman services | Write Quadlet files")

    generation = next(task for task in MAIN_TASK_LIST if task["name"] == "Podman services | Generate application secrets")
    assert (
        MAIN_TASK_NAMES.index("Podman services | Initialize service") < MAIN_TASK_LIST.index(execution) < MAIN_TASK_LIST.index(generation)
    )
    assert MAIN_TASK_LIST.index(generation) < MAIN_TASK_LIST.index(common) < MAIN_TASK_LIST.index(prepare)
    assert ownership["ansible.builtin.include_role"]["tasks_from"] == "operational_requirements"
    assert set(ownership["tags"]) <= set(ownership["ansible.builtin.include_role"]["apply"]["tags"])
    assert "podman_services_service.name" in ownership["vars"]["service_common_name"]
    assert not any(task.get("ansible.builtin.file", {}).get("recurse") for task in MAIN_TASK_LIST)
    assert "podman_services_service.container.mounts" in common["vars"]["service_common_host_defaults"]
    assert "omit if ansible_check_mode" in common["vars"]["service_common_default_owner"]
    assert "podman_services_execution.host_user" in common["vars"]["service_common_default_owner"]
    assert "omit if ansible_check_mode" in common["vars"]["service_common_default_group"]
    assert "podman_services_execution.host_user" in common["vars"]["service_common_default_group"]


def test_quadlet_logging_hides_only_resolved_environment_values():
    include = next(task for task in MAIN_TASK_LIST if task["name"] == "Podman services | Write Quadlet files")
    tasks = {task["name"]: task for task in PREPARE_TASK_LIST}
    environment = tasks["Quadlets | Write protected environment file"]
    container = tasks["Quadlets | Write container Quadlet"]

    assert "no_log" not in include
    assert "no_log" not in include["ansible.builtin.include_tasks"]["apply"]
    assert include["ansible.builtin.include_tasks"]["apply"]["diff"] is False
    assert environment["no_log"] is True
    assert environment["diff"] is False
    assert "no_log" not in tasks["Quadlets | Write network Quadlet"]
    assert "no_log" not in tasks["Quadlets | Write volume Quadlets"]
    assert "no_log" not in container
    assert container["diff"] is False
    assert "EnvironmentFile=" in CONTAINER_TEMPLATE
    assert "Environment={{" not in CONTAINER_TEMPLATE


def test_rootless_common_managed_files_inherit_the_dedicated_execution_owner():
    common = next(task for task in MAIN_TASK_LIST if task["name"] == "Podman services | Prepare service files and directories")
    copy = next(task for task in COMMON_COPIES if task["name"] == "Service common copies | Copy static files")
    template = next(
        task for task in COMMON_TEMPLATES if task["name"] == "Service common templates | Render application templates on target host"
    )

    assert "podman_services_execution.host_user" in common["vars"]["service_common_default_owner"]
    assert "podman_services_execution.host_user" in common["vars"]["service_common_default_group"]
    assert "service_common_copy_default_owner" in copy["ansible.builtin.copy"]["owner"]
    assert "service_common_copy_default_group" in copy["ansible.builtin.copy"]["group"]
    assert "service_common_template_default_owner" in template["ansible.builtin.template"]["owner"]
    assert "service_common_template_default_group" in template["ansible.builtin.template"]["group"]


def test_quadlet_directory_prerequisite_exists_before_templates():
    directory = next(task for task in PREPARE_TASK_LIST if task["name"] == "Quadlets | Ensure Quadlet directory exists")
    first_template = next(task for task in PREPARE_TASK_LIST if "ansible.builtin.template" in task)

    assert PREPARE_TASK_LIST.index(directory) < PREPARE_TASK_LIST.index(first_template)
    assert directory["ansible.builtin.file"]["path"] == "{{ podman_services_quadlet_dir }}"
    assert directory["ansible.builtin.file"]["mode"] == ("{{ '0700' if podman_services_execution.mode == 'rootless' else '0755' }}")


def test_remove_stops_container_before_network_then_removes_files():
    for service_stop, network_stop in (
        ("Remove | Stop system service without deleting data", "Remove | Stop managed system network service"),
        ("Remove | Stop user service without deleting data", "Remove | Stop managed user network service"),
    ):
        ordered = [
            service_stop,
            network_stop,
            "Remove | Check managed network before removal",
            "Remove | Remove managed network if present",
            "Remove | Remove saved generated files",
        ]
        positions = [REMOVE_TASK_NAMES.index(name) for name in ordered]
        assert positions == sorted(positions)


def test_remove_only_orchestration_is_guarded_by_normalized_action():
    tasks = grouped_tasks(MAIN_TASKS)
    remove_only_tasks = {
        "Podman services | Remove Podman service",
        "Podman services | Remove service integrations",
        "Podman services | Finish service removal",
    }

    guarded = set()
    for task in tasks:
        if task["name"] not in remove_only_tasks:
            continue
        guarded.add(task["name"])
        conditions = task.get("when", [])
        if isinstance(conditions, str):
            conditions = [conditions]
        assert "podman_services_common_action == 'remove'" in conditions

    assert guarded == remove_only_tasks


def test_external_or_unproven_network_is_not_created_or_removed():
    # External networks must never be created, and absent ownership evidence
    # must never authorize a network stop/removal. Additional inspections are OK.
    prepare = next(
        task
        for task in walk_tasks(yaml.safe_load(PREPARE_TASKS))
        if task.get("ansible.builtin.template", {}).get("src") == "network.network.j2"
    )
    network_operations = [
        task
        for task in walk_tasks(yaml.safe_load(REMOVE_TASKS))
        if task.get("ansible.builtin.systemd_service", {}).get("name") == "{{ podman_services_remove_network.name }}-network.service"
        or task.get("ansible.builtin.command", {}).get("argv", [])[:2] == ["podman", "network"]
    ]
    assert "not podman_services_service.network.external | bool" in prepare["when"]
    assert network_operations, "The network ownership checks must cover actual lifecycle operations"
    for task in network_operations:
        assert "podman_services_remove_network.managed | default(false) | bool" in task["when"]


def test_managed_network_quadlet_is_rendered_before_container_quadlet():
    assert PREPARE_TASK_NAMES.index("Quadlets | Write network Quadlet") < PREPARE_TASK_NAMES.index("Quadlets | Write container Quadlet")


def test_network_validation_occurs_before_template_rendering():
    assert ALL_TASK_NAMES.index("Init | Build Podman service settings") < ALL_TASK_NAMES.index("Quadlets | Write network Quadlet")


def test_managed_network_remove_failure_is_not_suppressed():
    task = next(task for task in yaml.safe_load(REMOVE_TASKS) if task["name"] == "Remove | Remove managed network if present")

    assert "failed_when" not in task
    assert "not ansible_check_mode" in task["when"]


def test_secret_skip_existing_semantics_are_explicit():
    assert "skip_existing:" in TASKS
    assert "podman_secret_policy(podman_services_state)" in TASKS


def test_podman_consumes_canonical_dispatch_context_without_owning_lookup():
    assert "podman_services_common_context" in (TASKS_DIR / "sub_tasks" / "init.yml").read_text()
    assert "podman_services_common_values" in (TASKS_DIR / "sub_tasks" / "init.yml").read_text()
    assert "tasks_from: infisical" not in MAIN_TASKS
    assert "infisical.vault.read_secrets" not in TASKS
    assert 'name: "{{ podman_services_secret.name }}"' in TASKS
    assert 'data: "{{ podman_services_effective_secret_values[podman_services_secret.var] }}"' in TASKS
    assert "podman_secret_policy(podman_services_state)).force" in TASKS
    assert "podman_secret_policy(podman_services_state)).skip_existing" in TASKS
    assert "not ansible_check_mode" in TASKS


def test_absent_container_unit_is_checked_before_stop():
    assert REMOVE_TASK_NAMES.index("Remove | Check system service before removal") < REMOVE_TASK_NAMES.index(
        "Remove | Stop system service without deleting data"
    )
    assert REMOVE_TASK_NAMES.index("Remove | Check user service before removal") < REMOVE_TASK_NAMES.index(
        "Remove | Stop user service without deleting data"
    )
    assert "--property=LoadState" in TASKS
    assert "stdout | trim != 'not-found'" in TASKS


def test_absent_container_unit_is_checked_before_recreate_preparation_stop():
    tasks = grouped_tasks(MAIN_TASKS)
    stop_dependents = next(task for task in tasks if task["name"] == "Podman services | Stop shared-network services before recreate")
    load_state = next(task for task in tasks if task["name"] == "Podman services | Check service before recreate")
    stop = next(task for task in tasks if task["name"] == "Podman services | Stop service before recreate")
    cleanup = next(task for task in tasks if task["name"] == "Podman services | Remove stopped container before recreate")

    assert tasks.index(stop_dependents) < tasks.index(load_state) < tasks.index(stop) < tasks.index(cleanup)
    assert load_state["ansible.builtin.command"]["argv"] == [
        "systemctl",
        "show",
        "{{ podman_services_unit_name }}",
        "--property=LoadState",
        "--value",
    ]
    assert load_state["changed_when"] is False
    assert load_state["failed_when"] is False
    assert "podman_services_recreate_unit_load_state.stdout | trim != 'not-found'" in stop["when"]
    assert cleanup["vars"]["podman_services_cleanup_unit_name"] == "{{ podman_services_unit_name }}"
    assert cleanup["vars"]["podman_services_cleanup_container_name"] == "{{ podman_services_service.unit_name }}"


def test_namespace_provider_recreate_cleans_dependents_then_provider_before_clean_start_and_restore():
    main = grouped_tasks(MAIN_TASKS)
    lifecycle = yaml.safe_load(LIFECYCLE_TASKS)
    stop_dependents_include = next(
        task for task in main if task["name"] == "Podman services | Stop shared-network services before recreate"
    )
    provider_stop = next(task for task in main if task["name"] == "Podman services | Stop service before recreate")
    provider_cleanup = next(task for task in main if task["name"] == "Podman services | Remove stopped container before recreate")
    provider_start = next(task for task in lifecycle if task["name"] == "Service | Start system service for recreate")
    provider_verify = next(task for task in lifecycle if task["name"] == "Service | Verify system service is active")
    restore_include = next(task for task in lifecycle if task["name"] == "Service | Restore previously running shared-network services")

    assert main.index(stop_dependents_include) < main.index(provider_stop) < main.index(provider_cleanup)
    assert lifecycle.index(provider_start) < lifecycle.index(provider_verify) < lifecycle.index(restore_include)
    assert provider_start["ansible.builtin.systemd_service"]["state"] == "started"
    assert stop_dependents_include["ansible.builtin.include_tasks"]["file"] == "sub_tasks/stop_shared_network_services.yml"
    assert "podman_services_namespace_dependents | length > 0" in stop_dependents_include["when"]
    assert "not (podman_services_namespace_dependents_quiesced | bool)" in stop_dependents_include["when"]


def test_shared_network_cleanup_stops_and_removes_loaded_consumers_but_restores_only_running_ones():
    record = next(task for task in STOP_SHARED_NETWORK_TASK_LIST if task["name"] == "Shared network | Record dependent service states")
    select = next(task for task in STOP_SHARED_NETWORK_TASK_LIST if task["name"] == "Shared network | Select previously running services")
    select_loaded = next(task for task in STOP_SHARED_NETWORK_TASK_LIST if task["name"] == "Shared network | Select deployed services")
    stop = next(task for task in STOP_SHARED_NETWORK_TASK_LIST if task["name"] == "Shared network | Stop dependent services")
    cleanup = next(task for task in STOP_SHARED_NETWORK_TASK_LIST if task["name"] == "Shared network | Remove stopped dependent containers")
    verify_inactive = next(
        task for task in CLEANUP_STOPPED_CONTAINER_TASK_LIST if task["name"] == "Container cleanup | Verify service is stopped"
    )
    remove_container = next(
        task for task in CLEANUP_STOPPED_CONTAINER_TASK_LIST if task["name"] == "Container cleanup | Remove stopped container"
    )
    restore = next(
        task for task in RESTORE_SHARED_NETWORK_TASK_LIST if task["name"] == "Shared network | Restore previously running services"
    )
    verify = next(task for task in RESTORE_SHARED_NETWORK_TASK_LIST if task["name"] == "Shared network | Verify restored services")

    assert record["ansible.builtin.command"]["argv"] == [
        "systemctl",
        "is-active",
        "{{ podman_services_namespace_dependent.unit_name }}",
    ]
    assert record["failed_when"] == "podman_services_namespace_dependent_states.rc not in [0, 3, 4]"
    assert "selectattr('rc', 'equalto', 0)" in select["ansible.builtin.set_fact"]["podman_services_active_namespace_dependents"]
    assert "rejectattr('rc', 'equalto', 4)" in select_loaded["ansible.builtin.set_fact"]["podman_services_loaded_namespace_dependents"]
    assert stop["loop"] == "{{ podman_services_loaded_namespace_dependents | reverse | list }}"
    assert STOP_SHARED_NETWORK_TASK_LIST.index(stop) < STOP_SHARED_NETWORK_TASK_LIST.index(cleanup)
    assert cleanup["loop"] == "{{ podman_services_loaded_namespace_dependents | reverse | list }}"
    assert cleanup["vars"]["podman_services_cleanup_unit_name"] == "{{ podman_services_cleanup_dependent.unit_name }}"
    assert cleanup["vars"]["podman_services_cleanup_container_name"] == "{{ podman_services_cleanup_dependent.container_name }}"
    assert CLEANUP_STOPPED_CONTAINER_TASK_LIST.index(verify_inactive) < CLEANUP_STOPPED_CONTAINER_TASK_LIST.index(remove_container)
    assert verify_inactive["ansible.builtin.command"]["argv"] == [
        "systemctl",
        "is-active",
        "{{ podman_services_cleanup_unit_name }}",
    ]
    assert verify_inactive["failed_when"] == "podman_services_cleanup_unit_state.rc not in [3, 4]"
    assert remove_container["ansible.builtin.command"]["argv"] == [
        "podman",
        "rm",
        "--force",
        "--ignore",
        "{{ podman_services_cleanup_container_name }}",
    ]
    assert restore["loop"] == "{{ podman_services_active_namespace_dependents }}"
    assert verify["loop"] == "{{ podman_services_active_namespace_dependents }}"
    shared_network_lifecycle = STOP_SHARED_NETWORK_TASKS + RESTORE_SHARED_NETWORK_TASKS + CLEANUP_STOPPED_CONTAINER_TASKS
    assert "ignore_errors" not in shared_network_lifecycle
    assert "--depend" not in shared_network_lifecycle
    assert "sleep" not in shared_network_lifecycle.lower()
    for service_name in ("gluetun", "jdownloader2", "mullvad-browser"):
        assert service_name not in shared_network_lifecycle.lower()


def test_update_stops_dependents_only_when_provider_replacement_is_required():
    lifecycle = yaml.safe_load(LIFECYCLE_TASKS)
    stop_dependents = next(task for task in lifecycle if task["name"] == "Service | Stop shared-network services before update")
    stop = next(task for task in lifecycle if task["name"] == "Service | Stop system service before update replacement")
    cleanup = next(task for task in lifecycle if task["name"] == "Service | Remove stopped container before update replacement")
    start = next(task for task in lifecycle if task["name"] == "Service | Start system service after update replacement")

    assert lifecycle.index(stop_dependents) < lifecycle.index(stop) < lifecycle.index(cleanup) < lifecycle.index(start)
    assert "podman_services_state == 'update'" in stop_dependents["when"]
    assert "podman_services_requires_restart | bool" in stop_dependents["when"]
    assert "podman_services_namespace_dependents | length > 0" in stop_dependents["when"]
    for task in (stop, cleanup, start):
        assert "podman_services_state == 'update'" in task["when"]
        assert "podman_services_requires_restart | bool" in task["when"]
    assert start["ansible.builtin.systemd_service"]["state"] == "started"


def test_execution_change_stops_dependents_before_switch():
    lifecycle = yaml.safe_load(LIFECYCLE_TASKS)
    stop_dependents = next(task for task in lifecycle if task["name"] == "Service | Stop shared-network services before execution change")
    switch = next(task for task in lifecycle if task["name"] == "Service | Switch execution settings when needed")

    assert lifecycle.index(stop_dependents) < lifecycle.index(switch)
    assert "podman_services_execution_transition | bool" in stop_dependents["when"]
    assert "podman_services_namespace_dependents | length > 0" in stop_dependents["when"]
    transition_stop = next(
        task for task in EXECUTION_TRANSITION_TASK_LIST if task["name"] == "Execution switch | Stop previous system service"
    )
    transition_cleanup = next(
        task for task in EXECUTION_TRANSITION_TASK_LIST if task["name"] == "Execution switch | Remove stopped previous rootful container"
    )
    transition_start = next(
        task for task in EXECUTION_TRANSITION_TASK_LIST if task["name"] == "Execution switch | Start service with new execution settings"
    )
    assert (
        EXECUTION_TRANSITION_TASK_LIST.index(transition_stop)
        < EXECUTION_TRANSITION_TASK_LIST.index(transition_cleanup)
        < EXECUTION_TRANSITION_TASK_LIST.index(transition_start)
    )
    assert transition_cleanup["vars"]["podman_services_cleanup_container_name"] == "{{ podman_services_service.unit_name }}"


def test_split_tasks_notify_the_existing_daemon_reload_handler():
    handler_name = "Podman services | daemon reload"
    assert f"listen: {handler_name}" in PODMAN_HANDLERS
    # Check the writes/deletions themselves, not a fixed number of tasks: retiring
    # a protected environment file also requires a daemon reload.
    mutations = [
        task
        for task in grouped_tasks(PREPARE_TASKS)
        if "ansible.builtin.template" in task or task.get("ansible.builtin.file", {}).get("state") == "absent"
    ]
    mutations += [task for task in REMOVE_TASK_LIST if task.get("loop_control", {}).get("loop_var") == "podman_services_generated_path"]
    assert mutations
    assert all(task.get("notify") == handler_name for task in mutations)
    assert "notify: Prep | daemon reload" not in TASKS
    assert "notify: Remove | daemon reload" not in TASKS


def test_podman_secret_loop_uses_a_role_prefixed_variable_without_item_references():
    tasks = yaml.safe_load(SECRET_TASKS)
    task = next(task for task in tasks if task["name"] == "Secrets | Create or update Podman secrets")

    assert task["loop_control"]["loop_var"] == "podman_services_secret"
    assert re.search(r"(?<![A-Za-z0-9_])item(?![A-Za-z0-9_])", str(task)) is None
    assert task["become"] is True
    assert task["become_user"] == "{{ podman_services_execution.host_user | default('root') }}"
    assert task["environment"] == "{{ podman_services_runtime_environment }}"
    assert task["no_log"] is True
    assert task["diff"] is False


def test_podman_generated_path_loop_uses_a_role_prefixed_variable_without_item_references():
    tasks = yaml.safe_load(REMOVE_TASKS)
    task = next(task for task in tasks if task["name"] == "Remove | Remove saved generated files")

    assert task["loop_control"]["loop_var"] == "podman_services_generated_path"
    assert re.search(r"(?<![A-Za-z0-9_])item(?![A-Za-z0-9_])", str(task)) is None


def test_podman_render_tasks_publish_the_normalized_service_to_templates():
    tasks = yaml.safe_load(PREPARE_TASKS)
    template_sources = {"network.network.j2", "env.env.j2", "container.container.j2"}
    render_tasks = [
        task
        for task in tasks
        if isinstance(task.get("ansible.builtin.template"), dict) and task["ansible.builtin.template"].get("src") in template_sources
    ]

    assert {task["ansible.builtin.template"]["src"] for task in render_tasks} == template_sources
    for task in render_tasks:
        assert task["vars"]["podman_service"] == "{{ podman_services_service }}"


def test_podman_common_resolution_precedes_shared_and_runtime_rendering():
    native_secret = MAIN_TASK_NAMES.index("Podman services | Manage Podman secrets")
    shared = MAIN_TASK_NAMES.index("Podman services | Prepare service files and directories")
    prepare = MAIN_TASK_NAMES.index("Podman services | Write Quadlet files")

    assert (
        ALL_TASK_NAMES.index("Init | Store shared service context")
        < ALL_TASK_NAMES.index("Quadlets | Write protected environment file")
        < ALL_TASK_NAMES.index("Quadlets | Write container Quadlet")
    )
    configure = MAIN_TASK_NAMES.index("Podman services | Configure application")
    stop = MAIN_TASK_NAMES.index("Podman services | Stop service before recreate")
    assert shared < configure < stop < native_secret < prepare
    native_secret_task = MAIN_TASK_LIST[native_secret]
    assert "not ansible_check_mode" in native_secret_task["when"]


def test_podman_dynamic_includes_propagate_required_tags():
    required_tags = {
        "sub_tasks/init.yml": {"deploy", "update", "remove", "recreate", "drift", "bootstrap"},
        "sub_tasks/quadlets.yml": {"deploy", "update", "remove", "recreate", "drift", "bootstrap"},
        "sub_tasks/image.yml": {"deploy", "update", "recreate", "bootstrap"},
        "sub_tasks/network_changes.yml": {"update", "recreate"},
        "sub_tasks/service_state.yml": {"deploy", "update", "remove", "recreate", "bootstrap"},
        "sub_tasks/remove.yml": {"remove"},
        "sub_tasks/image_drift.yml": {"drift"},
    }
    checked = set()

    for task in grouped_tasks(MAIN_TASKS):
        include = task.get("ansible.builtin.include_tasks")
        if not isinstance(include, dict) or include.get("file") not in required_tags:
            continue
        include_file = include["file"]
        required = required_tags[include_file]
        assert required.issubset(set(task.get("tags", [])))
        assert required.issubset(set(include.get("apply", {}).get("tags", [])))
        checked.add(include_file)

    assert checked == set(required_tags)


def test_remove_handler_flush_is_gated_by_a_conditional_dynamic_include():
    main_tasks = grouped_tasks(MAIN_TASKS)
    include = next(task for task in main_tasks if task["name"] == "Podman services | Finish service removal")
    flush_tasks = yaml.safe_load((TASKS_DIR / "sub_tasks" / "finish_remove.yml").read_text())

    assert include["when"] == "podman_services_common_action == 'remove'"
    assert include["ansible.builtin.include_tasks"] == {
        "file": "sub_tasks/finish_remove.yml",
        "apply": {"tags": ["remove"]},
    }
    assert include["tags"] == ["remove"]
    assert "ansible.builtin.meta" not in include
    assert flush_tasks == [
        {
            "name": "Removal | Apply pending systemd reloads",
            "ansible.builtin.meta": "flush_handlers",
            "tags": ["remove"],
        }
    ]
    assert "when" not in flush_tasks[0]


def test_external_network_preflight_uses_exact_read_only_podman_argv():
    tasks = grouped_tasks(MAIN_TASKS)
    check = next(task for task in tasks if task["name"] == "Podman services | Check configured external network")
    require = next(task for task in tasks if task["name"] == "Podman services | Verify configured external network exists")

    assert check["ansible.builtin.command"] == {"argv": ["podman", "network", "exists", "{{ podman_services_service.network.name }}"]}
    assert "ansible.builtin.shell" not in check
    assert check["changed_when"] is False
    assert check["failed_when"] is False
    assert check["register"] == "podman_services_external_network_check"
    assert require["ansible.builtin.assert"]["that"] == ["podman_services_external_network_check.rc == 0"]
    assert "Podman network store" in require["ansible.builtin.assert"]["fail_msg"]


def test_external_network_preflight_is_live_only_and_excludes_remove_and_managed_networks():
    tasks = grouped_tasks(MAIN_TASKS)
    preflight = [
        task
        for task in tasks
        if task["name"]
        in {
            "Podman services | Check configured external network",
            "Podman services | Verify configured external network exists",
        }
    ]

    assert len(preflight) == 2
    for task in preflight:
        assert "not ansible_check_mode" in task["when"]
        assert "podman_services_common_action in ['deploy', 'update', 'recreate', 'bootstrap']" in task["when"]
        assert "podman_services_service.network is mapping" in task["when"]
        assert "podman_services_service.network.external | bool" in task["when"]
        assert "remove" not in task["tags"]
        assert "drift" not in task["tags"]


def test_external_network_failure_is_fatal_before_any_mutating_service_work():
    tasks = grouped_tasks(MAIN_TASKS)
    names = [task["name"] for task in tasks]
    require = names.index("Podman services | Verify configured external network exists")
    later_mutating_boundaries = [
        "Podman services | Check service before recreate",
        "Podman services | Generate application secrets",
        "Podman services | Manage Podman secrets",
        "Podman services | Prepare service files and directories",
        "Podman services | Write Quadlet files",
        "Podman services | Manage service state",
    ]

    assert names.index("Podman services | Initialize service") < require
    assert all(require < names.index(name) for name in later_mutating_boundaries)


def test_normalized_unit_name_drives_generated_files_container_name_and_lifecycle_unit():
    init_tasks = yaml.safe_load((TASKS_DIR / "sub_tasks" / "init.yml").read_text())
    prepare_tasks = yaml.safe_load(PREPARE_TASKS)
    lifecycle_tasks = yaml.safe_load((TASKS_DIR / "sub_tasks" / "service_state.yml").read_text())
    derive = next(task for task in init_tasks if task["name"] == "Init | Set systemd service name")
    env_render = next(task for task in prepare_tasks if task["name"] == "Quadlets | Write protected environment file")
    container_render = next(task for task in prepare_tasks if task["name"] == "Quadlets | Write container Quadlet")

    assert derive["ansible.builtin.set_fact"]["podman_services_unit_name"] == ("{{ podman_services_service.unit_name ~ '.service' }}")
    assert env_render["ansible.builtin.template"]["dest"].endswith("/{{ podman_services_service.unit_name }}.env")
    assert container_render["ansible.builtin.template"]["dest"].endswith("/{{ podman_services_service.unit_name }}.container")
    assert "ContainerName={{ podman_service.unit_name }}" in (
        (REPO_ROOT / "ansible/roles/podman_services/templates/container.container.j2").read_text()
    )
    lifecycle_units = [
        task["ansible.builtin.systemd_service"]["name"] for task in lifecycle_tasks if "ansible.builtin.systemd_service" in task
    ]
    assert lifecycle_units
    assert set(lifecycle_units) == {"{{ podman_services_unit_name }}"}


def test_rootless_account_preparation_is_separate_and_safe_in_check_mode():
    tasks = yaml.safe_load(EXECUTION_PREPARE_TASKS)
    account = next(task for task in tasks if task["name"] == "Execution | Create dedicated rootless account")
    linger = next(task for task in tasks if task["name"] == "Execution | Enable rootless account linger")
    manager = next(task for task in tasks if task["name"] == "Execution | Start rootless user systemd manager")
    verify_linger = next(
        task for task in tasks if task["name"] == "Execution | Verify the started rootless account will retain its manager at boot"
    )

    assert account["ansible.builtin.user"] == {
        "name": "{{ podman_services_execution.host_user }}",
        "uid": "{{ podman_services_execution.host_id | default(omit) }}",
        "comment": "Managed rootless Podman account for {{ podman_services_service.name }}",
        "home": "{{ podman_services_execution_home }}",
        "create_home": True,
        "shell": "{{ podman_services_nologin_shell }}",
        "password_lock": True,
        "group": "{{ podman_services_execution.host_user }}",
        "state": "present",
    }
    marker = next(task for task in tasks if task["name"] == "Execution | Save dedicated account ownership marker")
    append = next(task for task in tasks if task["name"] == "Execution | Add declared storage groups to the proven account")
    assert tasks.index(marker) < tasks.index(append)
    assert not any(task.get("ansible.builtin.include_tasks", {}).get("file") == "execution_manager_groups.yml" for task in tasks)
    for task in (account, linger, manager, verify_linger):
        assert "not ansible_check_mode" in task["when"]
    assert tasks.index(linger) < tasks.index(manager) < tasks.index(verify_linger)
    assert verify_linger["when"] == manager["when"]
    assert "podman_services_rootless_account_plan.create | bool" in account["when"]
    assert linger["ansible.builtin.command"]["argv"] == [
        "loginctl",
        "enable-linger",
        "{{ podman_services_execution.host_user }}",
    ]
    assert manager["ansible.builtin.systemd_service"]["name"] == "user@{{ podman_services_execution_uid }}.service"

    linger_failed_when = NativeEnvironment(undefined=StrictUndefined).from_string("{{ " + verify_linger["failed_when"] + " }}")
    for result in ({"rc": 0, "stdout": "yes\n"}, {"rc": 0, "stdout": "  yes  \r\n"}):
        assert linger_failed_when.render(podman_services_linger_verification=result) is False
    for result in ({"rc": 0, "stdout": "no\n"}, {"rc": 1, "stdout": "yes\n"}):
        assert linger_failed_when.render(podman_services_linger_verification=result) is True


def test_rootless_pasta_configuration_is_account_scoped_and_precedes_account_mutation():
    tasks = yaml.safe_load(EXECUTION_PREPARE_TASKS)
    names = [task["name"] for task in tasks]
    validate = next(task for task in tasks if task["name"] == "Execution | Validate managed rootless pasta configuration")
    routes = next(task for task in tasks if task["name"] == "Execution | Read host IPv4 routes for pasta conflict detection")
    reject = next(task for task in tasks if task["name"] == "Execution | Reject conflicting host IPv4 routes")
    account = next(task for task in tasks if task["name"] == "Execution | Create dedicated rootless account")
    directories = next(task for task in tasks if task["name"] == "Execution | Ensure rootless Podman directories exist")
    manage = next(task for task in tasks if task["name"] == "Execution | Manage rootless pasta network drop-in")

    assert "podman_rootless_pasta_config" in validate["ansible.builtin.set_fact"]["podman_services_rootless_pasta_config"]
    assert routes["ansible.builtin.command"]["argv"] == ["ip", "-j", "-4", "route", "show", "table", "all"]
    assert routes["changed_when"] is False
    assert reject["ansible.builtin.assert"]["that"] == ["podman_services_rootless_host_route_overlaps | length == 0"]
    assert names.index(validate["name"]) < names.index(routes["name"]) < names.index(reject["name"]) < names.index(account["name"])
    assert names.index(directories["name"]) < names.index(manage["name"])

    assert manage["ansible.builtin.template"] == {
        "src": "rootless-network.conf.j2",
        "dest": "{{ podman_services_rootless_network_conf_path }}",
        "owner": "{{ podman_services_execution.host_user }}",
        "group": "{{ podman_services_execution.host_user }}",
        "mode": "0600",
    }
    assert "podman_services_execution.mode == 'rootless'" in manage["when"]
    assert "not ansible_check_mode" in manage["when"]
    assert "podman_services_common_action in ['deploy', 'update', 'recreate', 'bootstrap']" in manage["when"]
    assert "/.config/containers/containers.conf.d/20-podman-services-network.conf" in EXECUTION_PREPARE_TASKS
    assert "/.config/containers/containers.conf'" not in EXECUTION_PREPARE_TASKS


def test_rootless_pasta_defaults_and_template_do_not_change_mtu_or_port_forwarding():
    assert "podman_services_rootless_pasta_subnet: 10.0.2.0/24" in PODMAN_SERVICES_DEFAULTS
    assert "podman_services_rootless_pasta_gateway: 10.0.2.2" in PODMAN_SERVICES_DEFAULTS
    assert "podman_services_rootless_pasta_dns_forward: 10.0.2.3" in PODMAN_SERVICES_DEFAULTS
    assert "[network]" in ROOTLESS_NETWORK_TEMPLATE
    assert "pasta_options" in ROOTLESS_NETWORK_TEMPLATE
    assert "mtu" not in ROOTLESS_NETWORK_TEMPLATE.lower()
    assert '"-t"' not in ROOTLESS_NETWORK_TEMPLATE
    assert '"-u"' not in ROOTLESS_NETWORK_TEMPLATE
    assert '"-T"' not in ROOTLESS_NETWORK_TEMPLATE
    assert '"-U"' not in ROOTLESS_NETWORK_TEMPLATE


def test_rootless_pasta_dropin_is_preserved_on_remove_and_prepared_before_transitions():
    manage = next(task for task in EXECUTION_PREPARE_TASK_LIST if task["name"] == "Execution | Manage rootless pasta network drop-in")

    assert "remove" not in manage["tags"]
    assert "drift" not in manage["tags"]
    assert "20-podman-services-network.conf" not in REMOVE_TASKS
    assert "containers.conf.d" not in REMOVE_TASKS
    assert MAIN_TASK_NAMES.index("Podman services | Prepare execution environment") < MAIN_TASK_NAMES.index(
        "Podman services | Manage service state"
    )


def test_rootless_pasta_check_mode_reports_the_exact_dropin_without_mutation():
    tasks = yaml.safe_load(EXECUTION_PREPARE_TASKS)
    report = next(task for task in tasks if task["name"] == "Execution | Report planned rootless pasta configuration")
    manage = next(task for task in tasks if task["name"] == "Execution | Manage rootless pasta network drop-in")

    assert "ansible_check_mode" in report["when"]
    assert report["changed_when"] is True
    assert "podman_services_rootless_network_conf_path" in report["ansible.builtin.debug"]["msg"]
    assert "not ansible_check_mode" in manage["when"]


def test_rootless_runtime_context_is_task_owned_and_reset_per_service():
    init = (TASKS_DIR / "sub_tasks" / "init.yml").read_text()

    assert "podman_services_execution: {}" in init
    assert "podman_services_runtime_environment: {}" in init
    assert "HOME:" in EXECUTION_PREPARE_TASKS
    assert "XDG_RUNTIME_DIR:" in EXECUTION_PREPARE_TASKS
    assert "DBUS_SESSION_BUS_ADDRESS:" in EXECUTION_PREPARE_TASKS
    assert "ansible_facts.getent_passwd" in EXECUTION_PREPARE_TASKS
    assert "{{ getent_passwd" not in EXECUTION_PREPARE_TASKS
    container_template = (REPO_ROOT / "ansible/roles/podman_services/templates/container.container.j2").read_text()
    assert "XDG_RUNTIME_DIR" not in container_template
    assert "DBUS_SESSION_BUS_ADDRESS" not in container_template


def test_rootless_quadlet_paths_and_ownership_are_execution_selected():
    prepare = yaml.safe_load(PREPARE_TASKS)
    directory = next(task for task in prepare if task["name"] == "Quadlets | Ensure Quadlet directory exists")
    renders = [task for task in prepare if "ansible.builtin.template" in task]

    assert directory["ansible.builtin.file"]["path"] == "{{ podman_services_quadlet_dir }}"
    assert "0700" in directory["ansible.builtin.file"]["mode"]
    for task in renders:
        template = task["ansible.builtin.template"]
        assert template["owner"] == "{{ podman_services_execution_owner }}"
        assert template["group"] == "{{ podman_services_execution_group }}"
        assert "not (ansible_check_mode and podman_services_execution.mode == 'rootless')" in task["when"]


def test_rootless_operations_use_selected_account_and_user_manager():
    lifecycle = yaml.safe_load(LIFECYCLE_TASKS)
    user_tasks = [task for task in lifecycle if "user service" in task["name"] or "user systemd" in task["name"]]

    assert user_tasks
    for task in user_tasks:
        assert task["become_user"] == "{{ podman_services_execution.host_user }}"
        assert task["environment"] == "{{ podman_services_runtime_environment }}"
    assert any(task.get("ansible.builtin.systemd_service", {}).get("scope") == "user" for task in user_tasks)
    assert "become_user: \"{{ podman_services_execution.host_user | default('root') }}\"" in (
        (TASKS_DIR / "sub_tasks" / "image.yml").read_text()
    )


def test_transition_validates_target_before_stopping_previous_and_cleans_only_after_success():
    assert MAIN_TASK_NAMES.index("Podman services | Prepare execution environment") < MAIN_TASK_NAMES.index(
        "Podman services | Check service before recreate"
    )
    assert LIFECYCLE_TASK_NAMES.index("Service | Validate user Quadlets with Podman generator") < LIFECYCLE_TASK_NAMES.index(
        "Service | Switch execution settings when needed"
    )
    assert (
        EXECUTION_TRANSITION_TASK_NAMES.index("Execution switch | Start service with new execution settings")
        < EXECUTION_TRANSITION_TASK_NAMES.index("Execution switch | Verify old files are Ansible-managed before deletion")
        < EXECUTION_TRANSITION_TASK_NAMES.index("Execution switch | Remove old Ansible-managed generated files")
    )
    transition = next(
        task for task in EXECUTION_TRANSITION_TASK_LIST if task["name"] == "Execution switch | Start service with new execution settings"
    )
    guard = next(task for task in PREPARE_TASK_LIST if task["name"] == "Quadlets | Guard the replacement before publishing its definition")
    assert (
        PREPARE_TASK_NAMES.index("Quadlets | Record transition ownership before guarding the replacement")
        < PREPARE_TASK_LIST.index(guard)
        < PREPARE_TASK_NAMES.index("Quadlets | Write container Quadlet")
    )
    assert "podman_services_execution_transition or podman_services_pending_reverted" in guard["when"]
    assert EXECUTION_TRANSITION_TASK_NAMES.index("Execution switch | Block automatic revival of the previous writer") < (
        EXECUTION_TRANSITION_TASK_NAMES.index("Execution switch | Stop previous system service")
    )
    assert EXECUTION_TRANSITION_TASK_NAMES.index("Execution switch | Prove the previous writer is absent") < (
        EXECUTION_TRANSITION_TASK_NAMES.index(transition["name"])
    )
    start_names = [task["name"] for task in transition["block"]]
    assert start_names.index("Execution switch | Refresh groups with both writers still guarded") < start_names.index(
        "Execution switch | Release the replacement after verifying previous absence"
    )
    refresh = next(task for task in LIFECYCLE_TASK_LIST if task["name"] == "Service | Refresh groups for an unchanged execution account")
    assert "not (podman_services_execution_transition | bool)" in refresh["when"]
    rescue_names = [task["name"] for task in transition["rescue"]]
    assert rescue_names.index("Execution switch | Prove the failed replacement is absent before rollback") < rescue_names.index(
        "Execution switch | Release the previous writer for rollback"
    )
    report = rescue_names.index("Execution switch | Report failed switch after rollback")
    assert rescue_names.index("Execution switch | Restore previous system service") < report
    assert rescue_names.index("Execution switch | Restore previous user service") < report


def test_transition_targets_exact_unit_and_does_not_prune_podman_state():
    assert "{{ podman_services_unit_name }}" in EXECUTION_TRANSITION_TASKS
    assert "podman network rm" not in EXECUTION_TRANSITION_TASKS
    assert 'argv: [podman, network, rm, "{{ podman_services_previous_network.name }}"]' in EXECUTION_TRANSITION_TASKS
    assert "podman_services_service.network.name" not in EXECUTION_TRANSITION_TASKS
    assert "prune" not in EXECUTION_TRANSITION_TASKS
    assert "--depend" not in EXECUTION_TRANSITION_TASKS + CLEANUP_STOPPED_CONTAINER_TASKS


def test_rootful_lifecycle_remains_system_scoped_and_rootless_lifecycle_is_user_scoped():
    lifecycle = yaml.safe_load(LIFECYCLE_TASKS)
    rootful = next(task for task in lifecycle if task["name"] == "Service | Start system service")
    rootless = next(task for task in lifecycle if task["name"] == "Service | Start user service")

    assert "scope" not in rootful["ansible.builtin.systemd_service"]
    assert "podman_services_execution.mode == 'rootful'" in rootful["when"]
    assert rootless["ansible.builtin.systemd_service"]["scope"] == "user"
    assert "podman_services_execution.mode == 'rootless'" in rootless["when"]


def test_rootful_and_rootless_generated_file_removal_requires_managed_marker():
    read = next(task for task in REMOVE_TASK_LIST if task["name"] == "Remove | Read existing managed generated files")
    marker = next(task for task in REMOVE_TASK_LIST if task["name"] == "Remove | Verify files are Ansible-managed before deletion")
    delete = next(task for task in REMOVE_TASK_LIST if task["name"] == "Remove | Remove saved generated files")

    for task in (read, marker):
        assert "podman_services_active_execution.mode in ['rootful', 'rootless']" in task["when"]
        assert task["no_log"] is True
        assert task["diff"] is False
    assert "Generated by Ansible" in str(marker["ansible.builtin.assert"]["that"])
    assert delete["loop"] == "{{ podman_services_remove_generated_paths }}"


def test_rootless_account_is_inspected_before_any_account_mutation_and_uses_a_dedicated_group():
    tasks = yaml.safe_load(EXECUTION_PREPARE_TASKS)
    names = [task["name"] for task in tasks]

    decision = names.index("Execution | Decide how to manage rootless account")
    group = names.index("Execution | Create dedicated rootless primary group")
    account = names.index("Execution | Create dedicated rootless account")
    assert names.index("Execution | Check selected rootless account") < decision < group < account
    assert names.index("Execution | Check selected rootless home") < decision
    assert names.index("Execution | Check selected account marker") < decision
    assert "podman_rootless_account_contract" in str(tasks[decision])
    assert tasks[group]["ansible.builtin.group"]["name"] == "{{ podman_services_execution.host_user }}"
    assert tasks[account]["ansible.builtin.user"]["group"] == "{{ podman_services_execution.host_user }}"
    assert "groups" not in tasks[account]["ansible.builtin.user"]


def test_remove_and_drift_select_persisted_active_owner_without_creating_rootless_state():
    prepare = yaml.safe_load(EXECUTION_PREPARE_TASKS)
    select = next(task for task in prepare if task["name"] == "Execution | Select execution settings for this action")
    account = next(task for task in prepare if task["name"] == "Execution | Create dedicated rootless account")
    linger = next(task for task in prepare if task["name"] == "Execution | Enable rootless account linger")
    directory = next(task for task in yaml.safe_load(PREPARE_TASKS) if task["name"] == "Quadlets | Ensure Quadlet directory exists")

    assert (
        "podman_services_common_action in ['remove', 'drift']" in select["ansible.builtin.set_fact"]["podman_services_operation_execution"]
    )
    for task in (account, linger):
        assert "podman_services_common_action in ['deploy', 'update', 'recreate', 'bootstrap']" in task["when"]
    assert "podman_services_state != 'remove'" in directory["when"]
    assert "podman_services_active_execution" in REMOVE_TASKS
    assert "podman_services_active_execution" in (TASKS_DIR / "sub_tasks" / "image_drift.yml").read_text()


def test_execution_state_tracks_exact_generated_resources_and_removal_deletes_state_last():
    lifecycle = yaml.safe_load(LIFECYCLE_TASKS)
    remove = yaml.safe_load(REMOVE_TASKS)
    resources = next(task for task in lifecycle if task["name"] == "Service | Record managed resources after successful start")
    persist = next(task for task in lifecycle if task["name"] == "Service | Save successful execution state")
    state_remove = next(task for task in remove if task["name"] == "Remove | Remove saved execution state")

    assert set(resources["ansible.builtin.set_fact"]["podman_services_execution_resource_state"]) == {
        "network",
        "volumes",
        "generated_files",
    }
    content = persist["ansible.builtin.copy"]["content"]
    assert "version: 2" in content
    assert "quadlet_dir:" in content
    assert "unit_name:" in content
    assert "resources:" in content
    assert remove.index(state_remove) == len(remove) - 1


def test_drift_initializes_a_missing_result_before_optional_active_store_inspection():
    tasks = yaml.safe_load(DRIFT_TASKS)
    names = [task["name"] for task in tasks]
    initialize = next(task for task in tasks if task["name"] == "Image drift | Initialize service inspection result")
    inspect = next(task for task in tasks if task["name"] == "Image drift | Check running container image")
    capture = next(task for task in tasks if task["name"] == "Image drift | Store running container image")
    classify = next(task for task in tasks if task["name"] == "Image drift | Compare desired and running images")

    assert names.index(initialize["name"]) < names.index(inspect["name"]) < names.index(capture["name"]) < names.index(classify["name"])
    assert initialize["ansible.builtin.set_fact"]["podman_services_drift_inspection_result"] == {"rc": 125, "stdout": ""}
    for task in (inspect, capture):
        assert "not ansible_check_mode" in task["when"]
        assert "podman_services_active_execution.mode in ['rootful', 'rootless']" in task["when"]
    assert inspect["become_user"] == "{{ podman_services_active_execution.host_user | default('root') }}"
    assert inspect["environment"] == "{{ podman_services_runtime_environment }}"
    assert capture["ansible.builtin.set_fact"]["podman_services_drift_inspection_result"] == ("{{ podman_services_drift_inspect_command }}")
    assert "podman_services_drift_inspection_result" in classify["ansible.builtin.set_fact"]["podman_services_image_reference_drift"]
    assert "podman_services_desired_execution" not in DRIFT_TASKS


def test_previous_managed_network_cleanup_is_failure_aware_and_transactional():
    tasks = yaml.safe_load(EXECUTION_TRANSITION_TASKS)
    names = [task["name"] for task in tasks]
    query_unit = next(task for task in tasks if task["name"] == "Execution switch | Check previous system network service")
    query_user_unit = next(task for task in tasks if task["name"] == "Execution switch | Check previous user network service")
    require_unit = next(task for task in tasks if task["name"] == "Execution switch | Verify previous network service check succeeded")
    stop_units = [
        task
        for task in tasks
        if task["name"]
        in {"Execution switch | Stop previous system network service", "Execution switch | Stop previous user network service"}
    ]
    query = next(task for task in tasks if task["name"] == "Execution switch | Check previous managed network")
    remove = next(task for task in tasks if task["name"] == "Execution switch | Remove unused previous managed network")
    verify = next(task for task in tasks if task["name"] == "Execution switch | Verify previous managed network was removed")
    require_absent = next(task for task in tasks if task["name"] == "Execution switch | Confirm previous managed network is gone")
    delete = next(task for task in tasks if task["name"] == "Execution switch | Remove old Ansible-managed generated files")
    persist = next(task for task in yaml.safe_load(LIFECYCLE_TASKS) if task["name"] == "Service | Save successful execution state")

    for unit_query in (query_unit, query_user_unit):
        assert unit_query["failed_when"] is False
        assert unit_query["register"] in str(require_unit["ansible.builtin.assert"]["that"])
    assert len(stop_units) == 2
    assert all("failed_when" not in task for task in stop_units)
    assert "podman_services_previous_system_network_unit.rc | default(1) == 0" in str(require_unit["ansible.builtin.assert"]["that"])
    assert "['loaded', 'not-found']" in str(require_unit["ansible.builtin.assert"]["that"])
    assert query["ansible.builtin.command"]["argv"] == [
        "podman",
        "network",
        "exists",
        "{{ podman_services_previous_network.name }}",
    ]
    assert query["failed_when"] == "podman_services_previous_network_exists.rc not in [0, 1]"
    assert "podman_services_previous_network_exists.rc == 0" in remove["when"]
    assert "failed_when" not in remove
    assert verify["failed_when"] == "podman_services_previous_network_verify.rc not in [0, 1]"
    assert require_absent["ansible.builtin.assert"]["that"] == ["podman_services_previous_network_verify.rc == 1"]
    assert names.index(require_unit["name"]) < names.index(query["name"])
    assert names.index(query["name"]) < names.index(remove["name"]) < names.index(verify["name"])
    assert names.index(verify["name"]) < names.index(require_absent["name"]) < names.index(delete["name"])
    assert "previous files and ownership state are retained" in require_unit["ansible.builtin.assert"]["fail_msg"]
    assert "previous files and ownership state are retained" in require_absent["ansible.builtin.assert"]["fail_msg"]
    lifecycle_include = next(
        task for task in yaml.safe_load(LIFECYCLE_TASKS) if task["name"] == "Service | Switch execution settings when needed"
    )
    assert "ignore_errors" not in lifecycle_include
    assert LIFECYCLE_TASK_NAMES.index(lifecycle_include["name"]) < LIFECYCLE_TASK_NAMES.index(persist["name"])


def test_execution_transitions_clean_only_previous_store_and_network_metadata():
    derive = next(
        task for task in EXECUTION_TRANSITION_TASK_LIST if task["name"] == "Execution switch | Determine resources from previous execution"
    )
    runtime_tasks = [
        next(task for task in EXECUTION_TRANSITION_TASK_LIST if task["name"] == name)
        for name in (
            "Execution switch | Check previous managed network",
            "Execution switch | Remove unused previous managed network",
            "Execution switch | Verify previous managed network was removed",
        )
    ]

    assert "podman_services_previous_execution.resources" in str(derive)
    assert "podman_services_previous_execution.version | default(0) == 2" in str(derive)
    for task in runtime_tasks:
        assert task["ansible.builtin.command"]["argv"][-1] == "{{ podman_services_previous_network.name }}"
        assert "podman_services_previous_execution.host_user" in task["become_user"]
        assert task["environment"] == "{{ podman_services_previous_runtime_environment }}"
    assert "podman_services_service.network.name" not in EXECUTION_TRANSITION_TASKS
    assert "podman_services_runtime_environment" not in str(runtime_tasks)


def test_transition_failure_reports_start_stop_and_rollback_diagnostics_without_journal_output():
    tasks = yaml.safe_load(EXECUTION_TRANSITION_TASKS)
    transition = next(task for task in tasks if task["name"] == "Execution switch | Start service with new execution settings")
    report = next(task for task in transition["rescue"] if task["name"] == "Execution switch | Report failed switch after rollback")
    message = report["ansible.builtin.fail"]["msg"]

    assert "Desired start rc=" in message
    assert "Stopping the failed destination rc=" in message
    assert "Restoring the previous service rc=" in message
    assert "stderr" in message
    assert "journal" not in message.lower()


def test_transition_generated_file_contents_are_not_logged():
    tasks = yaml.safe_load(EXECUTION_TRANSITION_TASKS)
    read = next(task for task in tasks if task["name"] == "Execution switch | Read old generated files")
    marker = next(task for task in tasks if task["name"] == "Execution switch | Verify old files are Ansible-managed before deletion")

    for task in (read, marker):
        assert task["no_log"] is True
        assert task["diff"] is False


def test_execution_preparation_is_included_with_all_service_action_tags():
    include = next(task for task in grouped_tasks(MAIN_TASKS) if task["name"] == "Podman services | Prepare execution environment")
    expected = {"deploy", "update", "remove", "recreate", "drift", "bootstrap"}

    assert set(include["tags"]) == expected
    assert set(include["ansible.builtin.include_tasks"]["apply"]["tags"]) == expected


def test_rootless_check_mode_uses_an_in_memory_render_plan_without_runtime_modules():
    check_tasks = yaml.safe_load((TASKS_DIR / "sub_tasks" / "check_quadlets.yml").read_text())
    include = next(task for task in PREPARE_TASK_LIST if task["name"] == "Quadlets | Preview rootless Quadlet changes")
    names = [task["name"] for task in check_tasks]

    assert include["ansible.builtin.include_tasks"]["file"] == "sub_tasks/check_quadlets.yml"
    assert "ansible_check_mode" in include["when"]
    assert "podman_services_execution.mode == 'rootless'" in include["when"]
    assert {
        "Check mode | Build network Quadlet preview",
        "Check mode | Build volume Quadlet previews",
        "Check mode | Build environment file preview",
        "Check mode | Build container Quadlet preview",
        "Check mode | Validate generated Quadlet previews",
        "Check mode | Report planned file change",
    }.issubset(names)
    rendered = " ".join(str(task.get("ansible.builtin.set_fact", {})) for task in check_tasks)
    for template in ("network.network.j2", "volume.volume.j2", "env.env.j2", "container.container.j2"):
        assert template in rendered
    assert not any(
        module in task
        for task in check_tasks
        for module in (
            "ansible.builtin.command",
            "ansible.builtin.systemd_service",
            "ansible.builtin.file",
            "ansible.builtin.copy",
            "ansible.builtin.template",
        )
    )


def test_execution_owner_and_previous_quadlet_derivations_are_sequential():
    prepare_names = [task["name"] for task in EXECUTION_PREPARE_TASK_LIST]
    active = next(task for task in EXECUTION_PREPARE_TASK_LIST if task["name"] == "Execution | Determine current execution settings")
    previous = next(task for task in EXECUTION_PREPARE_TASK_LIST if task["name"] == "Execution | Store current execution settings")
    transition_names = [task["name"] for task in EXECUTION_TRANSITION_TASK_LIST]
    directory = next(
        task for task in EXECUTION_TRANSITION_TASK_LIST if task["name"] == "Execution switch | Determine previous Quadlet directory"
    )
    resources = next(
        task for task in EXECUTION_TRANSITION_TASK_LIST if task["name"] == "Execution switch | Determine resources from previous execution"
    )

    assert prepare_names.index(active["name"]) < prepare_names.index(previous["name"])
    assert previous["ansible.builtin.set_fact"]["podman_services_previous_execution"] == ("{{ podman_services_active_execution }}")
    assert transition_names.index(directory["name"]) < transition_names.index(resources["name"])
    assert "podman_services_previous_quadlet_dir" in resources["ansible.builtin.set_fact"]["podman_services_stale_generated_paths"]


def test_execution_state_versions_gate_resource_aware_cleanup():
    version = next(task for task in EXECUTION_PREPARE_TASK_LIST if task["name"] == "Execution | Validate saved execution state version")
    remove = next(task for task in REMOVE_TASK_LIST if task["name"] == "Remove | Load saved resources for removal")
    facts = remove["ansible.builtin.set_fact"]

    assert "podman_services_execution_state.version is not defined" in str(version["ansible.builtin.assert"]["that"])
    assert "podman_services_execution_state.version is integer" in str(version["ansible.builtin.assert"]["that"])
    assert "podman_services_execution_state.version == 2" in str(version["ansible.builtin.assert"]["that"])
    assert "version | default(0) == 2" in facts["podman_services_remove_network"]
    assert "version | default(0) == 2" in facts["podman_services_remove_generated_paths"]
