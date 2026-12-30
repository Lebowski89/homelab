<!-- DOCSIBLE START -->

# 📃 Role overview

## system





| Field                | Value           |
|--------------------- |-----------------|
| Readme update        | 2026/12/30 |








### Defaults

**These are static variables with lower priority**

#### File: defaults/main.yml

| Var          | Type         | Value       |
|--------------|--------------|-------------|
| [system_packages_enabled](defaults/main.yml#L3)   | bool | `True` |    
| [system_log_capacity_enabled](defaults/main.yml#L5)   | bool | `False` |    
| [system_journal_only_enabled](defaults/main.yml#L7)   | bool | `False` |    
| [system_alloy_journal_probe_enabled](defaults/main.yml#L9)   | bool | `False` |    
| [system_sysctl_enabled](defaults/main.yml#L10)   | bool | `True` |    
| [system_limits_enabled](defaults/main.yml#L11)   | bool | `True` |    
| [system_guest_agent_enabled](defaults/main.yml#L12)   | bool | `True` |    
| [system_extra_packages](defaults/main.yml#L13)   | list | `[]` |    
| [system_package_cache_valid_time](defaults/main.yml#L14)   | int | `3600` |    
| [system_storage_zfs_enabled](defaults/main.yml#L18)   | bool | `False` |    
| [system_storage_zfs_arc_max_mib](defaults/main.yml#L19)   | int | `512` |    
| [system_storage_zfs_repository](defaults/main.yml#L20)   | str | `zfs-2.4-kmod` |    
| [system_storage_groups](defaults/main.yml#L21)   | dict | `{}` |    
| [system_storage_nfs_exports](defaults/main.yml#L22)   | list | `[]` |    
| [system_storage_boot_enabled](defaults/main.yml#L25)   | bool | `False` |    
| [system_storage_boot_pools](defaults/main.yml#L26)   | list | `[]` |    
| [system_storage_boot_mounts](defaults/main.yml#L27)   | list | `[]` |    
| [system_storage_boot_before_units](defaults/main.yml#L28)   | list | `[]` |    
| [system_storage_boot_device_wait_seconds](defaults/main.yml#L29)   | int | `30` |    
| [system_storage_boot_helper_path](defaults/main.yml#L30)   | str | `/usr/local/libexec/skynet-storage-boot` |    
| [system_storage_boot_config_path](defaults/main.yml#L31)   | str | `/etc/skynet-storage-boot.json` |    
| [system_storage_boot_unit_name](defaults/main.yml#L32)   | str | `skynet-storage-boot.service` |    
| [system_storage_optional_boot_enabled](defaults/main.yml#L35)   | bool | `False` |    
| [system_storage_optional_boot_pools](defaults/main.yml#L36)   | list | `[]` |    
| [system_storage_optional_boot_mounts](defaults/main.yml#L37)   | list | `[]` |    
| [system_storage_optional_boot_before_units](defaults/main.yml#L38)   | list | `[]` |    
| [system_storage_optional_boot_device_wait_seconds](defaults/main.yml#L39)   | int | `30` |    
| [system_storage_optional_boot_config_path](defaults/main.yml#L40)   | str | `/etc/skynet-storage-optional-boot.json` |    
| [system_storage_optional_boot_unit_name](defaults/main.yml#L41)   | str | `skynet-storage-optional-boot.service` |    
| [system_storage_optional_boot_timer_name](defaults/main.yml#L42)   | str | `skynet-storage-optional-boot.timer` |    
| [system_storage_optional_boot_timer_on_boot_sec](defaults/main.yml#L43)   | str | `15s` |    
| [system_storage_sftp_receivers](defaults/main.yml#L46)   | list | `[]` |    
| [system_storage_sftp_receivers_state_path](defaults/main.yml#L47)   | str | `/etc/skynet-storage-sftp-receivers.json` |    
| [system_storage_nfsd_settings](defaults/main.yml#L51)   | dict | `{}` |    
| [system_storage_nfsd_config_path](defaults/main.yml#L52)   | str | `/etc/nfs.conf.d/90-skynet-plex.conf` |    
| [system_storage_nfsd_legacy_dropin_path](defaults/main.yml#L53)   | str | `/etc/systemd/system/nfs-server.service.d/90-skynet-plex.conf` |    
| [system_sysctl_file](defaults/main.yml#L56)   | str | `/etc/sysctl.d/99-ubuntu-tuning.conf` |    
| [system_limits_file](defaults/main.yml#L57)   | str | `/etc/security/limits.d/99-ubuntu.conf` |    
| [system_limits](defaults/main.yml#L58)   | list | `[]` |    
| [system_limits.**0**](defaults/main.yml#L59)   | dict | `{}` |    
| [system_limits.0.**domain**](defaults/main.yml#L59)   | str | `*` |    
| [system_limits.0.**type**](defaults/main.yml#L60)   | str | `-` |    
| [system_limits.0.**item**](defaults/main.yml#L61)   | str | `nofile` |    
| [system_limits.0.**value**](defaults/main.yml#L62)   | int | `100000` |    
| [system_swap_enabled](defaults/main.yml#L66)   | bool | `False` |    
| [system_swap_path](defaults/main.yml#L67)   | str | `/swapfile` |    
| [system_swap_size_mb](defaults/main.yml#L68)   | int | `2048` |    
| [system_nic_interfaces](defaults/main.yml#L71)   | dict | `{}` |    
| [system_nic_migrate_legacy](defaults/main.yml#L73)   | bool | `False` |    
| [system_updates_upgrade](defaults/main.yml#L76)   | bool | `True` |    
| [system_updates_autoremove](defaults/main.yml#L77)   | bool | `False` |    
| [system_updates_autoclean](defaults/main.yml#L78)   | bool | `False` |    
| [system_resolved_enabled](defaults/main.yml#L82)   | bool | `False` |    
| [system_resolved_disable_stub](defaults/main.yml#L83)   | bool | `False` |    
| [system_resolved_manage_resolv_conf](defaults/main.yml#L84)   | str | `{{ system_resolved_disable_stub }}` |    
| [system_resolved_manage_nsswitch](defaults/main.yml#L85)   | str | `{{ ansible_facts.pkg_mgr ¦ default('') == 'apt' }}` |    
| [system_resolved_nsswitch_path](defaults/main.yml#L86)   | str | `/etc/nsswitch.conf` |    
| [system_resolved_nsswitch_backup](defaults/main.yml#L87)   | bool | `True` |    
| [system_resolved_nsswitch_hosts_line](defaults/main.yml#L88)   | str | `hosts:          files resolve [!UNAVAIL=return] dns` |    
| [system_resolved_packages](defaults/main.yml#L89)   | str | `{{ ['libnss-resolve'] if ansible_facts.pkg_mgr == 'apt' else ['systemd-resolved'] }}` |    
| [system_resolved_service_name](defaults/main.yml#L90)   | str | `systemd-resolved` |    
| [system_resolved_config_dir](defaults/main.yml#L91)   | str | `/etc/systemd/resolved.conf.d` |    
| [system_resolved_dropin_path](defaults/main.yml#L92)   | str | `{{ system_resolved_config_dir }}/99-skynet.conf` |    
| [system_resolved_resolv_conf_path](defaults/main.yml#L93)   | str | `/etc/resolv.conf` |    
| [system_resolved_resolv_conf_target](defaults/main.yml#L94)   | str | `<multiline value: folded_strip>` |    
| [system_resolved_fallback_dns](defaults/main.yml#L98)   | list | `[]` |    
| [system_resolved_fallback_dns.**0**](defaults/main.yml#L98)   | str | `1.1.1.1` |    
| [system_resolved_fallback_dns.**1**](defaults/main.yml#L98)   | str | `9.9.9.9` |    
| [system_resolved_cleanup_dropins](defaults/main.yml#L99)   | str | `{{ ['/etc/systemd/resolved.conf.d/no-stub-listener.conf'] if ansible_facts.pkg_mgr == 'apt' else [] }}` |    
| [system_apt_environment](defaults/main.yml#L101)   | dict | `{}` |    
| [system_apt_environment.**DEBIAN_FRONTEND**](defaults/main.yml#L102)   | str | `noninteractive` |    
| [system_apt_environment.**DEBIAN_PRIORITY**](defaults/main.yml#L103)   | str | `critical` |    
| [system_sysctl_settings](defaults/main.yml#L105)   | dict | `{}` |    
| [system_sysctl_settings.fs.inotify.**max_user_watches**](defaults/main.yml#L106)   | int | `524288` |    
| [system_sysctl_settings.net.core.**default_qdisc**](defaults/main.yml#L107)   | str | `fq` |    
| [system_sysctl_settings.net.core.**rmem_max**](defaults/main.yml#L108)   | int | `67108864` |    
| [system_sysctl_settings.net.core.**somaxconn**](defaults/main.yml#L109)   | int | `4096` |    
| [system_sysctl_settings.net.core.**wmem_max**](defaults/main.yml#L110)   | int | `67108864` |    
| [system_sysctl_settings.net.ipv4.conf.all.**accept_redirects**](defaults/main.yml#L111)   | int | `0` |    
| [system_sysctl_settings.net.ipv4.conf.all.**accept_source_route**](defaults/main.yml#L112)   | int | `0` |    
| [system_sysctl_settings.net.ipv4.conf.all.**secure_redirects**](defaults/main.yml#L113)   | int | `0` |    
| [system_sysctl_settings.net.ipv4.**tcp_congestion_control**](defaults/main.yml#L114)   | str | `bbr` |    
| [system_sysctl_settings.net.ipv4.**tcp_fin_timeout**](defaults/main.yml#L115)   | int | `10` |    
| [system_sysctl_settings.net.ipv4.**tcp_max_syn_backlog**](defaults/main.yml#L116)   | int | `30000` |    
| [system_sysctl_settings.net.ipv4.**tcp_max_tw_buckets**](defaults/main.yml#L117)   | int | `2000000` |    
| [system_sysctl_settings.net.ipv4.**tcp_mtu_probing**](defaults/main.yml#L118)   | int | `1` |    
| [system_sysctl_settings.net.ipv4.**tcp_rfc1337**](defaults/main.yml#L119)   | int | `1` |    
| [system_sysctl_settings.net.ipv4.**tcp_rmem**](defaults/main.yml#L120)   | str | `4096 87380 33554432` |    
| [system_sysctl_settings.net.ipv4.**tcp_sack**](defaults/main.yml#L121)   | int | `1` |    
| [system_sysctl_settings.net.ipv4.**tcp_slow_start_after_idle**](defaults/main.yml#L122)   | int | `0` |    
| [system_sysctl_settings.net.ipv4.**tcp_tw_reuse**](defaults/main.yml#L123)   | int | `2` |    
| [system_sysctl_settings.net.ipv4.**tcp_window_scaling**](defaults/main.yml#L124)   | int | `1` |    
| [system_sysctl_settings.net.ipv4.**tcp_wmem**](defaults/main.yml#L125)   | str | `4096 87380 33554432` |    
| [system_sysctl_settings.net.ipv4.**udp_rmem_min**](defaults/main.yml#L126)   | int | `8192` |    
| [system_sysctl_settings.net.ipv4.**udp_wmem_min**](defaults/main.yml#L127)   | int | `8192` |    
| [system_sysctl_settings.net.ipv4.neigh.default.**gc_thresh1**](defaults/main.yml#L128)   | int | `1024` |    
| [system_sysctl_settings.net.ipv4.neigh.default.**gc_thresh2**](defaults/main.yml#L129)   | int | `2048` |    
| [system_sysctl_settings.net.ipv4.neigh.default.**gc_thresh3**](defaults/main.yml#L130)   | int | `4096` |    
| [system_sysctl_settings.vm.**dirty_background_ratio**](defaults/main.yml#L131)   | int | `10` |    
| [system_sysctl_settings.vm.**dirty_ratio**](defaults/main.yml#L132)   | int | `15` |    
| [system_sysctl_settings.vm.**swappiness**](defaults/main.yml#L133)   | int | `10` |    


### Vars

**These are variables with higher priority**
#### File: vars/Debian.yml

| Var          | Type         | Value       |
|--------------|--------------|-------------|
| [system_platform_packages](vars/Debian.yml#L2)   | list | `[]` |    
| [system_platform_packages.**0**](vars/Debian.yml#L3)   | str | `python3` |    
| [system_platform_packages.**1**](vars/Debian.yml#L4)   | str | `python3-apt` |    
| [system_platform_packages.**2**](vars/Debian.yml#L5)   | str | `ca-certificates` |    
| [system_platform_packages.**3**](vars/Debian.yml#L6)   | str | `curl` |    
| [system_platform_packages.**4**](vars/Debian.yml#L7)   | str | `wget` |    
| [system_platform_packages.**5**](vars/Debian.yml#L8)   | str | `git` |    
| [system_platform_packages.**6**](vars/Debian.yml#L9)   | str | `jq` |    
| [system_platform_packages.**7**](vars/Debian.yml#L10)   | str | `rsync` |    
| [system_platform_packages.**8**](vars/Debian.yml#L11)   | str | `logrotate` |    
| [system_platform_packages.**9**](vars/Debian.yml#L12)   | str | `nano` |    
| [system_platform_packages.**10**](vars/Debian.yml#L13)   | str | `unzip` |    
| [system_platform_packages.**11**](vars/Debian.yml#L14)   | str | `tree` |    
| [system_platform_packages.**12**](vars/Debian.yml#L15)   | str | `lsof` |    
#### File: vars/RedHat.yml

| Var          | Type         | Value       |
|--------------|--------------|-------------|
| [system_platform_packages](vars/RedHat.yml#L4)   | list | `[]` |    
| [system_platform_packages.**0**](vars/RedHat.yml#L5)   | str | `python3` |    
| [system_platform_packages.**1**](vars/RedHat.yml#L6)   | str | `ca-certificates` |    
| [system_platform_packages.**2**](vars/RedHat.yml#L7)   | str | `wget` |    
| [system_platform_packages.**3**](vars/RedHat.yml#L8)   | str | `git` |    
| [system_platform_packages.**4**](vars/RedHat.yml#L9)   | str | `jq` |    
| [system_platform_packages.**5**](vars/RedHat.yml#L10)   | str | `rsync` |    
| [system_platform_packages.**6**](vars/RedHat.yml#L11)   | str | `logrotate` |    
| [system_platform_packages.**7**](vars/RedHat.yml#L12)   | str | `nano` |    
| [system_platform_packages.**8**](vars/RedHat.yml#L13)   | str | `unzip` |    
| [system_platform_packages.**9**](vars/RedHat.yml#L14)   | str | `tree` |    
| [system_platform_packages.**10**](vars/RedHat.yml#L15)   | str | `lsof` |    


### Tasks


#### File: tasks/cleanup.yml

| Name | Module | Has Conditions | Comments |
| ---- | ------ | -------------- | -------- |
| System cleanup ¦ Inspect legacy NIC tuning files | ansible.builtin.stat | False | Preserve legacy settings by default. Only an explicit, validated replacement
may retire the exact unit and generated script previously owned by ubuntu. |
| System cleanup ¦ Read regular legacy NIC tuning files | ansible.builtin.slurp | True |  |
| System cleanup ¦ Identify unchanged role-owned NIC tuning | ansible.builtin.set_fact | False |  |
| System cleanup ¦ Require an explicit verified transition before replacing a legacy tuner | ansible.builtin.assert | True |  |
| System cleanup ¦ Disable unchanged legacy NIC tuning | ansible.builtin.systemd_service | True |  |
| System cleanup ¦ Remove unchanged legacy NIC tuning files | ansible.builtin.file | True |  |
| System cleanup ¦ Report preserved legacy NIC tuning | ansible.builtin.debug | True |  |

#### File: tasks/limits.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| System ¦ Retire blanket memlock rules from the old role-owned file | ansible.builtin.lineinfile | False |
| System ¦ Configure login-session limits | community.general.pam_limits | False |

#### File: tasks/logging.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| System ¦ Resolve the Ubuntu cloud-init package split | ansible.builtin.include_tasks | True |
| System ¦ Configure the journal and its local consumers | ansible.builtin.import_tasks | False |
| System ¦ Create the host logrotate timer drop-in directory | ansible.builtin.file | False |
| System ¦ Configure the 15-minute logrotate check | ansible.builtin.copy | False |
| System ¦ Install the independent Traefik rotation units | ansible.builtin.copy | False |
| System ¦ Load logging units even when retrying an unchanged deployment | ansible.builtin.systemd_service | True |
| System ¦ Enable and start both logrotate schedules | ansible.builtin.systemd_service | True |

#### File: tasks/logging_alloy_probe.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| System ¦ Install the journal probe | ansible.builtin.copy | False |
| System ¦ Install the journal probe units | ansible.builtin.copy | False |
| System ¦ Enable the independent journal probe | ansible.builtin.systemd_service | True |

#### File: tasks/logging_cloud_init.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| System ¦ Inspect both cloud-init rotation definitions | ansible.builtin.stat | False |
| System ¦ Check package conffile records for the duplicate | block | True |
| System ¦ Read dpkg ownership and obsolete status | ansible.builtin.command | False |
| System ¦ Require an unmodified obsolete rule and its installed replacement | ansible.builtin.assert | False |
| System ¦ Remove only the verified obsolete cloud-init rotation definition | ansible.builtin.file | False |

#### File: tasks/logging_journal.yml

| Name | Module | Has Conditions | Comments |
| ---- | ------ | -------------- | -------- |
| System ¦ Create the journal configuration drop-in directory | ansible.builtin.file | False |  |
| System ¦ Configure persistent journal storage limits | ansible.builtin.copy | False |  |
| System ¦ Retire the previous managed journal drop-in | ansible.builtin.file | False |  |
| System ¦ Read effective journal configuration before retiring syslog | ansible.builtin.command | True |  |
| System ¦ Require the managed forwarding setting to win | ansible.builtin.assert | True |  |
| System ¦ Compare installed journal settings with the last applied copy | ansible.builtin.stat | False |  |
| System ¦ Apply persistent journal limits | ansible.builtin.systemd_service | True |  |
| System ¦ Flush the journal to persistent storage | ansible.builtin.command | True | Flush is idempotent and creates persistent storage when needed. |
| System ¦ Record journal configuration only after activation and flush | ansible.builtin.copy | True |  |
| System ¦ Discover the local syslog service | ansible.builtin.service_facts | True |  |
| System ¦ Inspect active and retained rsyslog rotation configurations | ansible.builtin.stat | True |  |
| System ¦ Retain the legacy rotation configuration without running its reopen hook | block | True |  |
| System ¦ Require an unconflicted legacy rotation file | ansible.builtin.assert | False |  |
| System ¦ Preserve the exact legacy rule outside logrotate's include directory | ansible.builtin.copy | False |  |
| System ¦ Remove the saved legacy rule from logrotate scheduling | ansible.builtin.file | False |  |
| System ¦ Retire redundant syslog storage after activating journald | ansible.builtin.systemd_service | True |  |
| System ¦ Configure the independent native Alloy journal probe | ansible.builtin.import_tasks | True |  |

#### File: tasks/main.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| System ¦ Validate platform and feature selection | ansible.builtin.include_tasks | False |  |
| System ¦ Install baseline packages | ansible.builtin.include_tasks | True |  |
| System ¦ Configure explicitly enabled ZFS storage | ansible.builtin.include_tasks | True |  |
| System ¦ Configure exact-GUID ZFS boot import and mount sequencing | ansible.builtin.include_tasks | True |  |
| System ¦ Configure isolated optional daily-use ZFS boot import and mount sequencing | ansible.builtin.include_tasks | True |  |
| System ¦ Retire disabled optional daily-use ZFS boot automation | ansible.builtin.include_tasks | True |  |
| System ¦ Correct the nfsd configuration location when declared | ansible.builtin.include_tasks | True |  |
| System ¦ Retire removed restricted ZFS backup SFTP receivers | ansible.builtin.include_tasks | False |  |
| System ¦ Configure restricted ZFS backup SFTP receivers | ansible.builtin.include_tasks | True |  |
| System ¦ Configure kernel settings | ansible.builtin.include_tasks | True |  |
| System ¦ Bound persistent logs and schedule rotation checks | ansible.builtin.include_tasks | True |  |
| System ¦ Configure login-session limits | ansible.builtin.include_tasks | True |  |
| System ¦ Configure explicitly enabled emergency swap | ansible.builtin.include_tasks | True |  |
| System ¦ Configure optional host resolver | ansible.builtin.include_tasks | True |  |
| System ¦ Configure explicitly selected NIC settings | ansible.builtin.include_tasks | False |  |
| System ¦ Inspect legacy NIC tuning and explicit transition | ansible.builtin.include_tasks | False |  |
| System ¦ Perform explicitly requested package maintenance | ansible.builtin.include_tasks | True |  |

#### File: tasks/nic.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| System NIC ¦ Inspect existing role persistence | ansible.builtin.stat | False |
| System NIC ¦ Configure selected devices and retire removed selections | block | True |
| System NIC ¦ Inspect persistence artifact ownership | ansible.builtin.stat | False |
| System NIC ¦ Read existing regular persistence artifacts | ansible.builtin.slurp | True |
| System NIC ¦ Refuse unrelated persistence artifacts | ansible.builtin.assert | True |
| System NIC ¦ Install inspection tools using APT | ansible.builtin.apt | True |
| System NIC ¦ Install inspection tools using DNF | ansible.builtin.dnf | True |
| System NIC ¦ Validate all selected hardware and capabilities before changes | ansible.builtin.command | True |
| System NIC ¦ Record completed preflight | ansible.builtin.set_fact | False |
| System NIC ¦ Transition the former role-owned tuner explicitly | ansible.builtin.include_tasks | False |
| System NIC ¦ Escape selected interface instance names | ansible.builtin.command | False |
| System NIC ¦ Inspect enabled instances | ansible.builtin.find | False |
| System NIC ¦ Disable removed interface selections without resetting hardware | ansible.builtin.systemd_service | True |
| System NIC ¦ Ensure NetworkManager dispatcher directory exists | ansible.builtin.file | False |
| System NIC ¦ Write shared settings and persistence | ansible.builtin.template | False |
| System NIC ¦ Enable device-bound instances | ansible.builtin.systemd_service | True |
| System NIC ¦ Apply configuration changes or repair detected drift | ansible.builtin.systemd_service | True |
| System NIC ¦ Explain check-mode hardware verification boundary | ansible.builtin.debug | True |

#### File: tasks/packages.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| System ¦ Install APT baseline packages | ansible.builtin.apt | True |
| System ¦ Install DNF baseline packages | ansible.builtin.dnf | True |
| System ¦ Install QEMU Guest Agent for virtual machines | block | True |
| System ¦ Install guest agent using APT | ansible.builtin.apt | True |
| System ¦ Install guest agent using DNF | ansible.builtin.dnf | True |
| System ¦ Enable and start QEMU Guest Agent | ansible.builtin.systemd_service | True |

#### File: tasks/resolved.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| System resolver ¦ Validate the direct task entry point | ansible.builtin.import_tasks | False |
| System resolver ¦ Install APT resolver packages | ansible.builtin.apt | True |
| System resolver ¦ Install RPM resolver packages | ansible.builtin.dnf | True |
| System resolver ¦ Preview RPM setup without runtime or file mutations | ansible.builtin.debug | True |
| System resolver ¦ Configure the selected resolver | ansible.builtin.include_tasks | True |

#### File: tasks/resolved_configure.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| System resolver ¦ Ensure systemd-resolved is enabled and running | ansible.builtin.systemd_service | False |
| System resolver ¦ Verify the declared NSS provider without external DNS | ansible.builtin.command | True |
| System resolver ¦ Ensure resolved config directory exists | ansible.builtin.file | False |
| System resolver ¦ Remove stale unmanaged resolved drop-ins | ansible.builtin.file | True |
| System resolver ¦ Configure systemd-resolved drop-in | ansible.builtin.copy | False |
| System resolver ¦ Apply DNS stub listener changes before dependent services | ansible.builtin.meta | True |
| System resolver ¦ Republish NetworkManager DNS after resolver changes | ansible.builtin.command | True |
| System resolver ¦ Verify the active stub before relying on its output | block | True |
| System resolver ¦ Read the running resolver process after configuration | ansible.builtin.command | False |
| System resolver ¦ Read the configured stub socket owners | community.general.listen_ports_facts | False |
| System resolver ¦ Require both stub protocols to belong to the selected resolver | ansible.builtin.assert | False |
| System resolver ¦ Inspect the resolved output before changing the link | ansible.builtin.stat | True |
| System resolver ¦ Require usable output before changing resolver ownership | ansible.builtin.assert | True |
| System resolver ¦ Reinspect resolver ownership immediately before replacement | ansible.builtin.stat | True |
| System resolver ¦ Retain a changed resolver owner during preparation | ansible.builtin.assert | True |
| System resolver ¦ Point resolv.conf at the selected resolved output | ansible.builtin.file | True |
| System resolver ¦ Ensure NSS uses systemd-resolved before plain DNS | ansible.builtin.lineinfile | True |

#### File: tasks/resolved_rpm_validate.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| System resolver ¦ Preserve RPM NSS and require a usable resolver target | ansible.builtin.assert | False |
| System resolver ¦ Resolve this invocation's unit and NSS requirement | ansible.builtin.set_fact | False |
| System resolver ¦ Inspect installed package ownership | ansible.builtin.package_facts | False |
| System resolver ¦ Require explicit ownership for Fedora's initial package transition | ansible.builtin.assert | True |
| System resolver ¦ Read the existing service ownership | ansible.builtin.service_facts | False |
| System resolver ¦ Require the existing NetworkManager publisher | ansible.builtin.assert | False |
| System resolver ¦ Inspect the active DNS publisher without activation | ansible.builtin.command | False |
| System resolver ¦ Require resolved to be the selected DNS publisher | ansible.builtin.assert | False |
| System resolver ¦ Inspect the resolver path without following links | ansible.builtin.stat | False |
| System resolver ¦ Require a root-owned resolver path before adoption | ansible.builtin.assert | False |
| System resolver ¦ Read the existing regular resolver file | ansible.builtin.slurp | True |
| System resolver ¦ Refuse another resolver owner's file or link | ansible.builtin.assert | False |
| System resolver ¦ Inspect NSS before disabling or bypassing the stub | ansible.builtin.slurp | True |
| System resolver ¦ Require split DNS through the existing NSS policy | ansible.builtin.assert | True |
| System resolver ¦ Inspect the current resolver process | ansible.builtin.command | True |
| System resolver ¦ Inspect socket ownership before enabling the stub | community.general.listen_ports_facts | True |
| System resolver ¦ Reject another owner of the stub addresses | ansible.builtin.assert | True |

#### File: tasks/resolved_validate.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| System resolver ¦ Validate platform and independent management flags | ansible.builtin.assert | False |
| System resolver ¦ Inspect image-based deployment before direct imports | ansible.builtin.stat | False |
| System resolver ¦ Reject image-based deployment before mutation | ansible.builtin.assert | False |
| System resolver ¦ Validate RPM ownership before baseline or resolver changes | ansible.builtin.include_tasks | True |

#### File: tasks/storage.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| Storage ¦ Trust the published OpenZFS EL10 signing key | ansible.builtin.rpm_key | False |  |
| Storage ¦ Check for the official repository configuration | ansible.builtin.stat | False |  |
| Storage ¦ Install the official OpenZFS release package | ansible.builtin.dnf | True |  |
| Storage ¦ Disable the default DKMS repository | community.general.ini_file | True |  |
| Storage ¦ Install the selected signed kernel module and utilities | ansible.builtin.dnf | True |  |
| Storage ¦ Persist the OpenZFS ARC limit | ansible.builtin.copy | False |  |
| Storage ¦ Load ZFS at boot | ansible.builtin.copy | False |  |
| Storage ¦ Load ZFS now | community.general.modprobe | True |  |
| Storage ¦ Inspect the user-space and running kernel module versions | ansible.builtin.command | True |  |
| Storage ¦ Reject disagreement between OpenZFS utilities and the loaded module | ansible.builtin.assert | True |  |
| Storage ¦ Read the active ARC limit | ansible.builtin.command | True |  |
| Storage ¦ Reconcile the live ARC limit without unloading ZFS | ansible.builtin.shell | True |  |
| Storage ¦ Install the exact ZFS mount check | ansible.builtin.copy | False |  |
| Storage ¦ Ensure the approved storage groups exist | ansible.builtin.group | False |  |
| Storage ¦ Configure native read-only NFS exports | ansible.builtin.include_tasks | True |  |
| Storage ¦ Retire previously managed exports when the list is empty | ansible.builtin.include_tasks | True |  |

#### File: tasks/storage_backup_receiver.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Storage backup receiver ¦ Preview the restricted receiver changes | ansible.builtin.debug | True |
| Storage backup receiver ¦ Apply restricted receiver configuration | block | True |
| Storage backup receiver ¦ Ensure the receiver ownership marker directory exists | ansible.builtin.file | True |
| Storage backup receiver ¦ Record validated receiver ownership before provisioning | ansible.builtin.copy | False |
| Storage backup receiver ¦ Ensure SELinux policy tooling is present | ansible.builtin.dnf | False |
| Storage backup receiver ¦ Install exact ZFS mount guard | ansible.builtin.copy | False |
| Storage backup receiver ¦ Ensure SELinux directory exists | ansible.builtin.file | False |
| Storage backup receiver ¦ Install scoped receiver SELinux policy source | ansible.builtin.copy | False |
| Storage backup receiver ¦ Inspect loaded SELinux policy modules | ansible.builtin.command | False |
| Storage backup receiver ¦ Load the scoped receiver SELinux type | ansible.builtin.command | True |
| Storage backup receiver ¦ Label each listening port for sshd | community.general.seport | False |
| Storage backup receiver ¦ Verify the exact dataset is mounted | ansible.builtin.command | False |
| Storage backup receiver ¦ Ensure each dedicated primary group exists | ansible.builtin.group | False |
| Storage backup receiver ¦ Ensure each dedicated SFTP account is locked and nologin | ansible.builtin.user | False |
| Storage backup receiver ¦ Keep each approved chroot ancestor root-owned and closed to group/world writes | ansible.builtin.file | False |
| Storage backup receiver ¦ Keep each chroot root root-owned and closed to group/world writes | ansible.builtin.file | False |
| Storage backup receiver ¦ Create only the dedicated writable repository directory | ansible.builtin.file | False |
| Storage backup receiver ¦ Declare SELinux context for each chroot parent | community.general.sefcontext | False |
| Storage backup receiver ¦ Declare SELinux context for each chroot root | community.general.sefcontext | False |
| Storage backup receiver ¦ Declare SELinux context for each repository tree | community.general.sefcontext | False |
| Storage backup receiver ¦ Restore only the chroot parent label | community.general.serestorecon | False |
| Storage backup receiver ¦ Restore labels inside each isolated chroot | community.general.serestorecon | False |
| Storage backup receiver ¦ Ensure dedicated receiver configuration directories exist | ansible.builtin.file | False |
| Storage backup receiver ¦ Generate an independent host key when absent | ansible.builtin.command | False |
| Storage backup receiver ¦ Restrict host private key permissions | ansible.builtin.file | False |
| Storage backup receiver ¦ Keep host public key readable without exposing private material | ansible.builtin.file | False |
| Storage backup receiver ¦ Install only the approved client public key | ansible.builtin.copy | False |
| Storage backup receiver ¦ Install restricted sshd configuration | ansible.builtin.template | False |
| Storage backup receiver ¦ Install isolated receiver units | ansible.builtin.template | False |
| Storage backup receiver ¦ Validate effective sshd configuration before starting | ansible.builtin.command | False |
| Storage backup receiver ¦ Permit only approved source addresses through firewalld | ansible.posix.firewalld | False |
| Storage backup receiver ¦ Apply queued systemd changes | ansible.builtin.meta | False |
| Storage backup receiver ¦ Build the installed receiver convergence manifest | ansible.builtin.set_fact | False |
| Storage backup receiver ¦ Inspect installed receiver files for convergence | ansible.builtin.stat | False |
| Storage backup receiver ¦ Calculate desired receiver configuration fingerprints | ansible.builtin.set_fact | False |
| Storage backup receiver ¦ Read each previously converged receiver fingerprint | ansible.builtin.command | False |
| Storage backup receiver ¦ Converge each running listener with its installed configuration | ansible.builtin.systemd_service | False |
| Storage backup receiver ¦ Record converged receiver configuration fingerprints | ansible.builtin.copy | False |

#### File: tasks/storage_backup_receiver_retire.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Storage backup receiver retirement ¦ Validate retirement inputs before inspection | ansible.builtin.assert | False |
| Storage backup receiver retirement ¦ Inspect the receiver state marker | ansible.builtin.stat | False |
| Storage backup receiver retirement ¦ Preview obsolete receiver retirement | ansible.builtin.debug | True |
| Storage backup receiver retirement ¦ Retire obsolete receiver access safely | block | True |
| Storage backup receiver retirement ¦ Require a root-owned regular state marker | ansible.builtin.assert | False |
| Storage backup receiver retirement ¦ Read previously recorded receiver declarations | ansible.builtin.slurp | False |
| Storage backup receiver retirement ¦ Decode the recorded receiver declarations | ansible.builtin.set_fact | False |
| Storage backup receiver retirement ¦ Validate the recorded receiver declarations before changes | ansible.builtin.assert | False |
| Storage backup receiver retirement ¦ Compute desired and retired receiver declarations | ansible.builtin.set_fact | False |
| Storage backup receiver retirement ¦ Inspect retired receiver unit files before stopping | ansible.builtin.stat | False |
| Storage backup receiver retirement ¦ Inspect retired receiver unit state before stopping | ansible.builtin.command | False |
| Storage backup receiver retirement ¦ Require readable systemd state for retired receiver units | ansible.builtin.assert | False |
| Storage backup receiver retirement ¦ Stop and disable loaded retired receiver units | ansible.builtin.systemd_service | True |
| Storage backup receiver retirement ¦ Inspect retired receiver unit state after stopping | ansible.builtin.command | False |
| Storage backup receiver retirement ¦ Require no active or queued retired receiver listener | ansible.builtin.assert | False |
| Storage backup receiver retirement ¦ Remove retired receiver unit config and keys | ansible.builtin.file | False |
| Storage backup receiver retirement ¦ Remove obsolete repository SELinux mappings | community.general.sefcontext | False |
| Storage backup receiver retirement ¦ Remove obsolete sshd port labels when unused | community.general.seport | False |
| Storage backup receiver retirement ¦ Withdraw obsolete receiver firewalld allowances | ansible.posix.firewalld | False |
| Storage backup receiver retirement ¦ Reload systemd after removing retired receiver units | ansible.builtin.systemd_service | True |
| Storage backup receiver retirement ¦ Update the receiver state marker after retirement | ansible.builtin.copy | True |
| Storage backup receiver retirement ¦ Remove the receiver state marker when none remain | ansible.builtin.file | True |

#### File: tasks/storage_backup_receiver_validate.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Storage backup receiver ¦ Validate the declared receiver list | ansible.builtin.assert | False |
| Storage backup receiver ¦ Validate every receiver security boundary | ansible.builtin.assert | False |
| Storage backup receiver ¦ Reject duplicate receivers and ports | ansible.builtin.assert | False |
| Storage backup receiver ¦ Inspect the shared /mnt ancestor before receiver provisioning | ansible.builtin.stat | False |
| Storage backup receiver ¦ Require a root-owned non-writable /mnt ancestor | ansible.builtin.assert | False |

#### File: tasks/storage_boot.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Storage boot ¦ Preview the managed boot sequence in check mode | ansible.builtin.debug | True |
| Storage boot ¦ Install exact-GUID import and mount sequencer | block | True |
| Storage boot ¦ Ensure helper directory exists | ansible.builtin.file | False |
| Storage boot ¦ Install exact-GUID helper | ansible.builtin.copy | False |
| Storage boot ¦ Write reviewed boot configuration | ansible.builtin.copy | False |
| Storage boot ¦ Install boot sequencing unit | ansible.builtin.template | False |
| Storage boot ¦ Flush the boot unit reload before starting the unit | ansible.builtin.meta | False |
| Storage boot ¦ Enable and run the idempotent storage boot check | ansible.builtin.systemd_service | False |

#### File: tasks/storage_boot_validate.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Storage boot ¦ Validate exact pool and dataset selections before changes | ansible.builtin.assert | False |
| Storage boot ¦ Validate declared exact GUID pools | ansible.builtin.assert | False |
| Storage boot ¦ Reject duplicate pool and device selections | ansible.builtin.assert | False |
| Storage boot ¦ Validate declared exact dataset mounts | ansible.builtin.assert | False |
| Storage boot ¦ Require read-only mounts for read-only pools | ansible.builtin.assert | False |
| Storage boot ¦ Reject duplicate dataset mounts | ansible.builtin.assert | False |
| Storage boot ¦ Validate explicit startup ordering units | ansible.builtin.assert | False |

#### File: tasks/storage_nfs.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Storage ¦ Install the native NFS server | ansible.builtin.dnf | False |
| Storage ¦ Verify each export resides on its intended ZFS mount | ansible.builtin.command | True |
| Storage ¦ Ensure NFS configuration directories exist | ansible.builtin.file | False |
| Storage ¦ Install the NFS mount guard | ansible.builtin.template | False |
| Storage ¦ Publish restricted read-only exports | ansible.builtin.template | False |
| Storage ¦ Reconcile the NFS service | ansible.builtin.systemd_service | True |
| Storage ¦ Reconcile active exports through the guarded unit | ansible.builtin.systemd_service | True |
| Storage ¦ Clear superseded export withdrawal after applying the new exports | ansible.builtin.file | True |

#### File: tasks/storage_nfs_conf.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Storage NFS configuration ¦ Preview the scoped nfsd configuration correction | ansible.builtin.debug | True |
| Storage NFS configuration ¦ Apply the scoped nfsd configuration correction | block | True |
| Storage NFS configuration ¦ Ensure nfs.conf.d directory exists | ansible.builtin.file | False |
| Storage NFS configuration ¦ Install nfsd settings in the supported directory | ansible.builtin.template | False |
| Storage NFS configuration ¦ Remove the misplaced systemd drop-in | ansible.builtin.file | False |
| Storage NFS configuration ¦ Validate the effective nfsd config without restarting NFS | ansible.builtin.command | False |
| Storage NFS configuration ¦ Apply queued systemd reload | ansible.builtin.meta | False |
| Storage NFS configuration ¦ Finalize the changed-state result | ansible.builtin.debug | True |

#### File: tasks/storage_nfs_conf_validate.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Storage NFS configuration ¦ Validate nfsd settings and target paths | ansible.builtin.assert | False |

#### File: tasks/storage_nfs_retire.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Storage ¦ Identify previously managed NFS configuration | ansible.builtin.stat | False |
| Storage ¦ Retire the role-owned NFS export declarations | block | True |
| Storage ¦ Checkpoint export withdrawal before changing files | ansible.builtin.copy | False |
| Storage ¦ Remove the managed export file | ansible.builtin.file | False |
| Storage ¦ Reconcile configured exports without starting NFS | ansible.builtin.command | True |
| Storage ¦ Remove the retired mount guard | ansible.builtin.file | False |
| Storage ¦ Load the NFS unit without the retired guard | ansible.builtin.systemd_service | True |
| Storage ¦ Clear the completed withdrawal checkpoint | ansible.builtin.file | True |

#### File: tasks/storage_optional_boot.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Storage optional boot ¦ Preview the managed optional boot sequence in check mode | ansible.builtin.debug | True |
| Storage optional boot ¦ Install isolated optional pool import and mount timer | block | True |
| Storage optional boot ¦ Ensure helper directory exists | ansible.builtin.file | False |
| Storage optional boot ¦ Install exact-GUID helper | ansible.builtin.copy | False |
| Storage optional boot ¦ Write reviewed optional boot configuration | ansible.builtin.copy | False |
| Storage optional boot ¦ Install optional boot service unit | ansible.builtin.template | False |
| Storage optional boot ¦ Install optional boot trigger timer unit | ansible.builtin.template | False |
| Storage optional boot ¦ Flush the optional boot unit reload before starting units | ansible.builtin.meta | False |
| Storage optional boot ¦ Enable and start the optional boot trigger timer | ansible.builtin.systemd_service | False |
| Storage optional boot ¦ Run the idempotent optional storage boot check | ansible.builtin.systemd_service | False |

#### File: tasks/storage_optional_boot_retire.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Storage optional boot ¦ Inspect optional boot timer unit file | ansible.builtin.stat | False |
| Storage optional boot ¦ Inspect optional boot service unit file | ansible.builtin.stat | False |
| Storage optional boot ¦ Inspect optional boot configuration file | ansible.builtin.stat | False |
| Storage optional boot ¦ Inspect optional boot pending reload marker file | ansible.builtin.stat | False |
| Storage optional boot ¦ Validate and retire managed optional boot artifacts | block | True |
| Storage optional boot ¦ Require existing optional boot artifacts to be regular files | ansible.builtin.assert | True |
| Storage optional boot ¦ Slurp optional boot timer unit file when present | ansible.builtin.slurp | True |
| Storage optional boot ¦ Slurp optional boot service unit file when present | ansible.builtin.slurp | True |
| Storage optional boot ¦ Slurp optional boot configuration file when present | ansible.builtin.slurp | True |
| Storage optional boot ¦ Slurp optional boot pending reload marker when present | ansible.builtin.slurp | True |
| Storage optional boot ¦ Verify optional boot timer content markers | ansible.builtin.assert | True |
| Storage optional boot ¦ Verify optional boot service content markers | ansible.builtin.assert | True |
| Storage optional boot ¦ Verify optional boot configuration content markers | ansible.builtin.assert | True |
| Storage optional boot ¦ Verify optional boot pending reload marker content | ansible.builtin.assert | True |
| Storage optional boot ¦ Reject pending reload marker path collision | ansible.builtin.assert | False |
| Storage optional boot ¦ Require root-owned mode and ownership for existing artifacts | ansible.builtin.assert | True |
| Storage optional boot ¦ Preview validated disabled optional boot retirement in check mode | ansible.builtin.debug | True |
| Storage optional boot ¦ Inspect optional boot service state before retirement | ansible.builtin.command | True |
| Storage optional boot ¦ Require optional boot service idle and unqueued before retirement | ansible.builtin.assert | True |
| Storage optional boot ¦ Disable and stop only the optional boot timer unit | ansible.builtin.systemd_service | True |
| Storage optional boot ¦ Inspect optional boot service state after stopping the timer | ansible.builtin.command | True |
| Storage optional boot ¦ Require optional boot service idle and unqueued after timer stop | ansible.builtin.assert | True |
| Storage optional boot ¦ Record pending systemd reload marker before unlinking units | ansible.builtin.copy | True |
| Storage optional boot ¦ Remove verified optional boot artifacts non-recursively | ansible.builtin.command | True |
| Storage optional boot ¦ Complete pending systemd reload after unlinking optional boot unit files | ansible.builtin.systemd_service | True |
| Storage optional boot ¦ Remove pending systemd reload marker after successful daemon reload | ansible.builtin.command | True |

#### File: tasks/storage_optional_boot_validate.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Storage optional boot ¦ Validate optional boot inputs before changes | ansible.builtin.assert | False |
| Storage optional boot ¦ Validate declared optional pools | ansible.builtin.assert | False |
| Storage optional boot ¦ Reject duplicate optional pool and device selections | ansible.builtin.assert | False |
| Storage optional boot ¦ Validate declared optional dataset mounts | ansible.builtin.assert | False |
| Storage optional boot ¦ Require read-only mounts for read-only optional pools | ansible.builtin.assert | False |
| Storage optional boot ¦ Reject duplicate optional dataset mounts | ansible.builtin.assert | False |
| Storage optional boot ¦ Validate optional startup ordering units | ansible.builtin.assert | False |
| Storage optional boot ¦ Reject overlap with core storage boot configuration | ansible.builtin.assert | True |
| Storage optional boot ¦ Reject nested or overlapping cross-scope mountpoints | ansible.builtin.assert | True |

#### File: tasks/storage_validate.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Storage ¦ Validate the host and OpenZFS inputs | ansible.builtin.assert | False |
| Storage ¦ Validate restricted read-only export declarations | ansible.builtin.assert | False |
| Storage ¦ Validate the dedicated storage group allocations | ansible.builtin.assert | False |
| Storage ¦ Check existing allocations by group name and numeric GID | ansible.builtin.command | False |

#### File: tasks/swap.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| PostgreSQL emergency swap ¦ Discover active swap sources | ansible.builtin.command | False |
| PostgreSQL emergency swap ¦ Discover persistent swap sources | ansible.builtin.command | False |
| PostgreSQL emergency swap ¦ Normalize discovered swap sources | ansible.builtin.set_fact | False |
| PostgreSQL emergency swap ¦ Identify administrator-provided swap | ansible.builtin.set_fact | False |
| PostgreSQL emergency swap ¦ Inspect managed path | ansible.builtin.stat | False |
| PostgreSQL emergency swap ¦ Inspect existing managed path signature | ansible.builtin.command | True |
| PostgreSQL emergency swap ¦ Refuse to overwrite an unrelated managed path | ansible.builtin.assert | True |
| PostgreSQL emergency swap ¦ Preserve administrator-provided swap | ansible.builtin.debug | True |
| PostgreSQL emergency swap ¦ Reconcile managed swap file | block | True |
| PostgreSQL emergency swap ¦ Allocate managed file | ansible.builtin.command | False |
| PostgreSQL emergency swap ¦ Protect managed file | ansible.builtin.file | True |
| PostgreSQL emergency swap ¦ Format newly allocated file | ansible.builtin.command | True |
| PostgreSQL emergency swap ¦ Persist managed file | ansible.builtin.lineinfile | False |
| PostgreSQL emergency swap ¦ Activate managed file | ansible.builtin.command | True |
| PostgreSQL emergency swap ¦ Report safe check-mode plan | ansible.builtin.debug | True |

#### File: tasks/sysctl.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| System ¦ Remove retired keys only from the role-owned sysctl file | ansible.builtin.lineinfile | False |
| System ¦ Persist shared kernel settings | ansible.posix.sysctl | False |

#### File: tasks/updates.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| System updates ¦ Upgrade installed APT packages | ansible.builtin.apt | True |
| System updates ¦ Upgrade installed DNF packages | ansible.builtin.dnf | True |
| System updates ¦ Remove unused APT dependencies when requested | ansible.builtin.apt | True |
| System updates ¦ Clean obsolete APT cache when requested | ansible.builtin.apt | True |
| System updates ¦ Remove unused DNF dependencies when requested | ansible.builtin.dnf | True |

#### File: tasks/validate.yml

| Name | Module | Has Conditions | Tags |
| ---- | ------ | -------------- | -----|
| System ¦ Inspect image-based deployment marker | ansible.builtin.stat | False |  |
| System ¦ Reject unsupported platforms before changes | ansible.builtin.assert | False |  |
| System ¦ Validate boolean feature flags | ansible.builtin.assert | False |  |
| System ¦ Validate enabled storage before baseline changes | ansible.builtin.include_tasks | True |  |
| System ¦ Validate exact-GUID storage boot schema before baseline changes | ansible.builtin.include_tasks | True |  |
| System ¦ Validate optional storage boot schema before baseline changes | ansible.builtin.include_tasks | True |  |
| System ¦ Validate disabled optional storage boot retirement safety before baseline changes | ansible.builtin.assert | True |  |
| System ¦ Validate nfsd configuration before baseline changes | ansible.builtin.include_tasks | True |  |
| System ¦ Validate restricted backup SFTP receiver schema before baseline changes | ansible.builtin.include_tasks | True |  |
| System ¦ Reject unsupported cache maintenance | ansible.builtin.assert | True |  |
| System ¦ Validate optional resolver support | ansible.builtin.import_tasks | True |  |
| System ¦ Validate swap inputs before discovery | ansible.builtin.assert | True |  |
| System NIC ¦ Validate interface selection mapping | ansible.builtin.assert | False |  |
| System NIC ¦ Validate selected names and independent boolean settings | ansible.builtin.assert | False |  |
| System NIC ¦ Reset preflight result for this role invocation | ansible.builtin.set_fact | False |  |
| System ¦ Select native package list | ansible.builtin.include_vars | False |  |









#### Dependencies

No dependencies specified.
<!-- DOCSIBLE END -->
