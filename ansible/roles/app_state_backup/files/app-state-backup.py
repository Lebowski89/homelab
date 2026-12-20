#!/usr/bin/python3
"""Publish only complete captures and replicate exact Restic recovery points."""

import argparse
import datetime
import fcntl
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

CONFIG = Path("/etc/app-state-backup")
STATE = Path("/var/lib/app-state-backup")
CAPTURE = Path("/run/app-state-backup/capture")
VERIFIED = "app-state-verified"
CANDIDATE = "app-state-candidate"
SNAPSHOT_ID = re.compile(r"[a-f0-9]{64}")
MAX_AGE = 36 * 3600
ABANDONED_AGE = 7 * 86400
LOCK_WAIT_SECONDS = 3 * 3600
LOCK_RETRY_SECONDS = 5
PRIMARY_RETRY_SECONDS = 15
RESUME_WAIT_SECONDS = 60
SECONDARY_READY_WAIT_SECONDS = 120
INHIBITOR_START_WAIT_SECONDS = 30
SYSTEMD_INHIBIT = "/usr/bin/systemd-inhibit"
METRICS = (
    "last_attempt",
    "last_success",
    "last_run_success",
    "recovery_point",
    "last_capture_success",
    "duration",
    "repository_bytes",
    "available_bytes",
    "secondary_available_bytes",
    "capture_failed",
    "database_validation_failed",
    "upload_failed",
)


class CommandFailure(RuntimeError):
    def __init__(self, command, code):
        super().__init__(f"{command} exited with status {code}")
        self.code = code


def execute(*args, timeout=7200, input_data=None):
    result = subprocess.run(args, capture_output=True, timeout=timeout, check=False, input=input_data)
    if result.returncode:
        # Diagnostics can contain data paths or credential-bearing transport output.
        raise CommandFailure(Path(args[0]).name, result.returncode)
    return result.stdout


def restic(repository, *args, timeout=7200):
    return execute(
        "/usr/bin/restic",
        "--repository-file",
        str(CONFIG / repository),
        "--password-file",
        str(CONFIG / f"{repository}.password"),
        "--retry-lock",
        "5m",
        "-o",
        "sftp.args=" + " ".join(ssh_options()),
        *args,
        timeout=timeout,
    )


def ssh_options():
    return [
        "-F",
        str(CONFIG / "ssh_config"),
        "-oBatchMode=yes",
        "-oStrictHostKeyChecking=yes",
        f"-oUserKnownHostsFile={CONFIG}/known_hosts",
        "-oGlobalKnownHostsFile=/dev/null",
        "-oIdentitiesOnly=yes",
        "-oConnectTimeout=10",
    ]


def atomic_write(path, contents, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            os.fchmod(output.fileno(), mode)
            output.write(contents.encode())
            output.flush()
            os.fsync(output.fileno())
            temporary.replace(path)
            directory_fd = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            temporary.unlink(missing_ok=True)


def snapshot_id(value):
    if not isinstance(value, str) or not SNAPSHOT_ID.fullmatch(value):
        raise ValueError("Invalid Restic snapshot ID")
    return value


def snapshots(repository, stream, tags=VERIFIED, *, timeout=7200):
    items = json.loads(restic(repository, "snapshots", "--json", "--host", stream, "--tag", tags, timeout=timeout))
    for item in items:
        snapshot_id(item["id"])
    return items


def captured_at(snapshot):
    return int(datetime.datetime.fromisoformat(snapshot["time"].replace("Z", "+00:00")).timestamp())


def receipt(repository, snapshot):
    return json.loads(restic(repository, "dump", snapshot_id(snapshot["id"]), str(CAPTURE / "receipt.json")))


def exact_snapshot(repository, stream, tag):
    matches = snapshots(repository, stream, f"{VERIFIED},{tag}")
    if len(matches) != 1:
        raise RuntimeError("Expected exactly one verified snapshot for this recovery point")
    return matches[0]


def wait_for_repository(probe, seconds, failure_message):
    deadline = time.monotonic() + seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(failure_message)
        try:
            result = probe(timeout=min(20, remaining))
        except CommandFailure as error:
            # Restic uses status 1 for transport failures. Specific errors,
            # including missing repository and wrong password, remain fatal.
            if error.code != 1:
                raise
        except subprocess.TimeoutExpired:
            pass
        else:
            if result is not None:
                return result
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(failure_message)
        time.sleep(min(PRIMARY_RETRY_SECONDS, remaining))


def publish(config, state):
    adapter = config["capture"]

    def capture(operation, timeout):
        args = [adapter, operation, str(CAPTURE)]
        if config.get("profile") == "rocky-zfs":
            args.extend([str(CONFIG / "zfs-capture.json"), str(STATE)])
        execute(*args, timeout=timeout)

    state["capture_failed"] = 1
    if CAPTURE.exists() or CAPTURE.is_symlink():
        raise RuntimeError("Capture workspace already exists")
    # systemd can discard the workspace after an interruption while an LVM
    # snapshot remains. Reconcile the adapter's owned state under the same
    # writer lock, even if the remote repository is currently unavailable.
    capture("cleanup", timeout=180)
    state["capture_failed"] = 0
    state["upload_failed"] = 1
    ready_wait = config.get("primary_ready_wait_seconds", 0)
    if ready_wait:
        wait_for_repository(
            lambda *, timeout: restic("primary", "cat", "config", timeout=timeout),
            ready_wait,
            "The primary Restic repository was not ready before the capture deadline",
        )
    else:
        restic("primary", "cat", "config")
    state["upload_failed"] = 0
    state["capture_failed"] = 1
    run = "run-" + uuid.uuid4().hex
    started = int(time.time())
    CAPTURE.mkdir(parents=True, mode=0o700)
    try:
        try:
            capture("prepare", timeout=1800)
        except CommandFailure as error:
            state["database_validation_failed"] = int(error.code == 20)
            raise
        manifest = json.loads((CAPTURE / "manifest.json").read_text())
        if not manifest["paths"]:
            raise ValueError("Capture contains no backup paths")
        paths = []
        for item in manifest["paths"]:
            path = CAPTURE / item
            if Path(item).is_absolute() or not path.resolve(strict=True).is_relative_to(CAPTURE) or "\n" in item:
                raise ValueError("Capture path escapes the workspace")
            paths.append(str(path))
        excludes = manifest.get("excludes", [])
        if any(Path(item).is_absolute() or ".." in Path(item).parts or "\n" in item for item in excludes):
            raise ValueError("Invalid capture exclusion")
        capture_receipt = {"stream": config["stream"], "run": run, "captured_at": started, **manifest["evidence"]}
        atomic_write(CAPTURE / "receipt.json", json.dumps(capture_receipt))
        state["last_capture_success"] = int(time.time())
        state["capture_failed"] = 0
        state["upload_failed"] = 1
        paths_file = CAPTURE / "paths"
        paths_file.write_text("\n".join([*paths, str(CAPTURE / "receipt.json")]) + "\n")
        excludes_file = CAPTURE / "excludes"
        excludes_file.write_text("\n".join(str(CAPTURE / item) for item in excludes) + "\n")
        stamp = datetime.datetime.fromtimestamp(started).strftime("%Y-%m-%d %H:%M:%S")
        output = restic(
            "primary",
            "backup",
            "--json",
            "--one-file-system",
            "--host",
            config["stream"],
            "--tag",
            f"{CANDIDATE},{run}",
            "--time",
            stamp,
            "--files-from-verbatim",
            str(paths_file),
            "--exclude-file",
            str(excludes_file),
        )
        summary = next(
            entry for entry in reversed([json.loads(line) for line in output.splitlines()]) if entry.get("message_type") == "summary"
        )
        candidate = snapshot_id(summary["snapshot_id"])
        capture("verify", timeout=60)
    finally:
        # Preserve an unclean workspace for explicit recovery if the adapter cannot
        # prove it has released its mounts and snapshots.
        capture("cleanup", timeout=180)
        shutil.rmtree(CAPTURE)
    if receipt("primary", {"id": candidate}) != capture_receipt:
        raise RuntimeError("Candidate snapshot did not contain the completed capture receipt")
    restic("primary", "tag", "--add", VERIFIED, "--remove", CANDIDATE, candidate)
    published = exact_snapshot("primary", config["stream"], run)
    state["upload_failed"] = 0
    logging.info("Published recovery point %s", published["id"])
    return started, int(summary.get("data_added_packed", 0))


def newest(repository, stream):
    snapshot = max(snapshots(repository, stream), key=captured_at)
    age = time.time() - captured_at(snapshot)
    if not 0 <= age <= MAX_AGE:
        raise RuntimeError(f"Newest verified {repository} recovery point is stale or in the future")
    return snapshot


def copy_to_secondary(config):
    stream = config["stream"]
    mirror_wait = config.get("mirror_wait_seconds", 0)
    if mirror_wait:

        def fresh_primary(*, timeout):
            points = snapshots("primary", stream, timeout=timeout)
            if not points:
                return None
            latest = max(points, key=captured_at)
            timestamp = captured_at(latest)
            now = time.time()
            if timestamp > now:
                raise RuntimeError("Newest verified primary recovery point is in the future")
            return latest if datetime.date.fromtimestamp(timestamp) == datetime.date.fromtimestamp(now) else None

        source = wait_for_repository(fresh_primary, mirror_wait, "No verified primary recovery point was published today")
    else:
        source = newest("primary", stream)
    source_receipt = receipt("primary", source)
    run = source_receipt["run"]
    if source_receipt["stream"] != stream or run not in source["tags"] or not re.fullmatch(r"run-[a-f0-9]{32}", run):
        raise RuntimeError("Primary recovery point has an invalid receipt")
    # Restic reads a locked repository and copies the one selected point. It never
    # mirrors a live repository directory or grants the source secondary access.
    restic(
        "secondary",
        "copy",
        "--from-repository-file",
        str(CONFIG / "primary"),
        "--from-password-file",
        str(CONFIG / "primary.password"),
        snapshot_id(source["id"]),
    )
    protected = exact_snapshot("secondary", stream, run)
    if receipt("secondary", protected) != source_receipt:
        raise RuntimeError("Protected snapshot receipt differs from the primary capture")
    restic("secondary", "check")
    logging.info("Verified protected recovery point %s", protected["id"])
    return captured_at(protected), 0


def secondary_free_bytes(host):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", host):
        raise ValueError("Expected the configured SFTP host alias")
    output = execute(
        "sftp",
        *ssh_options(),
        "-b",
        "-",
        host,
        input_data=b"df /repo\n",
        timeout=60,
    )
    rows = [line.split() for line in output.decode().splitlines()]
    values = [int(row[2]) for row in rows if len(row) == 5 and all(field.isdecimal() for field in row[:4])]
    if len(values) != 1:
        raise RuntimeError("Could not confirm available space on the protected SFTP destination")
    return values[0] * 1024


def maintain(config):
    stream = config["stream"]
    restic("primary", "check", "--read-data-subset", "5%")
    collect_abandoned_candidates(stream)
    restic("secondary", "check", "--read-data-subset", "5%")
    source = newest("primary", stream)
    if datetime.datetime.fromtimestamp(captured_at(source)).date() != datetime.date.today():
        raise RuntimeError("Retention requires a verified recovery point captured today")
    source_receipt = receipt("primary", source)
    protected = exact_snapshot("secondary", stream, source_receipt["run"])
    if receipt("secondary", protected) != source_receipt:
        raise RuntimeError("Retention requires a verified copy of the current primary recovery point")
    used = 0
    retention = config["retention"]
    for repository in ("primary", "secondary"):
        restic(
            repository,
            "forget",
            "--host",
            stream,
            "--tag",
            VERIFIED,
            "--group-by",
            "host",
            "--keep-daily",
            str(retention["daily"]),
            "--keep-weekly",
            str(retention["weekly"]),
            "--keep-monthly",
            str(retention["monthly"]),
            "--prune",
        )
        restic(repository, "check")
        if repository == "primary":
            used = int(json.loads(restic(repository, "stats", "--mode", "raw-data", "--json"))["total_size"])
    return captured_at(protected), used


def collect_abandoned_candidates(stream):
    cutoff = time.time() - ABANDONED_AGE
    abandoned = []
    for snapshot in snapshots("primary", stream, CANDIDATE):
        tags = snapshot["tags"]
        if len(tags) != 2 or CANDIDATE not in tags or not any(re.fullmatch(r"run-[a-f0-9]{32}", tag) for tag in tags):
            continue
        if captured_at(snapshot) < cutoff:
            abandoned.append(snapshot_id(snapshot["id"]))
    if abandoned:
        # Promotion writes a new ID. An explicit candidate ID cannot select the
        # promoted point even if the source completes promotion concurrently.
        restic("primary", "forget", *abandoned)
        logging.info("Removed %d abandoned candidate snapshots", len(abandoned))


def restore(config, full):
    snapshot = newest("secondary", config["stream"])
    prefix = str(CAPTURE)
    with tempfile.TemporaryDirectory(prefix="restore-", dir=STATE) as target:
        args = ["restore", f"{snapshot_id(snapshot['id'])}:{prefix}", "--verify", "--target", target]
        if config.get("restore_omit_selinux_label"):
            args.extend(["--exclude-xattr", "security.selinux"])
        if not full:
            for path in config["restore_sample"]:
                args.extend(["--include", f"/{path}"])
        restic("secondary", *args)
        validator = [config["restore_validator"]]
        if config.get("profile") == "rocky-zfs":
            validator.append("validate")
        execute(*validator, target, "full" if full else "sample", timeout=1800)
    return captured_at(snapshot), 0


def wait_for_lock(lock):
    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("Timed out waiting for the application backup lock") from None
            time.sleep(min(LOCK_RETRY_SECONDS, remaining))


def wait_for_resume():
    deadline = time.monotonic() + RESUME_WAIT_SECONDS
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError("Logind did not finish resuming before the resume gate deadline")
        state = execute(
            "/usr/bin/busctl",
            "--system",
            "get-property",
            "org.freedesktop.login1",
            "/org/freedesktop/login1",
            "org.freedesktop.login1.Manager",
            "PreparingForSleep",
            timeout=min(5, remaining),
        ).strip()
        if state == b"b false":
            return
        if state != b"b true":
            raise RuntimeError("Unexpected logind sleep state")
        time.sleep(min(1, max(0, deadline - time.monotonic())))


def collect_capacity(config, action, state):
    state.update(available_bytes=None, secondary_available_bytes=None)
    if config.get("capacity_path"):
        try:
            state["available_bytes"] = shutil.disk_usage(config["capacity_path"]).free
        except OSError:
            logging.warning("Primary backup storage capacity is unavailable")
    if action == "mirror" and config.get("secondary_sftp_host"):
        try:
            state["secondary_available_bytes"] = secondary_free_bytes(config["secondary_sftp_host"])
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired):
            logging.warning("Protected backup storage capacity is unavailable")


@contextmanager
def operation_state(action):
    os.umask(0o077)
    config = json.loads((CONFIG / "config.json").read_text())
    metric_path = Path(config["metrics_dir"]) / f"app_state_backup_{config['stream']}_{action}.prom"
    state_path = STATE / f"{action}.json"
    with (STATE / "lock").open("a") as lock:
        wait_for_lock(lock)
        state = dict.fromkeys(METRICS, 0)
        if state_path.is_file():
            state.update(json.loads(state_path.read_text()))
        try:
            yield config, state
        finally:
            atomic_write(state_path, json.dumps(state))
            labels = f'stream="{config["stream"]}",operation="{action}"'
            metrics = "".join(f"app_state_backup_{key}{{{labels}}} {'NaN' if value is None else value}\n" for key, value in state.items())
            atomic_write(metric_path, metrics, mode=0o644)


def resume_gate(action):
    if action not in ("mirror", "maintain", "restore", "restore-full"):
        raise ValueError("Unsupported destination backup operation")
    started = int(time.time())
    try:
        wait_for_resume()
        wait_for_repository(
            lambda *, timeout: restic("secondary", "cat", "config", timeout=timeout),
            SECONDARY_READY_WAIT_SECONDS,
            "The protected Restic repository was not ready before the destination deadline",
        )
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        with operation_state(action) as (_, state):
            state.update(last_attempt=started, last_run_success=0)
        raise


def run_inhibited(action, stream):
    operation_args = [action, "--stream", stream] if stream is not None else [action]
    attempted = int(time.time())
    deadline = time.monotonic() + INHIBITOR_START_WAIT_SECONDS
    with tempfile.TemporaryDirectory(prefix="inhibitor-", dir=CAPTURE.parent) as directory:
        started = Path(directory) / "started"
        command = [
            SYSTEMD_INHIBIT,
            "--what=idle:sleep:handle-lid-switch",
            "--mode=block",
            "--who=Restic",
            "--why=Protected backup and metric collection",
            "/bin/sh",
            "-c",
            """marker=$1; python=$2; helper=$3; shift 3
: > "$marker" || exit 125
IFS= read -r permission && [ "$permission" = start ] || exit 125
"$python" "$helper" wait-for-resume "$@" && "$python" "$helper" "$@"
status=$?
sleep 65
exit "$status"
""",
            "sh",
            str(started),
            sys.executable,
            str(Path(__file__).resolve()),
            *operation_args,
        ]
        while time.monotonic() < deadline:
            with subprocess.Popen(command, stdin=subprocess.PIPE) as process:
                while process.poll() is None and not started.exists():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    time.sleep(min(0.05, remaining))
                # The child holds the inhibitor and still cannot start a job
                # until the parent grants permission within the deadline.
                if started.exists() and process.poll() is None and time.monotonic() < deadline:
                    process.communicate(b"start\n")
                    return process.returncode
                if process.poll() is None:
                    process.kill()
                status = process.wait()
            # Logind can refuse the inhibitor while it completes a suspend.
            if status != 1 or started.exists():
                break
            time.sleep(min(1, max(0, deadline - time.monotonic())))
    with operation_state(action) as (_, state):
        state.update(last_attempt=attempted, last_run_success=0)
    logging.error("Could not start an inhibited backup within the acquisition window")
    return 1


def record_unit_failure(action):
    # systemd can fail before the inhibitor starts the Python runner.
    if os.environ.get("SERVICE_RESULT", "success") != "success":
        with operation_state(action) as (_, state):
            if state["last_run_success"] or not state["last_attempt"]:
                state.update(last_attempt=int(time.time()), last_run_success=0)


def run(action):
    with operation_state(action) as (config, state):
        started = int(time.time())
        state.update(last_attempt=started, last_run_success=0)
        state.update(capture_failed=0, database_validation_failed=0, upload_failed=0)
        try:
            match action:
                case "publish":
                    point, size = publish(config, state)
                case "mirror":
                    point, size = copy_to_secondary(config)
                case "maintain":
                    point, size = maintain(config)
                case "restore" | "restore-full":
                    point, size = restore(config, full=action == "restore-full")
                case _:
                    raise ValueError("Unsupported backup operation")
            state.update(last_success=int(time.time()), last_run_success=1, recovery_point=point, repository_bytes=size)
        finally:
            state["duration"] = int(time.time()) - started
            collect_capacity(config, action, state)


def select_stream(stream):
    global CONFIG, STATE, CAPTURE
    if stream == "fedora-media" or not re.fullmatch(r"[a-z][a-z0-9_-]{1,47}", stream):
        raise ValueError("Invalid isolated backup stream")
    config = CONFIG / stream
    if json.loads((config / "config.json").read_text())["stream"] != stream:
        raise ValueError("Isolated backup stream differs from its installed configuration")
    CONFIG = config
    STATE = STATE / stream
    CAPTURE = CAPTURE.parent.with_name(f"{CAPTURE.parent.name}-{stream}") / CAPTURE.name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    operations = ("publish", "mirror", "maintain", "restore", "restore-full")
    destination_commands = ("run-inhibited", "wait-for-resume", "record-unit-failure")
    parser.add_argument("operation", choices=(*operations, *destination_commands))
    parser.add_argument("destination_operation", nargs="?")
    parser.add_argument("--stream")
    args = parser.parse_args()
    if args.operation in destination_commands:
        if args.destination_operation not in operations[1:]:
            parser.error("A destination operation is required")
    elif args.destination_operation is not None:
        parser.error("Unexpected destination operation")
    try:
        if args.stream is not None:
            select_stream(args.stream)
        if args.operation == "run-inhibited":
            sys.exit(run_inhibited(args.destination_operation, args.stream))
        elif args.operation == "wait-for-resume":
            resume_gate(args.destination_operation)
        elif args.operation == "record-unit-failure":
            record_unit_failure(args.destination_operation)
        else:
            run(args.operation)
    except (RuntimeError, ValueError, KeyError, OSError, subprocess.TimeoutExpired, StopIteration) as error:
        logging.error("%s failed (%s)", args.operation, type(error).__name__)
        if isinstance(error, RuntimeError):
            logging.error("%s", error)
        sys.exit(1)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    main()
