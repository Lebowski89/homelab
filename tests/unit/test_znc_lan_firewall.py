"""Exercise ZNC LAN firewalld playbook zone resolution without host mutation."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
ANSIBLE = str(Path(sys.executable).with_name("ansible-playbook"))
pytestmark = pytest.mark.integration
ZNC_RULE = 'rule family="ipv4" source address="192.0.2.0/24" destination address="192.0.2.46/32" port port="16502" protocol="tcp" accept'


@pytest.fixture
def znc_playbook(tmp_path):
    checkout = tmp_path / "ansible"
    (checkout / "group_vars/all/services").mkdir(parents=True)
    shutil.copyfile(ROOT / "ansible/znc-lan-firewall.yml", checkout / "znc-lan-firewall.yml")
    shutil.copyfile(ROOT / "ansible/group_vars/all/services/znc.yml", checkout / "group_vars/all/services/znc.yml")

    playbook = yaml.safe_load((checkout / "znc-lan-firewall.yml").read_text())
    for task in playbook[0]["tasks"]:
        if "ansible.posix.firewalld" in task:
            # Replace only the host-mutating module boundary; task arguments,
            # conditions, registrations and failure handling stay real.
            task["fixture_znc_firewalld"] = task.pop("ansible.posix.firewalld")
    (checkout / "znc-lan-firewall.yml").write_text(yaml.safe_dump(playbook, sort_keys=False))

    actions = tmp_path / "action_plugins"
    actions.mkdir()
    (actions / "fixture_znc_firewalld.py").write_text(
        "import json, os\n"
        "from ansible.plugins.action import ActionBase\n"
        "class ActionModule(ActionBase):\n"
        "    def run(self, tmp=None, task_vars=None):\n"
        "        with open(os.environ['FIXTURE_FIREWALLD_RECORD'], 'a', encoding='utf-8') as stream:\n"
        "            stream.write(json.dumps(self._task.args, sort_keys=True) + '\\n')\n"
        "        return {'changed': False}\n"
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    firewall_cmd = bin_dir / "firewall-cmd"
    firewall_cmd.write_text(
        f"""#!{sys.executable}
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FIXTURE_FIREWALLD_COMMANDS"], "a", encoding="utf-8") as stream:
    stream.write(json.dumps(args) + "\\n")
mode = os.environ["FIXTURE_FIREWALLD_CASE"]
if args == ["--get-default-zone"]:
    if mode in {"unbound", "unbound-stdout"}:
        print("FedoraServer")
    elif mode == "default-failure":
        print("Invalid Zone!")
    else:
        print("Unexpected default-zone lookup", file=sys.stderr)
        sys.exit(1)
elif args and args[0].startswith("--get-zone-of-interface="):
    if mode == "explicit":
        print("public")
    elif mode == "unbound-stdout":
        print("no zone")
    elif mode in {"unbound", "default-failure"}:
        print("no zone", file=sys.stderr)
        sys.exit(2)
    elif mode == "lookup-failure":
        print("Error: permission denied", file=sys.stderr)
        sys.exit(1)
    else:
        print("Unexpected interface-zone lookup", file=sys.stderr)
        sys.exit(1)
else:
    print("Unexpected firewall-cmd arguments", file=sys.stderr)
    sys.exit(1)
"""
    )
    firewall_cmd.chmod(0o755)
    cfg = tmp_path / "ansible.cfg"
    cfg.write_text(
        f"[defaults]\nstdout_callback = default\naction_plugins = {actions}\ninject_facts_as_vars = false\nhost_key_checking = False\n"
    )
    record = tmp_path / "firewalld.jsonl"
    commands = tmp_path / "commands.jsonl"
    variables = tmp_path / "variables.json"
    variables.write_text(
        json.dumps(
            {
                "services_lan_cidr": "192.0.2.0/24",
                "local_ip": "192.0.2.46",
                "ansible_facts": {"default_ipv4": {"interface": "eth0"}},
            }
        )
    )
    inventory = tmp_path / "inventory.yml"
    inventory.write_text(
        yaml.safe_dump(
            {
                "all": {
                    "children": {
                        "tags_service_controller": {
                            "hosts": {
                                "rocky": {
                                    "ansible_connection": "local",
                                    "ansible_become": False,
                                    "ansible_python_interpreter": sys.executable,
                                }
                            }
                        }
                    }
                }
            }
        )
    )

    def run(case, *, enabled=True):
        declaration = yaml.safe_load((ROOT / "ansible/group_vars/all/services/znc.yml").read_text())
        declaration["znc"]["enabled"] = enabled
        (checkout / "group_vars/all/services/znc.yml").write_text(yaml.safe_dump(declaration, sort_keys=False))
        record.unlink(missing_ok=True)
        commands.unlink(missing_ok=True)
        environment = {key: value for key, value in os.environ.items() if not key.startswith("ANSIBLE_")}
        environment.update(
            PATH=f"{bin_dir}:{os.environ['PATH']}",
            ANSIBLE_CONFIG=str(cfg),
            ANSIBLE_LOCAL_TEMP=str(tmp_path / "local"),
            ANSIBLE_REMOTE_TEMP=str(tmp_path / "remote"),
            ANSIBLE_COLLECTIONS_SCAN_SYS_PATH="false",
            ANSIBLE_NOCOLOR="true",
            FIXTURE_FIREWALLD_CASE=case,
            FIXTURE_FIREWALLD_RECORD=str(record),
            FIXTURE_FIREWALLD_COMMANDS=str(commands),
        )
        result = subprocess.run(
            [ANSIBLE, "-i", str(inventory), str(checkout / "znc-lan-firewall.yml"), "-e", "@" + str(variables)],
            cwd=checkout,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        firewalld = [json.loads(line) for line in record.read_text().splitlines()] if record.exists() else []
        invocations = [json.loads(line) for line in commands.read_text().splitlines()] if commands.exists() else []
        return result, firewalld, invocations

    return run


@pytest.mark.parametrize(("enabled", "state"), [(True, "enabled"), (False, "disabled")])
def test_znc_lan_firewall_uses_explicit_interface_zone(znc_playbook, enabled, state):
    result, firewalld, commands = znc_playbook("explicit", enabled=enabled)
    assert result.returncode == 0, result.stdout + result.stderr
    assert commands == [["--get-zone-of-interface=eth0"]]
    assert firewalld == [
        {
            "zone": "public",
            "rich_rule": ZNC_RULE,
            "permanent": True,
            "immediate": True,
            "state": state,
        }
    ]


@pytest.mark.parametrize("case", ["unbound", "unbound-stdout"])
def test_znc_lan_firewall_falls_back_to_default_zone_for_unbound_interface(znc_playbook, case):
    result, firewalld, commands = znc_playbook(case)
    assert result.returncode == 0, result.stdout + result.stderr
    assert commands == [["--get-zone-of-interface=eth0"], ["--get-default-zone"]]
    assert firewalld == [
        {
            "zone": "FedoraServer",
            "rich_rule": ZNC_RULE,
            "permanent": True,
            "immediate": True,
            "state": "enabled",
        }
    ]


@pytest.mark.parametrize(
    ("case", "expected_commands"),
    [
        ("lookup-failure", [["--get-zone-of-interface=eth0"]]),
        ("default-failure", [["--get-zone-of-interface=eth0"], ["--get-default-zone"]]),
    ],
)
def test_znc_lan_firewall_keeps_unexpected_lookup_failures_fatal(znc_playbook, case, expected_commands):
    result, firewalld, commands = znc_playbook(case)
    assert result.returncode != 0
    assert not firewalld
    assert commands == expected_commands
