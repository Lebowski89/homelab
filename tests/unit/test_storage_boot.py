import importlib.machinery
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
BOOT_SCRIPT = REPO_ROOT / "ansible/roles/system/files/skynet-storage-boot"


def load_boot_module():
    loader = importlib.machinery.SourceFileLoader("skynet_storage_boot", str(BOOT_SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def boot_config(tmp_path):
    return {
        "pools": [
            {
                "name": "firecuda",
                "guid": "14463941933007251993",
                "devices": ["/dev/disk/by-id/nvme-eui.6479a792bf01d0ec-part1"],
            },
            {
                "name": "matrix",
                "guid": "7448601789742091833",
                "devices": [
                    "/dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1",
                    "/dev/disk/by-id/wwn-0x5000c500dc6fe056-part1",
                ],
            },
        ],
        "mounts": [
            {"dataset": "firecuda", "mountpoint": "/mnt/firecuda", "read_only": False},
            {"dataset": "firecuda/data", "mountpoint": "/mnt/firecuda/data", "read_only": True},
            {"dataset": "firecuda/opencloud", "mountpoint": "/mnt/firecuda/opencloud", "read_only": True},
            {"dataset": "matrix/data", "mountpoint": "/mnt/matrix/data", "read_only": False},
            {"dataset": "matrix/opencloud", "mountpoint": "/mnt/matrix/opencloud", "read_only": False},
        ],
        "device_wait_seconds": 0,
    }


def fake_backend(module, monkeypatch, *, imported=None, mounts=None, fail_import=None):
    imported = dict(imported or {})
    mounts = dict(mounts or {})
    pools = {
        "firecuda": {
            "guid": "14463941933007251993",
            "readonly": "off",
            "datasets": {
                "firecuda": ("/mnt/firecuda", "off"),
                "firecuda/data": ("/mnt/firecuda/data", "on"),
                "firecuda/opencloud": ("/mnt/firecuda/opencloud", "on"),
            },
        },
        "matrix": {
            "guid": "7448601789742091833",
            "readonly": "off",
            "datasets": {
                "matrix/data": ("/mnt/matrix/data", "off"),
                "matrix/opencloud": ("/mnt/matrix/opencloud", "off"),
            },
        },
    }
    commands = []

    def fake_run(argv):
        commands.append(argv)
        if argv[0] == "zpool":
            if argv[1:3] == ["list", "-H"]:
                if argv[3:4] == ["-o"] and argv[4] == "name,guid":
                    return "\n".join(f"{name}\t{guid}" for name, guid in imported.items())
                if argv[3:4] == ["-o"] and argv[4] == "name,guid,health,readonly":
                    name = argv[5]
                    if name not in imported:
                        raise RuntimeError("pool missing")
                    return f"{name}\t{imported[name]}\tONLINE\t{pools[name]['readonly']}"
            if argv[1:4] == ["get", "-H", "-o"] and argv[4:6] == ["value", "cachefile"]:
                return "none"
            if argv[1:3] == ["status", "-x"]:
                return f"pool '{argv[3]}' is healthy"
            if argv[1:3] == ["import", "-N"]:
                assert argv[3:5] == ["-d", "/dev/disk/by-id"], "import must use by-id discovery"
                guid = argv[5]
                if fail_import == guid:
                    raise RuntimeError("import failed")
                name = next(key for key, value in pools.items() if value["guid"] == guid and key not in imported)
                imported[name] = guid
                return ""
        if argv[0] == "zfs":
            if argv[1:4] == ["list", "-H", "-o"]:
                dataset = argv[5]
                for pool in pools.values():
                    if dataset in pool["datasets"]:
                        mountpoint, readonly = pool["datasets"][dataset]
                        return f"{dataset}\t{mountpoint}\t{readonly}\t{'yes' if mountpoint in mounts else 'no'}"
                raise RuntimeError("dataset missing")
            if argv[1] == "mount":
                dataset = argv[2]
                for pool in pools.values():
                    if dataset in pool["datasets"]:
                        mountpoint, readonly = pool["datasets"][dataset]
                        mounts[mountpoint] = f"{dataset} zfs {'ro' if readonly == 'on' else 'rw'},noatime"
                        return ""
                raise RuntimeError("dataset missing")
        if argv[0] == "findmnt":
            mountpoint = argv[-1]
            if mountpoint not in mounts:
                raise RuntimeError("not mounted")
            return mounts[mountpoint]
        raise AssertionError(f"unexpected command: {argv}")

    monkeypatch.setattr(module, "run", fake_run)
    monkeypatch.setattr(module.shutil, "which", lambda name: f"/usr/sbin/{name}")
    monkeypatch.setattr(module.os.path, "exists", lambda value: True)
    monkeypatch.setattr(module.os.path, "realpath", lambda value: value)
    return imported, mounts, commands


def run_boot(module, monkeypatch, tmp_path, config, *, imported=None, mounts=None, fail_import=None):
    config_file = tmp_path / "storage.json"
    config_file.write_text(json.dumps(config))
    state = fake_backend(module, monkeypatch, imported=imported, mounts=mounts, fail_import=fail_import)
    monkeypatch.setattr(sys, "argv", ["skynet-storage-boot", str(config_file)])
    return module.main(), *state


def test_storage_boot_imports_exact_guids_and_preserves_readonly_mounts(tmp_path, monkeypatch):
    module = load_boot_module()
    rc, imported, mounts, commands = run_boot(module, monkeypatch, tmp_path, boot_config(tmp_path))
    assert rc == 0
    assert imported == {"firecuda": "14463941933007251993", "matrix": "7448601789742091833"}
    assert mounts["/mnt/firecuda"].endswith("rw,noatime")
    assert mounts["/mnt/firecuda/data"].endswith("ro,noatime")
    assert mounts["/mnt/firecuda/opencloud"].endswith("ro,noatime")
    assert mounts["/mnt/matrix/data"].endswith("rw,noatime")
    assert mounts["/mnt/matrix/opencloud"].endswith("rw,noatime")
    imports = [cmd for cmd in commands if cmd[:2] == ["zpool", "import"]]
    assert imports == [
        ["zpool", "import", "-N", "-d", "/dev/disk/by-id", "14463941933007251993"],
        ["zpool", "import", "-N", "-d", "/dev/disk/by-id", "7448601789742091833"],
    ]
    assert all("skynet" not in " ".join(cmd) and "phase1rocky" not in " ".join(cmd) for cmd in commands)
    assert not any("-a" in cmd for cmd in commands)


def test_storage_boot_is_idempotent_when_pools_and_exact_mounts_already_exist(tmp_path, monkeypatch):
    module = load_boot_module()
    imported = {"firecuda": "14463941933007251993", "matrix": "7448601789742091833"}
    mounts = {
        "/mnt/firecuda": "firecuda zfs rw,noatime",
        "/mnt/firecuda/data": "firecuda/data zfs ro,noatime",
        "/mnt/firecuda/opencloud": "firecuda/opencloud zfs ro,noatime",
        "/mnt/matrix/data": "matrix/data zfs rw,noatime",
        "/mnt/matrix/opencloud": "matrix/opencloud zfs rw,noatime",
    }
    rc, imported, mounts, commands = run_boot(module, monkeypatch, tmp_path, boot_config(tmp_path), imported=imported, mounts=mounts)
    assert rc == 0
    assert not any(cmd[0] in {"zpool", "zfs"} and cmd[1] in {"import", "mount"} for cmd in commands)


@pytest.mark.parametrize(
    "mountpoint,options,match",
    [
        ("/mnt/firecuda/data", "rw,noatime", "must be mounted read-only"),
        ("/mnt/firecuda", "ro,noatime", "must be mounted read-write"),
    ],
)
def test_storage_boot_fails_closed_on_wrong_mount_options(tmp_path, monkeypatch, mountpoint, options, match, capsys):
    module = load_boot_module()
    mounts = {
        "/mnt/firecuda": "firecuda zfs rw,noatime",
        "/mnt/firecuda/data": "firecuda/data zfs ro,noatime",
        "/mnt/firecuda/opencloud": "firecuda/opencloud zfs ro,noatime",
        "/mnt/matrix/data": "matrix/data zfs rw,noatime",
        "/mnt/matrix/opencloud": "matrix/opencloud zfs rw,noatime",
    }
    source = mounts[mountpoint].split()[0]
    mounts[mountpoint] = f"{source} zfs {options}"
    rc, _, _, _ = run_boot(
        module,
        monkeypatch,
        tmp_path,
        boot_config(tmp_path),
        imported={"firecuda": "14463941933007251993", "matrix": "7448601789742091833"},
        mounts=mounts,
    )
    assert rc == 1
    assert match in capsys.readouterr().err


def test_storage_boot_rejects_wrong_guid_and_never_imports_forbidden_pools(tmp_path, monkeypatch):
    module = load_boot_module()
    rc, _, _, commands = run_boot(
        module,
        monkeypatch,
        tmp_path,
        boot_config(tmp_path),
        imported={"firecuda": "99999999999999999999"},
    )
    assert rc == 1
    assert not any(cmd[1] == "import" for cmd in commands if cmd[0] == "zpool")

    config = boot_config(tmp_path)
    config["pools"][0]["name"] = "skynet"
    config["mounts"][0]["dataset"] = "skynet"
    config["mounts"][1]["dataset"] = "skynet/data"
    config["mounts"][2]["dataset"] = "skynet/opencloud"
    rc, _, _, commands = run_boot(module, monkeypatch, tmp_path, config)
    assert rc == 1
    assert not commands


def test_storage_boot_rejects_device_mount_mismatch_and_preserves_missing_device_failure(tmp_path, monkeypatch):
    module = load_boot_module()
    config = boot_config(tmp_path)
    config["mounts"][3]["mountpoint"] = "/mnt/matrix/other"
    rc, _, _, _ = run_boot(module, monkeypatch, tmp_path, config)
    assert rc == 1
    # Missing by-id device must fail before any import.
    config = boot_config(tmp_path)
    config_file = tmp_path / "storage-missing.json"
    config_file.write_text(json.dumps(config))
    fake_backend(module, monkeypatch)
    monkeypatch.setattr(module.os.path, "exists", lambda value: not value.endswith("wwn-0x5000c500dc6fe056-part1"))
    monkeypatch.setattr(sys, "argv", ["skynet-storage-boot", str(config_file)])
    assert module.main() == 1


def test_rocky_host_declares_only_reviewed_boot_pools_and_mounts():
    host_vars = yaml.safe_load((REPO_ROOT / "ansible/host_vars/rocky.yml").read_text())
    assert host_vars["system_storage_boot_enabled"] is True
    assert host_vars["system_storage_boot_pools"] == [
        {
            "name": "firecuda",
            "guid": "14463941933007251993",
            "devices": ["/dev/disk/by-id/nvme-eui.6479a792bf01d0ec-part1"],
        },
        {
            "name": "matrix",
            "guid": "7448601789742091833",
            "devices": [
                "/dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1",
                "/dev/disk/by-id/wwn-0x5000c500dc6fe056-part1",
                "/dev/disk/by-id/wwn-0x5000c500dcacd8d9-part1",
                "/dev/disk/by-id/wwn-0x5000c500c72e15d3-part1",
                "/dev/disk/by-id/wwn-0x5000c500b36c3d05-part1",
            ],
        },
    ]
    assert host_vars["system_storage_boot_mounts"] == [
        {"dataset": "firecuda", "mountpoint": "/mnt/firecuda", "read_only": False},
        {"dataset": "firecuda/data", "mountpoint": "/mnt/firecuda/data", "read_only": True},
        {"dataset": "firecuda/opencloud", "mountpoint": "/mnt/firecuda/opencloud", "read_only": True},
        {"dataset": "firecuda/fedora-media-protected", "mountpoint": "/mnt/firecuda/fedora-media-protected", "read_only": False},
        {"dataset": "matrix/data", "mountpoint": "/mnt/matrix/data", "read_only": False},
        {"dataset": "matrix/opencloud", "mountpoint": "/mnt/matrix/opencloud", "read_only": False},
    ]
    assert not any("skynet" in str(pool).lower() or "phase1rocky" in str(pool).lower() for pool in host_vars["system_storage_boot_pools"])
    for unit in (
        "qbittorrent.service",
        "blackbox-exporter.service",
        "alloy-mgt.service",
        "nfs-server.service",
        "fedora-protected-sftp.service",
    ):
        assert unit in host_vars["system_storage_boot_before_units"]
    assert any(unit.startswith("user@") and unit.endswith(".service") for unit in host_vars["system_storage_boot_before_units"])


def test_rocky_protected_receiver_is_isolated_to_approved_dataset_and_identity():
    host_vars = yaml.safe_load((REPO_ROOT / "ansible/host_vars/rocky.yml").read_text())
    receivers = host_vars["system_storage_sftp_receivers"]
    assert len(receivers) == 1
    receiver = receivers[0]
    assert receiver["dataset"] == "firecuda/fedora-media-protected"
    assert receiver["mountpoint"] == "/mnt/firecuda/fedora-media-protected"
    assert receiver["user"] == receiver["group"] == "restic-fedora-protected"
    assert receiver["listen_address"] == "192.168.80.46"
    assert receiver["allowed_sources"] == ["192.168.80.23"]
    assert receiver["listen_address"] not in receiver["allowed_sources"]
    assert receiver["authorized_key"].startswith("ssh-ed25519 ")
    assert "PRIVATE KEY" not in receiver["authorized_key"]
    for name in ("password", "private", "secret"):
        assert name not in receiver
    assert {
        "dataset": receiver["dataset"],
        "mountpoint": receiver["mountpoint"],
        "read_only": False,
    } in host_vars["system_storage_boot_mounts"]
    assert f"{receiver['name']}-sftp.service" in host_vars["system_storage_boot_before_units"]
    unit_template = (REPO_ROOT / "ansible/roles/system/templates/storage-sftp-receiver.service.j2").read_text()
    assert "Requires=skynet-storage-boot.service" in unit_template
    assert "After=network.target skynet-storage-boot.service" in unit_template
    assert "ExecStartPre=/usr/local/bin/skynet-require-zfs" in unit_template
    assert "IPAddressDeny=any" in unit_template
    sshd_template = (REPO_ROOT / "ansible/roles/system/templates/storage-sftp-receiver.conf.j2").read_text()
    assert "AllowUsers {{ system_storage_sftp_receiver.user }}" in sshd_template
    assert "ForceCommand internal-sftp -d /repo" in sshd_template
    assert "DisableForwarding yes" in sshd_template
    assert "PermitTTY no" in sshd_template
    assert "PasswordAuthentication no" in sshd_template


def test_rocky_nfsd_settings_are_in_supported_config_location():
    host_vars = yaml.safe_load((REPO_ROOT / "ansible/host_vars/rocky.yml").read_text())
    assert host_vars["system_storage_nfsd_settings"] == {
        "host": "192.168.80.46",
        "tcp": "y",
        "udp": "n",
        "vers3": "n",
        "vers4": "y",
    }
    defaults = yaml.safe_load((REPO_ROOT / "ansible/roles/system/defaults/main.yml").read_text())
    assert defaults["system_storage_nfsd_config_path"].startswith("/etc/nfs.conf.d/")
    assert defaults["system_storage_nfsd_legacy_dropin_path"].startswith("/etc/systemd/system/nfs-server.service.d/")
    task = (REPO_ROOT / "ansible/roles/system/tasks/storage_nfs_conf.yml").read_text()
    assert "nfsd_legacy_dropin_path" in task
    assert "ansible.builtin.systemd_service" not in task


def test_rocky_native_config_export_declares_reviewed_paths_and_excludes_image_store():
    script = (REPO_ROOT / "ansible/roles/app_state_backup/files/rocky-native-config-export").read_text()
    assert "etc/dns" in script
    assert "etc/keepalived" in script
    assert "var/lib/podman-services" in script
    assert "etc/skynet-rocky-postgres" in script
    assert "var/lib/$name/.config" in script
    assert ".local/share/containers" not in script.replace(
        "not the\n# rootless container image and cache stores under .local/share/containers.", ""
    )
    assert 'tar --numeric-owner --xattrs --acls -czf "$destination/rocky-native-config.tar"' in script
