from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVICES_DIR = REPO_ROOT / "ansible/group_vars/all/services"
SENSITIVE_COMMON_TEMPLATES = {
    "configs/gotify.env.j2",
    "configs/homepage/services.yaml.j2",
    "configs/imagemaid.j2",
    "configs/kometa.yml.j2",
    "configs/opencloud/opencloud.env.j2",
    "configs/qui.env.j2",
    "configs/recyclarr/secrets.yml.j2",
    "configs/seerr.env.j2",
    "configs/stash.yml.j2",
    "configs/vaultwarden.env.j2",
}


def load_services():
    services = {}
    for path in sorted(SERVICES_DIR.glob("*.yml")):
        data = yaml.safe_load(path.read_text()) or {}
        assert isinstance(data, dict), f"{path} must contain a mapping"
        services.update(data)
    return services


def iter_common_sources(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"copies", "templates", "swarm_env_templates"} and isinstance(child, list):
                for item in child:
                    if isinstance(item, dict) and item.get("src"):
                        yield "templates" if key == "swarm_env_templates" else key, item["src"]
            yield from iter_common_sources(child)
    elif isinstance(value, list):
        for child in value:
            yield from iter_common_sources(child)


def source_path(kind, source):
    role = REPO_ROOT / "ansible/roles/service_common"
    return role / ("templates" if kind == "templates" else "") / source


def collect_sensitive_template_declarations(value, sensitive_templates=SENSITIVE_COMMON_TEMPLATES, path=""):
    found = []
    if isinstance(value, dict):
        source = value.get("src")
        if isinstance(source, str) and source in sensitive_templates:
            found.append((path, value))
        for key, child in value.items():
            child_path = f"{path}.{key}" if path else str(key)
            found.extend(collect_sensitive_template_declarations(child, sensitive_templates, child_path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            child_path = f"{path}[{index}]" if path else f"[{index}]"
            found.extend(collect_sensitive_template_declarations(child, sensitive_templates, child_path))
    return found


def validate_sensitive_template_declarations(services, sensitive_templates=SENSITIVE_COMMON_TEMPLATES):
    occurrences = collect_sensitive_template_declarations(services, sensitive_templates)
    errors = []
    present = {item.get("src") for _, item in occurrences}
    for source in sorted(set(sensitive_templates) - present):
        errors.append(("<services>", source, "missing required sensitive template"))
    for location, item in occurrences:
        if item.get("no_log") is not True:
            errors.append((location, item.get("src"), "no_log must be the boolean true"))
        if item.get("mode") != "0600":
            errors.append((location, item.get("src"), "mode must be the string '0600'"))
    assert not errors, "Unsafe sensitive template declarations:\n" + "\n".join(
        f"{location}: {source}: {reason}" for location, source, reason in errors
    )
    return occurrences


def test_every_common_copy_and_template_source_exists():
    missing = []
    for service_name, service in load_services().items():
        for kind, source in iter_common_sources(service):
            path = source_path(kind, source)
            if not path.is_file():
                missing.append(f"{service_name}: {source} ({path})")
    assert not missing, "Missing common assets:\n" + "\n".join(missing)


def test_secret_bearing_common_templates_disable_logging_and_use_restrictive_modes():
    validate_sensitive_template_declarations(load_services())


def test_multiple_valid_sensitive_template_occurrences_pass():
    services = {
        "svc": {
            "targets": {
                "a": {
                    "templates": [
                        {"src": "configs/qui.env.j2", "mode": "0600", "no_log": True},
                        {"src": "configs/qui.env.j2", "mode": "0600", "no_log": True},
                    ]
                }
            }
        }
    }

    occurrences = validate_sensitive_template_declarations(services, {"configs/qui.env.j2"})

    assert [location for location, _ in occurrences] == ["svc.targets.a.templates[0]", "svc.targets.a.templates[1]"]


@pytest.mark.parametrize(
    "unsafe",
    [
        pytest.param({"src": "configs/qui.env.j2", "mode": "0644", "no_log": True}, id="unsafe-mode"),
        pytest.param({"src": "configs/qui.env.j2", "mode": "0600"}, id="missing-no-log"),
    ],
)
@pytest.mark.parametrize("unsafe_first", [True, False])
def test_any_unsafe_occurrence_fails_even_with_valid_sibling(unsafe, unsafe_first):
    valid = {"src": "configs/qui.env.j2", "mode": "0600", "no_log": True}
    declarations = [unsafe, valid] if unsafe_first else [valid, unsafe]
    services = {"svc": {"targets": {"a": {"templates": declarations}}}}

    with pytest.raises(AssertionError) as failure:
        validate_sensitive_template_declarations(services, {"configs/qui.env.j2"})

    message = str(failure.value)
    unsafe_location = "svc.targets.a.templates[0]" if unsafe_first else "svc.targets.a.templates[1]"
    assert unsafe_location in message
    assert "configs/qui.env.j2" in message
    assert ("no_log" if "no_log" not in unsafe else "mode") in message


@pytest.mark.parametrize(
    "unsafe",
    [
        pytest.param({"src": "configs/qui.env.j2", "mode": "0600"}, id="missing-no-log"),
        pytest.param({"src": "configs/qui.env.j2", "mode": "0644", "no_log": True}, id="unsafe-mode"),
    ],
)
@pytest.mark.parametrize("unsafe_first", [True, False])
def test_any_unsafe_occurrence_across_services_fails_regardless_of_order(unsafe, unsafe_first):
    valid = {"src": "configs/qui.env.j2", "mode": "0600", "no_log": True}
    services = {
        "valid_service": {"templates": [valid]},
        "unsafe_service": {"templates": [unsafe]},
    }
    if not unsafe_first:
        services = dict(reversed(list(services.items())))

    with pytest.raises(AssertionError) as failure:
        validate_sensitive_template_declarations(services, {"configs/qui.env.j2"})

    message = str(failure.value)
    assert "unsafe_service.templates[0]" in message
    assert "valid_service" not in message
    assert "configs/qui.env.j2" in message
    assert ("no_log" if "no_log" not in unsafe else "mode") in message


@pytest.mark.parametrize(
    "declaration",
    [
        {"src": "configs/qui.env.j2", "mode": "0600"},
        {"src": "configs/qui.env.j2", "mode": "0600", "no_log": False},
        {"src": "configs/qui.env.j2", "mode": "0600", "no_log": "true"},
    ],
)
def test_sensitive_template_rejects_missing_false_or_nonboolean_no_log(declaration):
    with pytest.raises(AssertionError, match="no_log"):
        validate_sensitive_template_declarations({"svc": {"templates": [declaration]}}, {"configs/qui.env.j2"})


@pytest.mark.parametrize(
    "declaration",
    [
        {"src": "configs/qui.env.j2", "mode": "0644", "no_log": True},
        {"src": "configs/qui.env.j2", "mode": "0640", "no_log": True},
        {"src": "configs/qui.env.j2", "no_log": True},
        {"src": "configs/qui.env.j2", "mode": 0o600, "no_log": True},
    ],
)
def test_sensitive_template_rejects_inappropriate_mode(declaration):
    with pytest.raises(AssertionError, match="mode"):
        validate_sensitive_template_declarations({"svc": {"templates": [declaration]}}, {"configs/qui.env.j2"})


def test_missing_required_sensitive_template_is_rejected():
    services = {"svc": {"templates": [{"src": "configs/qui.env.j2", "mode": "0600", "no_log": True}]}}

    with pytest.raises(AssertionError) as failure:
        validate_sensitive_template_declarations(services, {"configs/qui.env.j2", "configs/gotify.env.j2"})

    message = str(failure.value)
    assert "configs/gotify.env.j2" in message
    assert "missing" in message
