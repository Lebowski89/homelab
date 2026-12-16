<!-- DOCSIBLE START -->

# 📃 Role overview

## app_state_backup





| Field                | Value           |
|--------------------- |-----------------|
| Readme update        | 2026/12/16 |








### Defaults

**These are static variables with lower priority**

#### File: defaults/main.yml

| Var          | Type         | Value       |
|--------------|--------------|-------------|
| [app_state_backup_side](defaults/main.yml#L2)   | str |  |    
| [app_state_backup_stream](defaults/main.yml#L3)   | str |  |    
| [app_state_backup_profile](defaults/main.yml#L4)   | str |  |    
| [app_state_backup_schedule_enabled](defaults/main.yml#L5)   | bool | `False` |    
| [app_state_backup_wake_system](defaults/main.yml#L6)   | bool | `False` |    
| [app_state_backup_primary_ready_wait_seconds](defaults/main.yml#L7)   | int | `0` |    
| [app_state_backup_mirror_wait_seconds](defaults/main.yml#L8)   | int | `0` |    
| [app_state_backup_private_dir](defaults/main.yml#L9)   | str |  |    
| [app_state_backup_metrics_dir](defaults/main.yml#L10)   | str | `/var/lib/node_exporter/textfile_collector` |    
| [app_state_backup_capacity_path](defaults/main.yml#L11)   | str |  |    
| [app_state_backup_secondary_sftp_host](defaults/main.yml#L12)   | str |  |    
| [app_state_backup_retention](defaults/main.yml#L13)   | dict | `{}` |    
| [app_state_backup_retention.**daily**](defaults/main.yml#L14)   | int | `14` |    
| [app_state_backup_retention.**weekly**](defaults/main.yml#L15)   | int | `8` |    
| [app_state_backup_retention.**monthly**](defaults/main.yml#L16)   | int | `12` |    
| [app_state_backup_schedules](defaults/main.yml#L17)   | dict | `{}` |    
| [app_state_backup_schedules.**publish**](defaults/main.yml#L18)   | str | `*-*-* 04:40:00` |    
| [app_state_backup_schedules.**mirror**](defaults/main.yml#L19)   | str | `*-*-* 07:10:00` |    
| [app_state_backup_schedules.**maintain**](defaults/main.yml#L20)   | str | `Sun *-*-* 09:10:00` |    
| [app_state_backup_schedules.**restore**](defaults/main.yml#L21)   | str | `*-*-01 11:10:00` |    
| [app_state_backup_restore_sample](defaults/main.yml#L22)   | list | `[]` |    
| [app_state_backup_restore_sample.**0**](defaults/main.yml#L23)   | str | `receipt.json` |    
| [app_state_backup_restore_sample.**1**](defaults/main.yml#L24)   | str | `databases` |    
| [app_state_backup_restore_sample.**2**](defaults/main.yml#L25)   | str | `root/opt/plex/Library/Application Support/Plex Media Server/Preferences.xml` |    
| [app_state_backup_restore_sample.**3**](defaults/main.yml#L26)   | str | `root/opt/technitium-recovery` |    
| [app_state_backup_transport_keys](defaults/main.yml#L27)   | list | `[]` |    
| [app_state_backup_transport_keys.**0**](defaults/main.yml#L28)   | str | `ssh-backup` |    





### Tasks


#### File: tasks/main.yml

| Name | Module | Has Conditions |
| ---- | ------ | -------------- |
| Validate app-state backup placement and configuration | ansible.builtin.assert | False |
| Record applicable backup operations | ansible.builtin.set_fact | False |
| Validate backup credential file names | ansible.builtin.assert | False |
| Validate offline credential bundle before installing backup jobs | ansible.builtin.assert | True |
| Validate repository endpoints without disclosing credentials | ansible.builtin.assert | True |
| Install supported Restic package | ansible.builtin.package | False |
| Verify Restic supports scripted repository operations | ansible.builtin.command | True |
| Create private backup directories | ansible.builtin.file | False |
| Install backup controller | ansible.builtin.copy | False |
| Install Fedora capture and restore tools | ansible.builtin.copy | True |
| Install credential and transport files from the offline backup bundle | ansible.builtin.copy | True |
| Write non-secret backup job configuration | ansible.builtin.copy | True |
| Install backup service units | ansible.builtin.template | False |
| Install backup timer units | ansible.builtin.template | False |
| Reload systemd for changed backup units | ansible.builtin.systemd_service | True |
| Apply the explicit backup scheduling choice | ansible.builtin.systemd_service | True |









#### Dependencies

No dependencies specified.
<!-- DOCSIBLE END -->
