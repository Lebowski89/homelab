# Repository test execution

Tests use synthetic inventories, fake external I/O and private temporary state.
They do not establish live application or firewall acceptance.

For historical audit, pruning and performance records, see
[Historical test audits and performance records](testing-history.md).

## Local test execution

Fast local unit tests (pure functions, parsers, rendering and fake-I/O
contracts):

```bash
/opt/ansible/ansible-venv/bin/python -m pytest tests/unit -m 'not integration' -q
```

Complete repository suite, including integration regressions:

```bash
/opt/ansible/ansible-venv/bin/python -m pytest tests/unit
```

Focused runs may select a single module or pytest node ID:

```bash
/opt/ansible/ansible-venv/bin/python -m pytest tests/unit/test_controller_podman_contract.py -q
/opt/ansible/ansible-venv/bin/python -m pytest \
  tests/unit/test_central_logging.py::test_current_rocky_controller_and_storage_collect_combined_log_targets -q
```

The read-only local CI advisory helper reports the profile, reason, evaluated
paths and recommended `pytest`, `ruff`, `yamllint` and `ansible-lint` commands
without executing them:

```bash
python scripts/ci/classify_ci_changes.py --local
python scripts/ci/classify_ci_changes.py --local --base-ref origin/main --json
```

## Integration markers and process isolation

Mark tests that start Ansible, a shell, compiler, subprocess or an isolated
operator workflow with `@pytest.mark.integration`. Mark consumers of fixtures
that launch those processes too. Pure production-function, parser, rendering and
fake-kernel tests stay unmarked.

The autouse `unit_process_boundary` fixture rejects an unmocked
`subprocess.Popen` in fast tests; it does not replace the kernel isolation used
by operator tests. If a regression needs to launch a process, mark it
`integration` rather than weakening the boundary.

Mutable inventories, files, kernel simulators, ports and process state remain
case-local. Use private temporary directories and files, and never make live
runtime sockets or production secrets available to fixtures. Local concurrent
validation must use separate `--basetemp`, `TMPDIR`, Ansible temporary
directories and log paths. Tests using `/opt/codex-rootless-check-*` names
include their pytest process PID. Separate CI runners isolate environment,
filesystem paths and processes; within a group tests remain sequential.

`--integration-shard INDEX/COUNT` selects one zero-based module shard when
running with `-m integration`. It keeps module-scoped fixtures together and
requires integration-only selection.

## Change-aware CI profiles and required checks

Feature branches validate on `pull_request` (`opened`, `synchronize`, `reopened`
and `labeled`), not on `push`. Push validation is restricted to `main`. Push and
pull-request path filters are identical and include the advertised `docs_only`
paths plus excluded operational/test-referenced docs: root `README.md`,
`AI_DISCLOSURE.md`, `AGENTS.md`/`**/AGENTS.md`, `docs/**`,
`ansible/**`, `molecule/**`, `terraform/**/README.md`, `terraform/README.md`,
and `.github/workflows/README.md`, along with the existing CI/Ansible paths.
Concurrency uses the workflow name plus PR number, falling back to the branch
ref for pushes: a newer revision cancels its superseded run without cancelling
another PR or branch.

`scripts/ci/classify_ci_changes.py` classifies the complete change set and emits
a fail-closed plan. The `plan` job installs Python 3.14.9 and pinned PyYAML from
`ansible/requirements.txt` before classification. Positive-allowlist reductions
only select work for the paths they prove safe:

- `renovate_tag_only`: verified Renovate container image tag-only pull requests.
- `docs_only`: safe Markdown allowlist (`README.md`, `AI_DISCLOSURE.md`,
  `docs/**/*.md`, `ansible/roles/<role>/README.md`, `terraform/**/README.md`)
  excluding `AGENTS.md`/`**/AGENTS.md` and operationally significant docs
  (`docs/testing.md`, `docs/service-firewall.md`,
  `docs/rocky-storage-daily-use.md`, `docs/mgt-native-operator.md`,
  `docs/ansible/collection-bundles.md`, `docs/ansible/requirements.md`,
  `docs/cheat_sheets/workstation-setup.md`,
  `ansible/group_vars/all/services/README.md`, `.github/workflows/README.md`,
  `molecule/README.md`). Pushes only use this exemption for verified docs.
- `ci_utility`: verified independent CI utility bundles (currently only
  `coderabbit_retry`); classifier, orchestration and shared test infrastructure
  are deliberately not allowlisted.
- `service_definition`: strict in-place modifications of 21 ordinary declarative
  container service definitions. Both base and head are parsed with a strict
  single-document YAML loader that rejects explicit tags, anchors, aliases,
  merge keys, non-string keys and duplicate keys. Top-level and target `runtime`
  values must be strictly `docker` or `podman`; disallowed nested fields
  (`prepare`, `firewall`, `protected`, `privileged`, capability/namespace and
  related security fields) are rejected; `network_mode` must be a plain
  non-template, non-`host` string. A semantic base-vs-head diff permits only
  safe changes to `image`, `description`, `tags`, `healthcheck` and `shm_size`
  (plain non-template values, with healthcheck limited to plain scalars/lists),
  plus identical `targets` names. Any change to `volumes`, `deploy`, `paths`,
  `ports`, `traefik`, `environment`, `infisical`, `env_file`, `templates`,
  `postgres`, `runtime`, `enabled`, `user`, `devices`, `named_networks`,
  `network_mode`, `hostname`, `no_new_privileges`, `systemd`,
  `operational_requirements`, `command`, `name`, target membership, or any
  unknown field selects `full_regression`. Pure comments or whitespace remain
  safe. Special services and added, renamed or deleted service files require
  full regression.
- `isolated_role`: verified isolated roles only (currently `hugo`); shared,
  storage, backup, security, firewall, network and runtime roles require full
  regression.
- `full_regression`: the default for mixed categories, unknown paths, deletions
  of non-doc files, renames across boundaries, invalid/missing comparison data,
  `workflow_dispatch`, and any other uncertainty.

Manual overrides always force full regression: add the `ci:full-regression` PR
label (applies to PRs matching `lint.yml` path filters; the `labeled` trigger
re-runs the PR head), dispatch the workflow with
`gh workflow run lint.yml --ref <branch>` (runs `full_regression` on any branch
regardless of path filters), or pass `--force-full-regression` to the classifier.
Renames/copies evaluate both paths and deletions of non-doc files fail closed.

Quality runs `scripts/ci/check_repo_policy_guards.py` for all non-Renovate
profiles (`profile != 'renovate_tag_only'`), including `docs_only`, preserving
the Renovate fast path. The guards check tracked/eligible untracked files for
forbidden private LAN CIDR values, removed legacy container-host fields and
OpenCloud-specific host custom fields, emitting only guard names and offending
relative paths.

Documentation validation (`docs_only`) runs
`python3 scripts/ci/classify_ci_changes.py --validate-docs`. Hand-written files
use strict `git diff --check`; generated Docsible role and Terraform READMEs
allow trailing spaces only on Markdown table rows while still rejecting CRLF,
tab/space-before-tab indentation, trailing whitespace on non-table lines and
merge conflict markers. Every added/modified/copied/renamed Markdown file must
exist in the checkout and contain no conflict markers.

The final required `lint` job runs with `always()` and requires a successful
`plan`, valid `plan` profile, successful `quality`, and for `run_tests=true`
successful tests. Only `docs_only` and `renovate_tag_only` may legitimately use
`run_tests=false` with skipped tests; any other result fails the gate. Intentional
reduced-profile step skips still finish their `plan` and `quality` jobs
successfully.

## Full regression and integration sharding

Full regression runs these six groups concurrently on separate GitHub runners:

```bash
python -m pytest tests/unit -m 'not integration' --durations=30 --durations-min=1
python -m pytest tests/unit/test_haproxy_operator_workflow.py -m integration --durations=30 --durations-min=1
python -m pytest tests/unit -m integration --ignore=tests/unit/test_haproxy_operator_workflow.py --integration-shard=0/4 --durations=30 --durations-min=1
python -m pytest tests/unit -m integration --ignore=tests/unit/test_haproxy_operator_workflow.py --integration-shard=1/4 --durations=30 --durations-min=1
python -m pytest tests/unit -m integration --ignore=tests/unit/test_haproxy_operator_workflow.py --integration-shard=2/4 --durations=30 --durations-min=1
python -m pytest tests/unit -m integration --ignore=tests/unit/test_haproxy_operator_workflow.py --integration-shard=3/4 --durations=30 --durations-min=1
```

Reduced profiles select smaller matrices: `service_definition` runs unit plus
service/firewall integration modules including the Qui rendering node
`tests/unit/test_service_firewall_preflight.py::test_real_swarm_environment_preview_uses_current_service_context[qui]`,
`isolated_role` runs unit plus the role's integration targets, and `ci_utility`
runs only its verified bundle tests. `docs_only` and `renovate_tag_only` emit a
non-empty skipped `none` sentinel matrix so workflow matrix expansion always
succeeds while `tests` is skipped. No changed filename is ever interpolated into
`pytest_args` or shell commands; matrix arguments are passed as JSON and
validated as a non-empty list of strings.

The dominant HAProxy operator module has its own dedicated runner. Other
integration modules are assigned largest-estimate-first to the least-loaded
shard across `0/4..3/4`, with module path and shard index breaking ties.
`tests/integration-durations.json` records summed JUnit case durations from the
prior validated run. It is a load estimate, not a selection allowlist: every
collected module is assigned, unseen modules use a one-second estimate, and
stale entries are ignored. All parameters and module-scoped fixtures stay
together. All four shards must use the same collection/selection arguments and
cover `0/4..3/4` completely and disjointly. Keep the estimates fixed through a
validation round and refresh them from measured JUnit reports when load changes
materially, not from test counts.

The required `lint` check depends on `plan`, `quality` and the entire test
matrix, runs even after failures/cancellation, and rejects anything except the
authorised results described above. Matrix fail-fast is disabled so one failing
group does not cancel evidence from others.

## Test module naming conventions

Unit tests remain a flat `tests/unit/test_<domain>_<contract>.py` layout. Do not
introduce nested test directories or split large modules solely by size. Name
modules for the current contract they protect rather than retired hosts or
one-off migrations, for example:

- `test_controller_podman_contract.py` — Podman controller selection, rendering
  and lifecycle contracts for the current Rocky controller and legacy `mgt`
  compatibility.
- `test_apt_repository_migration.py` — offline APT repository migration contracts.
- `test_netbox_inventory_contract.py` — NetBox inventory, tags, identity and
  retained-record contracts.
- `test_ci_test_execution.py` — CI event, path-filter and execution contracts.
- `test_service_common_assets.py` — common template/copy assets and sensitive
  declaration safety.
- `test_postgres_resource_safety.py` — PostgreSQL memory alerts, HAProxy
  readiness and resource safety.

Prefer repository-wide invariant tests for declarative service definitions;
add service-specific modules only for distinct behaviour, new schema/adapter
paths or demonstrated regressions.

## Legacy runtime compatibility coverage

Current Rocky topology is the primary placement, but supported compatibility
paths must remain exercised alongside it:

- Docker and legacy Swarm contracts: keep Docker runtime and Swarm compatibility
  tests, including `alloy` worker compatibility, shared HAProxy configuration
  rendering across Docker and Podman, legacy worker route/listener contracts and
  Docker firewall compatibility.
- `mgt`/`unraid` compatibility: parameterise controller-wide contracts over the
  current Rocky topology (`controller="rocky", storage="rocky"`) and legacy
  compatibility (`controller="mgt", storage="unraid"`). Preserve established
  compatibility names such as `mgt-services`, `alloy:mgt`, `haproxy:mgt` and
  `mgt_backends`. Do not globally replace `mgt` with `rocky`, and keep
  retired-source inventory record coverage for `mgt` and `unraid` without active
  management tags.
- `migrator/` offline contracts: keep migrator workspace, plan, convergence and
  rollback tests offline using synthetic inputs and private state. They must not
  require live databases, containers or external services.

## Test fixtures and safety conventions

Prefer running a supported role/task entry point with external I/O replaced.
Assert its output, generated configuration, selected hosts, commands, failure
status, cleanup and unchanged data. Task display names, exact task counts and
complete phase sequences are not operating contracts.

`tests/unit/ansible_task_cases.py` is a small test-only walker/section selector
for cases where a complete entry point cannot safely use the fixture hosts. The
async fixture uses local simulated workers, which cannot satisfy the real
SSH-only host contract. The projection must not invoke preceding live discovery;
the IPv6 fixture must not proceed into account preparation. Section selection
requires unique, ordered execution boundaries and fails clearly if incomplete.
It preserves enclosing block directives and refuses to slice recovery blocks;
those must be exercised through their entry point. Mutable task trees remain
case-local. No production test interface is exported.

Retain structural checks when they directly enforce a safety boundary:

- Applied tags prevent a selected include from silently skipping guards.
- Delegation and runtime ownership keep filesystem/runtime work on its owner.
- Check-mode guards and command sentinels prevent live mutations during planning.
- `no_log`/`diff` boundaries prevent credentials entering output.
- Validation before writes, stopping before cleanup, and rescue propagation
  prevent partial mutation, simultaneous writers and false success.

Use a narrow module/argument or result property for these checks rather than an
entire task dictionary. Comments should explain the concrete failure. The
existing isolated operator/kernel, policy-transaction and rollback tests remain
responsible for runtime isolation and recovery behaviour; task-source substring
checks cannot replace them.

Reused setup caches and test clocks:

- `test_controller_podman_contract.py` caches parsed catalog data and compiled
  Jinja objects. Each catalog call returns a deep copy; template renders create fresh
  contexts. Tests still exercise every real base/target declaration and strict
  negative input combination.
- HAProxy fixtures compile Python dependencies once, then copy them into each
  private case. Cached dependencies are not symlinked into an isolated child.
  Preparation snapshots, journals, policy, rollback files and runtime state
  remain independent. Python bytecode caching is allowed only within the
  existing kernel filesystem boundary. Landlock/seccomp still deny production
  paths and sockets. Tests explicitly check dependency-copy independence and
  kernel denial.
- Go projection tests share a session-scoped compiler cache, not their sources,
  binaries, templates, inputs or results. Builds retain offline toolchain
  settings.
- `tests/fixtures/ansible/retry_playbook.py` runs real Ansible with a short
  controller backoff clock only for fake-I/O firewall lifecycle tests. Retry
  conditions, attempt budgets, module execution, rescue and final failure status
  are unchanged. The clock records requested sleeps; tests compare them with
  actual attempts. It does not alter monotonic time, remote clocks, operation
  deadlines or the real watcher lock tests. Never use this launcher for live
  operations.

All fixtures must be synthetic and non-sensitive. Never place real credentials,
secret values, personal data or private operational inventories in test files,
assertions, failure messages or artifacts. Check mode must use deterministic,
syntax-valid, non-sensitive stand-ins provided through the generic contract.

## Optional Molecule VM tests

The [disposable VM system](../molecule/README.md) shares a serial Proxmox/cloud-init
lifecycle across Debian 13, Fedora 44, Rocky 10.2 and Ubuntu 26.04. It prepares
private inventory and trusted SSH without NetBox or Tailscale. Native Node
Exporter, runtime installation/coexistence, representative catalogue lifecycles
and protected traffic are distinct scenario families. See the
[acceptance summary](../molecule/README.md#recorded-acceptance) for recorded live results; syntax and simulated
failure tests alone do not establish functional acceptance. Public PR CI has no
infrastructure credentials. A separately enabled, protected controller workflow
runs trusted VM cases within an explicitly approved allocation.
The optional-tooling CLI regressions in `tests/molecule` run in the quality job
with SSH blocked. The existing `tests/unit` commands do not require Molecule.
