import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, StrictUndefined

REPO_ROOT = Path(__file__).resolve().parents[2]
ROLE_TASKS = REPO_ROOT / "ansible/roles/system/tasks"
BOOT_SCRIPT = REPO_ROOT / "ansible/roles/system/files/skynet-storage-boot"
ANSIBLE_PLAYBOOK = shutil.which(str(Path(sys.executable).with_name("ansible-playbook")))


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
    pool_specs=None,
    pool_readonly=None,
    discovered=None,
    strip_cachefile_override=False,
    device_identities=None,
    dataset_readonly=None,
    zfs_mounted=None,
    status_outputs=None,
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
    for name, spec in (pool_specs or {}).items():
        pools[name] = spec
    pools["firecuda"]["devices"] = pool_devices.get("firecuda", default_pool_devices["firecuda"])
    pools["matrix"]["devices"] = pool_devices.get("matrix", default_pool_devices["matrix"])
    for name, readonly in (pool_readonly or {}).items():
        pools[name]["readonly"] = readonly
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
                    f"\t{block['name']}  {block.get('state', 'ONLINE')}",
                ]
            )
            for label, state in block.get("vdev_states", {}).items():
                lines.append(f"\t  {label}  {state}")
            for device in block["devices"]:
                leaf_state = block.get("leaf_states", {}).get(device, "ONLINE")
                lines.append(f"\t  {device}  {leaf_state}")
        return "\n".join(lines)

    def default_status_output(name):
        lines = [
            f"  pool: {name}",
            " state: ONLINE",
            "config:",
            "",
            "\tNAME  STATE  READ WRITE CKSUM",
            f"\t{name}  ONLINE  0 0 0",
        ]
        for device in pools[name]["devices"]:
            lines.append(f"\t  {device}  ONLINE  0 0 0")
        lines.extend(["", "errors: No known data errors"])
        return "\n".join(lines)

    def discovery_blocks_for_devices(requested_devices):
        blocks = discovered if discovered is not None else default_discovery()
        requested = set(requested_devices)
        requested_guids = {pool["guid"] for pool in pools.values() if set(pool["devices"]) & requested}
        return [block for block in blocks if block["guid"] in requested_guids or set(block["devices"]) & requested]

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
            if argv[1:4] == ["status", "-P", argv[3]]:
                name = argv[3]
                if status_outputs is not None and name in status_outputs:
                    return status_outputs[name]
                if name not in pools:
                    raise RuntimeError("pool missing")
                return default_status_output(name)
            if argv[1:3] == ["status", "-x"]:
                return f"pool '{argv[3]}' is healthy"
            if argv[1] == "import" and (len(argv) < 3 or argv[2] != "-N"):
                if "-a" in argv or "-f" in argv:
                    raise AssertionError("discovery must not use -a or -f")
                assert argv[2] == "-d", "discovery must use explicit -d device pairs"
                requested_devices = []
                for index, argument in enumerate(argv):
                    if argument == "-d":
                        device = argv[index + 1]
                        assert device.startswith("/dev/disk/by-id/")
                        assert device != "/dev/disk/by-id", "broad by-id discovery is forbidden"
                        requested_devices.append(device)
                assert requested_devices, "discovery requires explicit devices"
                assert env and env.get("ZPOOL_VDEV_NAME_PATH") == "1"
                return discovery_output(discovery_blocks_for_devices(requested_devices))
            if argv[1:3] == ["import", "-N"]:
                if "-a" in argv or "-f" in argv:
                    raise AssertionError("import must not use -a or -f")
                guid = argv[-1]
                import_devices = []
                for index, argument in enumerate(argv):
                    if argument == "-d":
                        device = argv[index + 1]
                        assert device.startswith("/dev/disk/by-id/")
                        assert device != "/dev/disk/by-id", "broad by-id import is forbidden"
                        import_devices.append(device)
                if not import_devices:
                    raise AssertionError("import must use explicit by-id devices")
                if fail_import == guid:
                    raise RuntimeError("import failed")
                blocks = discovered if discovered is not None else default_discovery()
                block = next(block for block in blocks if block["guid"] == guid)
                cachefile = default_import_cachefile
                readonly = None
                for index, argument in enumerate(argv):
                    if argument == "-o" and index + 1 < len(argv):
                        option = argv[index + 1]
                        if option.startswith("cachefile="):
                            cachefile = option.split("=", 1)[1]
                        if option.startswith("readonly="):
                            readonly = option.split("=", 1)[1]
                imported[block["name"]] = guid
                cachefiles[block["name"]] = cachefile
                if readonly is not None:
                    pools[block["name"]]["readonly"] = readonly
                return ""
        if argv[0] == "zfs":
            if argv[1:4] == ["list", "-H", "-o"]:
                dataset = argv[5]
                for pool in pools.values():
                    if dataset in pool["datasets"]:
                        mountpoint, readonly = pool["datasets"][dataset]
                        readonly = (dataset_readonly or {}).get(dataset, readonly)
                        if zfs_mounted is not None and dataset in zfs_mounted:
                            mounted_state = zfs_mounted[dataset]
                        else:
                            mounted_state = "yes" if mountpoint in mounts else "no"
                        return f"{dataset}\t{mountpoint}\t{readonly}\t{mounted_state}"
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

    def fake_mounted_at(mountpoint):
        if mountpoint not in mounts:
            return []
        return [line for line in str(mounts[mountpoint]).splitlines() if line.strip()]

    def fake_verify_mount_visibility(dataset, mountpoint):
        if mountpoint not in mounts:
            raise RuntimeError(f"No active mountinfo entry for {mountpoint}; expected ZFS dataset {dataset}")
        lines = [line for line in str(mounts[mountpoint]).splitlines() if line.strip()]
        if len(lines) != 1:
            raise RuntimeError(f"Multiple active mount entries at {mountpoint}; refusing shadowed mount for {dataset}")
        fields = lines[0].split()
        if len(fields) < 2 or fields[0] != dataset or fields[1] != "zfs":
            source = fields[0] if fields else "unknown"
            fstype = fields[1] if len(fields) > 1 else "unknown"
            raise RuntimeError(f"{mountpoint} is mounted from {source} ({fstype}); expected ZFS dataset {dataset}")

    monkeypatch.setattr(module, "run", fake_run)
    monkeypatch.setattr(module, "mounted_at", fake_mounted_at)
    monkeypatch.setattr(module, "verify_mount_visibility", fake_verify_mount_visibility)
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
    pool_readonly=None,
    status_outputs=None,
):
    config_file = tmp_path / "storage.json"
    config_file.write_text(json.dumps(config))
    pool_devices = {pool["name"]: list(pool["devices"]) for pool in config["pools"]}
    pool_specs = {}
    for pool in config["pools"]:
        if pool["name"] in {"firecuda", "matrix"}:
            continue
        datasets = {}
        for mount in config["mounts"]:
            if mount["dataset"].split("/", 1)[0] == pool["name"]:
                datasets[mount["dataset"]] = (mount["mountpoint"], "off")
        pool_specs[pool["name"]] = {
            "guid": pool["guid"],
            "readonly": "off",
            "devices": list(pool["devices"]),
            "datasets": datasets,
        }
    state = fake_backend(
        module,
        monkeypatch,
        imported=imported,
        mounts=mounts,
        fail_import=fail_import,
        pool_devices=pool_devices,
        pool_specs=pool_specs,
        pool_readonly=pool_readonly,
        discovered=discovered,
        strip_cachefile_override=strip_cachefile_override,
        device_identities=device_identities,
        status_outputs=status_outputs,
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
            "/dev/disk/by-id/nvme-eui.6479a792bf01d0ec-part1",
            "14463941933007251993",
        ],
        [
            "zpool",
            "import",
            "-N",
            "-o",
            "cachefile=none",
            "-d",
            "/dev/disk/by-id/wwn-0x5000c500dc6fe056-part1",
            "-d",
            "/dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1",
            "7448601789742091833",
        ],
    ]
    discoveries = [cmd for cmd in commands if cmd[0] == "zpool" and cmd[1] == "import" and cmd[2:3] != ["-N"]]
    assert discoveries == [
        ["zpool", "import", "-d", "/dev/disk/by-id/nvme-eui.6479a792bf01d0ec-part1"],
        [
            "zpool",
            "import",
            "-d",
            "/dev/disk/by-id/wwn-0x5000c500dc6fe056-part1",
            "-d",
            "/dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1",
        ],
    ]
    assert commands.index(discoveries[0]) < commands.index(imports[0])
    assert all("skynet" not in " ".join(cmd) and "phase1rocky" not in " ".join(cmd) for cmd in commands)
    assert not any("-a" in cmd or "-f" in cmd for cmd in commands)
    assert not any(cmd[:2] == ["zfs", "set"] for cmd in commands)
    assert all("/dev/disk/by-id" not in cmd for cmd in commands)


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
    monkeypatch.setattr(module, "device_identity", lambda path: (8, path))
    devices = [
        "/dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1",
        "/dev/disk/by-id/wwn-0x5000c500dc6fe056-part1",
    ]
    discovered = module.discover_importable_pools(devices)
    assert discovered["7448601789742091833"]["devices"] == {
        "/dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1",
        "/dev/disk/by-id/wwn-0x5000c500dc6fe056-part1",
        "/dev/disk/by-id/wwn-0x5000c500dcacd8d9-part1",
        "/dev/disk/by-id/wwn-0x5000c500c72e15d3-part1",
        "/dev/disk/by-id/wwn-0x5000c500b36c3d05-part1",
    }
    assert discovered["7448601789742091833"]["vdev_states"] == {
        "raidz1-0": "ONLINE",
        "draid1:4d:12c:0s-0": "ONLINE",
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

    devices = [
        "/dev/disk/by-id/wwn-0x5000c500dc6fe056-part1",
        "/dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1",
    ]
    monkeypatch.setattr(module.subprocess, "run", fake_subprocess)
    monkeypatch.setattr(module, "device_identity", lambda path: (8, path))
    discovered = module.discover_importable_pools(devices)
    assert captured["env"]["ZPOOL_VDEV_NAME_PATH"] == "1"
    assert captured["argv"] == [
        "zpool",
        "import",
        "-d",
        "/dev/disk/by-id/wwn-0x5000c500dc6fe056-part1",
        "-d",
        "/dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1",
    ]
    assert discovered["7448601789742091833"]["devices"] == {
        "/dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1",
        "/dev/disk/by-id/wwn-0x5000c500dc6fe056-part1",
    }


def test_storage_boot_discovery_rejects_missing_or_broad_or_unverified_devices(monkeypatch):
    module = load_boot_module()
    called = []

    def fake_run(argv, env=None):
        called.append(argv)
        return ""

    monkeypatch.setattr(module, "run", fake_run)
    monkeypatch.setattr(module, "device_identity", lambda path: (8, path))
    with pytest.raises(RuntimeError, match="Explicit non-empty"):
        module.discover_importable_pools([])
    with pytest.raises(RuntimeError, match="verified normalized"):
        module.discover_importable_pools(["/dev/disk/by-id"])
    with pytest.raises(RuntimeError, match="verified normalized"):
        module.discover_importable_pools(["/dev/sda"])
    assert called == []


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
    assert not any(cmd[:3] == ["zpool", "status", "-P"] for cmd in commands)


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


def test_verify_mount_visibility_requires_matching_zfs_device_and_source(tmp_path, monkeypatch):
    module = load_boot_module()
    mountinfo = tmp_path / "mountinfo"
    module.MOUNTINFO_PATH = str(mountinfo)
    parent_mountpoint = "/mnt/rehearsalpool/data"
    child_mountpoint = "/mnt/rehearsalpool/data/child"
    parent_entry = f"100 1 0:40 / {parent_mountpoint} rw,relatime shared:1 - zfs rehearsalpool/data rw"
    child_entry = f"101 100 0:41 / {child_mountpoint} rw,relatime shared:2 - zfs rehearsalpool/data/child rw"
    mountinfo.write_text("\n".join([parent_entry, child_entry, ""]))
    devices = {parent_mountpoint: os.makedev(0, 40), child_mountpoint: os.makedev(0, 41)}
    monkeypatch.setattr(module.os, "stat", lambda path: type("Stat", (), {"st_dev": devices[path]})())
    module.verify_mount_visibility("rehearsalpool/data/child", child_mountpoint)
    devices[child_mountpoint] = os.makedev(0, 40)
    with pytest.raises(RuntimeError, match="refusing shadowed mount"):
        module.verify_mount_visibility("rehearsalpool/data/child", child_mountpoint)
    devices[child_mountpoint] = os.makedev(0, 41)
    mountinfo.write_text(
        "\n".join([parent_entry, f"101 100 0:41 / {child_mountpoint} rw,relatime shared:2 - zfs rehearsalpool/other rw", ""])
    )
    with pytest.raises(RuntimeError, match="expected ZFS dataset rehearsalpool/data/child"):
        module.verify_mount_visibility("rehearsalpool/data/child", child_mountpoint)
    mountinfo.write_text("\n".join([parent_entry, child_entry, child_entry, ""]))
    with pytest.raises(RuntimeError, match="Multiple active mount entries"):
        module.verify_mount_visibility("rehearsalpool/data/child", child_mountpoint)


def test_verify_mount_visibility_handles_mountinfo_escaped_mountpoint(tmp_path, monkeypatch):
    module = load_boot_module()
    mountinfo = tmp_path / "mountinfo"
    mountpoint = "/mnt/rehearsal pool/data"
    mountinfo.write_text("100 1 0:40 / /mnt/rehearsal\\040pool/data rw,relatime - zfs rehearsalpool/data rw\n")
    module.MOUNTINFO_PATH = str(mountinfo)
    monkeypatch.setattr(
        module.os,
        "stat",
        lambda path: type("Stat", (), {"st_dev": os.makedev(0, 40)})(),
    )
    module.verify_mount_visibility("rehearsalpool/data", mountpoint)


@pytest.mark.parametrize(
    "existing_mount",
    ["rehearsalpool/other zfs rw,noatime", "tmpfs tmpfs rw,nosuid,nodev"],
)
def test_storage_boot_refuses_overmount_before_zfs_mount(monkeypatch, existing_mount):
    module = load_boot_module()
    mountpoint = "/mnt/firecuda/data"
    _, mounts, commands = fake_backend(
        module,
        monkeypatch,
        mounts={mountpoint: existing_mount},
        zfs_mounted={"firecuda/data": "no"},
    )
    with pytest.raises(RuntimeError, match="already mounted.*refusing to mount firecuda/data over it"):
        module.ensure_mounts([{"dataset": "firecuda/data", "mountpoint": mountpoint, "read_only": False}])
    assert not any(cmd[:2] == ["zfs", "mount"] for cmd in commands)
    assert mounts[mountpoint] == existing_mount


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


def optional_skynet_config():
    return {
        "scope": "optional",
        "pools": [
            {
                "name": "skynet",
                "guid": "11112222333344445555",
                "devices": ["/dev/disk/by-id/wwn-0x9999000000000001-part1"],
            }
        ],
        "mounts": [
            {
                "dataset": "skynet/skynetz1",
                "mountpoint": "/mnt/skynet/skynetz1",
                "read_only": False,
            }
        ],
        "device_wait_seconds": 0,
    }


def test_storage_boot_legacy_core_config_defaults_scope_and_pool_readonly(tmp_path):
    module = load_boot_module()
    config = boot_config(tmp_path)
    assert "scope" not in config
    assert all("read_only" not in pool for pool in config["pools"])
    config_file = tmp_path / "storage.json"
    config_file.write_text(json.dumps(config))
    pools, mounts, wait_seconds = module.load_config(config_file)
    assert [pool["name"] for pool in pools] == ["firecuda", "matrix"]
    assert all(pool["read_only"] is False for pool in pools)
    assert wait_seconds == 0
    assert {"phase1rocky"} == module.ALWAYS_FORBIDDEN_POOLS
    assert {"skynet", "phase1rocky"} == module.CORE_FORBIDDEN_POOLS
    assert module.FORBIDDEN_POOLS == module.CORE_FORBIDDEN_POOLS
    assert [mount["dataset"] for mount in mounts][0] == "firecuda"


@pytest.mark.parametrize("scope,expected_forbidden", [("core", {"skynet", "phase1rocky"}), ("optional", {"phase1rocky"})])
def test_storage_boot_scope_controls_forbidden_pools(tmp_path, scope, expected_forbidden):
    module = load_boot_module()
    config_file = tmp_path / "storage.json"
    for forbidden in ("skynet", "phase1rocky"):
        config = optional_skynet_config()
        config["scope"] = scope
        config["pools"][0]["name"] = forbidden
        config["mounts"][0]["dataset"] = f"{forbidden}/skynetz1"
        config_file.write_text(json.dumps(config))
        if forbidden in expected_forbidden:
            with pytest.raises(ValueError, match="forbidden from automatic boot import"):
                module.load_config(config_file)
            pool = {"name": forbidden, "guid": "11112222333344445555", "devices": [config["pools"][0]["devices"][0]], "read_only": False}
            discovered = {
                "11112222333344445555": {
                    "name": forbidden,
                    "guid": "11112222333344445555",
                    "state": "ONLINE",
                    "devices": {config["pools"][0]["devices"][0]},
                    "vdev_states": {},
                    "leaf_states": {},
                }
            }
            with pytest.raises(RuntimeError, match="forbidden from automatic boot import"):
                module.validate_discovered_pool(
                    pool,
                    discovered,
                    forbidden_pools=module.CORE_FORBIDDEN_POOLS if scope == "core" else module.ALWAYS_FORBIDDEN_POOLS,
                )
        else:
            pools, _, _ = module.load_config(config_file)
            assert pools[0]["name"] == forbidden


def test_storage_boot_optional_scope_imports_and_mounts_explicit_skynet_dataset(tmp_path, monkeypatch):
    module = load_boot_module()
    config = optional_skynet_config()
    rc, imported, mounts, commands = run_boot(module, monkeypatch, tmp_path, config)
    assert rc == 0
    assert imported == {"skynet": "11112222333344445555"}
    assert mounts == {"/mnt/skynet/skynetz1": "skynet/skynetz1 zfs rw,noatime"}
    imports = [cmd for cmd in commands if cmd[:3] == ["zpool", "import", "-N"]]
    assert len(imports) == 1
    assert "--readonly" not in imports[0]
    assert "skynet" not in " ".join(imports[0])
    assert imports[0][-1] == "11112222333344445555"


@pytest.mark.parametrize("bad_scope", ["production", "", "CORE", None, 1])
def test_storage_boot_rejects_invalid_scope_before_commands(tmp_path, monkeypatch, bad_scope):
    module = load_boot_module()
    config = boot_config(tmp_path)
    config["scope"] = bad_scope
    rc, imported, mounts, commands = run_boot(module, monkeypatch, tmp_path, config)
    assert rc == 1
    assert imported == {} and mounts == {}
    assert commands == []


def test_storage_boot_rejects_unknown_top_level_config_key_before_commands(tmp_path, monkeypatch, capsys):
    module = load_boot_module()
    config = boot_config(tmp_path)
    config["unknown_key"] = True
    config_file = tmp_path / "storage.json"
    config_file.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="Unexpected top-level configuration keys: unknown_key"):
        module.load_config(config_file)
    rc, imported, mounts, commands = run_boot(module, monkeypatch, tmp_path, config)
    assert rc == 1
    assert imported == {} and mounts == {}
    assert commands == []
    assert "unknown_key" in capsys.readouterr().err


def test_storage_boot_rejects_duplicate_declared_mountpoint(tmp_path, monkeypatch, capsys):
    module = load_boot_module()
    config = boot_config(tmp_path)
    config["mounts"][1]["mountpoint"] = config["mounts"][0]["mountpoint"]
    config_file = tmp_path / "storage.json"
    config_file.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="Mountpoint /mnt/firecuda is declared more than once"):
        module.load_config(config_file)
    rc, imported, mounts, commands = run_boot(module, monkeypatch, tmp_path, config)
    assert rc == 1
    assert imported == {} and mounts == {}
    assert commands == []
    assert "declared more than once" in capsys.readouterr().err


def test_storage_boot_mounts_child_declared_first_after_parent_and_verifies_visibility(tmp_path, monkeypatch):
    module = load_boot_module()
    config = optional_skynet_config()
    config["mounts"] = [
        {"dataset": "skynet/skynetz1/child", "mountpoint": "/mnt/skynet/skynetz1/child", "read_only": False},
        {"dataset": "skynet/skynetz1", "mountpoint": "/mnt/skynet/skynetz1", "read_only": False},
    ]
    rc, imported, mounts, commands = run_boot(module, monkeypatch, tmp_path, config)
    assert rc == 0
    assert imported == {"skynet": "11112222333344445555"}
    mount_commands = [cmd for cmd in commands if cmd[:2] == ["zfs", "mount"]]
    assert [cmd[-1] for cmd in mount_commands] == ["skynet/skynetz1", "skynet/skynetz1/child"]
    assert set(mounts) == {"/mnt/skynet/skynetz1", "/mnt/skynet/skynetz1/child"}


def test_storage_boot_rejects_cross_pool_duplicate_block_device_identities_before_zpool(tmp_path, monkeypatch, capsys):
    module = load_boot_module()
    first = "/dev/disk/by-id/wwn-0x1111111111111111-part1"
    second = "/dev/disk/by-id/ata-duplicate-alias-part1"
    config = boot_config(tmp_path)
    config["pools"][0]["devices"] = [first]
    config["pools"][1]["devices"] = [second]
    rc, imported, mounts, commands = run_boot(
        module,
        monkeypatch,
        tmp_path,
        config,
        device_identities={first: (8, 99), second: (8, 99)},
    )
    assert rc == 1
    assert imported == {} and mounts == {}
    assert commands == []
    assert "multiple aliases" in capsys.readouterr().err


@pytest.mark.parametrize(
    "fault",
    [
        {"state": "DEGRADED"},
        {"vdev_states": {"mirror-0": "DEGRADED"}},
        {"vdev_states": {"raidz1-0": "FAULTED"}},
        {"leaf_states": {"/dev/disk/by-id/nvme-eui.6479a792bf01d0ec-part1": "FAULTED"}},
        {"leaf_states": {"/dev/disk/by-id/nvme-eui.6479a792bf01d0ec-part1": "OFFLINE"}},
        {"leaf_states": {"/dev/disk/by-id/nvme-eui.6479a792bf01d0ec-part1": "UNAVAIL"}},
        {"leaf_states": {"/dev/disk/by-id/nvme-eui.6479a792bf01d0ec-part1": "REMOVED"}},
        {"leaf_states": {"/dev/disk/by-id/nvme-eui.6479a792bf01d0ec-part1": "MISSING"}},
    ],
)
def test_storage_boot_rejects_non_online_pool_vdev_or_leaf_before_any_import(tmp_path, monkeypatch, capsys, fault):
    module = load_boot_module()
    config = boot_config(tmp_path)
    firecuda = {
        "name": "firecuda",
        "guid": "14463941933007251993",
        "state": "ONLINE",
        "devices": ["/dev/disk/by-id/nvme-eui.6479a792bf01d0ec-part1"],
        **fault,
    }
    matrix = {
        "name": "matrix",
        "guid": "7448601789742091833",
        "state": "ONLINE",
        "devices": [
            "/dev/disk/by-id/wwn-0x5000cca2b0d94c51-part1",
            "/dev/disk/by-id/wwn-0x5000c500dc6fe056-part1",
        ],
    }
    rc, imported, mounts, commands = run_boot(module, monkeypatch, tmp_path, config, discovered=[firecuda, matrix])
    assert rc == 1
    assert imported == {} and mounts == {}
    assert not any(cmd[:3] == ["zpool", "import", "-N"] for cmd in commands)
    error = capsys.readouterr().err
    assert "not ONLINE" in error or "non-ONLINE" in error


def test_storage_boot_rejects_unexpected_discovered_pool_on_declared_devices(tmp_path, monkeypatch, capsys):
    module = load_boot_module()
    config = boot_config(tmp_path)
    discovered = [
        {
            "name": "firecuda",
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
        {
            "name": "unexpected",
            "guid": "99999999999999999999",
            "state": "ONLINE",
            "devices": ["/dev/disk/by-id/nvme-eui.6479a792bf01d0ec-part1"],
        },
    ]
    rc, imported, mounts, commands = run_boot(module, monkeypatch, tmp_path, config, discovered=discovered)
    assert rc == 1
    assert imported == {} and mounts == {}
    assert not any(cmd[:3] == ["zpool", "import", "-N"] for cmd in commands)
    assert "unexpected pools" in capsys.readouterr().err


def test_storage_boot_read_only_pool_import_and_mount_contract(tmp_path, monkeypatch):
    module = load_boot_module()
    config = optional_skynet_config()
    config["pools"][0]["read_only"] = True
    config["mounts"][0]["read_only"] = True
    rc, imported, mounts, commands = run_boot(module, monkeypatch, tmp_path, config)
    assert rc == 0
    assert imported == {"skynet": "11112222333344445555"}
    assert mounts["/mnt/skynet/skynetz1"].endswith("ro,noatime")
    imports = [cmd for cmd in commands if cmd[:3] == ["zpool", "import", "-N"]]
    assert imports == [
        [
            "zpool",
            "import",
            "-N",
            "-o",
            "cachefile=none",
            "-o",
            "readonly=on",
            "-d",
            "/dev/disk/by-id/wwn-0x9999000000000001-part1",
            "11112222333344445555",
        ]
    ]
    assert not any(cmd[:2] == ["zfs", "set"] for cmd in commands)


def test_storage_boot_read_only_pool_rejects_writable_mount_before_commands(tmp_path, monkeypatch, capsys):
    module = load_boot_module()
    config = optional_skynet_config()
    config["pools"][0]["read_only"] = True
    config["mounts"][0]["read_only"] = False
    rc, imported, mounts, commands = run_boot(module, monkeypatch, tmp_path, config)
    assert rc == 1
    assert imported == {} and mounts == {}
    assert commands == []
    assert "must be read_only because pool skynet is declared read_only" in capsys.readouterr().err


@pytest.mark.parametrize(
    "declared_read_only,actual_readonly,expected_error",
    [
        (True, "off", "unexpected readonly=off; expected on"),
        (False, "on", "unexpected readonly=on; expected off"),
    ],
)
def test_storage_boot_read_only_pool_mismatch_fails_closed_without_transition(
    tmp_path,
    monkeypatch,
    capsys,
    declared_read_only,
    actual_readonly,
    expected_error,
):
    module = load_boot_module()
    config = optional_skynet_config()
    config["pools"][0]["read_only"] = declared_read_only
    config["mounts"][0]["read_only"] = declared_read_only
    rc, imported, mounts, commands = run_boot(
        module,
        monkeypatch,
        tmp_path,
        config,
        imported={"skynet": "11112222333344445555"},
        pool_readonly={"skynet": actual_readonly},
    )
    assert rc == 1
    assert imported == {"skynet": "11112222333344445555"}
    assert mounts == {}
    assert expected_error in capsys.readouterr().err
    assert not any(cmd[:3] == ["zpool", "import", "-N"] for cmd in commands)
    assert not any(cmd[:2] in (["zpool", "export"], ["zfs", "set"]) for cmd in commands)
    assert all("readonly=on" not in cmd and "readonly=off" not in cmd for cmd in commands)


def test_storage_boot_invalid_pool_read_only_boolean_rejected(tmp_path):
    module = load_boot_module()
    config = optional_skynet_config()
    config["pools"][0]["read_only"] = "true"
    config_file = tmp_path / "storage.json"
    config_file.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="strict boolean"):
        module.load_config(config_file)


def pool_status_output(name, leaves, *, pool_state="ONLINE", vdev_states=None):
    lines = [
        f"  pool: {name}",
        f" state: {pool_state}",
        "config:",
        "",
        "\tNAME                       STATE     READ WRITE CKSUM",
        f"\t{name}  {pool_state}  0 0 0",
    ]
    for label, state in (vdev_states or {}).items():
        lines.append(f"\t  {label}  {state}  0 0 0")
    for device, state in leaves:
        lines.append(f"\t    {device}  {state}  0 0 0")
    lines.extend(["", "errors: No known data errors"])
    return "\n".join(lines)


def test_storage_boot_imported_optional_pool_verifies_vdev_identities(tmp_path, monkeypatch):
    module = load_boot_module()
    expected = "/dev/disk/by-id/wwn-0x9999000000000001-part1"
    config = optional_skynet_config()
    mounts = {"/mnt/skynet/skynetz1": "skynet/skynetz1 zfs rw,noatime"}
    status = pool_status_output("skynet", [("wwn-0x9999000000000001-part1", "ONLINE")])
    rc, imported, mounted, commands = run_boot(
        module,
        monkeypatch,
        tmp_path,
        config,
        imported={"skynet": "11112222333344445555"},
        mounts=mounts,
        device_identities={expected: (8, 10)},
        status_outputs={"skynet": status},
    )
    assert rc == 0
    assert imported == {"skynet": "11112222333344445555"}
    assert mounted == mounts
    assert ["zpool", "status", "-P", "skynet"] in commands
    assert not any(cmd[:2] in (["zpool", "import"], ["zpool", "export"]) for cmd in commands)
    assert not any(cmd[:2] in (["zfs", "unmount"], ["zfs", "mount"], ["zfs", "set"]) for cmd in commands)


@pytest.mark.parametrize(
    ("case", "expected_error"),
    [
        ("missing", "device identities do not match"),
        ("unexpected", "device identities do not match"),
        ("wrong_partition", "device identities do not match"),
        ("degraded_vdev", "non-ONLINE vdev"),
        ("faulted_leaf", "non-ONLINE leaf"),
        ("degraded_pool", "status is not ONLINE"),
    ],
)
def test_storage_boot_imported_optional_pool_rejects_bad_vdev_topology_without_mutation(
    tmp_path,
    monkeypatch,
    capsys,
    case,
    expected_error,
):
    module = load_boot_module()
    expected = "/dev/disk/by-id/wwn-0x9999000000000001-part1"
    wrong = "/dev/disk/by-id/ata-wrong-partition"
    config = optional_skynet_config()
    identities = {expected: (8, 10), wrong: (8, 11)}
    if case == "missing":
        status = pool_status_output("skynet", [])
    elif case == "unexpected":
        status = pool_status_output(
            "skynet",
            [(expected, "ONLINE"), ("/dev/disk/by-id/wwn-0x9999000000000009-part1", "ONLINE")],
        )
    elif case == "wrong_partition":
        status = pool_status_output("skynet", [(wrong, "ONLINE")])
    elif case == "degraded_vdev":
        status = pool_status_output("skynet", [(expected, "ONLINE")], vdev_states={"mirror-0": "DEGRADED"})
    elif case == "faulted_leaf":
        status = pool_status_output("skynet", [(expected, "FAULTED")])
    else:
        status = pool_status_output("skynet", [(expected, "ONLINE")], pool_state="DEGRADED")

    rc, imported, mounted, commands = run_boot(
        module,
        monkeypatch,
        tmp_path,
        config,
        imported={"skynet": "11112222333344445555"},
        mounts={"/mnt/skynet/skynetz1": "skynet/skynetz1 zfs rw,noatime"},
        device_identities=identities,
        status_outputs={"skynet": status},
    )
    assert rc == 1
    assert imported == {"skynet": "11112222333344445555"}
    assert mounted == {"/mnt/skynet/skynetz1": "skynet/skynetz1 zfs rw,noatime"}
    assert expected_error in capsys.readouterr().err
    assert ["zpool", "status", "-P", "skynet"] in commands
    assert not any(cmd[:2] in (["zpool", "import"], ["zpool", "export"]) for cmd in commands)
    assert not any(cmd[0] == "zfs" for cmd in commands)


def test_storage_optional_boot_systemd_units_isolate_failure_domain():
    service_template = (REPO_ROOT / "ansible/roles/system/templates/skynet-storage-optional-boot.service.j2").read_text()
    timer_template = (REPO_ROOT / "ansible/roles/system/templates/skynet-storage-optional-boot.timer.j2").read_text()
    service_render = Environment(undefined=StrictUndefined).from_string(service_template).render
    timer_render = Environment(undefined=StrictUndefined).from_string(timer_template).render
    rendered_service = service_render(
        ansible_managed="Managed by Ansible",
        system_storage_boot_unit_name="skynet-storage-boot.service",
        system_storage_optional_boot_before_units=["consumer-b.service", "consumer-a.service", "consumer-b.service"],
        system_storage_boot_helper_path="/usr/local/libexec/skynet-storage-boot",
        system_storage_optional_boot_config_path="/etc/skynet-storage-optional-boot.json",
    )
    assert "DefaultDependencies=no" in rendered_service
    assert (
        "After=local-fs.target systemd-modules-load.service systemd-udevd.service systemd-udev-trigger.service skynet-storage-boot.service"
    ) in rendered_service
    assert "Wants=systemd-modules-load.service" in rendered_service
    assert "Before=consumer-a.service consumer-b.service" in rendered_service
    assert "[Install]" not in rendered_service
    assert "WantedBy=" not in rendered_service
    assert "multi-user.target" not in rendered_service
    assert "Type=oneshot" in rendered_service
    assert "RemainAfterExit=yes" in rendered_service
    assert "ExecStart=/usr/local/libexec/skynet-storage-boot /etc/skynet-storage-optional-boot.json" in rendered_service
    assert "TimeoutStartSec=90" in rendered_service
    rendered_without_consumers = service_render(
        ansible_managed="Managed by Ansible",
        system_storage_boot_unit_name="skynet-storage-boot.service",
        system_storage_optional_boot_before_units=[],
        system_storage_boot_helper_path="/usr/local/libexec/skynet-storage-boot",
        system_storage_optional_boot_config_path="/etc/skynet-storage-optional-boot.json",
    )
    assert "Before=" not in rendered_without_consumers
    rendered_timer = timer_render(
        ansible_managed="Managed by Ansible",
        system_storage_boot_unit_name="skynet-storage-boot.service",
        system_storage_optional_boot_unit_name="skynet-storage-optional-boot.service",
        system_storage_optional_boot_timer_on_boot_sec="15s",
    )
    assert "skynet-storage-boot.service" not in rendered_timer
    assert "After=" not in rendered_timer
    assert "OnBootSec=15s" in rendered_timer
    assert "AccuracySec=1s" in rendered_timer
    assert "Unit=skynet-storage-optional-boot.service" in rendered_timer
    assert "WantedBy=timers.target" in rendered_timer


def test_storage_optional_boot_validation_and_tasks_remain_fail_closed():
    def flatten(tasks):
        for task in tasks:
            yield task
            for branch in ("block", "rescue", "always"):
                yield from flatten(task.get(branch, []))

    validate_tasks = list(
        flatten(yaml.safe_load((REPO_ROOT / "ansible/roles/system/tasks/storage_optional_boot_validate.yml").read_text()))
    )
    core_tasks = list(flatten(yaml.safe_load((REPO_ROOT / "ansible/roles/system/tasks/storage_boot_validate.yml").read_text())))
    core_pool_assert = next(task for task in core_tasks if "Validate declared exact GUID pools" in task.get("name", ""))
    core_that = " ".join(core_pool_assert["ansible.builtin.assert"]["that"])
    assert "system_storage_boot_pool.name not in ['skynet', 'phase1rocky']" in core_that
    assert "read_only | default(false) is boolean" in core_that
    assert any("Require read-only mounts for read-only pools" in task.get("name", "") for task in core_tasks)
    optional_pool_assert = next(task for task in validate_tasks if "Validate declared optional pools" in task.get("name", ""))
    optional_that = " ".join(optional_pool_assert["ansible.builtin.assert"]["that"])
    assert "system_storage_optional_boot_pool.name != 'phase1rocky'" in optional_that
    assert "system_storage_optional_boot_pool.read_only | default(false) is boolean" in optional_that
    core_input_assert = next(
        task for task in core_tasks if "Validate exact pool and dataset selections before changes" in task.get("name", "")
    )
    assert any(
        "system_storage_boot_device_wait_seconds is not boolean" in condition
        for condition in core_input_assert["ansible.builtin.assert"]["that"]
    )
    optional_mount_assert = next(task for task in validate_tasks if "Validate declared optional dataset mounts" in task.get("name", ""))
    assert any(
        "system_storage_optional_boot_mount.dataset is match('^[A-Za-z][A-Za-z0-9_.-]*(/[A-Za-z0-9_.:-]+)*$')" in condition
        for condition in optional_mount_assert["ansible.builtin.assert"]["that"]
    )
    core_mount_assert = next(task for task in core_tasks if "Validate declared exact dataset mounts" in task.get("name", ""))
    assert any(
        "system_storage_boot_mount.dataset is match('^[A-Za-z][A-Za-z0-9_.-]*(/[A-Za-z0-9_.:-]+)*$')" in condition
        for condition in core_mount_assert["ansible.builtin.assert"]["that"]
    )
    disjoint_assert = next(task for task in validate_tasks if task.get("when") == "system_storage_boot_enabled | default(false)")
    disjoint_that = " ".join(disjoint_assert["ansible.builtin.assert"]["that"])
    for fragment in (
        "map(attribute='name')",
        "map(attribute='guid')",
        "map(attribute='devices')",
        "map(attribute='dataset')",
        "map(attribute='mountpoint')",
        "system_storage_optional_boot_before_units",
        "intersect",
        "system_storage_optional_boot_unit_name not in system_storage_boot_before_units",
        "system_storage_optional_boot_timer_name not in system_storage_boot_before_units",
    ):
        assert fragment in disjoint_that
    ordering_assert = next(task for task in validate_tasks if "Validate optional startup ordering units" in task.get("name", ""))
    ordering_that = " ".join(ordering_assert["ansible.builtin.assert"]["that"])
    for forbidden_target in (
        "multi-user.target",
        "timers.target",
        "default.target",
        "basic.target",
        "sysinit.target",
        "local-fs.target",
        "network.target",
        "network-online.target",
        "system_storage_boot_unit_name",
        "system_storage_optional_boot_unit_name",
        "system_storage_optional_boot_timer_name",
    ):
        assert forbidden_target in ordering_that

    install_tasks = yaml.safe_load((REPO_ROOT / "ansible/roles/system/tasks/storage_optional_boot.yml").read_text())
    assert install_tasks[0]["when"] == "ansible_check_mode"
    assert "ansible.builtin.debug" in install_tasks[0]
    assert "ansible.builtin.copy" not in install_tasks[0]
    assert install_tasks[1]["when"] == "not ansible_check_mode"
    nested = list(flatten(install_tasks[1]["block"]))
    modules = {module for task in nested for module in task if module.startswith("ansible.builtin.")}
    assert {"ansible.builtin.file", "ansible.builtin.copy", "ansible.builtin.template", "ansible.builtin.systemd_service"} <= modules
    assert not any(
        module.startswith("ansible.builtin.")
        and module
        not in {
            "ansible.builtin.file",
            "ansible.builtin.copy",
            "ansible.builtin.template",
            "ansible.builtin.systemd_service",
            "ansible.builtin.meta",
            "ansible.builtin.fail",
            "ansible.builtin.debug",
        }
        for task in install_tasks
        for module in task
    )
    config_copy = next(task for task in nested if "Write reviewed optional boot configuration" in task.get("name", ""))
    assert "'scope': 'optional'" in config_copy["ansible.builtin.copy"]["content"]
    timer_task = next(task for task in nested if "Enable and start the optional boot trigger timer" in task.get("name", ""))
    assert timer_task["ansible.builtin.systemd_service"]["name"] == "{{ system_storage_optional_boot_timer_name }}"
    assert timer_task["ansible.builtin.systemd_service"]["enabled"] is True
    assert "restarted" in timer_task["ansible.builtin.systemd_service"]["state"]
    assert "started" in timer_task["ansible.builtin.systemd_service"]["state"]
    service_task = next(task for task in nested if "Run the idempotent optional storage boot check" in task.get("name", ""))
    assert service_task["ansible.builtin.systemd_service"]["name"] == "{{ system_storage_optional_boot_unit_name }}"
    assert "enabled" not in service_task["ansible.builtin.systemd_service"]
    assert "system_storage_optional_boot_helper.changed" in service_task["ansible.builtin.systemd_service"]["state"]
    assert "system_storage_optional_boot_config.changed" in service_task["ansible.builtin.systemd_service"]["state"]
    assert "system_storage_optional_boot_unit.changed" in service_task["ansible.builtin.systemd_service"]["state"]
    assert not any("WantedBy=multi-user.target" in task.get("ansible.builtin.template", {}).get("src", "") for task in nested)
    rescue = install_tasks[1].get("rescue", [])
    assert any("ansible.builtin.fail" in task for task in rescue)
    boot_task = list(flatten(yaml.safe_load((REPO_ROOT / "ansible/roles/system/tasks/storage_boot.yml").read_text())))
    boot_config_copy = next(
        task
        for task in boot_task
        if isinstance(task.get("ansible.builtin.copy"), dict)
        and task["ansible.builtin.copy"].get("dest") == "{{ system_storage_boot_config_path }}"
    )
    assert "'scope': 'core'" in boot_config_copy["ansible.builtin.copy"]["content"]


def valid_optional_boot_ansible_vars(tmp_path):
    return {
        "system_storage_boot_enabled": True,
        "system_storage_boot_pools": [
            {
                "name": "corepool",
                "guid": "22223333444455556666",
                "devices": ["/dev/disk/by-id/wwn-0x9999000000000002-part1"],
            }
        ],
        "system_storage_boot_mounts": [{"dataset": "corepool/data", "mountpoint": "/mnt/corepool/data", "read_only": False}],
        "system_storage_boot_before_units": ["core-consumer.service"],
        "system_storage_boot_config_path": "/etc/skynet-storage-boot.json",
        "system_storage_boot_unit_name": "skynet-storage-boot.service",
        "system_storage_boot_helper_path": str(tmp_path / "helpers" / "skynet-storage-boot"),
        "system_storage_boot_device_wait_seconds": 0,
        "system_storage_optional_boot_enabled": True,
        "system_storage_optional_boot_pools": [
            {
                "name": "skynet",
                "guid": "11112222333344445555",
                "devices": ["/dev/disk/by-id/wwn-0x9999000000000001-part1"],
                "read_only": True,
            }
        ],
        "system_storage_optional_boot_mounts": [
            {
                "dataset": "skynet/skynetz1",
                "mountpoint": "/mnt/skynet/skynetz1",
                "read_only": True,
            }
        ],
        "system_storage_optional_boot_before_units": ["optional-consumer.service"],
        "system_storage_optional_boot_device_wait_seconds": 0,
        "system_storage_optional_boot_config_path": str(tmp_path / "etc" / "skynet-storage-optional-boot.json"),
        "system_storage_optional_boot_unit_name": "skynet-storage-optional-boot.service",
        "system_storage_optional_boot_timer_name": "skynet-storage-optional-boot.timer",
        "system_storage_optional_boot_timer_on_boot_sec": "15s",
    }


def run_offline_ansible(tmp_path, variables, task_files, *, check, action_plugins=None):
    playbook = tmp_path / "offline-playbook.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "name": "Exercise storage boot tasks offline",
                    "hosts": "localhost",
                    "connection": "local",
                    "gather_facts": False,
                    "vars": variables,
                    "tasks": [{"ansible.builtin.import_tasks": str(path)} for path in task_files],
                }
            ],
            sort_keys=False,
        )
    )
    config = tmp_path / "ansible.cfg"
    filter_plugins = REPO_ROOT / "ansible/roles/system/filter_plugins"
    config_lines = ["[defaults]", "stdout_callback = default", f"filter_plugins = {filter_plugins}"]
    if action_plugins is not None:
        config_lines.append(f"action_plugins = {action_plugins}")
    config.write_text("\n".join(config_lines) + "\n")
    for directory in ("ansible-home", "ansible-local", "ansible-remote"):
        (tmp_path / directory).mkdir(exist_ok=True)
    env = {
        **os.environ,
        "ANSIBLE_CONFIG": str(config),
        "ANSIBLE_HOME": str(tmp_path / "ansible-home"),
        "ANSIBLE_LOCAL_TEMP": str(tmp_path / "ansible-local"),
        "ANSIBLE_REMOTE_TEMP": str(tmp_path / "ansible-remote"),
        "ANSIBLE_NOCOLOR": "1",
    }
    command = [ANSIBLE_PLAYBOOK, "-i", "localhost,", str(playbook)]
    if check:
        command.append("--check")
    return subprocess.run(
        command,
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def run_optional_boot_ansible(tmp_path, variables):
    return run_offline_ansible(
        tmp_path,
        variables,
        [ROLE_TASKS / "storage_optional_boot_validate.yml", ROLE_TASKS / "storage_optional_boot.yml"],
        check=True,
    )


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
def test_storage_optional_boot_real_ansible_check_mode_passes_without_mutation(tmp_path):
    variables = valid_optional_boot_ansible_vars(tmp_path)
    result = run_optional_boot_ansible(tmp_path, variables)
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "Would install" in output
    assert "No imports, mounts, timer actions or service actions are performed in check mode." in output
    assert not Path(variables["system_storage_boot_helper_path"]).exists()
    assert not Path(variables["system_storage_optional_boot_config_path"]).exists()


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
@pytest.mark.parametrize(
    ("case", "expected_error"),
    [
        ("phase1rocky", "phase1rocky is forbidden"),
        ("read_write_mount_on_read_only_pool", "must also declare read_only: true"),
        ("core_pool_overlap", "must not overlap"),
        ("core_device_overlap", "must not overlap"),
        ("core_dataset_overlap", "must not overlap"),
        ("core_mountpoint_overlap", "must not overlap"),
        ("core_before_units_overlap", "must not overlap"),
        ("core_before_units_optional_service", "must not overlap"),
        ("core_before_units_optional_timer", "must not overlap"),
        ("forbidden_before_unit", "must not reference core boot targets or boot units"),
        ("non_boolean_read_only", "optional strict read_only boolean"),
        ("malformed_dataset", "Each optional mount requires"),
        ("conflicting_helper_and_optional_config", "Optional storage boot inputs are incomplete or invalid"),
        ("conflicting_optional_and_core_config", "Optional storage boot inputs are incomplete or invalid"),
        ("conflicting_optional_config_and_service_unit", "Optional storage boot inputs are incomplete or invalid"),
        ("redundant_double_slash_optional_config", "Optional storage boot inputs are incomplete or invalid"),
        ("redundant_dot_segment_optional_config", "Optional storage boot inputs are incomplete or invalid"),
        ("redundant_parent_segment_optional_config", "Optional storage boot inputs are incomplete or invalid"),
        ("whitespace_optional_config_path", "Optional storage boot inputs are incomplete or invalid"),
        ("percent_helper_path", "Optional storage boot inputs are incomplete or invalid"),
        (
            "nested_optional_mountpoint_under_core",
            "Core and optional mountpoints must not be equal or nested in either direction.",
        ),
        (
            "nested_core_mountpoint_under_optional",
            "Core and optional mountpoints must not be equal or nested in either direction.",
        ),
    ],
)
def test_storage_optional_boot_real_ansible_rejects_invalid_optional_configs(tmp_path, case, expected_error):
    variables = valid_optional_boot_ansible_vars(tmp_path)
    if case == "phase1rocky":
        variables["system_storage_optional_boot_pools"][0]["name"] = "phase1rocky"
        variables["system_storage_optional_boot_mounts"][0]["dataset"] = "phase1rocky/skynetz1"
    elif case == "read_write_mount_on_read_only_pool":
        variables["system_storage_optional_boot_mounts"][0]["read_only"] = False
    elif case == "core_pool_overlap":
        variables["system_storage_boot_pools"][0]["name"] = "skynet"
    elif case == "core_device_overlap":
        variables["system_storage_boot_pools"][0]["devices"] = list(variables["system_storage_optional_boot_pools"][0]["devices"])
    elif case == "core_dataset_overlap":
        variables["system_storage_boot_mounts"][0]["dataset"] = "skynet/skynetz1"
    elif case == "core_mountpoint_overlap":
        variables["system_storage_boot_mounts"][0]["mountpoint"] = "/mnt/skynet/skynetz1"
    elif case == "core_before_units_overlap":
        variables["system_storage_boot_before_units"] = ["optional-consumer.service"]
    elif case == "core_before_units_optional_service":
        variables["system_storage_boot_before_units"] = ["skynet-storage-optional-boot.service"]
    elif case == "core_before_units_optional_timer":
        variables["system_storage_boot_before_units"] = ["skynet-storage-optional-boot.timer"]
    elif case == "forbidden_before_unit":
        variables["system_storage_optional_boot_before_units"] = ["multi-user.target"]
    elif case == "non_boolean_read_only":
        variables["system_storage_optional_boot_pools"][0]["read_only"] = "true"
    elif case == "malformed_dataset":
        variables["system_storage_optional_boot_mounts"][0]["dataset"] = "skynet//skynetz1"
    elif case == "conflicting_helper_and_optional_config":
        variables["system_storage_boot_helper_path"] = variables["system_storage_optional_boot_config_path"]
    elif case == "conflicting_optional_and_core_config":
        variables["system_storage_optional_boot_config_path"] = "/etc/skynet-storage-boot.json"
    elif case == "conflicting_optional_config_and_service_unit":
        variables["system_storage_optional_boot_config_path"] = "/etc/systemd/system/skynet-storage-optional-boot.service"
    elif case == "redundant_double_slash_optional_config":
        variables["system_storage_optional_boot_config_path"] = "/etc//skynet-storage-optional-boot.json"
    elif case == "redundant_dot_segment_optional_config":
        variables["system_storage_optional_boot_config_path"] = "/etc/./skynet-storage-optional-boot.json"
    elif case == "redundant_parent_segment_optional_config":
        variables["system_storage_optional_boot_config_path"] = "/etc/../etc/skynet-storage-optional-boot.json"
    elif case == "whitespace_optional_config_path":
        variables["system_storage_optional_boot_config_path"] = "/etc/skynet storage optional.json"
    elif case == "percent_helper_path":
        variables["system_storage_boot_helper_path"] = "/usr/local/libexec/skynet-%n-storage-boot"
    elif case == "nested_optional_mountpoint_under_core":
        variables["system_storage_optional_boot_mounts"][0]["mountpoint"] = "/mnt/corepool/data/child"
    elif case == "nested_core_mountpoint_under_optional":
        variables["system_storage_optional_boot_mounts"][0]["mountpoint"] = "/mnt/corepool"
    else:
        raise AssertionError(f"unhandled case: {case}")

    result = run_optional_boot_ansible(tmp_path, variables)
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert expected_error in output, output


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
@pytest.mark.parametrize("case", ["sibling_prefix", "same_scope_nested", "colon_datasets"])
def test_storage_optional_boot_real_ansible_accepts_valid_edge_cases(tmp_path, case):
    variables = valid_optional_boot_ansible_vars(tmp_path)
    if case == "sibling_prefix":
        variables["system_storage_optional_boot_mounts"][0]["mountpoint"] = "/mnt/corepool/data2"
    elif case == "same_scope_nested":
        variables["system_storage_optional_boot_mounts"].append({"dataset": "skynet", "mountpoint": "/mnt/skynet", "read_only": True})
    elif case == "colon_datasets":
        variables["system_storage_boot_mounts"][0]["dataset"] = "corepool/data:v1"
        variables["system_storage_optional_boot_mounts"][0]["dataset"] = "skynet/archive:2026"
    else:
        raise AssertionError(f"unhandled case: {case}")
    result = run_optional_boot_ansible(tmp_path, variables)
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "Would install" in output


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
def test_storage_boot_core_real_ansible_accepts_colon_dataset_names(tmp_path):
    variables = valid_optional_boot_ansible_vars(tmp_path)
    variables["system_storage_boot_mounts"][0]["dataset"] = "corepool/data:v1"
    result = run_offline_ansible(tmp_path, variables, [ROLE_TASKS / "storage_boot_validate.yml"], check=True)
    output = result.stdout + result.stderr
    assert result.returncode == 0, output


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
@pytest.mark.parametrize(
    "case",
    [
        "conflicting_helper_and_config",
        "conflicting_config_and_unit",
        "redundant_double_slash",
        "redundant_dot_segment",
        "redundant_parent_segment",
        "whitespace_helper_path",
        "percent_config_path",
        "unit_name_starting_with_dash",
    ],
)
def test_storage_boot_core_real_ansible_rejects_unsafe_destinations(tmp_path, case):
    variables = valid_optional_boot_ansible_vars(tmp_path)
    if case == "conflicting_helper_and_config":
        variables["system_storage_boot_helper_path"] = "/etc/skynet-storage-boot.json"
    elif case == "conflicting_config_and_unit":
        variables["system_storage_boot_config_path"] = "/etc/systemd/system/skynet-storage-boot.service"
    elif case == "redundant_double_slash":
        variables["system_storage_boot_config_path"] = "/etc//skynet-storage-boot.json"
    elif case == "redundant_dot_segment":
        variables["system_storage_boot_config_path"] = "/etc/./skynet-storage-boot.json"
    elif case == "redundant_parent_segment":
        variables["system_storage_boot_config_path"] = "/etc/../etc/skynet-storage-boot.json"
    elif case == "whitespace_helper_path":
        variables["system_storage_boot_helper_path"] = "/usr/local/libexec/skynet storage boot"
    elif case == "percent_config_path":
        variables["system_storage_boot_config_path"] = "/etc/skynet-%n-storage-boot.json"
    elif case == "unit_name_starting_with_dash":
        variables["system_storage_boot_unit_name"] = "-skynet-storage-boot.service"
    else:
        raise AssertionError(f"unhandled case: {case}")
    result = run_offline_ansible(tmp_path, variables, [ROLE_TASKS / "storage_boot_validate.yml"], check=True)
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "Storage boot inputs are incomplete or invalid" in output, output


def retire_boot_ansible_vars(tmp_path):
    return {
        "system_storage_boot_helper_path": str(tmp_path / "helpers" / "skynet-storage-boot"),
        "system_storage_optional_boot_config_path": str(tmp_path / "etc" / "skynet-storage-optional-boot.json"),
        "system_storage_optional_boot_unit_name": "skynet-test-optional-retire.service",
        "system_storage_optional_boot_timer_name": "skynet-test-optional-retire.timer",
    }


def valid_optional_retire_config_json():
    return json.dumps(
        {
            "scope": "optional",
            "pools": [
                {
                    "name": "skynet",
                    "guid": "11112222333344445555",
                    "devices": ["/dev/disk/by-id/wwn-0x9999000000000001-part1"],
                }
            ],
            "mounts": [
                {
                    "dataset": "skynet/skynetz1",
                    "mountpoint": "/mnt/skynet/skynetz1",
                    "read_only": True,
                }
            ],
            "device_wait_seconds": 0,
        }
    )


RETIRE_RELOAD_MARKER_CONTENT = "skynet-storage-optional-boot-retire-reload-pending"


def run_retire_ansible_with_shims(
    tmp_path,
    variables,
    *,
    check,
    shim_stat=False,
    shim_command=False,
    shim_systemd_service=False,
    shim_copy=False,
    extra_vars=None,
):
    action_plugins = tmp_path / "action_plugins"
    action_plugins.mkdir(exist_ok=True)
    calls_path = tmp_path / "retire-calls.jsonl"
    calls_path.unlink(missing_ok=True)
    run_variables = {**variables, "fixture_retire_calls": str(calls_path)}
    if extra_vars:
        run_variables.update(extra_vars)
    if shim_stat:
        (action_plugins / "skynet_fixture_owned_stat.py").write_text(
            """import os
import stat

from ansible.plugins.action import ActionBase


class ActionModule(ActionBase):
    def run(self, tmp=None, task_vars=None):
        path = self._task.args["path"]
        try:
            metadata = os.lstat(path)
        except FileNotFoundError:
            return {"changed": False, "stat": {"exists": False}}
        return {
            "changed": False,
            "stat": {
                "exists": True,
                "path": path,
                "isreg": stat.S_ISREG(metadata.st_mode),
                "islnk": stat.S_ISLNK(metadata.st_mode),
                "isdir": stat.S_ISDIR(metadata.st_mode),
                "uid": 0,
                "gid": 0,
                "wgrp": bool(metadata.st_mode & stat.S_IWGRP),
                "woth": bool(metadata.st_mode & stat.S_IWOTH),
            },
        }
"""
        )
    if shim_command:
        (action_plugins / "skynet_fixture_command.py").write_text(
            r"""import json
import os
from pathlib import Path

from ansible.plugins.action import ActionBase


class ActionModule(ActionBase):
    def run(self, tmp=None, task_vars=None):
        variables = task_vars or {}
        argv = list(self._task.args.get("argv") or [])
        record = Path(variables["fixture_retire_calls"])
        with record.open("a", encoding="utf-8") as output:
            output.write(json.dumps({"module": "command", "argv": argv}) + "\n")
        if argv[:2] == ["systemctl", "show"]:
            stdout = variables.get(
                "fixture_systemctl_stdout",
                "ActiveState=inactive\nSubState=dead\nLoadState=loaded\nJob=\n",
            )
            return {"changed": False, "rc": 0, "stdout": stdout, "stdout_lines": stdout.splitlines(), "stderr": ""}
        if len(argv) == 3 and argv[0] == "unlink" and argv[1] == "--":
            try:
                os.unlink(argv[2])
            except FileNotFoundError:
                return {"changed": False, "failed": True, "msg": "fixture unlink target missing", "rc": 1}
            return {"changed": True, "rc": 0, "stdout": "", "stdout_lines": [], "stderr": ""}
        return {"changed": False, "failed": True, "msg": f"unexpected fixture command: {argv}", "rc": 2}
"""
        )
    if shim_systemd_service:
        (action_plugins / "skynet_fixture_systemd_service.py").write_text(
            r"""import json
from pathlib import Path

from ansible.plugins.action import ActionBase


class ActionModule(ActionBase):
    def run(self, tmp=None, task_vars=None):
        variables = task_vars or {}
        arguments = dict(self._task.args or {})
        record = Path(variables["fixture_retire_calls"])
        with record.open("a", encoding="utf-8") as output:
            output.write(json.dumps({"module": "systemd_service", "args": arguments}, default=str) + "\n")
        if arguments.get("daemon_reload"):
            if variables.get("fixture_daemon_reload_fail"):
                return {"changed": False, "failed": True, "msg": "fixture daemon_reload failure"}
            return {"changed": True, "msg": "fixture daemon_reload complete"}
        return {"changed": True, "msg": "fixture service state applied"}
"""
        )
    if shim_copy:
        (action_plugins / "skynet_fixture_copy.py").write_text(
            r"""import json
import os
from pathlib import Path

from ansible.plugins.action import ActionBase


class ActionModule(ActionBase):
    def run(self, tmp=None, task_vars=None):
        variables = task_vars or {}
        arguments = dict(self._task.args or {})
        record = Path(variables["fixture_retire_calls"])
        with record.open("a", encoding="utf-8") as output:
            output.write(json.dumps({"module": "copy", "dest": arguments.get("dest")}, default=str) + "\n")
        destination = Path(arguments["dest"])
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(arguments.get("content", ""))
        if "mode" in arguments:
            os.chmod(destination, int(str(arguments["mode"]), 8))
        return {"changed": True, "dest": str(destination)}
"""
        )
    retire_source = (ROLE_TASKS / "storage_optional_boot_retire.yml").read_text()
    replacements = []
    if shim_stat:
        replacements.append(("ansible.builtin.stat:", "skynet_fixture_owned_stat:"))
    if shim_command:
        replacements.append(("ansible.builtin.command:", "skynet_fixture_command:"))
    if shim_systemd_service:
        replacements.append(("ansible.builtin.systemd_service:", "skynet_fixture_systemd_service:"))
    if shim_copy:
        replacements.append(("ansible.builtin.copy:", "skynet_fixture_copy:"))
    shimmed_source = retire_source
    for original, replacement in replacements:
        assert original in shimmed_source
        shimmed_source = shimmed_source.replace(original, replacement)
    assert shimmed_source != retire_source or not replacements
    shimmed_task = tmp_path / "storage_optional_boot_retire_shimmed.yml"
    shimmed_task.write_text(shimmed_source)
    return run_offline_ansible(
        tmp_path,
        run_variables,
        [shimmed_task],
        check=check,
        action_plugins=action_plugins if replacements else None,
    )


def read_retire_calls(tmp_path):
    calls_path = tmp_path / "retire-calls.jsonl"
    if not calls_path.exists():
        return []
    return [json.loads(line) for line in calls_path.read_text().splitlines() if line.strip()]


def run_retire_ansible_with_owned_stat_shim(tmp_path, variables, *, check):
    return run_retire_ansible_with_shims(tmp_path, variables, check=check, shim_stat=True)


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
@pytest.mark.parametrize("check", [False, True])
def test_storage_optional_boot_retire_real_ansible_fresh_host_is_noop(tmp_path, check):
    variables = retire_boot_ansible_vars(tmp_path)
    result = run_offline_ansible(tmp_path, variables, [ROLE_TASKS / "storage_optional_boot_retire.yml"], check=check)
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "changed=0" in output
    assert not Path(variables["system_storage_optional_boot_config_path"]).exists()


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
def test_storage_optional_boot_retire_real_ansible_check_mode_previews_without_mutation(tmp_path):
    variables = retire_boot_ansible_vars(tmp_path)
    config_path = Path(variables["system_storage_optional_boot_config_path"])
    config_path.parent.mkdir(parents=True)
    config_path.write_text(valid_optional_retire_config_json())
    config_path.chmod(0o644)
    before = config_path.read_text()
    result = run_retire_ansible_with_owned_stat_shim(tmp_path, variables, check=True)
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "Would disable and stop optional boot timer" in output
    assert "validated role-owned regular files" in output
    assert str(config_path) in output
    assert config_path.read_text() == before
    assert stat.S_IMODE(config_path.stat().st_mode) == 0o644


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
@pytest.mark.parametrize("mode", [0o664, 0o666])
@pytest.mark.parametrize("check", [False, True])
def test_storage_optional_boot_retire_rejects_writable_owned_config_without_mutation(tmp_path, mode, check):
    variables = retire_boot_ansible_vars(tmp_path)
    config_path = Path(variables["system_storage_optional_boot_config_path"])
    config_path.parent.mkdir(parents=True)
    config_path.write_text(valid_optional_retire_config_json())
    config_path.chmod(mode)
    before = config_path.read_text()
    result = run_retire_ansible_with_owned_stat_shim(tmp_path, variables, check=check)
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "root-owned" in output
    assert "Would disable and stop optional boot timer" not in output
    assert "Inspect optional boot service state before retirement" not in output
    assert "Remove verified optional boot artifacts non-recursively" not in output
    assert config_path.read_text() == before
    assert stat.S_IMODE(config_path.stat().st_mode) == mode


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
@pytest.mark.parametrize("check", [False, True])
@pytest.mark.parametrize("case", ["directory", "symlink", "plain_text", "core_json"])
def test_storage_optional_boot_retire_real_ansible_rejects_ambiguous_config_paths(tmp_path, case, check):
    variables = retire_boot_ansible_vars(tmp_path)
    config_path = Path(variables["system_storage_optional_boot_config_path"])
    config_path.parent.mkdir(parents=True)
    sentinel = None
    target = None
    if case == "directory":
        config_path.mkdir()
        sentinel = config_path / "sentinel.txt"
        sentinel.write_text("synthetic sentinel contents\n")
    elif case == "symlink":
        target = tmp_path / "sentinel-target.txt"
        target.write_text("synthetic symlink target contents\n")
        config_path.symlink_to(target)
    elif case == "plain_text":
        config_path.write_text("unrelated regular file contents\n")
    elif case == "core_json":
        config_path.write_text(json.dumps({"scope": "core", "pools": [], "mounts": []}))
    else:
        raise AssertionError(f"unhandled case: {case}")

    result = run_offline_ansible(
        tmp_path,
        variables,
        [ROLE_TASKS / "storage_optional_boot_retire.yml"],
        check=check,
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    if case == "directory":
        assert config_path.is_dir()
        assert sentinel is not None and sentinel.read_text() == "synthetic sentinel contents\n"
        assert "not a regular file" in output
    elif case == "symlink":
        assert config_path.is_symlink()
        assert target is not None and target.read_text() == "synthetic symlink target contents\n"
        assert "not a regular file" in output
    elif case == "plain_text":
        assert config_path.is_file()
        assert config_path.read_text() == "unrelated regular file contents\n"
    else:
        assert config_path.is_file()
        assert json.loads(config_path.read_text()) == {"scope": "core", "pools": [], "mounts": []}
        assert "not a reviewed optional-scope mapping" in output


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
@pytest.mark.skipif(os.geteuid() == 0, reason="requires a non-root pytest user")
@pytest.mark.parametrize("check", [False, True])
def test_storage_optional_boot_retire_real_ansible_rejects_non_root_config_before_systemctl(tmp_path, check):
    variables = retire_boot_ansible_vars(tmp_path)
    config_path = Path(variables["system_storage_optional_boot_config_path"])
    config_path.parent.mkdir(parents=True)
    config_path.write_text(valid_optional_retire_config_json())
    before = config_path.read_text()
    result = run_offline_ansible(
        tmp_path,
        variables,
        [ROLE_TASKS / "storage_optional_boot_retire.yml"],
        check=check,
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "root-owned" in output
    assert "Would disable and stop optional boot timer" not in output
    assert "Inspect optional boot service state before retirement" not in output
    assert "Remove verified optional boot artifacts non-recursively" not in output
    assert config_path.is_file()
    assert config_path.read_text() == before


def retire_reload_marker_path(variables):
    return Path(variables["system_storage_optional_boot_config_path"] + ".reload-pending")


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
def test_storage_optional_boot_retire_recovers_config_and_pending_marker(tmp_path):
    variables = retire_boot_ansible_vars(tmp_path)
    config_path = Path(variables["system_storage_optional_boot_config_path"])
    marker_path = retire_reload_marker_path(variables)
    config_path.parent.mkdir(parents=True)
    config_path.write_text(valid_optional_retire_config_json())
    config_path.chmod(0o644)
    marker_path.write_text(RETIRE_RELOAD_MARKER_CONTENT + "\n")
    marker_path.chmod(0o600)
    result = run_retire_ansible_with_shims(
        tmp_path,
        variables,
        check=False,
        shim_stat=True,
        shim_command=True,
        shim_systemd_service=True,
        shim_copy=True,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert not config_path.exists()
    assert not marker_path.exists()
    calls = read_retire_calls(tmp_path)
    unlink_calls = [call for call in calls if call["module"] == "command" and call["argv"][:2] == ["unlink", "--"]]
    assert [call["argv"][2] for call in unlink_calls] == [str(config_path), str(marker_path)]
    daemon_indices = [
        index for index, call in enumerate(calls) if call["module"] == "systemd_service" and call["args"].get("daemon_reload")
    ]
    assert len(daemon_indices) == 1
    marker_unlink_index = next(
        index for index, call in enumerate(calls) if call["module"] == "command" and call["argv"][:3] == ["unlink", "--", str(marker_path)]
    )
    assert daemon_indices[0] < marker_unlink_index
    assert not any(call["module"] == "copy" for call in calls)


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
def test_storage_optional_boot_retire_retries_pending_reload_marker_only(tmp_path):
    variables = retire_boot_ansible_vars(tmp_path)
    marker_path = retire_reload_marker_path(variables)
    marker_path.parent.mkdir(parents=True)
    marker_path.write_text(RETIRE_RELOAD_MARKER_CONTENT + "\n")
    marker_path.chmod(0o600)
    shims = {"shim_stat": True, "shim_command": True, "shim_systemd_service": True, "shim_copy": True}

    failed = run_retire_ansible_with_shims(
        tmp_path,
        variables,
        check=False,
        extra_vars={"fixture_daemon_reload_fail": True},
        **shims,
    )
    failed_output = failed.stdout + failed.stderr
    assert failed.returncode != 0, failed_output
    assert marker_path.is_file()
    assert marker_path.read_text() == RETIRE_RELOAD_MARKER_CONTENT + "\n"
    failed_calls = read_retire_calls(tmp_path)
    assert not any(call["module"] == "command" and call["argv"][:2] == ["unlink", "--"] for call in failed_calls)
    assert any(call["module"] == "systemd_service" and call["args"].get("daemon_reload") for call in failed_calls)

    retried = run_retire_ansible_with_shims(tmp_path, variables, check=False, **shims)
    assert retried.returncode == 0, retried.stdout + retried.stderr
    assert not marker_path.exists()
    retried_calls = read_retire_calls(tmp_path)
    daemon_index = next(
        index for index, call in enumerate(retried_calls) if call["module"] == "systemd_service" and call["args"].get("daemon_reload")
    )
    marker_unlink_index = next(
        index
        for index, call in enumerate(retried_calls)
        if call["module"] == "command" and call["argv"][:3] == ["unlink", "--", str(marker_path)]
    )
    assert daemon_index < marker_unlink_index

    fresh = run_retire_ansible_with_shims(tmp_path, variables, check=False, **shims)
    fresh_output = fresh.stdout + fresh.stderr
    assert fresh.returncode == 0, fresh_output
    assert "changed=0" in fresh_output
    assert read_retire_calls(tmp_path) == []


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
def test_storage_optional_boot_retire_check_mode_previews_pending_reload_marker_only(tmp_path):
    variables = retire_boot_ansible_vars(tmp_path)
    marker_path = retire_reload_marker_path(variables)
    marker_path.parent.mkdir(parents=True)
    marker_path.write_text(RETIRE_RELOAD_MARKER_CONTENT + "\n")
    marker_path.chmod(0o600)
    result = run_retire_ansible_with_shims(
        tmp_path,
        variables,
        check=True,
        shim_stat=True,
        shim_command=True,
        shim_systemd_service=True,
        shim_copy=True,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "Would disable and stop optional boot timer" in output
    assert "validated role-owned regular files" in output
    assert "pending systemd `daemon-reload`" in output
    assert "unlink reload marker" in output
    assert str(marker_path) in output
    assert "none" in output
    assert marker_path.is_file()
    assert marker_path.read_text() == RETIRE_RELOAD_MARKER_CONTENT + "\n"
    assert read_retire_calls(tmp_path) == []


@pytest.mark.integration
@pytest.mark.skipif(ANSIBLE_PLAYBOOK is None, reason="ansible-playbook is unavailable")
@pytest.mark.parametrize("check", [False, True])
@pytest.mark.parametrize("case", ["directory", "symlink", "plain_text", "mode_0664", "mode_0666"])
def test_storage_optional_boot_retire_rejects_unsafe_pending_reload_marker(tmp_path, case, check):
    variables = retire_boot_ansible_vars(tmp_path)
    marker_path = retire_reload_marker_path(variables)
    marker_path.parent.mkdir(parents=True)
    sentinel = None
    target = None
    mode = None
    if case == "directory":
        marker_path.mkdir()
        sentinel = marker_path / "sentinel.txt"
        sentinel.write_text("synthetic marker sentinel contents\n")
        expected_error = "not a regular file"
    elif case == "symlink":
        target = tmp_path / "marker-target.txt"
        target.write_text("synthetic marker target contents\n")
        marker_path.symlink_to(target)
        expected_error = "not a regular file"
    elif case == "plain_text":
        marker_path.write_text("unrelated pending marker contents\n")
        marker_path.chmod(0o600)
        expected_error = "does not contain the reviewed role marker"
    else:
        mode = int(case.removeprefix("mode_"), 8)
        marker_path.write_text(RETIRE_RELOAD_MARKER_CONTENT + "\n")
        marker_path.chmod(mode)
        expected_error = "root-owned"
    expected_mode = stat.S_IMODE(marker_path.stat().st_mode) if marker_path.is_file() and not marker_path.is_symlink() else None
    result = run_retire_ansible_with_shims(
        tmp_path,
        variables,
        check=check,
        shim_stat=True,
        shim_command=True,
        shim_systemd_service=True,
        shim_copy=True,
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert expected_error in output
    assert "Would disable and stop optional boot timer" not in output
    assert read_retire_calls(tmp_path) == []
    if case == "directory":
        assert marker_path.is_dir()
        assert sentinel is not None and sentinel.read_text() == "synthetic marker sentinel contents\n"
    elif case == "symlink":
        assert marker_path.is_symlink()
        assert target is not None and target.read_text() == "synthetic marker target contents\n"
    else:
        assert marker_path.is_file()
        assert marker_path.read_text() in {
            "unrelated pending marker contents\n",
            RETIRE_RELOAD_MARKER_CONTENT + "\n",
        }
        assert stat.S_IMODE(marker_path.stat().st_mode) == expected_mode


def test_storage_optional_boot_retirement_structure_is_fail_closed_and_wired():
    def flatten(tasks):
        for task in tasks:
            yield task
            for branch in ("block", "rescue", "always"):
                yield from flatten(task.get(branch, []))

    retire_path = ROLE_TASKS / "storage_optional_boot_retire.yml"
    retire_source = retire_path.read_text()
    retire_tasks = list(flatten(yaml.safe_load(retire_source)))
    assert "zpool" not in retire_source
    assert "zfs" not in retire_source
    assert re.search(r"\brm\b", retire_source) is None
    assert not any("ansible.builtin.file" in task for task in retire_tasks)
    blocks = [task for task in retire_tasks if "block" in task]
    assert len(blocks) == 1
    assert all(isinstance(task.get("rescue"), list) and task["rescue"] for task in retire_tasks if "block" in task)
    stats = [task for task in retire_tasks if "ansible.builtin.stat" in task]
    assert len(stats) == 4
    assert all(task["ansible.builtin.stat"]["follow"] is False for task in stats)
    assert {task["ansible.builtin.stat"]["path"] for task in stats} == {
        "/etc/systemd/system/{{ system_storage_optional_boot_timer_name }}",
        "/etc/systemd/system/{{ system_storage_optional_boot_unit_name }}",
        "{{ system_storage_optional_boot_config_path }}",
        "{{ system_storage_optional_boot_config_path }}.reload-pending",
    }
    slurps = [task for task in retire_tasks if "ansible.builtin.slurp" in task]
    assert len(slurps) == 4
    assert {task["ansible.builtin.slurp"]["src"] for task in slurps} == {
        "/etc/systemd/system/{{ system_storage_optional_boot_timer_name }}",
        "/etc/systemd/system/{{ system_storage_optional_boot_unit_name }}",
        "{{ system_storage_optional_boot_config_path }}",
        "{{ system_storage_optional_boot_reload_marker_path }}",
    }
    regular_assert = next(
        task for task in retire_tasks if "Require existing optional boot artifacts to be regular files" in task.get("name", "")
    )
    regular_that = " ".join(regular_assert["ansible.builtin.assert"]["that"])
    assert "stat.isreg | default(false)" in regular_that
    assert "stat.islnk | default(false)" in regular_that
    assert "stat.isdir | default(false)" in regular_that
    assert regular_assert["loop"] == "{{ system_storage_optional_boot_artifact_entries }}"
    timer_markers = next(task for task in retire_tasks if "Verify optional boot timer content markers" in task.get("name", ""))
    timer_that = " ".join(timer_markers["ansible.builtin.assert"]["that"])
    assert "Description=Trigger optional ZFS pool import and mount check after boot" in timer_that
    assert "('Unit=' ~ system_storage_optional_boot_unit_name)" in timer_that
    assert "WantedBy=timers.target" in timer_that
    service_markers = next(task for task in retire_tasks if "Verify optional boot service content markers" in task.get("name", ""))
    service_that = " ".join(service_markers["ansible.builtin.assert"]["that"])
    assert "Description=Import optional daily-use Rocky ZFS pools and mount reviewed datasets" in service_that
    assert "ExecStart=" in service_that
    assert "system_storage_boot_helper_path" in service_that
    assert "system_storage_optional_boot_config_path" in service_that
    assert "'[Install]' not in" in service_that
    config_markers = next(task for task in retire_tasks if "Verify optional boot configuration content markers" in task.get("name", ""))
    config_that = " ".join(config_markers["ansible.builtin.assert"]["that"])
    assert "is mapping" in config_that
    assert "get('scope') == 'optional'" in config_that
    assert "'pools' in system_storage_optional_boot_config_decoded" in config_that
    assert "'mounts' in system_storage_optional_boot_config_decoded" in config_that
    assert "difference(['scope', 'pools', 'mounts', 'device_wait_seconds'])" in config_that
    reload_markers = next(task for task in retire_tasks if "Verify optional boot pending reload marker content" in task.get("name", ""))
    reload_marker_that = " ".join(reload_markers["ansible.builtin.assert"]["that"])
    assert "system_storage_optional_boot_reload_marker_slurp.content | b64decode | trim" in reload_marker_that
    assert "== system_storage_optional_boot_reload_marker_content" in reload_marker_that
    collision_assert = next(task for task in retire_tasks if "Reject pending reload marker path collision" in task.get("name", ""))
    collision_that = " ".join(collision_assert["ansible.builtin.assert"]["that"])
    assert "system_storage_optional_boot_reload_marker_path not in [" in collision_that
    for destination in (
        "system_storage_boot_helper_path",
        "system_storage_boot_config_path | default('')",
        "system_storage_optional_boot_config_path",
        "'/etc/systemd/system/' ~ (system_storage_boot_unit_name | default(''))",
        "'/etc/systemd/system/' ~ system_storage_optional_boot_unit_name",
        "'/etc/systemd/system/' ~ system_storage_optional_boot_timer_name",
    ):
        assert destination in collision_that
    assert collision_assert["ansible.builtin.assert"]["fail_msg"] == (
        "Pending reload marker path collides with a managed storage boot destination; refusing retirement."
    )
    root_assert = next(
        task for task in retire_tasks if "Require root-owned mode and ownership for existing artifacts" in task.get("name", "")
    )
    root_that = " ".join(root_assert["ansible.builtin.assert"]["that"])
    assert "stat.uid | default(-1) == 0" in root_that
    assert "stat.gid | default(-1) == 0" in root_that
    assert "stat.wgrp | default(true)" in root_that
    assert "stat.woth | default(true)" in root_that
    assert root_assert["loop"] == "{{ system_storage_optional_boot_artifact_entries }}"
    preview = next(task for task in retire_tasks if "ansible.builtin.debug" in task)
    assert "ansible_check_mode" in str(preview["when"])
    preview_msg = preview["ansible.builtin.debug"]["msg"]
    assert "Would disable and stop optional boot timer" in preview_msg
    assert "validated role-owned regular files" in preview_msg
    assert "pending systemd `daemon-reload`" in preview_msg
    assert "unlink reload marker" in preview_msg
    block_task = blocks[0]
    block_when = str(block_task["when"])
    assert "system_storage_optional_boot_existing_paths | length > 0" in block_when
    assert "system_storage_optional_boot_reload_marker_file.stat.exists" in block_when
    block_vars = block_task["vars"]
    assert block_vars["system_storage_optional_boot_reload_marker_path"] == (
        "{{ system_storage_optional_boot_config_path }}.reload-pending"
    )
    assert block_vars["system_storage_optional_boot_reload_marker_content"] == RETIRE_RELOAD_MARKER_CONTENT
    reload_needed_var = str(block_vars["system_storage_optional_boot_reload_needed"])
    for marker_condition in (
        "system_storage_optional_boot_timer_file.stat.exists",
        "system_storage_optional_boot_service_file.stat.exists",
        "system_storage_optional_boot_reload_marker_file.stat.exists",
    ):
        assert marker_condition in reload_needed_var
    existing_paths_var = block_vars["system_storage_optional_boot_existing_paths"]
    assert "system_storage_optional_boot_timer_file.stat.exists" in existing_paths_var
    assert "system_storage_optional_boot_service_file.stat.exists" in existing_paths_var
    assert "system_storage_optional_boot_config_file.stat.exists" in existing_paths_var
    assert "reload_marker" not in existing_paths_var
    entries = block_vars["system_storage_optional_boot_artifact_entries"]
    assert len(entries) == 4
    assert {entry["path"] for entry in entries} == {
        "/etc/systemd/system/{{ system_storage_optional_boot_timer_name }}",
        "/etc/systemd/system/{{ system_storage_optional_boot_unit_name }}",
        "{{ system_storage_optional_boot_config_path }}",
        "{{ system_storage_optional_boot_reload_marker_path }}",
    }
    assert any(
        entry["path"] == "{{ system_storage_optional_boot_reload_marker_path }}"
        and "system_storage_optional_boot_reload_marker_file.stat" in str(entry["stat"])
        for entry in entries
    )
    nested = list(flatten(block_task["block"]))
    systemd_tasks = [task for task in nested if "ansible.builtin.systemd_service" in task]
    timer_disable = next(task for task in systemd_tasks if task["ansible.builtin.systemd_service"].get("enabled") is False)
    assert timer_disable["ansible.builtin.systemd_service"]["name"] == "{{ system_storage_optional_boot_timer_name }}"
    assert timer_disable["ansible.builtin.systemd_service"]["state"] == "stopped"
    assert "system_storage_optional_boot_timer_file.stat.exists" in str(timer_disable["when"])
    commands = [task for task in nested if "ansible.builtin.command" in task]
    show_commands = [task for task in commands if task["ansible.builtin.command"]["argv"][:2] == ["systemctl", "show"]]
    assert len(show_commands) == 2
    for command in show_commands:
        assert command["ansible.builtin.command"]["argv"] == [
            "systemctl",
            "show",
            "--property=ActiveState",
            "--property=SubState",
            "--property=LoadState",
            "--property=Job",
            "{{ system_storage_optional_boot_unit_name }}",
        ]
        assert command["changed_when"] is False
        assert command["failed_when"] is False
    pre_show, post_show = show_commands
    idle_asserts = [
        task
        for task in nested
        if "ansible.builtin.assert" in task and "system_storage_optional_boot_unit_idle" in str(task["ansible.builtin.assert"]["that"])
    ]
    assert len(idle_asserts) == 2
    pre_idle = next(task for task in idle_asserts if "pre_retire_state" in str(task))
    post_idle = next(task for task in idle_asserts if "post_retire_state" in str(task))
    assert "system_storage_optional_boot_pre_retire_state.rc == 0" in str(pre_idle)
    assert "system_storage_optional_boot_post_retire_state.rc == 0" in str(post_idle)
    copy_task = next(task for task in nested if "ansible.builtin.copy" in task)
    assert copy_task["ansible.builtin.copy"] == {
        "content": "{{ system_storage_optional_boot_reload_marker_content }}\n",
        "dest": "{{ system_storage_optional_boot_reload_marker_path }}",
        "owner": "root",
        "group": "root",
        "mode": "0600",
    }
    copy_when = str(copy_task["when"])
    assert "not ansible_check_mode" in copy_when
    assert "not system_storage_optional_boot_reload_marker_file.stat.exists" in copy_when
    assert "system_storage_optional_boot_timer_file.stat.exists" in copy_when
    assert "system_storage_optional_boot_service_file.stat.exists" in copy_when
    unlink_tasks = [task for task in commands if task["ansible.builtin.command"]["argv"][:2] == ["unlink", "--"]]
    assert len(unlink_tasks) == 2
    artifact_unlink = next(
        task for task in unlink_tasks if task["ansible.builtin.command"]["argv"][2] == "{{ system_storage_optional_boot_removed_path }}"
    )
    marker_unlink = next(
        task
        for task in unlink_tasks
        if task["ansible.builtin.command"]["argv"][2] == "{{ system_storage_optional_boot_reload_marker_path }}"
    )
    assert artifact_unlink["changed_when"] is True
    assert artifact_unlink["loop"] == "{{ system_storage_optional_boot_existing_paths }}"
    assert artifact_unlink["loop_control"]["loop_var"] == "system_storage_optional_boot_removed_path"
    artifact_when = str(artifact_unlink["when"])
    assert "not ansible_check_mode" in artifact_when
    assert "system_storage_optional_boot_existing_paths | length > 0" in artifact_when
    assert marker_unlink["changed_when"] is True
    assert marker_unlink["ansible.builtin.command"]["argv"] == [
        "unlink",
        "--",
        "{{ system_storage_optional_boot_reload_marker_path }}",
    ]
    marker_unlink_when = str(marker_unlink["when"])
    assert "not ansible_check_mode" in marker_unlink_when
    assert "system_storage_optional_boot_reload_needed" in marker_unlink_when
    daemon_reload = next(task for task in systemd_tasks if task["ansible.builtin.systemd_service"].get("daemon_reload") is True)
    daemon_when = str(daemon_reload["when"])
    assert "not ansible_check_mode" in daemon_when
    assert "system_storage_optional_boot_reload_needed" in daemon_when
    assert not any(
        task["ansible.builtin.systemd_service"].get("name") == "{{ system_storage_optional_boot_unit_name }}" for task in systemd_tasks
    )
    assert not any(module in task for task in retire_tasks for module in ("ansible.builtin.shell", "ansible.builtin.script"))
    assert root_assert["when"] == "system_storage_optional_boot_artifact.stat.exists"
    assert "ansible_check_mode" not in str(root_assert.get("when", ""))
    normal_tasks = [
        pre_show,
        pre_idle,
        timer_disable,
        post_show,
        post_idle,
        copy_task,
        artifact_unlink,
        daemon_reload,
        marker_unlink,
    ]
    for task in normal_tasks:
        assert "not ansible_check_mode" in str(task.get("when", "")), task.get("name")
    nested_names = [task.get("name") for task in nested]
    normal_indices = [nested_names.index(task["name"]) for task in normal_tasks]
    assert normal_indices == sorted(normal_indices)
    root_index = nested_names.index(root_assert["name"])
    preview_index = nested_names.index(preview["name"])
    assert preview_index == root_index + 1
    assert normal_indices == list(range(preview_index + 1, preview_index + 10))
    validation_tasks = (
        regular_assert,
        *slurps,
        timer_markers,
        service_markers,
        config_markers,
        reload_markers,
        collision_assert,
    )
    validation_indices = [nested_names.index(task["name"]) for task in validation_tasks]
    assert validation_indices == sorted(validation_indices)
    assert validation_indices[-1] < root_index < preview_index
    rescue = block_task.get("rescue", [])
    rescue_fail = next(task for task in rescue if "ansible.builtin.fail" in task)
    rescue_msg = " ".join(rescue_fail["ansible.builtin.fail"]["msg"].split())
    assert "Optional storage boot retirement failed closed" in rescue_msg
    assert "no pools, mounted datasets or active consumers were altered" in rescue_msg

    main_tasks = yaml.safe_load((ROLE_TASKS / "main.yml").read_text())
    optional_install = next(
        task for task in main_tasks if task.get("ansible.builtin.include_tasks", {}).get("file") == "storage_optional_boot.yml"
    )
    retire_include = next(
        task for task in main_tasks if task.get("ansible.builtin.include_tasks", {}).get("file") == "storage_optional_boot_retire.yml"
    )
    assert retire_include["when"] == "not system_storage_optional_boot_enabled"
    assert {"system", "system_storage", "system_storage_boot"} <= set(retire_include["tags"])
    assert {"system", "system_storage", "system_storage_boot"} <= set(retire_include["ansible.builtin.include_tasks"]["apply"]["tags"])
    assert main_tasks.index(optional_install) < main_tasks.index(retire_include)

    validate_tasks = yaml.safe_load((ROLE_TASKS / "validate.yml").read_text())
    disabled_assert = next(task for task in validate_tasks if "disabled optional storage boot retirement safety" in task.get("name", ""))
    assert disabled_assert["when"] == "not system_storage_optional_boot_enabled"
    assert {"system", "system_storage", "system_storage_boot"} <= set(disabled_assert["tags"])
    disabled_that = " ".join(disabled_assert["ansible.builtin.assert"]["that"])
    assert "unique | length == 3" in disabled_that
    assert "unique | length == 6" in disabled_that
    assert "match('^/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+$')" in disabled_that
    assert "intersect(['.', '..'])" in disabled_that


def test_storage_optional_boot_docs_document_async_consumers_and_safe_retirement():
    docs = (REPO_ROOT / "docs/rocky-storage-daily-use.md").read_text()
    assert "MUST NOT be enabled under `multi-user.target`" in docs
    assert "(`WantedBy=multi-user.target`)" in docs
    assert "WantedBy=skynet-storage-optional-boot.service" in docs
    assert "WantedBy=timers.target" in docs
    assert "systemctl list-dependencies multi-user.target" in docs
    assert "system_storage_optional_boot_enabled: false" in docs
    assert "without stopping `skynet-storage-optional-boot.service`" in docs
    assert "without exporting or unmounting datasets" in docs
    docs_flat = " ".join(docs.split())
    assert "`zpool get -H -o value cachefile skynet`" in docs_flat
    assert "the helper requires `cachefile=none` on an already-imported pool and fails closed otherwise." in docs_flat
    assert "Do not modify live pool properties during read-only preflight inspection" in docs_flat
    assert "`zpool set cachefile=none skynet`, which prevents cachefile-based auto-import at boot" in docs_flat
    assert (
        "requires separate explicit operator approval and should be performed only as part of enabling this optional boot path."
        in docs_flat
    )
    assert "Quiesce, stop, and disable all optional-storage consumers" in docs_flat
    assert (
        "including units installed under `WantedBy=skynet-storage-optional-boot.service` and any independent consumer timers/triggers"
    ) in docs_flat
    assert "before changing declarations or storage state" in docs_flat
    assert (
        "Disabling prevents starting or restarting `skynet-storage-optional-boot.service` from prematurely reactivating stopped consumers."
    ) in docs_flat
    assert (
        "complete operator verification of the exact pool readonly state, dataset mountpoints, "
        "effective mount options and consumer guards first."
    ) in docs_flat
    assert (
        "Only after successful operator verification, re-enable and start the disabled "
        "optional-storage consumers and independent consumer timers."
    ) in docs_flat
    assert (
        "Before running optional storage retirement and throughout unlinking and "
        "`systemctl daemon-reload`, the operator must quiesce and disable any independent consumer triggers"
    ) in docs_flat
    assert "so they cannot reactivate `skynet-storage-optional-boot.service` during retirement." in docs_flat
    assert "Automated retirement does not automatically stop or disable production consumers." in docs_flat
    assert "conservatively case-insensitive, so distinct paths differing only by letter case are rejected." in docs_flat
    assert (
        "child-first nested mount declarations within the same scope (declaring a child dataset mount before its parent dataset mount)"
    ) in docs_flat
    assert (
        "final mount visibility verification of every declared dataset and mountpoint "
        "after `ensure_mounts` completes, confirming no parent overlay hides a mounted child dataset."
    ) in docs_flat
    section = None
    exec_start_pre_lines = 0
    for line in docs.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            section = None
            continue
        if stripped in {"[Unit]", "[Service]", "[Install]", "[Timer]"}:
            section = stripped
            continue
        if stripped.startswith("ExecStartPre="):
            exec_start_pre_lines += 1
            assert section == "[Service]", f"ExecStartPre= must be under [Service], found under {section}"
    assert exec_start_pre_lines == 2
    service_template = (REPO_ROOT / "ansible/roles/system/templates/skynet-storage-optional-boot.service.j2").read_text()
    timer_template = (REPO_ROOT / "ansible/roles/system/templates/skynet-storage-optional-boot.timer.j2").read_text()
    assert "multi-user.target" not in service_template
    assert "multi-user.target" not in timer_template
    optional_validate = (ROLE_TASKS / "storage_optional_boot_validate.yml").read_text()
    assert "'multi-user.target'" in optional_validate
    assert "must not reference core boot targets or boot units" in optional_validate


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
    assert host_vars.get("system_storage_optional_boot_enabled", False) is False
    assert host_vars.get("system_storage_optional_boot_pools", []) == []
    assert all(pool["name"] in {"firecuda", "matrix"} for pool in host_vars["system_storage_boot_pools"])
    assert all("read_only" not in pool for pool in host_vars["system_storage_boot_pools"])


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


@pytest.mark.parametrize(
    ("output", "safe"),
    [
        ("ActiveState=active\nSubState=exited\nLoadState=loaded\nJob=\n", True),
        ("ActiveState=active\nSubState=exited\nLoadState=loaded\nJob=0\n", True),
        ("ActiveState=inactive\nSubState=dead\nLoadState=loaded\nJob=\n", True),
        ("ActiveState=failed\nSubState=failed\nLoadState=loaded\nJob=\n", True),
        ("ActiveState=activating\nSubState=start\nLoadState=loaded\nJob=start\n", False),
        ("ActiveState=inactive\nSubState=dead\nLoadState=loaded\nJob=start\n", False),
        ("ActiveState=active\nSubState=exited\nLoadState=loaded\nJob=start\n", False),
        ("ActiveState=active\nSubState=running\nLoadState=loaded\nJob=\n", False),
        ("ActiveState=reloading\nSubState=reload\nLoadState=loaded\nJob=\n", False),
        ("ActiveState=deactivating\nSubState=stop\nLoadState=loaded\nJob=\n", False),
    ],
)
def test_optional_boot_unit_idle_filter_reports_safe_only_for_idle_states(output, safe):
    module = load_system_storage_filter()
    state = module.system_storage_optional_boot_unit_idle(output)
    assert set(state) == {"active_state", "sub_state", "load_state", "job", "safe_to_retire"}
    assert state["safe_to_retire"] is safe


def test_optional_boot_unit_idle_filter_rejects_invalid_or_incomplete_output():
    module = load_system_storage_filter()
    with pytest.raises(module.AnsibleFilterError, match="text"):
        module.system_storage_optional_boot_unit_idle(123)
    with pytest.raises(module.AnsibleFilterError, match="ActiveState"):
        module.system_storage_optional_boot_unit_idle("LoadState=loaded\nJob=\n")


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
        "storage_optional_boot_validate.yml",
        "storage_nfs_conf_validate.yml",
        "storage_backup_receiver_validate.yml",
    ]
    baseline_index = next(i for i, task in enumerate(main_tasks) if task.get("name") == "System | Install baseline packages")
    validate_index = next(i for i, task in enumerate(main_tasks) if task.get("name") == "System | Validate platform and feature selection")
    assert validate_index < baseline_index
    optional_main_task = next(
        task
        for task in main_tasks
        if task.get("name") == "System | Configure isolated optional daily-use ZFS boot import and mount sequencing"
    )
    assert optional_main_task["when"] == "system_storage_optional_boot_enabled"
    assert optional_main_task["ansible.builtin.include_tasks"]["file"] == "storage_optional_boot.yml"
    assert {"system", "system_storage", "system_storage_boot"} <= set(optional_main_task["tags"])
    assert {"system", "system_storage", "system_storage_boot"} <= set(optional_main_task["ansible.builtin.include_tasks"]["apply"]["tags"])
    assert main_tasks.index(boot_task) < main_tasks.index(optional_main_task)
    optional_validate = next(
        task
        for task in validate_tasks
        if isinstance(task.get("ansible.builtin.include_tasks"), dict)
        and task["ansible.builtin.include_tasks"]["file"] == "storage_optional_boot_validate.yml"
    )
    assert optional_validate["when"] == "system_storage_optional_boot_enabled"
    assert {"system", "system_storage", "system_storage_boot"} <= set(optional_validate["tags"])
    assert {"system", "system_storage", "system_storage_boot"} <= set(optional_validate["ansible.builtin.include_tasks"]["apply"]["tags"])
    boolean_loop = next(task for task in validate_tasks if task.get("name") == "System | Validate boolean feature flags")
    assert "{{ system_storage_optional_boot_enabled }}" in boolean_loop["loop"]
    defaults = yaml.safe_load((REPO_ROOT / "ansible/roles/system/defaults/main.yml").read_text())
    assert defaults["system_storage_optional_boot_enabled"] is False
    assert defaults["system_storage_optional_boot_pools"] == []
    assert defaults["system_storage_optional_boot_mounts"] == []
    assert defaults["system_storage_optional_boot_before_units"] == []
    assert defaults["system_storage_optional_boot_device_wait_seconds"] == 30
    assert defaults["system_storage_optional_boot_config_path"] == "/etc/skynet-storage-optional-boot.json"
    assert defaults["system_storage_optional_boot_unit_name"] == "skynet-storage-optional-boot.service"
    assert defaults["system_storage_optional_boot_timer_name"] == "skynet-storage-optional-boot.timer"
    assert defaults["system_storage_optional_boot_timer_on_boot_sec"] == "15s"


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
