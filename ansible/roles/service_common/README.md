<!-- DOCSIBLE START -->

# 📃 Role overview

## service_common





| Field                | Value           |
|--------------------- |-----------------|
| Readme update        | 2026/12/27 |








### Defaults

**These are static variables with lower priority**

#### File: defaults/main.yml

| Var          | Type         | Value       |
|--------------|--------------|-------------|
| [service_common_name](defaults/main.yml#L3)   | str |  |    
| [service_common_runtime](defaults/main.yml#L4)   | str |  |    
| [service_common_action](defaults/main.yml#L5)   | str |  |    
| [service_common_service](defaults/main.yml#L6)   | dict | `{}` |    
| [service_common_execution_only](defaults/main.yml#L7)   | bool | `False` |    
| [service_common_target_hosts](defaults/main.yml#L8)   | list | `[]` |    
| [service_common_controller_host](defaults/main.yml#L9)   | str |  |    
| [service_common_default_owner](defaults/main.yml#L10)   | str | `1000` |    
| [service_common_default_group](defaults/main.yml#L11)   | str | `1000` |    
| [service_common_default_mode](defaults/main.yml#L12)   | str | `0755` |    
| [service_common_host_defaults](defaults/main.yml#L13)   | dict | `{}` |    
| [service_common_template_vars](defaults/main.yml#L14)   | dict | `{}` |    
| [service_common_infisical_secrets_map](defaults/main.yml#L15)   | list | `[]` |    
| [service_common_infisical_lookup_params](defaults/main.yml#L16)   | dict | `{}` |    
| [service_common_infisical_fail_on_empty](defaults/main.yml#L17)   | bool | `True` |    
| [service_common_environment](defaults/main.yml#L18)   | dict | `{}` |    
| [service_common_infisical_config](defaults/main.yml#L19)   | dict | `{}` |    
| [service_common_infisical_values](defaults/main.yml#L20)   | dict | `{}` |    
| [service_common_secret_declarations](defaults/main.yml#L21)   | list | `[]` |    
| [service_common_resolved_environment](defaults/main.yml#L22)   | dict | `{}` |    
| [service_common_traefik_internal_zone](defaults/main.yml#L23)   | str |  |    
| [service_common_traefik_dynamic_dir](defaults/main.yml#L24)   | str | `/opt/traefik/dynamic` |    
| [service_common_traefik_owner](defaults/main.yml#L25)   | str | `1000` |    
| [service_common_traefik_group](defaults/main.yml#L26)   | str | `1000` |    
| [service_common_prepare_actions](defaults/main.yml#L27)   | list | `[]` |    
| [service_common_prepare_actions.**0**](defaults/main.yml#L27)   | str | `deploy` |    
| [service_common_prepare_actions.**1**](defaults/main.yml#L27)   | str | `update` |    
| [service_common_prepare_actions.**2**](defaults/main.yml#L27)   | str | `recreate` |    
| [service_common_prepare_actions.**3**](defaults/main.yml#L27)   | str | `bootstrap` |    
| [service_common_remove_actions](defaults/main.yml#L28)   | list | `[]` |    
| [service_common_remove_actions.**0**](defaults/main.yml#L28)   | str | `remove` |    
| [service_common_file_contexts](defaults/main.yml#L31)   | list | `[]` |    
| [service_common_file_context_private_paths](defaults/main.yml#L32)   | list | `[]` |    
| [service_common_file_context_roots](defaults/main.yml#L33)   | list | `[]` |    
| [service_common_file_context_host](defaults/main.yml#L34)   | str |  |    
| [service_common_file_context_apply](defaults/main.yml#L35)   | bool | `False` |    
| [service_common_file_context_validate_only](defaults/main.yml#L36)   | bool | `False` |    





### Tasks


#### File: tasks/copies.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Service common copies ¦ Copy static files | ansible.builtin.copy | True |
| Service common copies ¦ Track application configuration changes | ansible.builtin.set_fact | False |
| Service common copies ¦ Wait for copied files | ansible.builtin.wait_for | True |

#### File: tasks/file_contexts.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Service common file contexts ¦ Validate the scoped request before inspection | ansible.builtin.assert | False |
| Service common file contexts ¦ Inspect target SELinux and platform facts | ansible.builtin.setup | False |
| Service common file contexts ¦ Resolve only the inspected SELinux status | ansible.builtin.set_fact | False |
| Service common file contexts ¦ Require known SELinux state | ansible.builtin.assert | False |
| Service common file contexts ¦ Resolve sources and approved roots without changing files | ansible.builtin.command | False |
| Service common file contexts ¦ Validate resolved containment for this invocation | ansible.builtin.set_fact | False |
| Service common file contexts ¦ Inspect exact sources without following links | ansible.builtin.stat | False |
| Service common file contexts ¦ Reject symlinks special files and mismatched path types | ansible.builtin.assert | False |
| Service common file contexts ¦ Inspect local persistent override file presence | ansible.builtin.stat | True |
| Service common file contexts ¦ Require a supported local policy store when present | ansible.builtin.assert | True |
| Service common file contexts ¦ Inspect local persistent file-context overrides | ansible.builtin.slurp | True |
| Service common file contexts ¦ Detect stale persistent mappings for private binds | ansible.builtin.set_fact | False |
| Service common file contexts ¦ Reject stale persistent mappings before private runtime relabeling | ansible.builtin.assert | True |
| Service common file contexts ¦ Preview persistent label changes | ansible.builtin.debug | True |
| Service common file contexts ¦ Apply only explicitly requested persistent contexts | block | True |
| Service common file contexts ¦ Validate policy-tool package support | ansible.builtin.assert | False |
| Service common file contexts ¦ Ensure SELinux policy tools are present | ansible.builtin.dnf | False |
| Service common file contexts ¦ Persist only the declared mapping | community.general.sefcontext | False |
| Service common file contexts ¦ Restore existing owned paths without crossing filesystems | community.general.serestorecon | True |

#### File: tasks/file_policy.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Service common ¦ Validate managed file restart policy | ansible.builtin.assert | False |

#### File: tasks/files.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Service common prepare ¦ Require target hosts for filesystem preparation | ansible.builtin.assert | True |  |
| Service common prepare ¦ Include path preparation per target | ansible.builtin.include_tasks | True |  |
| Service common prepare ¦ Include static copies per target | ansible.builtin.include_tasks | True |  |
| Service common prepare ¦ Include application templates per target | ansible.builtin.include_tasks | True |  |

#### File: tasks/infisical.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Service common Infisical ¦ Reset all per-service outputs | ansible.builtin.set_fact | False |  |
| Service common Infisical ¦ Validate and normalize declarations | ansible.builtin.set_fact | False |  |
| Service common Infisical ¦ Publish lookup config and value-free secret declarations | ansible.builtin.set_fact | False |  |
| Service common environment ¦ Validate and normalize canonical environment | ansible.builtin.set_fact | False |  |
| Service common Infisical ¦ Validate lookup parameters | ansible.builtin.assert | True |  |
| Service common Infisical ¦ Publish current-service lookup request | ansible.builtin.set_fact | True |  |
| Service common Infisical ¦ Fetch requested values | ansible.builtin.set_fact | True |  |
| Service common Infisical ¦ Enforce empty-value policy | ansible.builtin.set_fact | True |  |
| Service common Infisical ¦ Build deterministic check-mode values | ansible.builtin.set_fact | True |  |
| Service common environment ¦ Resolve canonical environment | ansible.builtin.set_fact | False |  |

#### File: tasks/main.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Service common ¦ Include interface validation | ansible.builtin.include_tasks | False |  |
| Service common ¦ Include shared preparation | ansible.builtin.include_tasks | True |  |
| Service common ¦ Include shared Traefik integration | ansible.builtin.include_tasks | True |  |
| Service common ¦ Include shared integration removal | ansible.builtin.include_tasks | True |  |

#### File: tasks/operational_inspection.yml

| Name | Module | Has Conditions | Tags | Comments |
| ---- | ------ | -------------- | -----| -------- |
| Service common ¦ Use the standalone runtime host connection | ansible.builtin.set_fact | True |  |  |
| Service common ¦ Inspect the managed service before making changes | service_operational_check | True |  |  |
| Service common ¦ Use the endpoint host's configured connection | ansible.builtin.set_fact | True |  | The controller can use a local connection. Set the delegated host connection
explicitly so endpoint audits use that host's inventory transport instead. |
| Service common ¦ Audit installed protection on each endpoint host | service_operational_check | True |  |  |
| Service common ¦ Save verified prerequisites for this service operation | ansible.builtin.set_fact | True |  |  |

#### File: tasks/operational_requirements.yml

| Name | Module | Has Conditions | Comments |
| ---- | ------ | -------------- | -------- |
| Service common ¦ Validate service requirements before inspection | ansible.builtin.assert | False |  |
| Service common ¦ Clear prerequisite results from the previous service operation | ansible.builtin.set_fact | False | A prerequisite proof is an in-memory result for one exact service contract.
It is not persisted acceptance and must not carry over to another operation. |
| Service common ¦ Verify database execution prerequisites before changing the service | ansible.builtin.include_tasks | True |  |
| Service common ¦ Check prerequisites before changing the service | ansible.builtin.include_tasks | True |  |
| Service common ¦ Reuse prerequisite checks completed before stopping the service | ansible.builtin.set_fact | True | Recreate must reuse successful checks after its old runtime has stopped;
rechecking stopped runtime identities could block their replacements. |
| Service common ¦ Require verified prerequisites before changing the service | ansible.builtin.assert | False |  |
| Service common ¦ Show required acknowledgements in the check-mode plan | ansible.builtin.debug | True |  |

#### File: tasks/paths.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Service common paths ¦ Validate each path specification | ansible.builtin.assert | False |
| Service common paths ¦ Apply filesystem state on target host | ansible.builtin.file | False |

#### File: tasks/postgres.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Service common PostgreSQL ¦ Validate and normalize declaration | ansible.builtin.set_fact | False |  |
| Service common PostgreSQL ¦ Verify the selected execution context | ansible.builtin.include_tasks | True |  |
| Service common PostgreSQL ¦ Report check-mode database plan | ansible.builtin.debug | True |  |
| Service common PostgreSQL ¦ Ensure declared databases exist | community.postgresql.postgresql_db | True |  |

#### File: tasks/postgres_operator.yml

| Name | Module | Has Conditions | Comments |
| ---- | ------ | -------------- | -------- |
| Service common PostgreSQL ¦ Resolve the controller's execution settings | ansible.builtin.set_fact | False |  |
| Service common PostgreSQL ¦ Validate operator selection | ansible.builtin.assert | False |  |
| Service common PostgreSQL ¦ Verify the prepared controller context before lifecycle changes | block | True |  |
| Service common PostgreSQL ¦ Inspect the existing operator installation | ansible.builtin.stat | False |  |
| Service common PostgreSQL ¦ Require the owned operator directory script and interpreter alias | ansible.builtin.assert | False |  |
| Service common PostgreSQL ¦ Verify database interpreter entry without connecting | ansible.builtin.command | False | The launcher checks real/effective UID, the persistent slice and its exact
cgroup, then starts the same Python used by the database module. No socket
or database operation is needed to prove that this context can be entered. |

#### File: tasks/preflight.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Service common prepare ¦ Reset managed configuration change output | ansible.builtin.set_fact | False |  |
| Service common prepare ¦ Validate managed file restart policy | ansible.builtin.assert | False |  |
| Service common prepare ¦ Include interface validation | ansible.builtin.include_tasks | False |  |
| Service common prepare ¦ Include PostgreSQL database preparation | ansible.builtin.include_tasks | True |  |
| Service common prepare ¦ Validate application templates before changing files | ansible.builtin.include_tasks | False |  |
| Service common prepare ¦ Inspect static configuration sources before applying files | ansible.builtin.stat | False |  |
| Service common prepare ¦ Require static configuration sources to exist | ansible.builtin.assert | False |  |

#### File: tasks/prepare.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Service common prepare ¦ Validate and reconcile prerequisites | ansible.builtin.include_tasks | False |  |
| Service common prepare ¦ Apply filesystem configuration | ansible.builtin.include_tasks | False |  |

#### File: tasks/remove_integrations.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Service common remove integrations ¦ Include interface validation | ansible.builtin.include_tasks | False |  |
| Service common remove integrations ¦ Resolve canonical and legacy Traefik paths | ansible.builtin.set_fact | False |  |
| Service common remove integrations ¦ Remove canonical and legacy Traefik configurations | ansible.builtin.file | False |  |

#### File: tasks/templates.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Service common templates ¦ Reset effective template declarations | ansible.builtin.set_fact | False |
| Service common templates ¦ Resolve effective template metadata | ansible.builtin.set_fact | False |
| Service common templates ¦ Inspect application template destinations | ansible.builtin.stat | False |
| Service common templates ¦ Render application templates on target host | ansible.builtin.template | True |
| Service common templates ¦ Reconcile application template filesystem metadata | ansible.builtin.file | True |
| Service common templates ¦ Track application configuration changes | ansible.builtin.set_fact | False |

#### File: tasks/templates_validate.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Service common templates ¦ Render declarations without changing active files | ansible.builtin.assert | True |

#### File: tasks/traefik.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Service common Traefik ¦ Include interface validation | ansible.builtin.include_tasks | False |  |
| Service common Traefik ¦ Resolve runtime-neutral render context | ansible.builtin.set_fact | False |  |
| Service common Traefik ¦ Resolve canonical and legacy paths | ansible.builtin.set_fact | False |  |
| Service common Traefik ¦ Render canonical dynamic configuration | ansible.builtin.template | False |  |
| Service common Traefik ¦ Remove distinct legacy Podman configuration after render | ansible.builtin.file | True |  |

#### File: tasks/validate.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Service common ¦ Validate role interface | ansible.builtin.assert | False |
| Service common ¦ Validate target hosts | ansible.builtin.assert | True |









#### Dependencies

No dependencies specified.
<!-- DOCSIBLE END -->
