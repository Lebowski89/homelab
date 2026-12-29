"""Validate and plan restricted backup SFTP receiver lifecycle operations."""

from __future__ import annotations

from collections.abc import Mapping

from ansible.errors import AnsibleFilterError


def system_storage_receiver_cleanup(previous, desired):
    """Return obsolete firewall tuples and SSH port labels for receiver convergence."""
    if not isinstance(previous, list) or isinstance(previous, (str, bytes)):
        raise AnsibleFilterError("Previous receiver declarations must be a list")
    if not isinstance(desired, list) or isinstance(desired, (str, bytes)):
        raise AnsibleFilterError("Desired receiver declarations must be a list")

    def declarations(value, name):
        result = []
        for index, item in enumerate(value):
            if not isinstance(item, Mapping):
                raise AnsibleFilterError(f"{name}[{index}] must be a mapping")
            port = item.get("port")
            zone = item.get("firewall_zone")
            sources = item.get("allowed_sources")
            mountpoint = item.get("mountpoint")
            if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
                raise AnsibleFilterError(f"{name}[{index}].port must be a valid port")
            if not isinstance(zone, str) or not zone:
                raise AnsibleFilterError(f"{name}[{index}].firewall_zone must be non-empty")
            if not isinstance(sources, list) or any(not isinstance(source, str) or not source for source in sources):
                raise AnsibleFilterError(f"{name}[{index}].allowed_sources must be a list of addresses")
            if not isinstance(mountpoint, str) or not mountpoint.startswith("/mnt/"):
                raise AnsibleFilterError(f"{name}[{index}].mountpoint must be an approved path")
            result.append((zone, port, sources, mountpoint))
        return result

    previous_entries = declarations(previous, "previous")
    desired_entries = declarations(desired, "desired")
    previous_rules = {(zone, source, port) for zone, port, sources, _ in previous_entries for source in sources}
    desired_rules = {(zone, source, port) for zone, port, sources, _ in desired_entries for source in sources}
    previous_ports = {port for _, port, _, _ in previous_entries}
    desired_ports = {port for _, port, _, _ in desired_entries}
    previous_mountpoints = {mountpoint for *_, mountpoint in previous_entries}
    desired_mountpoints = {mountpoint for *_, mountpoint in desired_entries}
    obsolete_rules = sorted(previous_rules - desired_rules, key=lambda item: (item[0], item[1], int(item[2])))
    return {
        "obsolete_firewall_rules": [{"zone": zone, "source": source, "port": port} for zone, source, port in obsolete_rules],
        "obsolete_ports": sorted(previous_ports - desired_ports),
        "obsolete_mountpoints": sorted(previous_mountpoints - desired_mountpoints),
    }


def system_storage_receiver_unit_state(show_output):
    """Parse systemctl show output and report whether no active/queued listener remains."""
    if not isinstance(show_output, str):
        raise AnsibleFilterError("systemctl show output must be text")
    properties = {}
    for raw_line in show_output.splitlines():
        if "=" not in raw_line:
            continue
        key, value = raw_line.split("=", 1)
        properties[key.strip()] = value.strip()
    active = properties.get("ActiveState")
    if not active:
        raise AnsibleFilterError("systemctl show output did not include ActiveState")
    job = properties.get("Job", "")
    return {
        "active_state": active,
        "sub_state": properties.get("SubState", ""),
        "load_state": properties.get("LoadState", ""),
        "job": job,
        "inactive": active in {"inactive", "failed"} and job in {"", "0"},
    }


def system_storage_optional_boot_unit_idle(show_output):
    """Parse systemctl show output and report whether both idle and unqueued."""
    if not isinstance(show_output, str):
        raise AnsibleFilterError("systemctl show output must be text")
    properties = {}
    for raw_line in show_output.splitlines():
        if "=" not in raw_line:
            continue
        key, value = raw_line.split("=", 1)
        properties[key.strip()] = value.strip()
    active = properties.get("ActiveState")
    if not active:
        raise AnsibleFilterError("systemctl show output did not include ActiveState")
    sub = properties.get("SubState", "")
    job = properties.get("Job", "")
    safe_to_retire = job in {"", "0"} and (active in {"inactive", "failed"} or (active == "active" and sub == "exited"))
    return {
        "active_state": active,
        "sub_state": sub,
        "load_state": properties.get("LoadState", ""),
        "job": job,
        "safe_to_retire": safe_to_retire,
    }


class FilterModule:
    """Expose restricted receiver lifecycle helpers to the system role."""

    def filters(self):
        return {
            "system_storage_receiver_cleanup": system_storage_receiver_cleanup,
            "system_storage_receiver_unit_state": system_storage_receiver_unit_state,
            "system_storage_optional_boot_unit_idle": system_storage_optional_boot_unit_idle,
        }
