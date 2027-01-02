"""Execute the real role decisions with controller-side, stateful fake host operations."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, StrictUndefined

REPO = Path(__file__).resolve().parents[2]
ANSIBLE = shutil.which(str(Path(sys.executable).with_name("ansible-playbook")))
pytestmark = pytest.mark.integration


def _instrument_system_tasks(tasks):
    modules = {
        "apt",
        "uri",
        "community.general.sefcontext",
        "community.general.serestorecon",
        "community.general.seport",
        "ansible.posix.firewalld",
        "community.general.listen_ports_facts",
        "community.general.modprobe",
        "get_url",
        "unarchive",
        "rpm_key",
        "yum_repository",
        "deb822_repository",
        "package_facts",
        "group",
        "user",
        "template",
        "tempfile",
        "script",
        "find",
        "dnf",
        "command",
        "stat",
        "slurp",
        "file",
        "copy",
        "lineinfile",
        "systemd_service",
        "systemd",
        "setup",
        "service_facts",
        "wait_for",
        "ansible.posix.sysctl",
        "community.general.pam_limits",
        "community.docker.docker_swarm",
        "community.docker.docker_network",
        "community.docker.docker_network_info",
        "community.docker.docker_node",
    }

    for task in tasks:
        for branch in ("block", "rescue", "always"):
            _instrument_system_tasks(task.get(branch, []))
        for module in modules:
            key = module if "." in module else f"ansible.builtin.{module}"
            if key in task:
                task["fixture_operation"] = {"module": module, "options": task.pop(key)}
        if task.get("ansible.builtin.include_role", {}).get("name") == "systemd_jobs":
            task["fixture_operation"] = {"module": "include_role", "options": task.pop("ansible.builtin.include_role")}
        if isinstance(task.get("ansible.builtin.include_tasks"), dict) and task["ansible.builtin.include_tasks"].get("file", "").startswith(
            "sub_tasks/"
        ):
            include = task["ansible.builtin.include_tasks"]
            if include["file"] not in {
                "sub_tasks/backup_prerequisites.yml",
                "sub_tasks/install.yml",
                "sub_tasks/swarm.yml",
                "sub_tasks/install/etcd.yml",
                "sub_tasks/install/patroni.yml",
                "sub_tasks/backup_remote_setup.yml",
            }:
                task["fixture_operation"] = {"module": "include_tasks", "options": task.pop("ansible.builtin.include_tasks")}


@pytest.fixture(scope="session")
def system_fixture_template(tmp_path_factory):
    """Prepare immutable role/action inputs once; never run Ansible in this tree."""
    tmp_path = tmp_path_factory.mktemp("system-fixture-template")
    roles = tmp_path / "roles"
    fixture_roles = ("system", "postgres", "postgres_exporter", "docker", "podman", "service_common", "service_firewall")
    for role in fixture_roles:
        shutil.copytree(REPO / "ansible/roles" / role, roles / role, ignore=shutil.ignore_patterns("__pycache__"))
    # Preserve the common role's canonical placement dependency in this copy.
    (tmp_path / "filter_plugins").mkdir()
    shutil.copyfile(REPO / "ansible/filter_plugins/service_catalog.py", tmp_path / "filter_plugins/service_catalog.py")
    for role in fixture_roles:
        # Only PostgreSQL's entry point and the moved dependency file are selected.
        paths = list((roles / role / "tasks").rglob("*.yml")) + list((roles / role / "handlers").glob("*.yml"))
        for path in paths:
            tasks = yaml.safe_load(path.read_text())
            _instrument_system_tasks(tasks)
            path.write_text(yaml.safe_dump(tasks, sort_keys=False))
    plugins = tmp_path / "action_plugins"
    plugins.mkdir()
    (plugins / "fixture_operation.py").write_text("""from ansible.plugins.action import ActionBase
from ansible.template import trust_as_template
import base64, fnmatch, hashlib, json, re
from pathlib import Path
class ActionModule(ActionBase):
    def run(self, tmp=None, task_vars=None):
        v = task_vars
        module, options = self._task.args['module'], self._task.args['options'] or {}
        record = {'module': module, 'options': options, 'environment': self._task.environment,
                  'no_log': self._task.no_log, 'diff': self._task.diff}
        if module == 'copy' and options.get('src') == 'docker-iptables-compat.conf':
            record['content'] = (Path(v['role_path']) / 'files' / options['src']).read_text()
        if module == 'copy' and options.get('dest') == '/etc/docker/daemon.json':
            record['content'] = options['content']
        if module == 'copy' and options.get('dest') == '/etc/modules-load.d/40-skynet-netavark-iptables.conf':
            record['content'] = options['content']
        if module == 'copy' and options.get('dest') == v.get('system_resolved_dropin_path', '/etc/systemd/resolved.conf.d/99-skynet.conf'):
            record['content'] = options['content']
        if module == 'template' and options.get('src') in (
            'rootful-dns.conf.j2', 'shared.network.j2', 'patroni.yml.j2', 'etcd.default.j2', 'patroni-rpm.conf.j2',
            'postgres_exporter.service.j2', 'password.j2', 'environment.j2'):
            expression = "{{ lookup('ansible.builtin.template', " + repr(options['src']) + ") }}"
            content = self._templar.template(trust_as_template(expression))
            if self._task.no_log and options['src'] in ('password.j2', 'environment.j2'):
                record['content_digest'] = hashlib.sha256(content.encode()).hexdigest()
            else:
                record['content'] = content
        with open(v['fixture_record'], 'a') as output:
            output.write(json.dumps(record, default=str) + '\\n')
        state_path = Path(v['fixture_state'])
        state = json.loads(state_path.read_text())
        result = {'changed': False, 'rc': 0, 'stdout': '', 'stdout_lines': []}
        if module == 'tempfile':
            counter = state.get('fixture_tempfile_counter', 0) + 1
            state['fixture_tempfile_counter'] = counter
            parent = Path(options.get('path', '/tmp'))
            result['path'] = str(parent / (options.get('prefix', '.ansible-') + f'fixture-{counter}'))
            result['changed'] = True
            state_path.write_text(json.dumps(state))
            return result
        if module == 'script':
            command_text = str(options.get('cmd', ''))
            if 'apply_remote_configuration.py' in command_text:
                result['stdout'] = 'POSTGRES_BACKUP_REMOTE_CONFIGURATION=UNCHANGED'
            elif 'transition_restore_validation_workspace.py' in command_text:
                result['stdout'] = 'POSTGRES_BACKUP_RESTORE_VALIDATION_TRANSITION=COMPLETE'
            else:
                result['stdout'] = ''
            result['stdout_lines'] = [result['stdout']] if result['stdout'] else []
            return result
        journal_settings = '/etc/systemd/journald.conf.d/zz-skynet-storage.conf'
        journal_receipt = '/var/lib/skynet-journald-storage.applied'
        syslog_rule = '/etc/logrotate.d/rsyslog'
        retained_syslog_rule = '/etc/rsyslog.logrotate.skynet-retired'
        nfs_checkpoint = '/etc/.skynet-storage-nfs-retirement-pending'
        if module == 'copy' and options.get('dest') == nfs_checkpoint:
            record['content'] = options['content']
        if module == 'systemd_service' and options.get('daemon_reload') and v.get('fixture_fail_nfs_daemon_reload', False):
            return dict(result, failed=True, msg='fixture-interrupted-nfs-daemon-reload')
        if module == 'stat' and options.get('path') in (syslog_rule, retained_syslog_rule):
            content = v.get('fixture_syslog_rules', {}).get(options['path'])
            return dict(result, stat={'exists': False} if content is None else {
                'exists': True, 'isreg': True, 'uid': 0, 'checksum': hashlib.sha1(content.encode()).hexdigest()})
        if module == 'command' and options.get('argv') == ['/usr/bin/systemd-analyze', 'cat-config', 'systemd/journald.conf']:
            return dict(result, stdout_lines=['ForwardToSyslog=yes', 'ForwardToSyslog=no'] + v.get('fixture_journal_overrides', []))
        if module == 'copy' and options.get('dest') in (journal_settings, journal_receipt):
            files = state.setdefault('journal_files', {})
            content = options.get('content') if options['dest'] == journal_settings else files[journal_settings]
            result['changed'] = files.get(options['dest']) != content
            if not self._play_context.check_mode:
                files[options['dest']] = content
                state_path.write_text(json.dumps(state))
            return result
        if module == 'stat' and options.get('path') in (journal_settings, journal_receipt):
            content = state.get('journal_files', {}).get(options['path'])
            return dict(result, stat={'exists': False} if content is None else
                        {'exists': True, 'checksum': hashlib.sha1(content.encode()).hexdigest()})
        if v.get('fixture_firewall_dependencies', False):
            if module == 'file' and options.get('state') == 'absent':
                result['changed'] = options['path'] in v.get('fixture_files', {})
            if module == 'command' and options['argv'][-3:-1] == ['remove', '--backend']:
                result['stdout'] = json.dumps({'changed': True})
            if module == 'systemd_service' and not self._play_context.check_mode:
                if options.get('state') == 'stopped':
                    state.setdefault('stopped_units', []).append(options['name'])
                    if options['name'] == 'skynet-worker-backend-firewall.service' and state.get('docker_requires_guard'):
                        state['docker_running'] = False
                if options.get('daemon_reload'):
                    state['docker_requires_guard'] = False
        if module in ('apt', 'dnf') and options.get('name') == 'qemu-guest-agent' and v.get('fixture_guest_agent_failure', False):
            return dict(result, failed=True, rc=1, msg='fixture-agent-failure')
        if module == 'dnf' and 'systemd-resolved' in options.get('name', []):
            if not self._play_context.check_mode:
                state['resolver_package_installed'] = True
                # Fedora's initial posttrans can replace the standard link.
                if v['fixture_facts']['distribution'] == 'Fedora' and 'systemd-resolved' not in v.get('fixture_packages', {}):
                    state.setdefault('resolver_links', {})['/etc/resolv.conf'] = '/run/systemd/resolve/stub-resolv.conf'
        if module == 'dnf' and isinstance(options.get('name'), list):
            if 'python3-docker' in options['name']:
                result['changed'] = not state.get('docker_sdk', False)
                if not self._play_context.check_mode:
                    state['docker_sdk'] = True
            # Fedora's unversioned RPMs obsolete the bare PGDG names. Qualified
            # name.arch requests select the real versioned package instead.
            for spec in options['name']:
                match = re.fullmatch(r'(postgresql[0-9]+(?:-server|-contrib)?)(?:[.](x86_64|aarch64))?', spec)
                if match:
                    name = match[1]
                    if v.get('fixture_postgres_wrong_provider', False) or (
                        v['fixture_facts']['distribution'] == 'Fedora' and not match[2]
                    ):
                        name = re.sub(r'[0-9]+', '', name)
                    result['changed'] |= name not in state.get('postgres_packages', [])
                    if not self._play_context.check_mode and name not in state.get('postgres_packages', []):
                        state.setdefault('postgres_packages', []).append(name)
        if module == 'dnf' and str(options.get('name', '')).startswith('kernel-modules-extra-'):
            if v.get('fixture_kernel_package_unavailable', False):
                return dict(result, failed=True, rc=1, msg='fixture-running-kernel-package-unavailable')
            # Reproduce Ansible DNF4's older-NEVRA no-op when a newer kernel
            # supplement is installed. An exact uname-r capability must still
            # install its missing provider alongside that newer version.
            skip_older = (options.get('use_backend') == 'dnf4'
                          and v.get('fixture_newer_kernel_supplement', False)
                          and 'uname-r = ' not in options['name'])
            skip_older = skip_older or v.get('fixture_kernel_install_noop', False)
            result['changed'] = not state.get('docker_addrtype_available', False) and not skip_older
            if not self._play_context.check_mode and not skip_older:
                state['docker_addrtype_available'] = True
        if module == 'community.docker.docker_swarm' and v.get('fixture_require_docker_sdk', False):
            if not state.get('docker_sdk', False):
                return dict(result, failed=True, msg='fixture-missing-docker-sdk')
            result['changed'] = not state.get('swarm_active', False)
            if not self._play_context.check_mode:
                state['swarm_active'] = True
        if module == 'setup':
            if 'ansible_selinux' in options.get('filter', []):
                result['ansible_facts'] = {'ansible_selinux': v.get('fixture_selinux', {'status': 'enabled'}),
                    'ansible_distribution': v['fixture_facts']['distribution'], 'ansible_pkg_mgr': v['fixture_facts']['pkg_mgr']}
            else:
                result['ansible_facts'] = dict(v['fixture_facts'])
                if 'selinux' in options.get('gather_subset', []):
                    result['ansible_facts']['selinux'] = v.get('fixture_selinux', {'status': 'enabled'})
        elif module == 'service_facts':
            result['ansible_facts'] = {'services': v.get('fixture_services', {})}
            if state.get('docker_started', False):
                result['ansible_facts']['services']['docker.service'] = {'state': 'running'}
            if state.get('resolver_started', False):
                result['ansible_facts']['services'][v.get('system_resolved_unit', 'systemd-resolved.service')] = {'state': 'running'}
        elif module == 'community.general.listen_ports_facts':
            started = state.get('resolver_started', False) or v.get('fixture_services', {}).get('systemd-resolved.service', {}).get('state') == 'running'
            listeners = [{'address': '127.0.0.53%lo', 'port': 53, 'pid': 777}] if started else []
            listeners = v.get('fixture_resolver_ports', listeners)
            result['ansible_facts'] = {'tcp_listen': listeners, 'udp_listen': listeners}
        elif module in ('community.general.sefcontext', 'community.general.serestorecon'):
            key = 'policy_contexts' if module.endswith('sefcontext') else 'restored_contexts'
            value = options.get('target', options.get('path'))
            result['changed'] = value not in state.get(key, [])
            if not self._play_context.check_mode and result['changed']:
                state.setdefault(key, []).append(value)
        elif module == 'package_facts':
            result['ansible_facts'] = {'packages': v.get('fixture_packages', {})}
            result['ansible_facts']['packages'].update({name: [{'version': 'fixture'}] for name in state.get('postgres_packages', [])})
            if state.get('resolver_package_installed', False):
                result['ansible_facts']['packages']['systemd-resolved'] = [{'version': 'fixture'}]
        elif module == 'template' or (module == 'copy' and 'content' in record):
            if options.get('dest') == '/etc/docker/daemon.json' and v.get('fixture_docker_config_invalid', False):
                return dict(result, failed=True, msg='fixture-dockerd-validation-failed')
            if 'content' in record or 'content_digest' in record:
                path = options['dest']
                content = record.get('content', record.get('content_digest'))
                previous = state.get('podman_files', {}).get(path, v.get('fixture_files', {}).get(path))
                result['changed'] = previous != content
                if not self._play_context.check_mode:
                    state.setdefault('podman_files', {})[path] = content
            else:
                result['changed'] = v.get('fixture_nic_artifacts_changed', False)
        elif module == 'copy' and options.get('dest', '').endswith('/postgres_exporter'):
            path, source = options['dest'], options['src']
            result['changed'] = state.get('exporter_binaries', {}).get(path) != source
            if not self._play_context.check_mode:
                state.setdefault('exporter_binaries', {})[path] = source
        elif module == 'find':
            if str(options.get('paths', '')).startswith(('/etc/containers', '/root/.config/containers')):
                files = dict(v.get('fixture_files', {}), **state.get('podman_files', {}))
                result['files'] = [{'path': path, 'isreg': path not in v.get('fixture_symlinks', []),
                                    'islnk': path in v.get('fixture_symlinks', [])}
                                   for path in files if str(Path(path).parent) == options['paths']
                                   and fnmatch.fnmatch(Path(path).name, options['patterns'])
                                   and Path(path).name != options.get('excludes')]
            else:
                result['files'] = [{'path': '/etc/systemd/system/multi-user.target.wants/' + unit} for unit in v.get('fixture_nic_enabled', [])]
        elif module == 'file' and options.get('path', '').endswith(('/40-skynet-docker-compat.conf', '/40-skynet-netavark-iptables.conf')) and options.get('state') == 'absent':
            result['changed'] = options['path'] in state.get('podman_files', {})
            if not self._play_context.check_mode:
                state.get('podman_files', {}).pop(options['path'], None)
        elif module == 'file' and options.get('state') == 'absent' and options['path'] in (
            nfs_checkpoint, '/etc/exports.d/skynet-storage.exports',
            '/etc/systemd/system/nfs-server.service.d/50-skynet-storage.conf'
        ):
            result['changed'] = options['path'] in state.get('podman_files', {})
            if not self._play_context.check_mode:
                state.get('podman_files', {}).pop(options['path'], None)
        elif module == 'file' and options.get('state') == 'link' and options.get('path', options.get('dest')) == v.get('system_resolved_resolv_conf_path', '/etc/resolv.conf'):
            path = options.get('path', options.get('dest'))
            previous = state.get('resolver_links', {}).get(path, v.get('fixture_link_targets', {}).get(path))
            result['changed'] = previous != options['src']
            if not self._play_context.check_mode:
                state.setdefault('resolver_links', {})[path] = options['src']
        elif module == 'stat':
            path = options['path']
            exists = v.get('fixture_ostree', False) if path == '/run/ostree-booted' else False
            if path == v.get('system_swap_path', '/swapfile'):
                exists = state.get('exists', False)
            if path in v.get('fixture_files', {}):
                exists = True
            if path in state.get('podman_files', {}):
                exists = True
            directory = path in v.get('fixture_directories', [])
            exists = exists or directory
            result['stat'] = {'exists': exists, 'isdir': directory, 'islnk': path in v.get('fixture_symlinks', []), 'isreg': exists and not directory,
                              'path': path, 'executable': exists, 'size': state.get('size', 2048 * 1024 * 1024)}
            link = state.get('resolver_links', {}).get(path, v.get('fixture_link_targets', {}).get(path))
            if link:
                result['stat'].update(exists=True, islnk=True, isreg=False, lnk_source=link)
            if path == v.get('system_resolved_resolv_conf_path', '/etc/resolv.conf'):
                result['stat'].update(uid=v.get('fixture_file_owners', {}).get(path, 0),
                                      mode=v.get('fixture_file_modes', {}).get(path, '0644'))
                content = state.get('resolver_foreign_file', v.get('fixture_files', {}).get(path, ''))
                if result['stat']['isreg']:
                    result['stat']['checksum'] = hashlib.sha1(content.encode()).hexdigest()
        elif module == 'slurp':
            path = options['src']
            content = state['podman_files'][path] if path in state.get('podman_files', {}) else v['fixture_files'][path]
            result['content'] = base64.b64encode(content.encode()).decode()
        elif module == 'uri':
            if options['url'].endswith('/info') and 'fixture_docker_selinux' in v:
                enabled = state.get('docker_selinux_active', v['fixture_docker_selinux'])
                result.update(status=200, json={'SecurityOptions': ['name=selinux'] if enabled else [],
                              'Swarm': {'LocalNodeState': v.get('fixture_docker_swarm_state', 'inactive')}})
            elif options['url'].endswith('/containers/json'):
                result.update(status=200, json=v.get('fixture_docker_containers', []))
            elif options.get('method') == 'POST':
                state['swarm_active'] = True
                state['swarm_role'] = 'manager' if 'tags_swarm_manager' in v['group_names'] else 'worker'
                state['swarm_availability'] = options['body']['Availability']
                result.update(status=200, changed=True)
            elif '/nodes/' in options['url']:
                result.update(status=404 if v.get('fixture_other_swarm', False) else 200,
                              json={'Spec': {'Role': state.get('swarm_role', v.get('fixture_swarm_existing_role', 'manager'))}})
            else:
                # This one-host fixture serves both delegated primary and local requests.
                primary = sum(json.loads(line)['module'] == 'uri'
                              for line in Path(v['fixture_record']).read_text().splitlines()) == 1
                active = primary or state.get('swarm_active', False)
                result.update(status=200, json={'Swarm': {
                    'LocalNodeState': 'active' if active else 'inactive',
                    'ControlAvailable': primary or state.get('swarm_role') == 'manager',
                    'NodeID': 'fixture-node' if active else ''}})
        elif module == 'command':
            argv = options['argv']
            command = argv[0]
            if command == 'busctl':
                assert '--auto-start=no' in argv
                result['stdout'] = 's "' + v.get('fixture_resolver_dns_mode', 'default') + '"'
            elif command == 'nmcli' and v.get('fixture_resolver_owner_changes', False):
                state['resolver_foreign_file'] = '# resolv.conf generated by another owner'
            elif command == 'getent' and argv[1] == 'group':
                group = v.get('fixture_storage_groups', {}).get(argv[-1])
                result.update(rc=0 if group else 2, stdout=group or '', stdout_lines=[group] if group else [])
            elif command == 'getent' and argv[1:4] == ['-s', 'resolve', 'hosts']:
                result['rc'] = 2 if v.get('fixture_resolver_nss_missing', False) else 0
                result['stdout'] = '127.0.0.1 localhost' if result['rc'] == 0 else ''
            elif command == 'systemctl' and '--property=MainPID' in argv:
                result['stdout'] = '777'
            elif argv[:3] == ['systemctl', 'show', 'docker.service']:
                result['stdout'] = v.get('fixture_docker_exec_start',
                    '{ path=/usr/bin/dockerd ; argv[]=/usr/bin/dockerd -H fd:// --containerd=/run/containerd/containerd.sock ; }')
            elif command == 'printenv':
                result['stdout'] = v.get('fixture_provider_environment', '')
                result['rc'] = 0 if result['stdout'] else 1
            elif command == 'ps':
                result['stdout'] = '\\n'.join(str(uid) for uid in v.get('fixture_conmon_uids', []))
                result['rc'] = 0 if result['stdout'] else 1
            elif command in ('iptables', 'ip6tables', 'iptables-save', 'ip6tables-save', 'iptables-restore', 'ip6tables-restore'):
                backend = 'legacy' if command == v.get('fixture_legacy_compat_tool') else 'nf_tables'
                result['stdout'] = command + ' v1.8.11 (' + backend + ')'
            elif argv[:3] == ['systemctl', 'show', 'patroni.service']:
                config = v.get('fixture_patroni_unit_config', '/etc/patroni/patroni.yml')
                fragment = v.get('fixture_patroni_unit_fragment', '/usr/lib/systemd/system/patroni.service')
                environment = v.get('fixture_patroni_unit_environment', 'MALLOC_ARENA_MAX=1')
                envfiles = v.get('fixture_patroni_unit_envfiles', '/etc/patroni_env.conf (ignore_errors=yes)')
                passed = v.get('fixture_patroni_unit_pass_environment', '')
                result['stdout_lines'] = [
                    'ExecStart={ path=/usr/bin/patroni ; argv[]=/usr/bin/patroni ' + config + ' ; ignore_errors=no ; }',
                    'FragmentPath=' + fragment, 'Environment=' + environment,
                    'PassEnvironment=' + passed, 'EnvironmentFiles=' + envfiles]
                result['stdout'] = '\\n'.join(result['stdout_lines'])
            elif command.endswith('/restic') and argv[-1] == 'version':
                result['stdout'] = v.get('fixture_restic_version', 'restic 0.19.1 compiled with fixture')
            elif command.endswith('/postgres') and argv[-1] == '--version':
                result['stdout'] = 'postgres (PostgreSQL) ' + v.get('fixture_postgres_version', '18.6')
            elif command == 'readlink':
                result['stdout'] = v.get('fixture_realpaths', {}).get(argv[-1], argv[-1])
            elif command == 'docker' and 'join-token' in argv:
                result['stdout'] = 'synthetic-test-token'
            elif command == 'podman':
                if 'info' in argv:
                    result['stdout'] = json.dumps(v.get('fixture_podman_host', {
                        'networkBackend': 'netavark', 'cgroupVersion': 'v2',
                        'security': {'rootless': False, 'selinuxEnabled': True},
                        'networkBackendInfo': {'path': '/fixture/netavark', 'dns': {'path': '/fixture/aardvark-dns'}}}))
                elif 'exists' in argv:
                    result['rc'] = v.get('fixture_network_exists_rc', 0 if state.get('podman_network', False) else 1)
                elif 'inspect' in argv:
                    result['stdout'] = json.dumps(v.get('fixture_network', [{'name': v['podman_shared_network_name'],
                        'driver': 'bridge', 'dns_enabled': True, 'internal': False}]))
                elif 'ps' in argv:
                    result['stdout_lines'] = v.get('fixture_dns_users', [])
                    result['stdout'] = '\\n'.join(result['stdout_lines'])
                else:
                    result['stdout'] = v.get('fixture_podman_version', 'podman version 5.4.2')
                    result['rc'] = 0 if result['stdout'] else 2
            elif command == 'modinfo':
                missing = v.get('fixture_addrtype_missing', False) if argv[-1] == 'xt_addrtype' else argv[-1] in v.get('fixture_bridge_modules_missing', [])
                available = state.get('docker_addrtype_available', not missing)
                result['rc'] = 0 if available else 1
                result['stdout'] = '/fixture/' + argv[-1] + '.ko.xz' if available else ''
            elif command == 'rpm':
                available = state.get('docker_addrtype_available', False)
                kernel_package = 'kernel-modules-extra-' + v['ansible_facts']['kernel']
                # rpm --whatprovides indexes the literal provide name. It does
                # not parse DNF's "capability = version" dependency expression.
                exact_package = argv == ['rpm', '-q', kernel_package]
                result['rc'] = 0 if available and exact_package else 1
                result['stdout'] = kernel_package if available and exact_package else 'no matching installed package'
            elif command == 'timeout':
                result['stdout_lines'] = ['SYSTEM_NIC_CHANGE=' + name for name in v.get('fixture_nic_drift', [])]
                result['stdout'] = '\\n'.join(result['stdout_lines'])
                if v.get('fixture_nic_preflight_failure', False):
                    result.update(rc=1, failed=True, msg='fixture-nic-preflight-failure')
            elif command == 'systemd-escape':
                result['stdout'] = argv[-1].replace('-', r'\\x2d')
            elif command == 'swapon' and '--show=NAME' in argv:
                result['stdout_lines'] = state.get('active', [])
            elif command == 'findmnt':
                result['stdout_lines'] = state.get('persistent', [])
                result['rc'] = 0 if result['stdout_lines'] else 1
            elif command == 'blkid':
                result['stdout'] = 'swap' if state.get('formatted', False) else ''
                result['rc'] = 0 if result['stdout'] else 2
            elif command == 'fallocate':
                result['changed'] = not state.get('exists', False)
                if not self._play_context.check_mode:
                    state['exists'] = True
            elif command == 'mkswap':
                if v.get('fixture_format_failure', False):
                    result.update(rc=1, failed=True)
                else:
                    state['formatted'] = True
            elif command == 'swapon':
                state['active'] = [argv[-1]]
        elif module == 'lineinfile' and options['path'] == '/etc/fstab':
            if not self._play_context.check_mode:
                state['persistent'] = [v.get('system_swap_path', '/swapfile')]
        elif module == 'systemd_service' and options.get('name', '').endswith('-network.service'):
            result['changed'] = not state.get('podman_network', False)
            if not self._play_context.check_mode:
                state['podman_network'] = True
        elif module == 'systemd_service' and str(options.get('name', '')).removesuffix('.service') == str(v.get('system_resolved_service_name', 'systemd-resolved')).removesuffix('.service'):
            started = state.get('resolver_started', v.get('fixture_services', {}).get('systemd-resolved.service', {}).get('state') == 'running')
            result['changed'] = options.get('state') == 'restarted' or not started
            if not self._play_context.check_mode:
                state['resolver_started'] = True
        elif module == 'systemd_service' and options.get('name') == 'docker.service' and 'fixture_docker_selinux' in v:
            active = state.get('docker_started', v.get('fixture_services', {}).get('docker.service', {}).get('state') == 'running')
            result['changed'] = options['state'] == 'restarted' or not active
            if not self._play_context.check_mode:
                state['docker_started'] = True
                if options['state'] == 'restarted' or not active:
                    config = state.get('podman_files', {}).get('/etc/docker/daemon.json', v.get('fixture_files', {}).get('/etc/docker/daemon.json', '{}'))
                    state['docker_selinux_active'] = json.loads(config).get('selinux-enabled', False) and not v.get('fixture_docker_capability_failure', False)
        state_path.write_text(json.dumps(state))
        return result
""")
    return tmp_path


@pytest.fixture
def system_run(tmp_path, system_fixture_template):
    # Physical copies keep modified roles, plugin bytecode and all runtime state
    # case-local. Only immutable preparation is shared, never an Ansible loader.
    shutil.copytree(system_fixture_template, tmp_path, dirs_exist_ok=True)
    plugins = tmp_path / "action_plugins"
    config = tmp_path / "ansible.cfg"
    config.write_text((REPO / "ansible/bootstrap.cfg").read_text().replace("[defaults]", f"[defaults]\naction_plugins = {plugins}"))
    state_file = tmp_path / "state.json"
    record = tmp_path / "calls.jsonl"

    def run(
        *,
        distro="Rocky",
        backend=None,
        tags="system_packages",
        overrides=None,
        state=None,
        check=False,
        main=False,
        role="system",
        inventory_groups=None,
        tasks_from=None,
    ):
        record.unlink(missing_ok=True)
        if state is not None or not state_file.exists():
            state_file.write_text(json.dumps(state or {}))
        facts = {
            "distribution": distro,
            "system": "Linux",
            "architecture": "x86_64",
            "distribution_release": "noble",
            "distribution_version": "10.2",
            "distribution_major_version": "10",
            "os_family": "Debian" if distro in ("Ubuntu", "Debian") else "RedHat",
            "pkg_mgr": backend or ("apt" if distro in ("Ubuntu", "Debian") else "dnf"),
            "service_mgr": "systemd",
            "virtualization_type": "kvm",
            "virtualization_role": "guest",
        }
        variables = {
            "ansible_facts": facts,
            "fixture_facts": facts,
            "fixture_record": str(record),
            "fixture_state": str(state_file),
            "system_hosts": "all",
            "services_controller_host": "localhost",
            "ansible_become": False,
        }
        if role in {"docker", "podman", "postgres_exporter"}:
            variables.update(
                {
                    "services_controller_inventory_group": "tags_service_controller",
                    "services_storage_inventory_group": "tags_service_storage",
                    "services_legacy_worker_inventory_group": "device_roles_storage",
                    "services_plex_host": "localhost",
                    "services_log_root": "/fixture/logs",
                    "services_public_zone": "example.invalid",
                    "services_internal_zone": "int.example.invalid",
                    "services_lan_cidr": "198.51.100.0/24",
                    "services_private_https_port": 8443,
                }
            )
        variables.update(overrides or {})
        variables["fixture_facts"] = variables.pop("ansible_facts", facts)
        inventory = tmp_path / "inventory.yml"
        inventory.write_text(
            yaml.safe_dump(
                {
                    "all": {
                        "children": {
                            "tags_skynet": {"hosts": {"localhost": variables}},
                            "tags_postgres": {"hosts": {"localhost": {}}},
                            **{
                                group: {"hosts": {"localhost": {}}}
                                for group in (
                                    "tags_docker",
                                    "tags_docker_install",
                                    "tags_swarm",
                                    "tags_podman",
                                    "tags_podman_install",
                                    "tags_service_controller",
                                    "tags_service_storage",
                                    *variables.get("fixture_inventory_groups", []),
                                )
                                if role in {"docker", "podman", "postgres_exporter"}
                            },
                            **(inventory_groups or {}),
                        }
                    }
                }
            )
        )
        plays = [
            {
                "hosts": "localhost",
                "connection": "local",
                "gather_facts": False,
                "pre_tasks": [{"name": "Gather fixture facts", "fixture_operation": {"module": "setup", "options": {}}, "tags": "always"}],
                **(
                    {
                        "tasks": [
                            {
                                "name": "Exercise the selected role entry point",
                                "ansible.builtin.include_role": {"name": role, "tasks_from": tasks_from},
                            }
                        ]
                    }
                    if tasks_from
                    else {"roles": [role]}
                ),
            }
        ]
        if main:
            plays = yaml.safe_load((REPO / "ansible/playbook.yml").read_text())
            for play in plays:
                _instrument_system_tasks(play.get("tasks", []))
            shutil.copytree(REPO / "ansible/tasks", tmp_path / "tasks", dirs_exist_ok=True)
            shutil.copytree(REPO / "ansible/filter_plugins", tmp_path / "filter_plugins", dirs_exist_ok=True)
            # Prove that application-wide Vault is never loaded with bootstrap.cfg.
            all_vars = tmp_path / "group_vars/all"
            all_vars.mkdir(parents=True, exist_ok=True)
            (all_vars / "private.yml").write_text("$ANSIBLE_VAULT;1.1;AES256\nsynthetic-invalid-vault\n")
        playbook = tmp_path / "playbook.yml"
        playbook.write_text(yaml.safe_dump(plays, sort_keys=False))
        result = subprocess.run(
            [ANSIBLE, "-i", str(inventory), "-c", "local", str(playbook), "--tags", tags, *(["--check"] if check else [])],
            env={
                **os.environ,
                "ANSIBLE_CONFIG": str(config),
                "ANSIBLE_INJECT_FACT_VARS": "false",
                "ANSIBLE_LOCAL_TEMP": str(tmp_path / "local"),
                "ANSIBLE_COLLECTIONS_PATH": str(tmp_path / "empty-collections"),
                "ANSIBLE_COLLECTIONS_SCAN_SYS_PATH": "false",
            },
            capture_output=True,
            text=True,
            check=False,
        )
        calls = [json.loads(line) for line in record.read_text().splitlines()] if record.exists() else []
        assert "Skipping plugin" not in result.stderr, result.stderr
        return result, calls, json.loads(state_file.read_text())

    return run


def test_system_fixture_inputs_and_runtime_state_are_case_local(system_run, system_fixture_template, tmp_path):
    # Mutations by one case must not poison the prepared source used by later
    # cases, including executable plugin inputs and per-case loader bytecode.
    for relative in ["roles/podman/tasks/main.yml", "action_plugins/fixture_operation.py", "filter_plugins/service_catalog.py"]:
        source, private = system_fixture_template / relative, tmp_path / relative
        before = source.read_bytes()
        assert private.read_bytes() == before
        assert private.stat().st_ino != source.stat().st_ino
        private.write_text("case-local poison\n")
        assert source.read_bytes() == before
    assert not (tmp_path / "state.json").exists()
    assert not (tmp_path / "calls.jsonl").exists()
    assert not (system_fixture_template / "ansible.cfg").exists()
    assert not list(system_fixture_template.rglob("__pycache__"))


def successful(result):
    assert result.returncode == 0, result.stdout + result.stderr


def package_calls(calls):
    return [call for call in calls if call["module"] in {"apt", "dnf"}]


@pytest.mark.parametrize(("distro", "backend"), [("Ubuntu", "apt"), ("Debian", "apt"), ("Rocky", "dnf"), ("Fedora", "dnf5")])
def test_native_packages_do_not_upgrade_or_cleanup_and_keep_guest_agent(system_run, distro, backend):
    result, calls, _ = system_run(distro=distro, backend=backend, main=True)
    successful(result)
    packages = package_calls(calls)
    assert packages and {call["module"] for call in packages} == {"apt" if backend == "apt" else "dnf"}
    for call in packages:
        assert call["options"]["state"] == "present"
        assert not {"upgrade", "autoremove", "autoclean"} & call["options"].keys()
        if backend != "apt":
            assert call["options"]["use_backend"] == backend
            assert "DEBIAN_FRONTEND" not in str(call["environment"])
            # Keep Rocky curl-minimal installed; no conflicting full-curl request.
            assert "curl" not in call["options"]["name"]
    assert any(call["options"].get("name") == "qemu-guest-agent" for call in packages)
    assert any(call["module"] == "systemd_service" and call["options"].get("name") == "qemu-guest-agent" for call in calls)
    assert not any(call["module"] in {"copy", "file", "lineinfile", "command"} for call in calls)


@pytest.mark.parametrize(
    ("distro", "backend", "overrides"),
    [
        ("CentOS", "dnf", {}),
        ("Bazzite", "dnf5", {}),
        ("Fedora", "dnf5", {"fixture_ostree": True}),
        ("Ubuntu", "dnf", {}),
        ("Rocky", "dnf", {"fixture_ostree": True}),
        ("Rocky", "dnf", {"system_swap_enabled": "yes"}),
    ],
)
def test_unsupported_platform_or_feature_fails_before_mutation(system_run, distro, backend, overrides):
    result, calls, _ = system_run(distro=distro, backend=backend, overrides=overrides, tags="system")
    assert result.returncode != 0
    assert {call["module"] for call in calls} <= {"stat", "setup"}


@pytest.mark.parametrize(("distro", "backend"), [("Ubuntu", "apt"), ("Rocky", "dnf"), ("Fedora", "dnf5")])
def test_baseline_and_explicit_maintenance_are_separate(system_run, distro, backend):
    result, calls, _ = system_run(distro=distro, backend=backend, tags="system")
    successful(result)
    assert all(call["options"].get("state") == "present" for call in package_calls(calls))
    assert not any(call["options"].get("dest") == "/etc/resolv.conf" for call in calls)
    result, calls, _ = system_run(distro=distro, backend=backend, tags="system_updates", check=True)
    successful(result)
    packages = package_calls(calls)
    assert len(packages) == 1
    assert packages[0]["options"].get("upgrade") == "safe" if backend == "apt" else packages[0]["options"]["update_only"]
    assert not any(call["options"].get("autoremove") or call["options"].get("autoclean") for call in calls)


@pytest.mark.parametrize("dns_host", [False, True])
def test_optional_ubuntu_resolver_keeps_split_dns_and_scoped_stub_configuration(system_run, dns_host):
    result, calls, _ = system_run(
        distro="Ubuntu",
        tags="system_resolved",
        overrides={
            "system_resolved_enabled": True,
            "system_resolved_disable_stub": dns_host,
        },
    )
    successful(result)
    nss = next(call for call in calls if call["module"] == "lineinfile")
    assert "resolve [!UNAVAIL=return] dns" in nss["options"]["line"]
    dropin = next(call for call in calls if call["module"] == "copy")
    assert ("DNSStubListener=no" in dropin["options"]["content"]) == dns_host
    links = [call for call in calls if call["module"] == "file" and call["options"].get("state") == "link"]
    assert bool(links) == dns_host


def test_guest_agent_check_mode_does_not_start_service_and_bare_metal_has_no_agent(system_run):
    result, calls, _ = system_run(check=True)
    successful(result)
    assert not any(call["module"] == "systemd_service" for call in calls)
    facts = {
        "distribution": "Rocky",
        "distribution_major_version": "10",
        "os_family": "RedHat",
        "pkg_mgr": "dnf",
        "service_mgr": "systemd",
        "virtualization_type": "NA",
        "virtualization_role": "host",
    }
    result, calls, _ = system_run(overrides={"ansible_facts": facts})
    successful(result)
    assert not any(call["options"].get("name") == "qemu-guest-agent" for call in calls)


@pytest.mark.parametrize("check", [False, True])
@pytest.mark.parametrize("source", ["active", "persistent"])
def test_administrator_swap_is_preserved(system_run, check, source):
    result, calls, state = system_run(
        tags="system_swap", check=check, state={source: ["/dev/zram0"]}, overrides={"system_swap_enabled": True}
    )
    successful(result)
    assert not any(call["module"] in {"file", "lineinfile"} for call in calls)
    assert not any(call["module"] == "command" and call["options"]["argv"][0] in {"fallocate", "mkswap"} for call in calls)
    assert state == {source: ["/dev/zram0"]}


def test_swap_check_mode_missing_file_is_read_only(system_run):
    result, calls, state = system_run(tags="system_swap", check=True, overrides={"system_swap_enabled": True})
    successful(result)
    assert not state
    assert not any(call["module"] == "command" and call["options"]["argv"][0] == "mkswap" for call in calls)
    assert not any(call["module"] == "command" and call["options"]["argv"] == ["swapon", "/swapfile"] for call in calls)


def test_swap_creation_rerun_and_recovery_do_not_reformat_existing_swap(system_run):
    overrides = {"system_swap_enabled": True}
    result, calls, state = system_run(tags="system_swap", overrides=overrides)
    successful(result)
    assert state["formatted"] and state["active"] == state["persistent"] == ["/swapfile"]
    result, calls, _ = system_run(tags="system_swap", overrides=overrides)
    successful(result)
    assert not any(call["module"] == "command" and call["options"]["argv"][0] == "mkswap" for call in calls)
    assert not any(call["module"] == "command" and call["options"]["argv"] == ["swapon", "/swapfile"] for call in calls)
    # A formatted file after interruption is safely persisted/activated again.
    result, calls, state = system_run(tags="system_swap", state={"exists": True, "formatted": True}, overrides=overrides)
    successful(result)
    assert state["active"] == state["persistent"] == ["/swapfile"]
    assert not any(call["module"] == "command" and call["options"]["argv"][0] == "mkswap" for call in calls)


def test_swap_refuses_unrelated_or_partially_unformatted_files(system_run):
    result, calls, state = system_run(
        tags="system_swap", state={"exists": True, "formatted": False}, overrides={"system_swap_enabled": True}
    )
    assert result.returncode != 0
    assert not any(call["module"] in {"file", "lineinfile"} for call in calls)
    result, _, state = system_run(tags="system_swap", state={}, overrides={"system_swap_enabled": True, "fixture_format_failure": True})
    assert result.returncode != 0 and state["exists"] and not state.get("formatted")
    result, calls, _ = system_run(tags="system_swap", overrides={"system_swap_enabled": True})
    assert result.returncode != 0
    assert not any(call["module"] == "command" and call["options"]["argv"][0] == "mkswap" for call in calls)


@pytest.mark.parametrize("modified", [False, True])
def test_legacy_nic_settings_are_preserved_without_an_explicit_transition(system_run, modified):
    tasks = yaml.safe_load((REPO / "ansible/roles/system/tasks/cleanup.yml").read_text())
    unit = next(task["vars"]["system_legacy_nic_unit"] for task in tasks if "vars" in task)
    files = {
        "/etc/systemd/system/nic-tuning.service": unit + ("# administrator change\n" if modified else ""),
        "/usr/local/sbin/nic-tuning.sh": "#!/usr/bin/env bash\nset -e\n\nethtool -K ens18 rx-udp-gro-forwarding on rx-gro-list off\n",
    }
    result, calls, _ = system_run(tags="system_cleanup", overrides={"fixture_files": files})
    successful(result)
    removed = [call["options"]["path"] for call in calls if call["module"] == "file" and call["options"]["state"] == "absent"]
    assert not removed
    assert not any(call["module"] == "command" for call in calls)


@pytest.mark.parametrize("tag", ["postgres_backup", "postgres_backup_setup", "postgres_backup_run"])
def test_postgres_backup_installs_dependencies_before_setup_or_execution(system_run, tag):
    result, calls, _ = system_run(
        distro="Ubuntu",
        role="postgres",
        tags=tag,
        overrides={
            "ansible_facts": {
                "distribution": "Ubuntu",
                "distribution_version": "24.04",
                "distribution_major_version": "24",
                "pkg_mgr": "apt",
                "system": "Linux",
                "service_mgr": "systemd",
            }
        },
    )
    successful(result)
    packages = package_calls(calls)
    assert len(packages) == 1 and packages[0]["options"]["state"] == "present"
    assert calls.index(packages[0]) < next(i for i, call in enumerate(calls) if call["module"] == "include_tasks")


def test_inventory_keeps_swap_explicit_and_scoped_to_postgres():
    defaults = yaml.safe_load((REPO / "ansible/roles/system/defaults/main.yml").read_text())
    postgres = yaml.safe_load((REPO / "ansible/group_vars/tags_postgres.yml").read_text())
    assert defaults["system_swap_enabled"] is False
    assert postgres["system_swap_enabled"] is True


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("packages", "system_packages"),
        ("updates", "system_updates"),
        ("sysctl", "system_sysctl"),
        ("limits", "system_limits"),
        ("nic", "system_nic"),
    ],
)
def test_skynet_system_static_bootstrap_and_retired_network_commands(tmp_path, command, expected):
    source = REPO / "ansible/roles/workstation/templates/skynet.j2"
    defaults = yaml.safe_load((REPO / "ansible/roles/workstation/defaults/main.yml").read_text())
    # Supply synthetic paths; wrapper only invokes the fake Ansible recorder.
    values = {key: str(tmp_path / key) for key in defaults if key.startswith("workstation_")}
    values["workstation_repository_path"] = str(REPO)
    values["workstation_user_home"] = str(tmp_path / "home")
    wrapper = tmp_path / "skynet"
    wrapper.write_text(Environment(undefined=StrictUndefined).from_string(source.read_text()).render(**values))
    fake = tmp_path / "ansible-playbook"
    record = tmp_path / "arguments.json"
    fake.write_text(
        f"#!{sys.executable}\nimport json,os,sys\nfrom pathlib import Path\nPath({str(record)!r}).write_text(json.dumps([sys.argv[1:],os.environ['ANSIBLE_CONFIG']]))\n"
    )
    fake.chmod(0o755)
    env = {
        **os.environ,
        "ANSIBLE_PLAYBOOK_BIN": str(fake),
        "INVENTORY": "192.0.2.10,",
        "ANSIBLE_LOG_PATH": str(tmp_path / "ansible.log"),
    }
    env.pop("ANSIBLE_CONFIG", None)
    result = subprocess.run(["bash", str(wrapper), "run", "system", command], env=env, capture_output=True, text=True, check=False)
    successful(result)
    args, config = json.loads(record.read_text())
    assert args[args.index("--tags") + 1] == expected
    assert "system_hosts=all" in args and config.endswith("bootstrap.cfg")
    record.unlink()
    for args in [("run", "ubuntu", "netplan"), ("check", "Ubuntu", "network"), ("check", "ubuntu_netplan"), ("check", "System", "netplan")]:
        result = subprocess.run(["bash", str(wrapper), *args], env=env, capture_output=True, text=True, check=False)
        assert result.returncode != 0 and not record.exists()


def test_rocky_prior_major_and_dnf_autoclean_are_rejected_before_packages(system_run):
    facts = {"distribution": "Rocky", "distribution_major_version": "9", "os_family": "RedHat", "pkg_mgr": "dnf", "service_mgr": "systemd"}
    result, calls, _ = system_run(overrides={"ansible_facts": facts})
    assert result.returncode != 0 and not package_calls(calls)
    result, calls, _ = system_run(tags="system_updates", overrides={"system_updates_autoclean": True})
    assert result.returncode != 0 and not package_calls(calls)


def test_logging_activation_recovers_unapplied_files_and_flushes_without_restarting_on_repeat(system_run):
    def operations(calls):
        return [
            call["options"]
            for call in calls
            if call["module"] == "systemd_service" or call["options"].get("argv") == ["/usr/bin/journalctl", "--flush"]
        ]

    options = {"tags": "system_logging", "overrides": {"system_log_capacity_enabled": True}}
    result, calls, state = system_run(**options)
    successful(result)
    expected = [
        {"name": "systemd-journald.service", "state": "restarted"},
        {"argv": ["/usr/bin/journalctl", "--flush"]},
        {"daemon_reload": True},
        {"name": "logrotate.timer", "enabled": True, "state": "started"},
        {"name": "skynet-traefik-logrotate.timer", "enabled": True, "state": "started"},
    ]
    assert operations(calls) == expected

    # The files were written but the previous invocation never activated them.
    del state["journal_files"]["/var/lib/skynet-journald-storage.applied"]
    result, calls, _ = system_run(**options, state=state, check=True)
    successful(result)
    assert not operations(calls)
    result, calls, _ = system_run(**options)
    successful(result)
    assert operations(calls) == expected
    result, calls, _ = system_run(**options)
    successful(result)
    assert operations(calls) == expected[1:]

    options["overrides"].update(
        system_journal_only_enabled=True,
        fixture_services={"rsyslog.service": {"state": "running", "status": "enabled"}},
        fixture_syslog_rules={"/etc/logrotate.d/rsyslog": "fixture vendor rotation rule"},
    )
    result, calls, _ = system_run(**options, check=True)
    successful(result)
    assert not operations(calls)
    rejected = {**options["overrides"], "fixture_journal_overrides": ["ForwardToSyslog=yes"]}
    result, calls, _ = system_run(tags=options["tags"], overrides=rejected)
    assert result.returncode != 0 and not operations(calls)
    result, calls, _ = system_run(**options)
    successful(result)
    assert operations(calls) == [
        *expected[:2],
        {"name": "rsyslog.service", "state": "stopped", "enabled": False, "masked": True},
        *expected[2:],
    ]
    saved = next(i for i, call in enumerate(calls) if call["options"].get("dest") == "/etc/rsyslog.logrotate.skynet-retired")
    withdrawn = next(
        i
        for i, call in enumerate(calls)
        if call["options"].get("path") == "/etc/logrotate.d/rsyslog" and call["options"].get("state") == "absent"
    )
    stopped = next(i for i, call in enumerate(calls) if call["options"].get("name") == "rsyslog.service")
    assert saved < withdrawn < stopped


@pytest.mark.parametrize(("changed", "drift", "expected"), [(False, [], []), (True, [], ["p0", "p1"]), (False, ["p1"], ["p1"])])
def test_nic_persistence_reapplies_configuration_changes_and_drift(system_run, changed, drift, expected):
    result, calls, _ = system_run(
        tags="system_nic",
        overrides={
            "system_nic_interfaces": {"p0": {"disable_fw_lldp": True}, "p1": {"udp_gro_forwarding": True}},
            "fixture_nic_artifacts_changed": changed,
            "fixture_nic_drift": drift,
        },
    )
    successful(result)
    restarted = [
        call["options"]["name"] for call in calls if call["module"] == "systemd_service" and call["options"].get("state") == "restarted"
    ]
    assert restarted == [f"skynet-system-nic@{name}.service" for name in expected]
    assert all(call["options"].get("state") != "started" for call in calls if call["module"] == "systemd_service")


@pytest.mark.parametrize(
    ("migrate", "modified", "preflight_failure", "accepted"),
    [
        (False, False, False, False),
        (True, True, False, False),
        (True, False, True, False),
        (True, False, False, True),
    ],
)
def test_nic_transition_requires_explicit_intent_known_artifacts_and_successful_preflight(
    system_run, migrate, modified, preflight_failure, accepted
):
    tasks = yaml.safe_load((REPO / "ansible/roles/system/tasks/cleanup.yml").read_text())
    unit = next(task["vars"]["system_legacy_nic_unit"] for task in tasks if "vars" in task)
    files = {
        "/etc/systemd/system/nic-tuning.service": unit + ("# administrator change\n" if modified else ""),
        "/usr/local/sbin/nic-tuning.sh": "#!/usr/bin/env bash\nset -e\n\nethtool -K p0 disable-fw-lldp on rx-udp-gro-forwarding on rx-gro-list off\n",
    }
    result, calls, _ = system_run(
        tags="system_nic",
        overrides={
            "system_nic_interfaces": {"p0": {"disable_fw_lldp": True}},
            "system_nic_migrate_legacy": migrate,
            "fixture_files": files,
            "fixture_nic_preflight_failure": preflight_failure,
        },
    )
    assert (result.returncode == 0) == accepted, result.stdout + result.stderr
    removals = [call for call in calls if call["module"] == "file" and call["options"].get("state") == "absent"]
    assert bool(removals) == accepted
    if not accepted:
        assert not any(call["module"] == "systemd_service" for call in calls)


def test_removed_nic_selection_disables_only_its_own_persistence(system_run):
    result, calls, _ = system_run(
        tags="system_nic",
        overrides={
            "system_nic_interfaces": {},
            "fixture_nic_enabled": ["skynet-system-nic@p0.service"],
            "fixture_files": {"/etc/systemd/system/skynet-system-nic@.service": "# Managed by Ansible: system NIC settings.\n"},
        },
    )
    successful(result)
    services = [call["options"] for call in calls if call["module"] == "systemd_service"]
    assert services == [{"name": "skynet-system-nic@p0.service", "enabled": False, "state": "stopped"}]


def test_nic_check_mode_never_applies_or_changes_services(system_run):
    result, calls, _ = system_run(
        tags="system_nic",
        check=True,
        overrides={
            "system_nic_interfaces": {"p0": {"disable_fw_lldp": True}},
            "fixture_nic_artifacts_changed": True,
        },
    )
    successful(result)
    assert not any(call["module"] == "systemd_service" for call in calls)
    assert not any(call["module"] == "command" and call["options"]["argv"][0] == "timeout" for call in calls)


@pytest.mark.parametrize(
    "interfaces", [{"p0": {"disable_fw_lldp": "yes"}}, {"p0;reboot": {"disable_fw_lldp": True}}, {"p0": {"unknown_setting": True}}]
)
def test_invalid_nic_selection_is_rejected_before_package_changes(system_run, interfaces):
    result, calls, _ = system_run(tags="system_nic", overrides={"system_nic_interfaces": interfaces})
    assert result.returncode != 0
    assert not package_calls(calls)
    assert not any(call["module"] == "command" for call in calls)


def test_nic_management_refuses_to_overwrite_an_unrelated_script(system_run):
    result, calls, _ = system_run(
        tags="system_nic",
        overrides={
            "system_nic_interfaces": {"p0": {"udp_gro_forwarding": True}},
            "fixture_files": {"/usr/local/sbin/skynet-system-nic": "#!/bin/sh\n# administrator settings\n"},
        },
    )
    assert result.returncode != 0
    assert not package_calls(calls)
    assert not any(call["module"] == "template" for call in calls)


@pytest.mark.parametrize(
    ("tag", "overrides", "error"),
    [
        ("system_packages", {"fixture_guest_agent_failure": True}, "fixture-agent-failure"),
        (
            "system_nic",
            {"system_nic_interfaces": {"p0": {"disable_fw_lldp": True}}, "fixture_nic_preflight_failure": True},
            "fixture-nic-preflight-failure",
        ),
    ],
)
def test_block_error_handling_preserves_failure_and_stops_later_changes(system_run, tag, overrides, error):
    result, calls, _ = system_run(tags=tag, overrides=overrides)
    assert result.returncode != 0
    assert error in result.stdout
    assert not any(call["module"] in {"template", "systemd_service"} for call in calls)


@pytest.mark.parametrize(
    ("mode", "kind", "scenario", "allowed"),
    [
        *[
            (mode, "directory", scenario, scenario == "exact")
            for mode in (None, "--prepare")
            for scenario in ("exact", "missing", "other", "symlink", "nested")
        ],
        (None, "file", "exact", False),
        ("--bind", "file", "exact", True),
        ("--bind", "absent", "exact", False),
        ("--bind", "file", "other", False),
        ("--bind", "file", "symlink", False),
        ("--bind", "file", "nested", False),
        ("--prepare-file", "file", "exact", True),
        ("--prepare-file", "absent", "exact", True),
        ("--prepare-file", "directory", "exact", False),
    ],
)
def test_zfs_mount_guard_requires_the_exact_dataset(tmp_path, monkeypatch, mode, kind, scenario, allowed):
    mount = tmp_path / "mount"
    mount.mkdir()
    child = mount / "data"
    child.mkdir()
    path = child
    if kind in {"file", "absent"}:
        path = child / "config.yaml"
        if kind == "file":
            path.touch()
    if scenario == "symlink":
        link = mount / "alias"
        link.symlink_to(path, target_is_directory=kind == "directory")
        path = link
    if mode == "--prepare":
        path = path / "new" / "config"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    tool = bin_dir / "findmnt"
    tool.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  *--mountpoint*) test "$1" = -rn || { printf "firecuda    zfs\\n"; exit; } ;;\n'
        "esac\n"
        'case "$*" in\n'
        '  *--mountpoint*) case "$SCENARIO" in missing) exit 1;; other) echo "c/d zfs";; *) echo "firecuda zfs";; esac;;\n'
        '  *--target*) if test "$SCENARIO" = nested; then printf "%s\\n" "$MOUNT/data"; else printf "%s\\n" "$MOUNT"; fi;;\n'
        "esac\n"
    )
    tool.chmod(0o700)
    monkeypatch.setenv("PATH", str(bin_dir) + ":" + os.environ["PATH"])
    monkeypatch.setenv("MOUNT", str(mount))
    monkeypatch.setenv("SCENARIO", scenario)
    result = subprocess.run(
        [
            "/bin/sh",
            str(REPO / "ansible/roles/system/files/skynet-require-zfs"),
            "firecuda",
            str(mount),
            str(path),
            *([mode] if mode else []),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == (0 if allowed else 1), result.stderr


def test_invalid_storage_input_stops_before_baseline_packages(system_run):
    from test_container_installation import facts

    rocky = facts("Rocky", "10.3", "dnf") | {"selinux": {"status": "enabled", "mode": "enforcing"}, "memtotal_mb": 4096}
    result, calls, _ = system_run(
        tags="system",
        overrides={"ansible_facts": rocky, "system_storage_zfs_enabled": True, "system_storage_zfs_arc_max_mib": 64},
    )
    assert result.returncode != 0
    assert not any(call["module"] in {"apt", "dnf", "systemd_service"} for call in calls)


@pytest.mark.parametrize(
    "groups",
    [
        {"skynet-storage-media": "skynet-storage-media:x:24001:"},
        {"24000": "unrelated:x:24000:"},
    ],
)
def test_storage_group_conflict_stops_before_baseline_packages(system_run, groups):
    from test_container_installation import facts

    rocky = facts("Rocky", "10.3", "dnf") | {"selinux": {"status": "enabled", "mode": "enforcing"}, "memtotal_mb": 4096}
    result, calls, _ = system_run(
        tags="system",
        overrides={
            "ansible_facts": rocky,
            "system_storage_zfs_enabled": True,
            "system_storage_groups": {"skynet-storage-media": 24000},
            "fixture_storage_groups": groups,
        },
    )
    assert result.returncode != 0
    assert [call["options"]["argv"] for call in calls if call["module"] == "command"] == [
        ["getent", "group", "skynet-storage-media"],
        ["getent", "group", "24000"],
    ]
    assert not any(call["module"] in {"apt", "dnf", "group", "systemd_service"} for call in calls)


@pytest.mark.parametrize("scenario", ["never-configured", "configured", "check", "interrupted"])
def test_retiring_nfs_exports_does_not_start_the_server(system_run, scenario):
    paths = ["/etc/exports.d/skynet-storage.exports", "/etc/systemd/system/nfs-server.service.d/50-skynet-storage.conf"]
    checkpoint = "/etc/.skynet-storage-nfs-retirement-pending"
    unrelated = {"/etc/exports.d/operator.exports": "/operator 192.0.2.9(ro)\n"}
    initial = unrelated | ({path: "managed" for path in paths} if scenario != "never-configured" else {})
    options = {"tasks_from": "storage_nfs_retire.yml", "tags": "all"}
    result, calls, state = system_run(
        **options,
        state={"podman_files": initial},
        check=scenario == "check",
        overrides={"fixture_fail_nfs_daemon_reload": scenario == "interrupted"},
    )
    if scenario == "interrupted":
        assert result.returncode != 0
        assert checkpoint in state["podman_files"]
        assert all(path not in state["podman_files"] for path in paths)
        result, calls, state = system_run(**options)
    successful(result)
    commands = [call["options"].get("argv") for call in calls if call["module"] == "command"]
    services = [call["options"] for call in calls if call["module"] == "systemd_service"]
    applied = scenario in {"configured", "interrupted"}
    assert commands == ([["/usr/sbin/exportfs", "-r"]] if applied else [])
    assert services == ([{"daemon_reload": True}] if applied else [])
    assert state["podman_files"] == (initial if scenario == "check" else unrelated)
