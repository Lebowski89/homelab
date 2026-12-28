"""Exercise OpenTofu's managed Proxmox Python interpreter selection offline."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "ansible/roles/opentofu"
ANSIBLE = str(Path(sys.executable).with_name("ansible-playbook"))
COLLECTIONS = os.pathsep.join(
    [
        str(ROOT / "ansible/collections"),
        str(Path.home() / ".ansible/collections"),
        str(Path.home() / ".local/share/homelab/collections"),
    ]
)
pytestmark = pytest.mark.integration


def write_script(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    path.chmod(0o755)


def write_unhealthy_python(path: Path, log: Path, managed_venv: Path, managed_log: Path) -> None:
    managed_python = (
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"with open({str(managed_log)!r}, 'a') as stream:\n"
        "    stream.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "sys.exit(0)\n"
    )
    scripts = {
        "python": managed_python,
        "pip": "#!/bin/sh\nexit 0\n",
        "activate": "",
    }
    write_script(
        path,
        f"""#!{sys.executable}
import json, os, sys
args = sys.argv[1:]
short = args if len(args) <= 3 else [args[0], (args[1] if len(args) > 1 else ''), '<module>']
with open({str(log)!r}, 'a') as stream:
    stream.write(json.dumps(short) + '\\n')
if len(args) == 2 and args == ['-c', 'import proxmoxer, requests']:
    sys.exit(1)
if len(args) == 3 and args[:2] == ['-m', 'venv']:
    target = os.path.join(args[2], 'bin')
    os.makedirs(target, exist_ok=True)
    for name, content in {scripts!r}.items():
        script = os.path.join(target, name)
        with open(script, 'w') as stream:
            stream.write(content)
        os.chmod(script, 0o755)
    sys.exit(0)
os.execv({sys.executable!r}, [{sys.executable!r}, *args])
""",
    )


def write_healthy_managed_python(path: Path, log: Path) -> None:
    write_script(
        path,
        f"""#!{sys.executable}
import json, sys
with open({str(log)!r}, 'a') as stream:
    stream.write(json.dumps(sys.argv[1:]) + '\\n')
sys.exit(0)
""",
    )


def run_selection(
    tmp_path: Path,
    *,
    system_python: Path,
    managed_python: Path,
    expected: str,
    check: bool = False,
    extra_tasks=None,
):
    tasks = [
        {
            "name": "Select Proxmox controller Python",
            "ansible.builtin.include_tasks": {"file": str(ROLE / "tasks/sub_tasks/proxmox_python.yml")},
        },
        *(
            extra_tasks
            if extra_tasks is not None
            else [
                {
                    "name": "Confirm selected interpreter",
                    "ansible.builtin.assert": {"that": [f"opentofu_proxmox_python == {expected!r}"]},
                }
            ]
        ),
    ]
    playbook = tmp_path / "play.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "name": "Exercise OpenTofu Proxmox Python selection",
                    "hosts": "controller",
                    "gather_facts": False,
                    "become": False,
                    "vars": {
                        "opentofu_controller_host": "controller",
                        "opentofu_proxmox_venv_path": str(managed_python.parent.parent),
                        "opentofu_proxmox_venv_python": "{{ opentofu_proxmox_venv_path }}/bin/python",
                        "opentofu_proxmox_python_packages": ["proxmoxer==2.3.0", "requests==2.34.2"],
                    },
                    "tasks": tasks,
                }
            ],
            sort_keys=False,
        )
    )
    inventory = tmp_path / "inventory.yml"
    inventory.write_text(
        yaml.safe_dump(
            {
                "all": {
                    "hosts": {
                        "controller": {
                            "ansible_connection": "local",
                            "ansible_python_interpreter": str(system_python),
                            "ansible_become": False,
                        }
                    }
                }
            }
        )
    )
    environment = {
        **os.environ,
        "ANSIBLE_CONFIG": str(tmp_path / "ansible.cfg"),
        "ANSIBLE_COLLECTIONS_PATH": COLLECTIONS,
        "ANSIBLE_LOCAL_TEMP": str(tmp_path / "local-tmp"),
    }
    (tmp_path / "ansible.cfg").write_text("[defaults]\nstdout_callback=default\n")
    return subprocess.run(
        [ANSIBLE, "-i", str(inventory), str(playbook), *(["--check"] if check else [])],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


def read_log(path: Path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_check_mode_accepts_existing_healthy_managed_virtualenv_without_mutation(tmp_path):
    system_log, managed_log = tmp_path / "system.jsonl", tmp_path / "managed.jsonl"
    system_python = tmp_path / "fake-system-python"
    managed = tmp_path / "managed-venv"
    write_unhealthy_python(system_python, system_log, managed, managed_log)
    write_healthy_managed_python(managed / "bin/python", managed_log)
    before = (managed / "bin/python").read_bytes()
    result = run_selection(
        tmp_path,
        system_python=system_python,
        managed_python=managed / "bin/python",
        expected=str(managed / "bin/python"),
        check=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "changed=0" in result.stdout
    assert (managed / "bin/python").read_bytes() == before
    assert not any("-m" in entry or "venv" in entry for entry in read_log(system_log))
    assert read_log(managed_log) == [["-c", "import proxmoxer, requests"]]


def test_check_mode_missing_managed_environment_fails_clearly_without_creating_it(tmp_path):
    system_log, managed_log = tmp_path / "system.jsonl", tmp_path / "managed.jsonl"
    system_python = tmp_path / "fake-system-python"
    managed = tmp_path / "missing-tools/venv"
    write_unhealthy_python(system_python, system_log, managed, managed_log)
    result = run_selection(
        tmp_path,
        system_python=system_python,
        managed_python=managed / "bin/python",
        expected=str(managed / "bin/python"),
        check=True,
    )
    assert result.returncode != 0
    output = result.stdout + result.stderr
    assert "lacks proxmoxer or requests" in output
    assert "managed virtualenv interpreter" in output
    assert str(managed / "bin/python") in output
    assert not (tmp_path / "missing-tools").exists() and not managed.exists()
    assert not any("-m" in entry or "venv" in entry for entry in read_log(system_log))
    assert read_log(managed_log) == []


def test_repeat_provisioning_is_idempotent_and_then_reuses_healthy_managed_virtualenv(tmp_path):
    system_log, managed_log = tmp_path / "system.jsonl", tmp_path / "managed.jsonl"
    system_python = tmp_path / "fake-system-python"
    managed = tmp_path / "tools/managed-venv"
    write_unhealthy_python(system_python, system_log, managed, managed_log)
    expected = str(managed / "bin/python")
    first = run_selection(tmp_path, system_python=system_python, managed_python=Path(expected), expected=expected)
    assert first.returncode == 0, first.stdout + first.stderr
    assert (managed / "bin/python").is_file()
    first_log = read_log(system_log)
    assert any("-m" in entry for entry in first_log)
    provisioned = (managed / "bin/python").read_bytes()
    managed_log.unlink(missing_ok=True)
    second = run_selection(tmp_path, system_python=system_python, managed_python=Path(expected), expected=expected)
    assert second.returncode == 0, second.stdout + second.stderr
    assert "changed=0" in second.stdout
    assert (managed / "bin/python").read_bytes() == provisioned
    assert read_log(managed_log) == [["-c", "import proxmoxer, requests"]]
    # The repeat run probes the healthy managed interpreter and does not create
    # another virtualenv or run pip.
    assert not any("-m" in entry for entry in read_log(system_log)[len(first_log) :])


def test_disabled_molecule_permission_operation_does_not_probe_or_provision(tmp_path):
    system_log = tmp_path / "system.jsonl"
    managed_log = tmp_path / "managed.jsonl"
    system_python = tmp_path / "fake-system-python"
    managed = tmp_path / "unused-managed-venv"
    write_unhealthy_python(system_python, system_log, managed, managed_log)
    playbook = tmp_path / "play.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "name": "Disabled Molecule permission operation",
                    "hosts": "controller",
                    "gather_facts": False,
                    "become": False,
                    "vars": {
                        "ansible_connection": "local",
                        "ansible_python_interpreter": str(system_python),
                        "ansible_become": False,
                        "opentofu_controller_host": "controller",
                        "opentofu_pve_host": "controller",
                        "opentofu_pve_molecule_permissions_enabled": False,
                        "opentofu_proxmox_venv_path": str(managed),
                    },
                    "tasks": [
                        {
                            "name": "Include OpenTofu role",
                            "ansible.builtin.include_role": {"name": "opentofu"},
                            "tags": ["opentofu", "opentofu_pve_user", "opentofu_molecule_permissions"],
                        }
                    ],
                }
            ]
        )
    )
    inventory = tmp_path / "inventory.yml"
    inventory.write_text(
        yaml.safe_dump(
            {
                "all": {
                    "children": {
                        "tags_skynet": {"hosts": {"controller": {"ansible_connection": "local"}}},
                        "tags_opentofu": {"children": {"tags_opentofu_pve_user": {"hosts": {"controller": {}}}}},
                    }
                }
            }
        )
    )
    config = tmp_path / "ansible.cfg"
    config.write_text("[defaults]\nstdout_callback=default\n")
    result = subprocess.run(
        [
            ANSIBLE,
            "-i",
            str(inventory),
            str(playbook),
            "--tags",
            "opentofu_molecule_permissions",
        ],
        cwd=tmp_path,
        env={
            **os.environ,
            "ANSIBLE_CONFIG": str(config),
            "ANSIBLE_COLLECTIONS_PATH": COLLECTIONS,
            "ANSIBLE_ROLES_PATH": str(ROOT / "ansible/roles"),
            "ANSIBLE_LOCAL_TEMP": str(tmp_path / "local-tmp"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "changed=0" in result.stdout
    assert not managed.exists()
    assert not any("import proxmoxer" in " ".join(entry) for entry in read_log(system_log))
