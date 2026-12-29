<!-- DOCSIBLE START -->

# 📃 Role overview

## podman_services





| Field                | Value           |
|--------------------- |-----------------|
| Readme update        | 2026/12/30 |








### Defaults

**These are static variables with lower priority**

#### File: defaults/main.yml

| Var          | Type         | Value       |
|--------------|--------------|-------------|
| [podman_services_system_quadlet_dir](defaults/main.yml#L3)   | str | `/etc/containers/systemd` |    
| [podman_services_quadlet_dir](defaults/main.yml#L4)   | str | `{{ podman_services_system_quadlet_dir }}` |    
| [podman_services_rootless_home_root](defaults/main.yml#L5)   | str | `/var/lib` |    
| [podman_services_host_zfs_paths](defaults/main.yml#L6)   | list | `[]` |    
| [podman_services_rootless_pasta_subnet](defaults/main.yml#L7)   | str | `10.0.2.0/24` |    
| [podman_services_rootless_pasta_gateway](defaults/main.yml#L8)   | str | `10.0.2.2` |    
| [podman_services_rootless_pasta_dns_forward](defaults/main.yml#L9)   | str | `10.0.2.3` |    
| [podman_services_rootless_pasta_ipv6_address](defaults/main.yml#L10)   | str | `fd00:2::2/64` |    
| [podman_services_rootless_pasta_ipv6_gateway](defaults/main.yml#L11)   | str | `fd00:2::1` |    
| [podman_services_execution_state_dir](defaults/main.yml#L12)   | str | `/var/lib/podman-services` |    
| [podman_services_nologin_shell](defaults/main.yml#L13)   | str | `/usr/sbin/nologin` |    
| [podman_services_action_remove](defaults/main.yml#L14)   | str | `{{ 'remove' in (ansible_run_tags ¦ default([])) }}` |    
| [podman_services_action_recreate](defaults/main.yml#L15)   | str | `{{ 'recreate' in (ansible_run_tags ¦ default([])) }}` |    
| [podman_services_action_update](defaults/main.yml#L16)   | str | `{{ 'update' in (ansible_run_tags ¦ default([])) }}` |    
| [podman_services_action_drift](defaults/main.yml#L17)   | str | `{{ 'drift' in (ansible_run_tags ¦ default([])) }}` |    
| [podman_services_action_bootstrap](defaults/main.yml#L18)   | str | `{{ 'bootstrap' in (ansible_run_tags ¦ default([])) }}` |    
| [podman_services_common_action](defaults/main.yml#L19)   | str | `<multiline value: folded_strip>` |    
| [podman_services_state](defaults/main.yml#L27)   | str | `<multiline value: folded_strip>` |    
| [podman_services_pull_images](defaults/main.yml#L36)   | bool | `True` |    
| [podman_services_prepare_execution_only](defaults/main.yml#L37)   | bool | `False` |    
| [podman_services_persist_shared_selinux](defaults/main.yml#L39)   | bool | `False` |    
| [podman_services_managed_namespace_dependents](defaults/main.yml#L40)   | list | `[]` |    
| [podman_services_traefik_delegate](defaults/main.yml#L41)   | str | `{{ podman_services_controller_host }}` |    
| [podman_services_traefik_dynamic_dir](defaults/main.yml#L42)   | str | `/opt/traefik/dynamic` |    
| [podman_services_traefik_dynamic_owner](defaults/main.yml#L43)   | str | `1000` |    
| [podman_services_traefik_dynamic_group](defaults/main.yml#L44)   | str | `1000` |    





### Tasks


#### File: tasks/main.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Podman services ¦ Reset this operation's firewall progress | ansible.builtin.set_fact | False |  |
| Podman services ¦ Prepare and run the scoped service operation | block | False |  |
| Podman services ¦ Initialize service | ansible.builtin.include_tasks | False |  |
| Podman services ¦ Refuse host listener removal while dependents remain active | service_firewall_lifecycle | True |  |
| Podman services ¦ Validate explicit storage labeling before mutation | ansible.builtin.set_fact | True |  |
| Podman services ¦ Validate declared storage contexts before filesystem preparation | ansible.builtin.include_role | True |  |
| Podman services ¦ Validate managed file policy before mutation | ansible.builtin.include_role | False |  |
| Podman services ¦ Build application preparation context | ansible.builtin.set_fact | False |  |
| Podman services ¦ Validate application settings | ansible.builtin.include_role | False |  |
| Podman services ¦ Store validated application outputs | ansible.builtin.set_fact | False |  |
| Podman services ¦ Prepare execution environment | ansible.builtin.include_tasks | False |  |
| Podman services ¦ Bind preparation to the selected execution store | ansible.builtin.set_fact | False |  |
| Podman services ¦ Finish explicit account preparation | ansible.builtin.meta | True |  |
| Podman services ¦ Check configured external network | ansible.builtin.command | True |  |
| Podman services ¦ Verify configured external network exists | ansible.builtin.assert | True |  |
| Podman services ¦ Generate application secrets | ansible.builtin.include_role | True |  |
| Podman services ¦ Combine service secret values and definitions | ansible.builtin.set_fact | False |  |
| Podman services ¦ Validate secret attachments | ansible.builtin.assert | True |  |
| Podman services ¦ Add Podman secret definitions | ansible.builtin.set_fact | False |  |
| Podman services ¦ Build application template values | ansible.builtin.include_role | True |  |
| Podman services ¦ Store application template values | ansible.builtin.set_fact | False |  |
| Podman services ¦ Install the exact native NFS mount verifier | ansible.builtin.copy | True |  |
| Podman services ¦ Install the bounded PostgreSQL startup readiness verifier | ansible.builtin.copy | True |  |
| Podman services ¦ Check the native NFS mount before preparing application files | ansible.builtin.command | True |  |
| Podman services ¦ Check externally managed storage before preparing application files | ansible.builtin.command | True |  |
| Podman services ¦ Prepare service files and directories | ansible.builtin.include_role | False |  |
| Podman services ¦ Retire the blocking host logrotate start hook after switching Traefik policies | ansible.builtin.file | True |  |
| Podman services ¦ Load the Traefik reopen unit and reconcile removal of the legacy hook | ansible.builtin.systemd_service | True |  |
| Podman services ¦ Snapshot managed configuration changes | ansible.builtin.set_fact | False |  |
| Podman services ¦ Read declared environment files | ansible.builtin.slurp | True |  |
| Podman services ¦ Parse ordered literal environment files | ansible.builtin.set_fact | True |  |
| Podman services ¦ Apply explicit environment overrides | ansible.builtin.set_fact | False |  |
| Podman services ¦ Configure application | ansible.builtin.include_role | True |  |
| Podman services ¦ Reconcile declared storage contexts after filesystem preparation | ansible.builtin.include_role | True |  |
| Podman services ¦ Stop shared-network services before recreate | ansible.builtin.include_tasks | True |  |
| Podman services ¦ Check service before recreate | ansible.builtin.command | True |  |
| Podman services ¦ Stop service before recreate | ansible.builtin.systemd_service | True |  |
| Podman services ¦ Remove stopped container before recreate | ansible.builtin.include_tasks | True |  |
| Podman services ¦ Manage Podman secrets | ansible.builtin.include_tasks | True |  |
| Podman services ¦ Protect host listeners before writing the startup unit | ansible.builtin.include_role | True |  |
| Podman services ¦ Write Quadlet files | ansible.builtin.include_tasks | False |  |
| Podman services ¦ Prepare container image | ansible.builtin.include_tasks | False |  |
| Podman services ¦ Check managed network changes | ansible.builtin.include_tasks | False |  |
| Podman services ¦ Start and verify the protected service operation | block | False |  |
| Podman services ¦ Record the start or removal attempt | ansible.builtin.set_fact | False |  |
| Podman services ¦ Manage service state | ansible.builtin.include_tasks | False |  |
| Podman services ¦ Configure Traefik integration | ansible.builtin.include_role | True |  |
| Podman services ¦ Remove Podman service | ansible.builtin.include_tasks | True |  |
| Podman services ¦ Remove service integrations | ansible.builtin.include_role | True |  |
| Podman services ¦ Check image drift | ansible.builtin.include_tasks | False |  |
| Podman services ¦ Finish service removal | ansible.builtin.include_tasks | True |  |
| Podman services ¦ Reconcile protection after runtime completion | ansible.builtin.include_role | True |  |
| Podman services ¦ Withdraw host listener protection after removal | ansible.builtin.include_role | True |  |

#### File: tasks/prepare_identity.yml

| Name | Module | Has Conditions | Comments |
| ---- | ------ | -------------- | -------- |
| Podman services ¦ Validate identity-only preparation | ansible.builtin.assert | False | Used before a provider starts: allocate/validate its callers' stable accounts,
without preparing application files, images, secrets or user managers. |
| Podman services ¦ Initialize only the declared caller identity | ansible.builtin.include_tasks | False |  |
| Podman services ¦ Prepare only the declared caller account | ansible.builtin.include_tasks | False |  |

#### File: tasks/stop_bootstrap.yml

| Name | Module | Has Conditions | Tags | Comments |
| ---- | ------ | -------------- | -----| -------- |
| Bootstrap stop ¦ Initialize exact service | ansible.builtin.include_tasks | False |  | Resolve persisted ownership through the adapter before stopping a bootstrap
batch. A changed desired account must not hide the old writer's manager. |
| Bootstrap stop ¦ Resolve persisted execution owner | ansible.builtin.include_tasks | False |  |  |
| Bootstrap stop ¦ Inspect exact owned unit | ansible.builtin.command | True |  |  |
| Bootstrap stop ¦ Stop exact owned unit | ansible.builtin.systemd_service | True |  |  |

#### File: tasks/sub_tasks/check_quadlets.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Check mode ¦ Reset planned Quadlet changes | ansible.builtin.set_fact | False |  |
| Check mode ¦ Build network Quadlet preview | ansible.builtin.set_fact | True |  |
| Check mode ¦ Build volume Quadlet previews | ansible.builtin.set_fact | False |  |
| Check mode ¦ Build environment file preview | ansible.builtin.set_fact | True |  |
| Check mode ¦ Build container Quadlet preview | ansible.builtin.set_fact | False |  |
| Check mode ¦ Validate generated Quadlet previews | ansible.builtin.assert | False |  |
| Check mode ¦ Build safe preview metadata | ansible.builtin.set_fact | False |  |
| Check mode ¦ Check existing generated files | ansible.builtin.stat | False |  |
| Check mode ¦ Read existing generated files | ansible.builtin.slurp | True |  |
| Check mode ¦ Compare planned and existing generated files | ansible.builtin.set_fact | False |  |
| Check mode ¦ Report planned file change | ansible.builtin.debug | True |  |
| Check mode ¦ Report deferred environment content comparison | ansible.builtin.debug | True |  |
| Check mode ¦ Clear secret values from preview state | ansible.builtin.set_fact | False |  |

#### File: tasks/sub_tasks/cleanup_stopped_rootful_container.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Container cleanup ¦ Verify service is stopped | ansible.builtin.command | False |  |
| Container cleanup ¦ Remove stopped container | ansible.builtin.command | False |  |

#### File: tasks/sub_tasks/execution.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Execution ¦ Check saved execution state | ansible.builtin.stat | False |  |
| Execution ¦ Read saved execution state | ansible.builtin.slurp | True |  |
| Execution ¦ Load saved execution state | ansible.builtin.set_fact | False |  |
| Execution ¦ Validate saved execution state version | ansible.builtin.assert | True |  |
| Execution ¦ Validate saved execution state | ansible.builtin.assert | True |  |
| Execution ¦ Check for legacy rootful Quadlet | ansible.builtin.stat | True |  |
| Execution ¦ Determine current execution settings | ansible.builtin.set_fact | False |  |
| Execution ¦ Store current execution settings | ansible.builtin.set_fact | False |  |
| Execution ¦ Select execution settings for this action | ansible.builtin.set_fact | False |  |
| Execution ¦ Read and validate any pending writer switch | ansible.builtin.include_tasks | False |  |
| Execution ¦ Apply selected execution settings | ansible.builtin.set_fact | False |  |
| Execution ¦ Validate managed rootless pasta configuration | ansible.builtin.set_fact | True |  |
| Execution ¦ Report planned rootless pasta configuration | ansible.builtin.debug | True |  |
| Execution ¦ Read host IPv4 routes for pasta conflict detection | ansible.builtin.command | True |  |
| Execution ¦ Detect conflicting host IPv4 routes | ansible.builtin.set_fact | True |  |
| Execution ¦ Reject conflicting host IPv4 routes | ansible.builtin.assert | True |  |
| Execution ¦ Read host IPv6 routes for direct pasta conflict detection | ansible.builtin.command | True |  |
| Execution ¦ Detect conflicting host IPv6 routes | ansible.builtin.set_fact | True |  |
| Execution ¦ Require a private IPv6 subnet separate from host routes | ansible.builtin.assert | True |  |
| Execution ¦ Check selected rootless account | ansible.builtin.getent | True |  |
| Execution ¦ Validate managed storage boot ordering setting | ansible.builtin.assert | True |  |
| Execution ¦ Require rootless account ordering after managed storage boot | ansible.builtin.assert | True |  |
| Execution ¦ Check selected rootless primary group | ansible.builtin.getent | True |  |
| Execution ¦ Check selected rootless home | ansible.builtin.stat | True |  |
| Execution ¦ Check selected account marker | ansible.builtin.stat | True |  |
| Execution ¦ Require a trusted account marker before reading it | ansible.builtin.assert | True |  |
| Execution ¦ Read selected account marker | ansible.builtin.slurp | True |  |
| Execution ¦ Load selected account marker | ansible.builtin.set_fact | True |  |
| Execution ¦ Check existing account password lock | ansible.builtin.command | True |  |
| Execution ¦ Check existing account group membership | ansible.builtin.command | True |  |
| Execution ¦ Decide how to manage rootless account | ansible.builtin.set_fact | True |  |
| Execution ¦ Ensure execution state directory exists | ansible.builtin.file | True |  |
| Execution ¦ Ensure account marker directory exists | ansible.builtin.file | True |  |
| Execution ¦ Verify requested storage group identities are provisioned | ansible.builtin.command | True |  |
| Execution ¦ Require the requested UID and GID to be unused before creating either identity | ansible.builtin.command | True |  |
| Execution ¦ Create dedicated rootless primary group | ansible.builtin.group | True |  |
| Execution ¦ Create dedicated rootless account | ansible.builtin.user | True |  |
| Execution ¦ Read dedicated rootless account details | ansible.builtin.getent | True |  |
| Execution ¦ Read dedicated rootless primary group details | ansible.builtin.getent | True |  |
| Execution ¦ Store rootless account runtime details | ansible.builtin.set_fact | True |  |
| Execution ¦ Check dedicated account password lock | ansible.builtin.command | True |  |
| Execution ¦ Check dedicated account group membership | ansible.builtin.command | True |  |
| Execution ¦ Verify dedicated rootless account settings | ansible.builtin.assert | True |  |
| Execution ¦ Save dedicated account ownership marker | ansible.builtin.copy | True |  |
| Execution ¦ Add declared storage groups to the proven account | ansible.builtin.user | True |  |
| Execution ¦ Read subordinate UID ranges | ansible.builtin.slurp | True |  |
| Execution ¦ Read subordinate GID ranges | ansible.builtin.slurp | True |  |
| Execution ¦ Validate subordinate ID ranges | ansible.builtin.set_fact | True |  |
| Execution ¦ Finish stable identity preparation before manager activation | ansible.builtin.meta | True |  |
| Podman services ¦ Protect declared publications before changing the service | ansible.builtin.include_role | True |  |
| Execution ¦ Record successful publication protection | ansible.builtin.set_fact | True |  |
| Execution ¦ Check for an application Quadlet before account-only manager preparation | ansible.builtin.stat | True |  |
| Execution ¦ Check rootless account linger state | ansible.builtin.stat | True |  |
| Execution ¦ Enable rootless account linger | ansible.builtin.command | True |  |
| Execution ¦ Start rootless user systemd manager | ansible.builtin.systemd_service | True |  |
| Execution ¦ Verify the started rootless account will retain its manager at boot | ansible.builtin.command | True |  |
| Execution ¦ Verify rootless runtime directory exists | ansible.builtin.stat | True |  |
| Execution ¦ Ensure rootless Podman directories exist | ansible.builtin.file | True |  |
| Execution ¦ Manage rootless pasta network drop-in | ansible.builtin.template | True |  |
| Execution ¦ Verify rootless user systemd manager | ansible.builtin.command | True |  |

#### File: tasks/sub_tasks/execution_manager_groups.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Execution ¦ Read the dedicated user manager PID | ansible.builtin.command | False |
| Execution ¦ Read the groups inherited by the dedicated user manager | ansible.builtin.command | False |
| Execution ¦ Read the account's current numeric groups | ansible.builtin.command | False |
| Execution ¦ Restart only the dedicated manager if its supplementary groups changed | ansible.builtin.systemd_service | True |

#### File: tasks/sub_tasks/execution_pending.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Execution pending ¦ Inspect the transition record without following links | ansible.builtin.stat | False |
| Execution pending ¦ Require a trusted transition record | ansible.builtin.assert | True |
| Execution pending ¦ Read the transition record | ansible.builtin.slurp | True |
| Execution pending ¦ Select the persisted and declared writers | ansible.builtin.set_fact | False |
| Execution pending ¦ Validate transition ownership and reject a third writer | ansible.builtin.assert | True |
| Execution pending ¦ Detect a declaration reverted to the persisted writer | ansible.builtin.set_fact | False |

#### File: tasks/sub_tasks/execution_pending_revert.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Execution revert ¦ Verify the recorded replacement account still exists | ansible.builtin.getent | True |
| Execution revert ¦ Derive the conflicting manager's home and UID | ansible.builtin.set_fact | False |
| Execution revert ¦ Verify the recorded replacement identity and managed directory | ansible.builtin.assert | False |
| Execution revert ¦ Select the conflicting local Podman store | ansible.builtin.set_fact | False |
| Execution revert ¦ Guard the abandoned replacement and reload its manager | ansible.builtin.include_tasks | False |
| Execution revert ¦ Prove the replacement manager has no active or starting service | ansible.builtin.command | False |
| Execution revert ¦ Prove the abandoned writer is absent | ansible.builtin.command | False |
| Execution revert ¦ Release the persisted writer and reload its manager | ansible.builtin.include_tasks | False |

#### File: tasks/sub_tasks/execution_pending_save.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Execution pending ¦ Identify the prepared replacement account | ansible.builtin.set_fact | False |
| Execution pending ¦ Refuse a changed replacement identity on retry | ansible.builtin.assert | True |
| Execution pending ¦ Ensure the managed state directory exists | ansible.builtin.file | False |
| Execution pending ¦ Save the exact writer pair before writing guards | ansible.builtin.copy | False |

#### File: tasks/sub_tasks/execution_writer_guard.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Execution guard ¦ Select the transition-owned drop-in | ansible.builtin.set_fact | False |
| Execution guard ¦ Inspect the scoped drop-in directory | ansible.builtin.stat | False |
| Execution guard ¦ Reject a redirected drop-in directory | ansible.builtin.assert | False |
| Execution guard ¦ Inspect the exact transition guard path | ansible.builtin.stat | False |
| Execution guard ¦ Reject an unowned transition guard | ansible.builtin.assert | True |
| Execution guard ¦ Create the scoped Quadlet drop-in directory | ansible.builtin.file | True |
| Execution guard ¦ Block automatic and dependency-driven starts | ansible.builtin.copy | True |
| Execution guard ¦ Release this exact guard | ansible.builtin.file | True |
| Execution guard ¦ Load the guard state into the selected manager | ansible.builtin.systemd_service | True |

#### File: tasks/sub_tasks/finish_remove.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Removal ¦ Apply pending systemd reloads | ansible.builtin.meta | False |  |

#### File: tasks/sub_tasks/image.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Image ¦ Pull configured container image | containers.podman.podman_image | True |  |
| Image ¦ Decide whether service restart is needed | ansible.builtin.set_fact | False |  |

#### File: tasks/sub_tasks/image_drift.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Image drift ¦ Initialize service inspection result | ansible.builtin.set_fact | True |  |
| Image drift ¦ Check running container image | ansible.builtin.command | True |  |
| Image drift ¦ Store running container image | ansible.builtin.set_fact | True |  |
| Image drift ¦ Compare desired and running images | ansible.builtin.set_fact | True |  |
| Image drift ¦ Report Podman image drift | ansible.builtin.debug | True |  |
| Image drift ¦ Report image is current | ansible.builtin.debug | True |  |

#### File: tasks/sub_tasks/init.yml

| Name | Module | Has Conditions | Tags | Comments |
| ---- | ------ | -------------- | -----| -------- |
| Init ¦ Validate selected service configuration | ansible.builtin.assert | False |  |  |
| Init ¦ Store container host defaults | ansible.builtin.set_fact | False |  |  |
| Init ¦ Clear PostgreSQL startup readiness target for execution-only preparation | ansible.builtin.set_fact | True |  |  |
| Init ¦ Resolve PostgreSQL startup readiness target | ansible.builtin.set_fact | True |  |  |
| Init ¦ Validate host-owned ZFS startup requirements | ansible.builtin.set_fact | False |  | Drift can rewrite Quadlets even when it does not prepare application storage. |
| Init ¦ Build Podman service settings | ansible.builtin.set_fact | False |  |  |
| Init ¦ Set systemd service name | ansible.builtin.set_fact | False |  |  |
| Podman services ¦ Require the firewall plan to belong to this service | ansible.builtin.assert | True |  |  |
| Init ¦ Enforce effective operational requirements | ansible.builtin.include_role | False |  |  |
| Init ¦ Validate shared-network dependent services | ansible.builtin.assert | False |  |  |
| Podman services ¦ Require the host listener plan to match this service | ansible.builtin.assert | True |  |  |
| Init ¦ Reset temporary service state | ansible.builtin.set_fact | False |  |  |
| Init ¦ Validate shared service context | ansible.builtin.assert | False |  |  |
| Init ¦ Store shared service context | ansible.builtin.set_fact | False |  |  |
| Init ¦ Add environment and secret settings | ansible.builtin.set_fact | False |  |  |
| Init ¦ Verify service is running on selected host | ansible.builtin.assert | False |  |  |
| Init ¦ Check the exact host datasets before preparing Podman state | ansible.builtin.command | True |  |  |
| Init ¦ Check guarded application paths before filesystem preparation | ansible.builtin.command | True |  |  |
| Init ¦ Inspect guarded copy sources on the controller | ansible.builtin.stat | True |  |  |
| Init ¦ Require single regular files for guarded copies | ansible.builtin.assert | True |  |  |
| Init ¦ Set initial execution settings | ansible.builtin.set_fact | False |  |  |

#### File: tasks/sub_tasks/network_changes.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Network ¦ Report managed network change that requires recreate | ansible.builtin.debug | True |  |

#### File: tasks/sub_tasks/quadlets.yml

| Name | Module | Has Conditions | Tags | Comments |
| ---- | ------ | -------------- | -----| -------- |
| Quadlets ¦ Preview rootless Quadlet changes | ansible.builtin.include_tasks | True |  |  |
| Quadlets ¦ Ensure Quadlet directory exists | ansible.builtin.file | True |  |  |
| Quadlets ¦ Write network Quadlet | ansible.builtin.template | True |  |  |
| Quadlets ¦ Write volume Quadlets | ansible.builtin.template | True |  |  |
| Quadlets ¦ Write protected environment file | ansible.builtin.template | True |  |  |
| Quadlets ¦ Retire the managed environment file when no values remain | block | True |  | Retire the old protected file before successful state can omit its ownership. |
| Quadlets ¦ Inspect the obsolete environment path without following links | ansible.builtin.stat | False |  |  |
| Quadlets ¦ Require scoped ownership before retiring an environment file | ansible.builtin.assert | True |  |  |
| Quadlets ¦ Read the obsolete environment marker privately | ansible.builtin.slurp | True |  |  |
| Quadlets ¦ Require the generated marker before retiring the environment file | ansible.builtin.assert | True |  |  |
| Quadlets ¦ Remove only the proved obsolete environment file | ansible.builtin.file | True |  |  |
| Quadlets ¦ Record transition ownership before guarding the replacement | ansible.builtin.include_tasks | True |  |  |
| Quadlets ¦ Guard the replacement before publishing its definition | ansible.builtin.include_tasks | True |  |  |
| Quadlets ¦ Write container Quadlet | ansible.builtin.template | True |  |  |

#### File: tasks/sub_tasks/remove.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Remove ¦ Load saved resources for removal | ansible.builtin.set_fact | True |  |
| Remove ¦ Report resources kept from legacy state | ansible.builtin.debug | True |  |
| Remove ¦ Validate saved resources before removal | ansible.builtin.assert | True |  |
| Remove ¦ Check system service before removal | ansible.builtin.command | True |  |
| Remove ¦ Stop system service without deleting data | ansible.builtin.systemd_service | True |  |
| Remove ¦ Check user service before removal | ansible.builtin.command | True |  |
| Remove ¦ Stop user service without deleting data | ansible.builtin.systemd_service | True |  |
| Remove ¦ Report network kept because ownership is unverified | ansible.builtin.debug | True |  |
| Remove ¦ Stop managed system network service | ansible.builtin.systemd_service | True |  |
| Remove ¦ Stop managed user network service | ansible.builtin.systemd_service | True |  |
| Remove ¦ Check managed network before removal | ansible.builtin.command | True |  |
| Remove ¦ Remove managed network if present | ansible.builtin.command | True |  |
| Remove ¦ Check saved generated files | ansible.builtin.stat | True |  |
| Remove ¦ Read existing managed generated files | ansible.builtin.slurp | True |  |
| Remove ¦ Verify files are Ansible-managed before deletion | ansible.builtin.assert | True |  |
| Remove ¦ Remove saved generated files | ansible.builtin.file | True |  |
| Remove ¦ Remove saved execution state | ansible.builtin.file | True |  |

#### File: tasks/sub_tasks/restore_shared_network_services.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Shared network ¦ Restore previously running services | ansible.builtin.systemd_service | False |
| Shared network ¦ Verify restored services | ansible.builtin.command | False |
| Shared network ¦ Clear saved service state | ansible.builtin.set_fact | False |

#### File: tasks/sub_tasks/secrets/manage.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Secrets ¦ Create or update Podman secrets | containers.podman.podman_secret | False |  |

#### File: tasks/sub_tasks/service_state.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Service ¦ Apply pending Quadlet changes | ansible.builtin.meta | False |  |
| Service ¦ Validate system Quadlets with Podman generator | ansible.builtin.command | True |  |
| Service ¦ Validate generated systemd service | ansible.builtin.command | True |  |
| Service ¦ Validate user Quadlets with Podman generator | ansible.builtin.command | True |  |
| Service ¦ Validate generated user systemd service | block | True |  |
| Service ¦ Allocate a private verification runtime directory | ansible.builtin.tempfile | False |  |
| Service ¦ Verify user units without the live manager socket | ansible.builtin.command | False |  |
| Service ¦ Stop shared-network services before execution change | ansible.builtin.include_tasks | True |  |
| Service ¦ Switch execution settings when needed | ansible.builtin.include_tasks | True |  |
| Service ¦ Recover the persisted writer when its pending switch was reverted | ansible.builtin.include_tasks | True |  |
| Service ¦ Refresh groups for an unchanged execution account | ansible.builtin.include_tasks | True |  |
| Service ¦ Start system service | ansible.builtin.systemd_service | True |  |
| Service ¦ Stop shared-network services before update | ansible.builtin.include_tasks | True |  |
| Service ¦ Stop system service before update replacement | ansible.builtin.systemd_service | True |  |
| Service ¦ Remove stopped container before update replacement | ansible.builtin.include_tasks | True |  |
| Service ¦ Start system service after update replacement | ansible.builtin.systemd_service | True |  |
| Service ¦ Start system service for recreate | ansible.builtin.systemd_service | True |  |
| Service ¦ Start user service | ansible.builtin.systemd_service | True |  |
| Service ¦ Restart user service when configuration changed | ansible.builtin.systemd_service | True |  |
| Service ¦ Restart user service for recreate | ansible.builtin.systemd_service | True |  |
| Service ¦ Verify system service is active | ansible.builtin.command | True |  |
| Service ¦ Verify user service is active | ansible.builtin.command | True |  |
| Service ¦ Restore previously running shared-network services | ansible.builtin.include_tasks | True |  |
| Service ¦ Ensure execution state directory exists | ansible.builtin.file | True |  |
| Service ¦ Record managed resources after successful start | ansible.builtin.set_fact | True |  |
| Service ¦ Save successful execution state | ansible.builtin.copy | True |  |
| Service ¦ Retire the pending switch after saving the successful execution state | ansible.builtin.file | True |  |

#### File: tasks/sub_tasks/stop_shared_network_services.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Shared network ¦ Record dependent service states | ansible.builtin.command | False |  |
| Shared network ¦ Select previously running services | ansible.builtin.set_fact | False |  |
| Shared network ¦ Select deployed services | ansible.builtin.set_fact | False |  |
| Shared network ¦ Stop dependent services | ansible.builtin.systemd_service | False |  |
| Shared network ¦ Remove stopped dependent containers | ansible.builtin.include_tasks | False |  |
| Shared network ¦ Record dependent services as stopped | ansible.builtin.set_fact | False |  |

#### File: tasks/sub_tasks/switch_execution.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Execution switch ¦ Determine previous Quadlet directory | ansible.builtin.set_fact | False |  |
| Execution switch ¦ Determine resources from previous execution | ansible.builtin.set_fact | False |  |
| Execution switch ¦ Report resources kept from legacy state | ansible.builtin.debug | True |  |
| Execution switch ¦ Validate previous resource records | ansible.builtin.assert | False |  |
| Execution switch ¦ Check previous rootless account | ansible.builtin.getent | True |  |
| Execution switch ¦ Check previous rootless primary group | ansible.builtin.getent | True |  |
| Execution switch ¦ Check previous rootless home | ansible.builtin.stat | True |  |
| Execution switch ¦ Check previous rootless password lock | ansible.builtin.command | True |  |
| Execution switch ¦ Check previous rootless group membership | ansible.builtin.command | True |  |
| Execution switch ¦ Inspect the previous account marker without following links | ansible.builtin.stat | True |  |
| Execution switch ¦ Require trusted previous account marker metadata | ansible.builtin.assert | True |  |
| Execution switch ¦ Read the trusted previous account marker | ansible.builtin.slurp | True |  |
| Execution switch ¦ Verify previous rootless account ownership | ansible.builtin.assert | True |  |
| Execution switch ¦ Check previous system service state | ansible.builtin.command | True |  |
| Execution switch ¦ Check previous user service state | ansible.builtin.command | True |  |
| Execution switch ¦ Record previous service state | ansible.builtin.set_fact | False |  |
| Execution switch ¦ Verify previous service state check succeeded | ansible.builtin.assert | False |  |
| Execution switch ¦ Block automatic revival of the previous writer | ansible.builtin.include_tasks | False |  |
| Execution switch ¦ Stop previous system service | ansible.builtin.systemd_service | True |  |
| Execution switch ¦ Stop previous user service | ansible.builtin.systemd_service | True |  |
| Execution switch ¦ Remove stopped previous rootful container | ansible.builtin.include_tasks | True |  |
| Execution switch ¦ Prove the previous writer is absent | ansible.builtin.command | False |  |
| Execution switch ¦ Start service with new execution settings | block | False |  |
| Execution switch ¦ Refresh groups with both writers still guarded | ansible.builtin.include_tasks | True |  |
| Execution switch ¦ Release the replacement after verifying previous absence | ansible.builtin.include_tasks | False |  |
| Execution switch ¦ Start new system service | ansible.builtin.command | True |  |
| Execution switch ¦ Start new user service | ansible.builtin.command | True |  |
| Execution switch ¦ Verify new system service | ansible.builtin.command | True |  |
| Execution switch ¦ Verify new user service | ansible.builtin.command | True |  |
| Execution switch ¦ Confirm new service started successfully | ansible.builtin.assert | False |  |
| Execution switch ¦ Check old generated files | ansible.builtin.stat | False |  |
| Execution switch ¦ Read old generated files | ansible.builtin.slurp | True |  |
| Execution switch ¦ Verify old files are Ansible-managed before deletion | ansible.builtin.assert | False |  |
| Execution switch ¦ Report previous network kept because ownership is unverified | ansible.builtin.debug | True |  |
| Execution switch ¦ Check previous system network service | ansible.builtin.command | True |  |
| Execution switch ¦ Check previous user network service | ansible.builtin.command | True |  |
| Execution switch ¦ Verify previous network service check succeeded | ansible.builtin.assert | True |  |
| Execution switch ¦ Stop previous system network service | ansible.builtin.systemd_service | True |  |
| Execution switch ¦ Stop previous user network service | ansible.builtin.systemd_service | True |  |
| Execution switch ¦ Check previous managed network | ansible.builtin.command | True |  |
| Execution switch ¦ Remove unused previous managed network | ansible.builtin.command | True |  |
| Execution switch ¦ Verify previous managed network was removed | ansible.builtin.command | True |  |
| Execution switch ¦ Confirm previous managed network is gone | ansible.builtin.assert | True |  |
| Execution switch ¦ Remove old Ansible-managed generated files | ansible.builtin.file | True |  |
| Execution switch ¦ Reload previous systemd manager | ansible.builtin.systemd_service | True |  |
| Execution switch ¦ Reload previous user systemd manager | ansible.builtin.command | True |  |
| Execution switch ¦ Retire the old guard with the old definition absent | ansible.builtin.include_tasks | False |  |

#### File: tasks/validate_definitions.yml

| Name | Module | Has Conditions | Comments |
| ---- | ------ | -------------- | -------- |
| Podman services ¦ Validate explicit bootstrap definitions | ansible.builtin.set_fact | False | Loading this role also registers its filters for independent bootstrap calls. |









#### Dependencies

No dependencies specified.
<!-- DOCSIBLE END -->
