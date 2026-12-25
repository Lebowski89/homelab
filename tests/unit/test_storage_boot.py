import importlib.machinery
import importlib.util
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, StrictUndefined

REPO_ROOT = Path(__file__).resolve().parents[2]
BOOT_SCRIPT = REPO_ROOT / "ansible/roles/system/files/skynet-storage-boot"


def load_boot_module():
    loader = importlib.machinery.SourceFileLoader("skynet_storage_boot", str(BOOT_SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def load_system_storage_filter():
    path = REPO_ROOT / "ansible/roles/system/filter_plugins/system_storage.py"
    loader = importlib.machinery.SourceFileLoader("system_storage_filter", str(path))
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


def fake_backend(
    module,
    monkeypatch,
    *,
    imported=None,
    mounts=None,
    fail_import=None,
    pool_devices=None,
    discovered=None,
    strip_cachefile_override=False,
    device_identities=None,
    dataset_readonly=None,
):
    imported = dict(imported or {})
    mounts = dict(mounts or {})
    default_pool_devices = {
        "firecuda": ["/dev/disk/by-id/nvme-eui.6479a792bf01d0ec-part1"],
        "matrix": [
            "/dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1",
            "/dev/disk/by-id/wwn-0x5000c500dc6fe056-part1",
        ],
    }
    pool_devices = {**default_pool_devices, **(pool_devices or {})}
    pools = {
        "firecuda": {
            "guid": "14463941933007251993",
            "readonly": "off",
            "devices": pool_devices.get("firecuda", default_pool_devices["firecuda"]),
            "datasets": {
                "firecuda": ("/mnt/firecuda", "off"),
                "firecuda/data": ("/mnt/firecuda/data", "off"),
                "firecuda/opencloud": ("/mnt/firecuda/opencloud", "off"),
                "firecuda/fedora-media-protected": ("/mnt/firecuda/fedora-media-protected", "off"),
            },
        },
        "matrix": {
            "guid": "7448601789742091833",
            "readonly": "off",
            "devices": pool_devices.get("matrix", default_pool_devices["matrix"]),
            "datasets": {
                "matrix/data": ("/mnt/matrix/data", "off"),
                "matrix/opencloud": ("/mnt/matrix/opencloud", "off"),
            },
        },
    }
    cachefiles = {name: "none" for name in imported}
    commands = []
    default_import_cachefile = "/etc/zfs/zpool.cache"
    identities = {
        "/dev/disk/by-id/nvme-eui.6479a792bf01d0ec-part1": (259, 1),
        "/dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1": (8, 1),
        "/dev/disk/by-id/wwn-0x5000c500dc6fe056-part1": (8, 2),
        **(device_identities or {}),
    }

    def default_discovery():
        blocks = []
        for name, pool in pools.items():
            if name in imported:
                continue
            blocks.append(
                {
                    "name": name,
                    "guid": pool["guid"],
                    "state": "ONLINE",
                    "devices": list(pool["devices"]),
                }
            )
        return blocks

    def discovery_output(blocks):
        lines = []
        for block in blocks:
            lines.extend(
                [
                    f"   pool: {block['name']}",
                    f"     id: {block['guid']}",
                    f"  state: {block.get('state', 'ONLINE')}",
                    " action: The pool can be imported using its name or numeric identifier.",
                    " config:",
                    "",
                    f"\t{block['name']}  ONLINE",
                ]
            )
            for device in block["devices"]:
                lines.append(f"\t  {device}  ONLINE")
        return "\n".join(lines)

    def fake_identity(path):
        if not path.startswith("/dev/disk/by-id/"):
            raise RuntimeError(f"fixture device is not under /dev/disk/by-id: {path}")
        return identities.get(path, (255, path))

    def fake_run(argv, env=None):
        argv = list(argv)
        if strip_cachefile_override and argv[:3] == ["zpool", "import", "-N"]:
            cleaned = []
            index = 0
            while index < len(argv):
                if argv[index] == "-o" and index + 1 < len(argv) and argv[index + 1] == "cachefile=none":
                    index += 2
                    continue
                cleaned.append(argv[index])
                index += 1
            argv = cleaned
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
                return cachefiles.get(argv[6], default_import_cachefile)
            if argv[1:3] == ["status", "-x"]:
                return f"pool '{argv[3]}' is healthy"
            if argv[1:4] == ["import", "-d", "/dev/disk/by-id"]:
                return discovery_output(discovered if discovered is not None else default_discovery())
            if argv[1:3] == ["import", "-N"]:
                try:
                    guid = argv[argv.index("-d") + 2]
                except (ValueError, IndexError):
                    raise AssertionError("import must use by-id discovery") from None
                assert argv[argv.index("-d") + 1] == "/dev/disk/by-id"
                if fail_import == guid:
                    raise RuntimeError("import failed")
                blocks = discovered if discovered is not None else default_discovery()
                block = next(block for block in blocks if block["guid"] == guid)
                cachefile = default_import_cachefile
                for index, argument in enumerate(argv):
                    if argument == "-o" and index + 1 < len(argv) and argv[index + 1].startswith("cachefile="):
                        cachefile = argv[index + 1].split("=", 1)[1]
                imported[block["name"]] = guid
                cachefiles[block["name"]] = cachefile
                return ""
        if argv[0] == "zfs":
            if argv[1:4] == ["list", "-H", "-o"]:
                dataset = argv[5]
                for pool in pools.values():
                    if dataset in pool["datasets"]:
                        mountpoint, readonly = pool["datasets"][dataset]
                        readonly = (dataset_readonly or {}).get(dataset, readonly)
                        return f"{dataset}\t{mountpoint}\t{readonly}\t{'yes' if mountpoint in mounts else 'no'}"
                raise RuntimeError("dataset missing")
            if argv[1] == "mount":
                dataset = argv[-1]
                assert argv[2:-1] in ([], ["-o", "ro"])
                for pool in pools.values():
                    if dataset in pool["datasets"]:
                        mountpoint, readonly = pool["datasets"][dataset]
                        readonly = (dataset_readonly or {}).get(dataset, readonly)
                        mode = "ro" if readonly == "on" or argv[2:-1] == ["-o", "ro"] else "rw"
                        mounts[mountpoint] = f"{dataset} zfs {mode},noatime"
                        return ""
                raise RuntimeError("dataset missing")
        if argv[0] == "findmnt":
            mountpoint = argv[-1]
            if mountpoint not in mounts:
                raise RuntimeError("not mounted")
            return mounts[mountpoint]
        raise AssertionError(f"unexpected command: {argv}")

    monkeypatch.setattr(module, "run", fake_run)
    monkeypatch.setattr(module, "device_identity", fake_identity)
    monkeypatch.setattr(module.shutil, "which", lambda name: f"/usr/sbin/{name}")
    monkeypatch.setattr(module.os.path, "exists", lambda value: True)
    monkeypatch.setattr(module.os.path, "realpath", lambda value: value)
    return imported, mounts, commands


def run_boot(
    module,
    monkeypatch,
    tmp_path,
    config,
    *,
    imported=None,
    mounts=None,
    fail_import=None,
    discovered=None,
    strip_cachefile_override=False,
    device_identities=None,
):
    config_file = tmp_path / "storage.json"
    config_file.write_text(json.dumps(config))
    pool_devices = {pool["name"]: list(pool["devices"]) for pool in config["pools"]}
    state = fake_backend(
        module,
        monkeypatch,
        imported=imported,
        mounts=mounts,
        fail_import=fail_import,
        pool_devices=pool_devices,
        discovered=discovered,
        strip_cachefile_override=strip_cachefile_override,
        device_identities=device_identities,
    )
    monkeypatch.setattr(sys, "argv", ["skynet-storage-boot", str(config_file)])
    return module.main(), *state


def test_storage_boot_imports_exact_guids_and_mounts_readonly_even_with_property_off(tmp_path, monkeypatch):
    module = load_boot_module()
    config = boot_config(tmp_path)
    config["mounts"].insert(
        3, {"dataset": "firecuda/fedora-media-protected", "mountpoint": "/mnt/firecuda/fedora-media-protected", "read_only": False}
    )
    rc, imported, mounts, commands = run_boot(module, monkeypatch, tmp_path, config)
    assert rc == 0
    assert imported == {"firecuda": "14463941933007251993", "matrix": "7448601789742091833"}
    assert mounts["/mnt/firecuda"].endswith("rw,noatime")
    assert mounts["/mnt/firecuda/data"].endswith("ro,noatime")
    assert mounts["/mnt/firecuda/opencloud"].endswith("ro,noatime")
    assert mounts["/mnt/firecuda/fedora-media-protected"].endswith("rw,noatime")
    assert "/mnt/matrix" not in mounts
    assert mounts["/mnt/matrix/data"].endswith("rw,noatime")
    assert mounts["/mnt/matrix/opencloud"].endswith("rw,noatime")
    imports = [cmd for cmd in commands if cmd[:3] == ["zpool", "import", "-N"]]
    assert imports == [
        [
            "zpool",
            "import",
            "-N",
            "-o",
            "cachefile=none",
            "-d",
            "/dev/disk/by-id",
            "14463941933007251993",
        ],
        [
            "zpool",
            "import",
            "-N",
            "-o",
            "cachefile=none",
            "-d",
            "/dev/disk/by-id",
            "7448601789742091833",
        ],
    ]
    discovery = commands.index(["zpool", "import", "-d", "/dev/disk/by-id"])
    assert discovery < commands.index(imports[0])
    assert all("skynet" not in " ".join(cmd) and "phase1rocky" not in " ".join(cmd) for cmd in commands)
    assert not any("-a" in cmd for cmd in commands)
    assert not any(cmd[:2] == ["zfs", "set"] for cmd in commands)


def test_storage_boot_refuses_to_override_readonly_property_on_declared_writable_dataset(monkeypatch):
    module = load_boot_module()
    dataset = "firecuda/fedora-media-protected"
    mountpoint = "/mnt/firecuda/fedora-media-protected"
    _, mounts, commands = fake_backend(module, monkeypatch, dataset_readonly={dataset: "on"})
    with pytest.raises(RuntimeError, match="readonly=on; refusing to override"):
        module.ensure_mounts([{"dataset": dataset, "mountpoint": mountpoint, "read_only": False}])
    assert not mounts
    assert not any(cmd[1] in {"mount", "set"} for cmd in commands)


def test_storage_boot_cold_import_requires_explicit_cachefile_none(tmp_path, monkeypatch, capsys):
    module = load_boot_module()
    rc, imported, mounts, _ = run_boot(
        module,
        monkeypatch,
        tmp_path,
        boot_config(tmp_path),
        strip_cachefile_override=True,
    )
    assert rc == 1
    assert imported == {"firecuda": "14463941933007251993"}
    assert mounts == {}
    assert "unexpected cachefile=/etc/zfs/zpool.cache" in capsys.readouterr().err


def test_storage_boot_rejects_forbidden_or_mismatched_discovered_pool_before_import(tmp_path, monkeypatch, capsys):
    module = load_boot_module()
    config = boot_config(tmp_path)
    forbidden = [
        {
            "name": "skynet",
            "guid": "14463941933007251993",
            "state": "ONLINE",
            "devices": ["/dev/disk/by-id/nvme-eui.6479a792bf01d0ec-part1"],
        },
        {
            "name": "matrix",
            "guid": "7448601789742091833",
            "state": "ONLINE",
            "devices": [
                "/dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1",
                "/dev/disk/by-id/wwn-0x5000c500dc6fe056-part1",
            ],
        },
    ]
    rc, imported, mounts, commands = run_boot(module, monkeypatch, tmp_path, config, discovered=forbidden)
    assert rc == 1
    assert imported == {} and mounts == {}
    assert not any(cmd[:3] == ["zpool", "import", "-N"] for cmd in commands)
    forbidden_error = capsys.readouterr().err
    assert "forbidden pool skynet" in forbidden_error or "expected firecuda" in forbidden_error

    wrong_devices = [
        {
            "name": "firecuda",
            "guid": "14463941933007251993",
            "state": "ONLINE",
            "devices": ["/dev/disk/by-id/other-device"],
        },
        {
            "name": "matrix",
            "guid": "7448601789742091833",
            "state": "ONLINE",
            "devices": [
                "/dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1",
                "/dev/disk/by-id/wwn-0x5000c500dc6fe056-part1",
            ],
        },
    ]
    rc, imported, mounts, commands = run_boot(module, monkeypatch, tmp_path, config, discovered=wrong_devices)
    assert rc == 1
    assert imported == {} and mounts == {}
    assert not any(cmd[:3] == ["zpool", "import", "-N"] for cmd in commands)
    assert "device identities do not match" in capsys.readouterr().err


def test_storage_boot_discovery_ignores_raidz_and_draid_vdev_names_and_reads_leaves(monkeypatch):
    module = load_boot_module()
    output = """   pool: matrix
     id: 7448601789742091833
  state: ONLINE
 status: Some supported features are not enabled on the pool.
 action: The pool can be imported using its name or numeric identifier.
 config:

	matrix                       ONLINE
	  raidz1-0                   ONLINE
	    /dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1  ONLINE
	    /dev/disk/by-id/wwn-0x5000c500dc6fe056-part1  ONLINE
	  logs
	    wwn-0x5000c500dcacd8d9-part1  ONLINE
	  draid1:4d:12c:0s-0        ONLINE
	    wwn-0x5000c500c72e15d3-part1  ONLINE
	  cache
	    wwn-0x5000c500b36c3d05-part1
	  spares
	    wwn-0x5000c500dcacd8d9-part1
"""
    monkeypatch.setattr(module, "run", lambda argv, env=None: output)
    discovered = module.discover_importable_pools()
    assert discovered["7448601789742091833"]["devices"] == {
        "/dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1",
        "/dev/disk/by-id/wwn-0x5000c500dc6fe056-part1",
        "/dev/disk/by-id/wwn-0x5000c500dcacd8d9-part1",
        "/dev/disk/by-id/wwn-0x5000c500c72e15d3-part1",
        "/dev/disk/by-id/wwn-0x5000c500b36c3d05-part1",
    }
    assert "raidz1-0" not in discovered["7448601789742091833"]["devices"]
    assert "draid1:4d:12c:0s-0" not in discovered["7448601789742091833"]["devices"]


def test_storage_boot_discovers_full_partition_paths_with_required_env(monkeypatch):
    module = load_boot_module()
    captured = {}

    class Completed:
        returncode = 0
        stderr = ""
        stdout = """   pool: matrix
     id: 7448601789742091833
  state: ONLINE
 config:

	matrix                       ONLINE
	  raidz1-0                   ONLINE
	    /dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1  ONLINE
	    /dev/disk/by-id/wwn-0x5000c500dc6fe056-part1  ONLINE
"""

    def fake_subprocess(argv, **kwargs):
        captured["argv"] = argv
        captured["env"] = kwargs.get("env")
        return Completed()

    monkeypatch.setattr(module.subprocess, "run", fake_subprocess)
    discovered = module.discover_importable_pools()
    assert captured["env"]["ZPOOL_VDEV_NAME_PATH"] == "1"
    assert captured["argv"] == ["zpool", "import", "-d", "/dev/disk/by-id"]
    assert discovered["7448601789742091833"]["devices"] == {
        "/dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1",
        "/dev/disk/by-id/wwn-0x5000c500dc6fe056-part1",
    }


def test_storage_boot_accepts_equivalent_aliases_for_the_same_partition(tmp_path, monkeypatch):
    module = load_boot_module()
    declared = "/dev/disk/by-id/wwn-0x1111111111111111-part1"
    alias = "/dev/disk/by-id/ata-WDC-WD40EFRX-68N32N0_WD-EXAMPLE-part1"
    config = boot_config(tmp_path)
    config["pools"][0]["devices"] = [declared]
    discovered = [
        {"name": "firecuda", "guid": "14463941933007251993", "state": "ONLINE", "devices": [alias]},
        {
            "name": "matrix",
            "guid": "7448601789742091833",
            "state": "ONLINE",
            "devices": [
                "/dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1",
                "/dev/disk/by-id/wwn-0x5000c500dc6fe056-part1",
            ],
        },
    ]
    rc, imported, _, commands = run_boot(
        module,
        monkeypatch,
        tmp_path,
        config,
        discovered=discovered,
        device_identities={declared: (259, 1), alias: (259, 1)},
    )
    assert rc == 0
    assert imported == {"firecuda": "14463941933007251993", "matrix": "7448601789742091833"}
    assert any(cmd[:3] == ["zpool", "import", "-N"] for cmd in commands)


def test_storage_boot_rejects_shortened_whole_disk_vdev_identity_before_import(tmp_path, monkeypatch, capsys):
    module = load_boot_module()
    declared = "/dev/disk/by-id/wwn-0x1111111111111111-part1"
    shortened = "/dev/disk/by-id/wwn-0x1111111111111111"
    config = boot_config(tmp_path)
    config["pools"][0]["devices"] = [declared]
    discovered = [
        {"name": "firecuda", "guid": "14463941933007251993", "state": "ONLINE", "devices": [shortened]},
        {
            "name": "matrix",
            "guid": "7448601789742091833",
            "state": "ONLINE",
            "devices": [
                "/dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1",
                "/dev/disk/by-id/wwn-0x5000c500dc6fe056-part1",
            ],
        },
    ]
    rc, imported, _, commands = run_boot(
        module,
        monkeypatch,
        tmp_path,
        config,
        discovered=discovered,
        device_identities={declared: (259, 1), shortened: (259, 0)},
    )
    assert rc == 1
    assert imported == {}
    assert not any(cmd[:3] == ["zpool", "import", "-N"] for cmd in commands)
    assert "device identities do not match" in capsys.readouterr().err


def test_storage_boot_rejects_duplicate_approved_aliases_for_one_block_device(tmp_path, monkeypatch, capsys):
    module = load_boot_module()
    first = "/dev/disk/by-id/wwn-0x1111111111111111-part1"
    second = "/dev/disk/by-id/ata-WDC-WD40EFRX-68N32N0_WD-EXAMPLE-part1"
    config = boot_config(tmp_path)
    config["pools"][0]["devices"] = [first, second]
    rc, imported, _, commands = run_boot(
        module,
        monkeypatch,
        tmp_path,
        config,
        device_identities={first: (259, 1), second: (259, 1)},
    )
    assert rc == 1
    assert imported == {}
    assert not any(cmd[:3] == ["zpool", "import", "-N"] for cmd in commands)
    assert "multiple aliases" in capsys.readouterr().err


def test_device_identity_requires_a_real_block_device(monkeypatch):
    module = load_boot_module()
    monkeypatch.setattr(module.os.path, "exists", lambda value: True)
    monkeypatch.setattr(module.os.path, "realpath", lambda value: "/dev/sda1")
    monkeypatch.setattr(
        module.os,
        "stat",
        lambda value: type("Stat", (), {"st_mode": stat.S_IFBLK | 0o600, "st_rdev": os.makedev(8, 1)})(),
    )
    assert module.device_identity("/dev/disk/by-id/wwn-example-part1") == (8, 1)
    monkeypatch.setattr(
        module.os,
        "stat",
        lambda value: type("Stat", (), {"st_mode": stat.S_IFREG | 0o600, "st_rdev": 0})(),
    )
    with pytest.raises(RuntimeError, match="block device"):
        module.device_identity("/dev/disk/by-id/wwn-example-part1")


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
    assert "ExecStartPre=/usr/local/bin/skynet-require-zfs" in unit_template
    assert "IPAddressDeny=any" in unit_template
    render = Environment(undefined=StrictUndefined).from_string(unit_template).render
    default_unit = render(
        ansible_managed="Managed by Ansible",
        system_storage_sftp_receiver=receiver,
        system_storage_boot_unit_name="skynet-storage-boot.service",
    )
    assert "Requires=skynet-storage-boot.service" in default_unit
    assert "After=network.target skynet-storage-boot.service" in default_unit
    custom_unit = render(
        ansible_managed="Managed by Ansible",
        system_storage_sftp_receiver=receiver,
        system_storage_boot_unit_name="custom-storage-boot.service",
    )
    assert "Requires=custom-storage-boot.service" in custom_unit
    assert "After=network.target custom-storage-boot.service" in custom_unit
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


def test_receiver_validation_retirement_and_retry_convergence_are_fail_closed():
    def flatten(tasks):
        for task in tasks:
            yield task
            for branch in ("block", "rescue", "always"):
                yield from flatten(task.get(branch, []))

    receiver_validate = list(
        flatten(yaml.safe_load((REPO_ROOT / "ansible/roles/system/tasks/storage_backup_receiver_validate.yml").read_text()))
    )
    assert any(
        "system_storage_sftp_receiver.mountpoint is match('^/mnt/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+$')"
        in task.get("ansible.builtin.assert", {}).get("that", [])
        for task in receiver_validate
    )
    mnt_stat_index = next(
        i
        for i, task in enumerate(receiver_validate)
        if task.get("name", "").endswith("Inspect the shared /mnt ancestor before receiver provisioning")
    )
    mnt_assert_index = next(
        i for i, task in enumerate(receiver_validate) if task.get("name", "").endswith("Require a root-owned non-writable /mnt ancestor")
    )
    assert mnt_stat_index < mnt_assert_index

    retire = list(flatten(yaml.safe_load((REPO_ROOT / "ansible/roles/system/tasks/storage_backup_receiver_retire.yml").read_text())))
    names = [task.get("name", "") for task in retire]
    state_assert_index = next(i for i, name in enumerate(names) if name.endswith("Require a root-owned regular state marker"))
    declaration_assert_index = next(
        i for i, name in enumerate(names) if name.endswith("Validate the recorded receiver declarations before changes")
    )
    cleanup_plan_index = next(i for i, name in enumerate(names) if name.endswith("Compute desired and retired receiver declarations"))
    before_state_index = next(i for i, name in enumerate(names) if name.endswith("Inspect retired receiver unit state before stopping"))
    stop_index = next(i for i, name in enumerate(names) if name.endswith("Stop and disable loaded retired receiver units"))
    after_state_index = next(i for i, name in enumerate(names) if name.endswith("Inspect retired receiver unit state after stopping"))
    inactive_assert_index = next(
        i for i, name in enumerate(names) if name.endswith("Require no active or queued retired receiver listener")
    )
    file_removal_index = next(i for i, name in enumerate(names) if name.endswith("Remove retired receiver unit config and keys"))
    firewall_index = next(i for i, name in enumerate(names) if name.endswith("Withdraw obsolete receiver firewalld allowances"))
    marker_update_index = next(i for i, name in enumerate(names) if name.endswith("Update the receiver state marker after retirement"))
    assert max(state_assert_index, declaration_assert_index) < cleanup_plan_index < before_state_index < stop_index
    assert stop_index < after_state_index < inactive_assert_index < file_removal_index < firewall_index < marker_update_index
    assert "system_storage_receiver_cleanup" in str(retire[cleanup_plan_index]["ansible.builtin.set_fact"])
    fcontext_task = next(task for task in retire if task.get("name", "").endswith("Remove obsolete repository SELinux mappings"))
    assert "system_storage_sftp_cleanup.obsolete_mountpoints" in str(fcontext_task.get("loop"))
    stop_task = retire[stop_index]
    assert "stat.exists" in str(stop_task["when"]) and "not-found" in str(stop_task["when"]) and "inactive" in str(stop_task["when"])
    inactive_task = retire[inactive_assert_index]
    assert "(system_storage_sftp_retire_state.stdout | system_storage_receiver_unit_state).inactive" in str(
        inactive_task["ansible.builtin.assert"]["that"]
    )
    removed_files_loop = str(retire[file_removal_index].get("loop"))
    assert "/etc/systemd/system/" in removed_files_loop
    assert "/etc/ssh/" in removed_files_loop
    assert "/etc/skynet-" in removed_files_loop
    assert "/repo" not in removed_files_loop
    assert "mountpoint" not in removed_files_loop
    assert "system_storage_sftp_cleanup.obsolete_firewall_rules" in str(retire[firewall_index].get("loop"))
    assert not any("subelements('allowed_sources')" in str(task.get("loop", "")) for task in retire)

    receiver = list(flatten(yaml.safe_load((REPO_ROOT / "ansible/roles/system/tasks/storage_backup_receiver.yml").read_text())))
    names = [task.get("name", "") for task in receiver]
    marker_index = next(i for i, name in enumerate(names) if name.endswith("Record validated receiver ownership before provisioning"))
    first_mutation_index = next(
        i
        for i, task in enumerate(receiver)
        if any(
            module in task
            for module in (
                "ansible.builtin.dnf",
                "ansible.builtin.copy",
                "ansible.builtin.file",
                "ansible.builtin.group",
                "ansible.builtin.user",
                "ansible.builtin.template",
                "ansible.builtin.command",
                "community.general.seport",
                "community.general.sefcontext",
                "community.general.serestorecon",
                "ansible.posix.firewalld",
                "ansible.builtin.systemd_service",
            )
        )
        and i != marker_index
        and not receiver[i].get("name", "").endswith("Ensure the receiver ownership marker directory exists")
    )
    stat_index = next(i for i, name in enumerate(names) if name.endswith("Inspect installed receiver files for convergence"))
    start_index = next(
        i for i, name in enumerate(names) if name.endswith("Converge each running listener with its installed configuration")
    )
    fingerprint_index = next(i for i, name in enumerate(names) if name.endswith("Record converged receiver configuration fingerprints"))
    assert marker_index < first_mutation_index < stat_index < start_index < fingerprint_index
    assert "system_storage_sftp_receivers_state_path" in str(receiver[marker_index]["ansible.builtin.copy"]["dest"])
    assert "restarted" in str(receiver[start_index]["ansible.builtin.systemd_service"]["state"])
    desired_hash_task = next(
        task for task in receiver if task.get("name", "").endswith("Calculate desired receiver configuration fingerprints")
    )
    assert "system_storage_sftp_convergence_file.name" in str(desired_hash_task["ansible.builtin.set_fact"])
    assert "item.name" not in str(desired_hash_task["ansible.builtin.set_fact"])
    assert not any("Restart storage SFTP receivers" in str(task.get("notify", "")) for task in receiver)


def test_receiver_cleanup_preserves_firewall_rules_shared_by_other_receivers():
    module = load_system_storage_filter()
    previous = [
        {
            "name": "left",
            "port": 2227,
            "firewall_zone": "public",
            "allowed_sources": ["192.0.2.10", "192.0.2.11"],
            "mountpoint": "/mnt/firecuda/left",
        },
        {
            "name": "right",
            "port": 2228,
            "firewall_zone": "public",
            "allowed_sources": ["192.0.2.20"],
            "mountpoint": "/mnt/firecuda/right",
        },
    ]
    desired = [
        {
            "name": "left",
            "port": 2227,
            "firewall_zone": "public",
            "allowed_sources": ["192.0.2.11"],
            "mountpoint": "/mnt/firecuda/left",
        },
        {
            "name": "new",
            "port": 2229,
            "firewall_zone": "public",
            "allowed_sources": ["192.0.2.20"],
            "mountpoint": "/mnt/firecuda/new",
        },
    ]
    plan = module.system_storage_receiver_cleanup(previous, desired)
    assert plan["obsolete_firewall_rules"] == [
        {"zone": "public", "source": "192.0.2.10", "port": 2227},
        {"zone": "public", "source": "192.0.2.20", "port": 2228},
    ]
    assert plan["obsolete_ports"] == [2228]
    assert plan["obsolete_mountpoints"] == ["/mnt/firecuda/right"]
    moved = module.system_storage_receiver_cleanup(
        [previous[0]],
        [{**previous[0], "mountpoint": "/mnt/firecuda/moved"}],
    )
    assert moved["obsolete_mountpoints"] == ["/mnt/firecuda/left"]
    shared = module.system_storage_receiver_cleanup(
        [previous[0]],
        [
            {
                "name": "other",
                "port": 2227,
                "firewall_zone": "public",
                "allowed_sources": ["192.0.2.10", "192.0.2.11"],
                "mountpoint": "/mnt/firecuda/left",
            }
        ],
    )
    assert shared == {"obsolete_firewall_rules": [], "obsolete_ports": [], "obsolete_mountpoints": []}


@pytest.mark.parametrize(
    ("output", "inactive"),
    [
        ("ActiveState=inactive\nSubState=dead\nLoadState=loaded\nJob=\n", True),
        ("ActiveState=failed\nSubState=failed\nLoadState=not-found\nJob=\n", True),
        ("ActiveState=active\nSubState=running\nLoadState=loaded\nJob=\n", False),
        ("ActiveState=inactive\nSubState=dead\nLoadState=loaded\nJob=start\n", False),
        ("ActiveState=activating\nSubState=start\nLoadState=loaded\nJob=start\n", False),
    ],
)
def test_receiver_unit_state_requires_no_active_or_queued_listener(output, inactive):
    module = load_system_storage_filter()
    state = module.system_storage_receiver_unit_state(output)
    assert state["inactive"] is inactive
    assert state["job"] in {"", "start"}


def test_receiver_unit_state_rejects_missing_systemd_state():
    module = load_system_storage_filter()
    with pytest.raises(Exception, match="ActiveState"):
        module.system_storage_receiver_unit_state("LoadState=not-found\n")


def test_storage_nfs_unit_uses_boot_sequencer_or_restores_zfs_mount_fallback():
    template = (REPO_ROOT / "ansible/roles/system/templates/storage-nfs-server.conf.j2").read_text()
    render = Environment(undefined=StrictUndefined).from_string(template).render
    managed = render(
        system_storage_boot_enabled=True,
        system_storage_boot_unit_name="skynet-storage-boot.service",
        system_storage_nfs_exports=[],
    )
    assert "After=skynet-storage-boot.service" in managed
    assert "zfs-mount.service" not in managed
    fallback = render(
        system_storage_boot_enabled=False,
        system_storage_boot_unit_name="skynet-storage-boot.service",
        system_storage_nfs_exports=[],
    )
    assert "Requires=zfs-mount.service" in fallback
    assert "After=zfs-mount.service" in fallback


def test_storage_validation_runs_before_baseline_and_shares_feature_tags():
    main_tasks = yaml.safe_load((REPO_ROOT / "ansible/roles/system/tasks/main.yml").read_text())
    assert main_tasks[0]["ansible.builtin.include_tasks"]["file"] == "validate.yml"
    assert "system_storage_boot" in main_tasks[0]["tags"]
    assert "system_storage" in main_tasks[0]["tags"]
    boot_task = next(
        task for task in main_tasks if task.get("name") == "System | Configure exact-GUID ZFS boot import and mount sequencing"
    )
    assert {"system", "system_storage", "system_storage_boot"} <= set(boot_task["tags"])
    assert {"system", "system_storage", "system_storage_boot"} <= set(boot_task["ansible.builtin.include_tasks"]["apply"]["tags"])
    validate_tasks = yaml.safe_load((REPO_ROOT / "ansible/roles/system/tasks/validate.yml").read_text())
    validation_names = [
        task["ansible.builtin.include_tasks"]["file"]
        for task in validate_tasks
        if isinstance(task.get("ansible.builtin.include_tasks"), dict)
    ]
    assert validation_names == [
        "storage_validate.yml",
        "storage_boot_validate.yml",
        "storage_nfs_conf_validate.yml",
        "storage_backup_receiver_validate.yml",
    ]
    baseline_index = next(i for i, task in enumerate(main_tasks) if task.get("name") == "System | Install baseline packages")
    validate_index = next(i for i, task in enumerate(main_tasks) if task.get("name") == "System | Validate platform and feature selection")
    assert validate_index < baseline_index


def test_rocky_native_config_export_declares_reviewed_paths_and_excludes_image_store():
    script = (REPO_ROOT / "ansible/roles/app_state_backup/files/rocky-native-config-export").read_text()
    for path in (
        "etc/dns",
        "etc/keepalived",
        "var/lib/podman-services",
        "etc/skynet-rocky-postgres",
        "etc/nfs.conf",
        "etc/nfs.conf.d",
        "etc/exports.d",
        "etc/firewalld",
        "etc/skynet-storage-boot.json",
        "etc/skynet-storage-sftp-receivers.json",
        "etc/skynet-fedora-protected",
        "etc/selinux/skynet_recovery_sftp.cil",
        "etc/selinux/targeted/contexts/files/file_contexts.local",
        "usr/local/libexec/skynet-storage-boot",
        "usr/local/bin/skynet-require-zfs",
        "var/lib/$name/.config",
    ):
        assert path in script
    assert ".local/share/containers" not in script.replace(
        "not the\n# rootless container image and cache stores under .local/share/containers.", ""
    )
    assert 'tar --numeric-owner --xattrs --acls -czf "$destination/rocky-native-config.tar"' in script


@pytest.mark.integration
def test_rocky_native_config_export_captures_boot_nfs_selinux_and_receiver_keys_without_logging(tmp_path):
    script = REPO_ROOT / "ansible/roles/app_state_backup/files/rocky-native-config-export"
    root = tmp_path / "root"
    destination = tmp_path / "destination"
    destination.mkdir()
    files = {
        "etc/skynet-fedora-protected/host_ed25519": "PRIVATE-KEY-SENTINEL\n",
        "etc/skynet-fedora-protected/authorized_keys": "ssh-ed25519 AAAA fixture\n",
        "etc/ssh/fedora-protected.conf": "Port 2227\n",
        "etc/skynet-storage-boot.json": '{"pools": []}\n',
        "etc/skynet-storage-sftp-receivers.json": "[]\n",
        "etc/nfs.conf": "[nfsd]\n",
        "etc/nfs.conf.d/90-skynet-plex.conf": "[nfsd]\n",
        "etc/exports.d/skynet-storage.exports": "/mnt/data 192.0.2.1(ro)\n",
        "etc/firewalld/zones/public.xml": "<zone/>\n",
        "etc/selinux/config": "SELINUX=enforcing\n",
        "etc/selinux/skynet_recovery_sftp.cil": "(type skynet_recovery_repo_t)\n",
        "etc/selinux/targeted/contexts/files/file_contexts.local": "/mnt/data -- system_u:object_r:var_t:s0\n",
        "etc/selinux/targeted/contexts/files/file_contexts.subs": "/mnt/data /var/lib/data\n",
        "usr/local/libexec/skynet-storage-boot": "#!/bin/sh\n",
        "usr/local/bin/skynet-require-zfs": "#!/bin/sh\n",
        "etc/systemd/system/fedora-protected-sftp.service": "[Unit]\n",
    }
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    result = subprocess.run(
        ["/bin/sh", str(script), str(destination)],
        env={**os.environ, "ROCKY_NATIVE_CONFIG_EXPORT_ROOT": str(root)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "PRIVATE-KEY-SENTINEL" not in result.stdout
    assert "PRIVATE-KEY-SENTINEL" not in result.stderr
    archive = destination / "rocky-native-config.tar"
    assert archive.is_file()
    assert archive.stat().st_mode & 0o777 == 0o600
    assert not (destination / ".rocky-native-config-paths").exists()
    listed = subprocess.check_output(["tar", "-tzf", str(archive)], text=True)
    for relative in files:
        assert relative in listed
