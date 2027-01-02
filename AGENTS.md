# Homelab Repository Instructions

These instructions apply to the entire repository.

A more specific `AGENTS.md` may add rules for its directory, but it must not weaken the safety, architecture, compatibility, or secret-handling boundaries defined here.

This file is a shared repository contract for implementation agents and review agents. Instructions that apply only to one mode are labelled accordingly.

## Instruction Precedence

1. Explicit instructions for the current task define its scope and intended outcome.
2. This file defines repository-wide architecture, safety, compatibility, and quality requirements.
3. A nested `AGENTS.md` may provide additional directory-specific guidance.
4. Existing repository architecture, tests, documentation, and recent history must be inspected before assuming that an unusual implementation is accidental.

Do not reinterpret a deliberate architecture or ownership decision as a regression merely because an older implementation behaved differently.

## Shared Working Principles

All agents must:

* Preserve the established architecture unless the current task explicitly changes it.
* Prefer concrete evidence from the current branch over assumptions based on naming or prior conventions.
* Distinguish repository invariants from implementation details.
* Avoid speculative cleanup, stylistic churn, and unrelated redesign.
* Avoid claims about live behaviour that repository-level inspection or static checks cannot prove.
* Treat generated files according to their established generator workflow.
* Report uncertainty when repository evidence is incomplete or conflicting.

### Repository-wide AI disclosure policy

* `AI_DISCLOSURE.md` is a standing, repository-wide statement describing the project's general use of AI.
* It is not a task diary, changelog, implementation record or per-PR attribution document.
* Agents must not modify this file as part of routine implementation, review, testing, deployment or PR publication.
* Task-specific AI attribution belongs in the established commit trailers and PR disclosure sections.
* Development progress and validation evidence belong in the appropriate checkpoints, mutation journals and PR summaries.
* Changes to `AI_DISCLOSURE.md` require explicit operator authorisation.
* Before committing, agents must verify that no unauthorised changes to `AI_DISCLOSURE.md` are staged.

### CI monitoring and usage efficiency

* Never continuously poll GitHub Actions or Forgejo CI workflows.
* Check workflow status once after pushing changes.
* If workflows are queued or running, conclude the turn and report the pending checks.
* Do not repeatedly fetch workflow jobs, sleep and poll, or wait for remote CI completion.
* Resume CI assessment only when explicitly requested by the operator.
* Retrieve detailed job logs only for failed jobs.
* Do not repeatedly poll CodeRabbit or other automated review services.
* Preserve model usage for substantive implementation, investigation and review work.

## Implementation Agents

Implementation agents include coding agents and other automated assistants that edit files or execute repository commands.

Implementation agents must:

* Work only on the requested phase, issue, or explicitly agreed follow-up.
* Prefer the smallest complete change that satisfies the request.
* Do not broaden focused work into a repository-wide cleanup, migration, rename, formatting pass, or redesign.
* Do not silently fix unrelated findings. Report them separately.
* Inspect the relevant implementation, tests, documentation, configuration, and recent history before editing.
* Validate before mutating whenever practical.
* Stop and explain when the requested change conflicts with an established architecture or safety boundary.
* Do not describe an incomplete phase as complete.

### Worktree, Working-Tree, and Agent Orchestration Safety

These rules apply to lead agents, implementation agents, and review agents.

* Require isolated Git worktrees for delegated implementation, with one designated implementation writer per worktree.
* Before starting work or editing, verify repository identity, branch, base revision, working directory, working-tree state, relevant diff, recent history, file ownership, and agent/session context; prefer fresh sessions for unrelated projects where practical.
* Treat existing modifications and untracked files as user-owned; preserve unrelated work and previous recovery artifacts; stop and explain if requested work overlaps existing modifications with unclear ownership.
* Never use destructive Git commands such as:

```text
git reset --hard
git clean
git checkout --
git restore .
```

  Do not use broad restore, checkout, formatting, or replacement operations when targeted changes are sufficient.
* Maintain persistent checkpoints, mutation journals, and safe handovers in local private state outside Git for substantial or multi-stage tasks.
* Fail closed when task delivery, ownership, or execution state is ambiguous; never automatically resubmit a potentially delivered task without reconciliation.
* Require independent implementation review and consolidated correction passes; avoid endless agent-to-agent review loops.
* When local orchestration tooling is configured, use its supported delegation and session lifecycle mechanisms without bypassing safeguards; keep ordinary repository contributions independent of specific commercial tools, and keep local installation paths, session IDs, workstation names, and wrapper internals out of repository content.

### Live-System Safety

Ordinary read-only repository inspection and read-only GitHub operations (such as reading pull requests, diffs, comments, reviews, labels, or checking CI status) within an authorised development task do not constitute live infrastructure access. Repository writes and GitHub mutations (commit, amend, rebase, merge, push, force-push, open or modify a pull request, reply to reviews, resolve review threads), SSH access, production APIs, remote Ansible check mode, disposable infrastructure rehearsal, and production mutations or commissioning require explicit authorisation for the current task. The sole standing exception is the narrow authorisation for the lead implementation agent to reply to and resolve authentic CodeRabbit-authored inline review threads on pull requests within its currently authorised task, as defined in `Standing Authorisation: CodeRabbit Inline Review Threads` below and in `docs/coderabbit-review-automation.md`; all other repository writes, GitHub mutations (including merges, human-authored review threads, and unrelated pull requests), production access, and deployment remain subject to explicit authorisation.

Unless explicitly authorised for the current task, implementation agents must not:

* Run Ansible against a live inventory or host.
* Invoke deployment, update, removal, bootstrap, reconcile, or drift operations through `skynet`.
* Access Infisical, PostgreSQL, NetBox APIs, Proxmox APIs, Docker, Podman, systemd, Traefik, or other live services.
* Run `tofu plan`, `tofu apply`, `tofu destroy`, imports, state operations, or provider upgrades.
* Create, retrieve, rotate, display, validate, or test real secrets.
* Delete, reset, clean, overwrite, or otherwise discard user-owned working-tree changes.
* Commit, amend, rebase, merge, push, force-push, open or modify a pull request, reply to reviews, or resolve review threads unless explicitly requested, except for the narrow standing authorisation in `Standing Authorisation: CodeRabbit Inline Review Threads` below and `docs/coderabbit-review-automation.md`, which applies only to the lead implementation agent replying to and resolving authentic CodeRabbit-authored inline review threads on pull requests within its currently authorised task.

Authorisation is tiered, and none of tiers 2–4 is implicitly authorised by a request for repository implementation:

1. Repository-only assessment and offline testing.
2. Read-only live-system inspection.
3. Disposable infrastructure rehearsal.
4. Production mutation and commissioning.

* SSH access, remote API calls, and remote Ansible check mode require current-task authorisation.
* An available credential does not constitute operational permission.
* Git worktree isolation is a development boundary, not an operating-system or infrastructure sandbox.
* Production operations and commissioning must remain separately authorised; merged repository changes do not imply commissioned production configuration.
* Destructive commands, recursive deletion, broad filesystem traversal, and storage discovery require particular care and must never be used speculatively.
* Existing backup repositories, snapshots, recovery points, and rollback artifacts must be preserved.
* Storage operations must use positively verified pool, dataset, device, and mount identities; destructive or stateful tests must use positively verified disposable targets.
* Successful static or offline validation does not prove live operational acceptance.

Repository-only validation is allowed.

Ansible syntax checks must use a localhost-only or otherwise non-live inventory.

OpenTofu formatting and offline validation are allowed when the directory is already initialised and the commands will not contact providers or alter state.

### Standing Authorisation: CodeRabbit Inline Review Threads

The lead implementation agent has standing authorisation to reply to and resolve authentic CodeRabbit-authored inline review threads on pull requests within its currently authorised task, using existing authorised GitHub access only. This standing authorisation does not introduce new credentials, permissions, or automation. It does not authorise merges, commits, pushes, opening or modifying pull requests, human-authored review threads, unrelated GitHub mutations, production access, or deployment; all of those continue to require explicit current-task authorisation. The full workflow is documented in `docs/coderabbit-review-automation.md`.

* Assess every CodeRabbit finding independently against the current implementation, repository conventions, and tests; automated review findings are not automatically authoritative.
* Consolidate actionable findings into a bounded correction pass rather than iterative per-comment churn or endless review loops.
* After fixes have been committed and pushed with appropriate authorisation, independently verify them against the actual remote pull request head.
* Before mutating any thread, verify pull request identity (it belongs to the current authorised task), authentic CodeRabbit thread authorship, the current remote pull request head, and unresolved state.
* Avoid duplicate replies and reconcile ambiguous API outcomes (timeouts, network failures, 5xx responses, partial state) against actual remote state before retrying.
* Reply directly to each addressed thread with a concise explanation, the relevant commit SHA, and genuine validation evidence, then resolve the thread.
* Findings that are demonstrably incorrect or already addressed may also be explained directly on the thread with concrete verification evidence and resolved following independent verification.
* Do not resolve findings solely because they are outdated, minor, inconvenient, or preventing merge. Leave uncertain, deferred, disputed, unverified, security-critical, or outstanding correctness findings open for operator assessment.
* Do not resolve human-authored review threads without explicit operator authorisation.
* Preserve the existing CodeRabbit review-request automation, per-pull-request and global cooldowns, retry budgets, and no-polling policy; do not automatically request another CodeRabbit review after resolving threads.
* Report thread-resolution actions (threads replied to and resolved, and any threads left open for operator assessment) in the Implementation Completion Report.

### Storage Ownership and Skynet Boundaries

See `docs/rocky-storage-daily-use.md` and `docs/rocky-migration/rocky-storage-preparation.md`.

* The core boot sequencer (`skynet-storage-boot.service`) manages reviewed core pools only and rejects `skynet` and `phase1rocky`.
* Optional daily-use storage uses the separate timer-isolated optional boot path (`docs/rocky-storage-daily-use.md`) and must never block core boot.
* Do not use force-import (`zpool import -f`), broad device discovery (`zpool import -a` or full `/dev/disk/by-id` scans), automatic pool retirement, or undocumented changes to live storage properties (`zfs set` / `zpool set`).
* Distinguish the `skynet` operator CLI from the ZFS pool named `skynet`.
* The `skynet` pool and `skynet/skynetz1` dataset contain important persistent data and require explicit, narrowly scoped operator authorisation for access or operational changes.
* Do not treat `skynet` as permanently offline, permanently read-only, or abandoned; its intended day-to-day accessibility remains an operator-approved operational objective.

## Review Agents

Review agents include automated review services and other agents that analyse pull requests or changes without implementing them.

Review agents must review every changed line and the directly affected behaviour for:

* correctness;
* regressions;
* security problems;
* secret exposure;
* data loss;
* unsafe live-system behaviour;
* idempotence failures;
* invalid state transitions;
* compatibility breaks;
* incorrect ownership boundaries;
* missing or ineffective validation;
* tests that do not prove their stated behaviour.

Before posting a finding, review agents must:

* Inspect the current branch implementation, not only the isolated diff line.
* Inspect nearby code and directly related call sites.
* Check relevant tests, documentation, configuration, and recent history.
* Determine whether the change is deliberate and consistent with repository architecture.
* Identify a concrete failure mode or violated repository invariant.
* Distinguish blocking defects from optional improvements.
* Avoid presenting assumptions as facts.

Review agents should be thorough, but they must not:

* Treat an intentional ownership change as a regression solely because an older guard or condition was removed.
* Request unrelated repository-wide cleanup in a focused pull request.
* Treat personal style preferences as correctness issues.
* Recommend new variables, abstractions, or compatibility layers without a demonstrated need.
* Request manual edits to generated files when the source or generator should be changed.
* Report generic project-wide docstring, documentation, or test-coverage targets unless the changed code introduces a concrete maintainability or correctness problem.
* Re-report pre-existing issues as though they were introduced by the pull request.
* Infer live-system behaviour from static tests alone.
* Assume that OpenTofu provisioning implies exclusive ownership of ongoing guest configuration.

Review findings are assessed on concrete impact and repository evidence; automated review findings are not automatically authoritative. Prefer consolidated correction passes. Automated review requests, rate-limit policy, and the standing review-thread handling workflow (including independent assessment and verification before replying to or resolving CodeRabbit inline threads) must follow `docs/coderabbit-review-automation.md`.

Genuinely unrelated or pre-existing findings may be reported separately as non-blocking observations when they are important, but they must not be presented as required changes for the current pull request.

## Architecture Boundaries

### Platform and Runtime Overview

* Rocky Linux is the primary storage and application controller (see `docs/rocky-migration/rocky-final-reboot-acceptance.md`).
* Containerised workloads predominantly run as rootless Podman Quadlets (`docs/podman-services.md`, `docs/container-runtimes.md`); Docker support remains active where explicitly declared with `runtime: docker`, preserving legacy compatibility and rollback guidance.
* Host-installed catalogue applications use `native_services` with `runtime: native` (see `docs/ansible/native-services.md`).
* Ownership remains clearly separated across `service_common`, `service_prepare`, `docker_services`, `podman_services`, `native_services`, the firewall roles (`service_firewall`, `mgt_firewall`, `worker_backend_firewall`), NetBox inventory, OpenTofu provisioning versus Ansible in-guest configuration, Infisical secret boundaries, and the established backup, monitoring and storage roles (`docs/application-state-backups.md`, `docs/postgresql-logical-backups.md`, `docs/availability-monitoring.md`, `docs/central-logging.md`).

### `service_common`

`service_common` contains runtime-neutral behaviour only.

It may own:

* service contract validation and normalisation;
* Infisical declaration validation and value lookup;
* runtime-neutral environment resolution;
* common filesystem paths;
* static copies and templates;
* Traefik dynamic configuration;
* PostgreSQL declaration validation;
* PostgreSQL database reconciliation.

It must not:

* call `community.docker` modules;
* call `containers.podman` modules;
* render Compose files;
* render Quadlets;
* start, stop, restart, pull, or remove containers;
* create Docker native secrets;
* create Podman native secrets;
* contain `docker_services_*` adapter variables;
* contain `podman_services_*` adapter variables;
* silently ignore unsupported runtime fields.

### Application Preparation

`service_prepare` owns application-specific validation, generated values, template derivation, and configuration preparation.

As a narrow exception to permanent runtime ownership, it may run short-lived preparation containers when the container:

* performs only application preparation or value generation;
* uses the service's selected Docker or Podman runtime;
* is never part of Compose, Quadlets, or deployed service state;
* is removed before service rendering and deployment, including after failures;
* is never started in check mode.

Application handlers must use the selected-runtime execution layer rather than calling Docker or Podman modules directly. Native secret materialisation and permanent container lifecycle remain runtime-adapter responsibilities.

### Runtime Adapters

`docker_services` and `podman_services` retain ownership of runtime-specific behaviour.

This includes:

* runtime-specific validation and normalisation;
* Compose or Quadlet rendering;
* image handling;
* runtime-native secret materialisation;
* runtime networks and volumes;
* deployed container lifecycle;
* systemd lifecycle;
* runtime-specific drift behaviour;
* runtime-specific removal behaviour.

Each runtime adapter must reset its per-service transient state before resolving another service.

Values returned by `service_common` that are required later must be copied into a runtime-prefixed adapter fact and explicitly passed into subsequent common-role calls.

Do not rely on generic facts surviving implicitly across separate role invocations.

Values, secrets, declarations, or state from one service must never satisfy another service.

### Native Services (`native_services`)

See `docs/ansible/native-services.md`.

* Native declarations use explicit `runtime: native` with `native.application`, typed `native.config`, `native.update_policy`, and `deploy.hosts` placement.
* Each application records ownership in `/var/lib/native_services/<application>.json`.
* Removal is non-recursive and retains persistent data and packages.
* Protected native endpoints and callers are blocked until a verified host-listener identity adapter exists.

### PostgreSQL

Common PostgreSQL preparation may:

* validate PostgreSQL declarations;
* normalise database declarations;
* resolve explicitly declared credential references;
* idempotently ensure that declared databases exist.

It must not:

* create Docker secrets;
* create Podman secrets;
* generate application-specific configuration;
* reintroduce runtime-specific PostgreSQL lookup paths;
* infer credentials from unrelated service state.

Database credentials must come from the current service's normalised Infisical declarations.

Host addressing should use explicit configuration or NetBox inventory data.

## Service Definitions and Compatibility

* Maintain one canonical service definition rather than separate runtime-specific copies.
* Every base service must declare exactly one supported runtime: `runtime: docker`, `runtime: podman`, or `runtime: native`. There is no implicit Docker default. Container portability applies across Docker and Podman; native targets follow `docs/ansible/native-services.md`.
* Follow `docs/service-definition-style.md` for the canonical immediate key order in base service and target mappings, and always keep `targets` last.
* For a portable service, changing only the runtime should preserve its intended:

  * image;
  * environment;
  * ports;
  * mounts;
  * health check;
  * security settings;
  * secrets;
  * Traefik route;
  * persistent data.
* Preserve existing Docker behaviour unless the current phase explicitly changes or migrates it.
* Keep compatibility adapters until repository service definitions have been deliberately migrated and tested.
* Do not modify service YAML during an infrastructure-only phase unless the infrastructure change explicitly requires it.
* During a service-schema or runtime-portability migration, modify only the named services or agreed migration batch.
* Preserve existing behaviour during migrations unless a behaviour change is explicitly intended and documented.
* Validate real base-plus-target service configurations before expanding a migration.
* Reject unsupported fields clearly instead of ignoring them.
* Do not invent variables, defaults, or compatibility paths merely to satisfy a test.
* Do not duplicate service definitions to avoid fixing shared normalisation or adapter wiring.

When changing a schema, tests must exercise real repository service files and effective base-plus-target merges where relevant. Synthetic fixtures alone are insufficient for repository-wide compatibility claims.

## NetBox and Inventory

NetBox is the source of truth for host identity and inventory-derived values where available.

This includes:

* `ansible_host`;
* `ansible_user`;
* `ansible_port`;
* `local_ip`;
* host UID and GID values;
* application and data roots;
* infrastructure tags;
* device roles;
* host role membership.

The NetBox dynamic inventory requires hosts to have a primary IP and composes `local_ip` from that primary address.

Do not duplicate NetBox-owned host data in service files or generic `group_vars` merely to work around missing wiring.

Fix the inventory or variable handoff instead.

When introducing runtime-neutral host variables, provide an intentional compatibility path from existing `docker_host_*` fields where required.

Do not remove legacy fields until:

* their consumers have been migrated;
* their NetBox definitions have been migrated;
* compatibility behaviour has been tested;
* the removal is part of the requested phase.

### OpenTofu and Ansible Ownership

OpenTofu ownership describes infrastructure lifecycle and provisioning.

It does not automatically exclude a guest from ongoing Ansible configuration.

In particular:

* OpenTofu may provision a VM and provide initial cloud-init configuration.
* Ansible may own ongoing in-guest configuration after provisioning.
* The `opentofu_managed` tag must not be treated as a blanket Ansible exclusion.
* Use an explicit role feature flag or a narrowly defined platform condition when a host must opt out.
* Platform-specific exclusions, such as Proxmox LXC restrictions, must be expressed directly rather than inferred from OpenTofu ownership.

Do not reintroduce broad `opentofu_managed` exclusions without an explicit architecture decision.

### Internal Domains and Secret-Derived Values

Do not invent duplicate internal-domain variables.

Use the repository's established Infisical and inventory contracts.

Check-mode behaviour must use generic declaration-driven mechanisms rather than hard-coded knowledge of a particular secret name.

## Secrets and Sensitive Data

* Never place or disclose credentials, secrets, personal photographs, private file inventories, or sensitive operational information in repository files, test fixtures, AI prompts, agent delegation messages, handover bundles, checkpoints, mutation journals, logs, diffs, assertions, failure messages, debug output, or artifacts.
* Synthetic, non-sensitive test fixtures remain permissible.
* Never pass secret values through command arguments that may be visible in process listings.
* Tasks that carry, derive, materialise, or reference secret values must use:

  * `no_log: true`;
  * `diff: false`.
* Validate required values as non-empty without displaying them.
* Keep value-free secret declarations separate from resolved secret values.
* `service_common` may return declarations and resolved values through explicitly separate interfaces.
* Docker and Podman adapters must materialise their own runtime-native secrets.
* Preserve immutable-secret replacement policies.
* Check mode must not contact Infisical or create secrets.
* Safe check-mode stand-ins must be deterministic, syntax-valid, non-sensitive, and provided through a generic contract.
* Do not apply `no_log` to unrelated tasks when doing so would hide useful validation errors.

Any review finding involving possible secret exposure should be treated as high priority.

## Ansible Conventions

* Use fully qualified collection names for modules.
* Role-owned variables and facts must use the appropriate role prefix.
* Tasks must be idempotent.
* Use accurate `changed_when` and `failed_when` behaviour.
* Use explicit `loop_control.loop_var` names.
* Do not rely on nested implicit `item` variables.
* Quote file modes.
* Use strict boolean validation for schema inputs.
* Do not accept arbitrary truthy strings where a boolean is required.
* Normalise values once and consume the normalised values consistently.
* Validate inputs before mutating state.
* Keep delegation explicit.
* Keep controller hosts explicit.
* Keep deploy hosts explicit.
* Keep filesystem target hosts explicit.
* Avoid generic facts whose ownership or lifetime is ambiguous.
* Prefer effective, role-prefixed variables for values used by multiple tasks or templates.

### Dynamic Includes and Tags

For dynamic includes:

* Put operation tags needed to select the include on the outer task.
* Propagate tags needed by included tasks through `apply.tags`.
* The outer and applied tag sets do not need to be identical.
* Either set may legitimately contain additional tags.
* Add or update a regression test when missing `apply.tags` could skip a safety, validation, or lifecycle task.

Check mode must validate and show a safe plan while avoiding:

* external secret lookups;
* secret creation;
* database connections;
* image pulls;
* container lifecycle changes;
* service lifecycle changes;
* live host mutations;
* other external side effects.

## OpenTofu Conventions

* Keep providers and modules pinned according to repository policy.
* Prefer NetBox-derived infrastructure data over duplicated literals.
* Preserve explicit input precedence over derived fallbacks.
* Validate user-supplied and derived network inputs.
* Normalise names once and use the normalised locals consistently.
* Trim string identifiers before using them in lookups or resource/module names.
* Pin downloaded cloud images by checksum.
* Keep local-storage resources on the correct Proxmox node.
* Do not introduce forced replacement of a VM, container, template, disk, or other stateful resource without identifying it clearly.
* Do not conceal resource replacement behind an apparently unrelated refactor.
* Keep fallback behaviour explicit and testable.
* Do not access providers or state during repository-only validation without explicit authorisation.

`tofu fmt` and offline `tofu validate` are allowed when relevant and already initialised.

Anything that contacts providers, refreshes remote state, changes state, or performs infrastructure actions requires explicit authorisation.

## Testing Requirements

Tests must prove behaviour rather than merely duplicate implementation strings.

Add or modify tests for non-trivial logic, safety boundaries, persistent-data or
configuration migrations, and regressions worth preserving. Prefer a small
number of behavioural tests with distinct failure modes over exhaustive
assertions of static configuration.

Do not add tests solely to mirror declarative YAML values, exact container image
tags, documentation wording, or generated output. Routine dependency and image
bumps normally require no test changes unless an upstream version boundary
changes behaviour this repository relies on. Document that boundary when a
compatibility test is necessary; exact patch pins are not generic review gates.

### Service definition test policy

Adding or changing an ordinary declarative service definition does not by
itself require a service-specific Python test when repository-wide tests
already load the real catalog and enforce the affected contracts.

Prefer repository-wide invariant and parametrized tests. Add service-specific
regression coverage only for distinct behaviour, such as a new schema or
adapter path, preparation handler, normalization or merge rule, generated
configuration contract, complicated secret handling, or a demonstrated
regression.

Do not add tests that merely restate declarative values such as a service's
name, runtime, image, host, port, or tags.

Static tests are useful for:

* wiring;
* task ordering;
* safety invariants;
* tag propagation;
* presence of required conditions;
* ownership boundaries.

Static tests must not be the only evidence for:

* normalisation;
* rendering;
* merge behaviour;
* adapter portability;
* runtime contracts.

For changes affecting service portability or shared contracts, include relevant coverage for:

* focused filter and normalisation behaviour;
* adapter rendering;
* real repository service definitions;
* effective base-plus-target merges;
* missing inputs;
* conflicting inputs;
* empty inputs;
* unsupported inputs;
* per-service fact isolation;
* secret isolation;
* existing Docker compatibility;
* Podman compatibility where supported;
* dynamic include tag propagation.

For infrastructure and network changes, include relevant coverage for:

* input precedence;
* derived fallbacks;
* address and prefix validation;
* effective interface selection;
* platform-specific exclusions;
* generated configuration consumption;
* idempotent present and absent states.

### Test Lifecycle and Retention

Permanent regression coverage is distinct from temporary engineering validation.
Temporary tests, probes, fixtures, diagnostics, and rehearsals used to investigate
a defect, validate a migration, establish a hypothesis, or prove a transition do
not automatically belong in the permanent suite.

A test should normally remain permanent when it:

* protects a supported operating contract;
* prevents a demonstrated defect that could recur;
* protects data integrity, security, privacy, recovery, or an important failure boundary;
* verifies maintained compatibility;
* exercises behaviour future changes could break.

A test may be eligible for retirement when it:

* exclusively validates a completed one-off migration whose implementation has been retired;
* depends on a historical topology, service identity, or configuration that is no longer supported;
* is a temporary diagnostic or acceptance experiment;
* duplicates stronger behavioural coverage;
* validates deliberately removed implementation machinery.

Before retaining a migration-specific test, consider whether it should instead
verify the resulting permanent operating contract.

Migration implementation plans should distinguish:

1. permanent operational code;
2. temporary transition or migration code;
3. temporary validation artifacts;
4. permanent regression tests;
5. rollback dependencies;
6. explicit retirement criteria.

At migration closeout, review the continued necessity of transition code and its
tests. Temporary validation artifacts must be stored in task-owned private
workspace locations where appropriate, with useful non-sensitive validation
evidence retained.

Agents must not weaken assertions, delete useful regression coverage, demote
tests, or remove compatibility solely to improve CI timings; removing permanent
guards requires a documented reason and independent review.

Agents must not add tests merely to mirror implementation text, task names,
declarative values, or a particular implementation choice unless enforcing a
concrete operating or safety contract. Prefer the smallest meaningful set of
behavioural tests with representative parameterisations; test count is not a
quality metric. Prefer focused tests for narrow changes and complete regression
coverage when shared behaviour, security, compatibility, recovery, or safety
boundaries change. Preserve the existing unit/integration process boundary.

### Temporary Workspace Safety

* Allocate unique task-owned temporary directories before running validation.
* Pass a fresh, unique, task-owned `--basetemp=<dir>` directory on every local pytest invocation; pytest clears `--basetemp` before each run.
* Do not reuse another invocation's `--basetemp` directory or share a `--basetemp` path across invocations.
* Do not recursively delete shared pytest roots, shared temporary directories, or unrelated agent artifacts.
* Verify cleanup paths and ownership before deletion, and record cleanup destinations in the mutation journal.
* Never change live configurations or production systems to compensate for an offline test failure.

Run relevant focused tests first, then the fast non-integration unit suite (`python -m pytest tests/unit -m "not integration" --basetemp=<fresh-task-basetemp>`).

* Run relevant integration tests according to affected behaviour, and run full regression coverage for significant shared-contract or safety-critical changes.
* Documentation-only changes do not ordinarily require running application tests; validate Markdown/references and `git diff --check`.
* Avoid unnecessarily rerunning the full integration suite after trivial corrections.

Typical repository-only validation may include:

```text
python -m pytest tests/unit -m "not integration" --basetemp=<fresh-task-basetemp>
ruff check .
ruff format --check .
ansible-lint <affected paths>
ansible-playbook -i localhost, ansible/playbook.yml --syntax-check
tofu fmt -check
tofu validate
git diff --check
```

Use the repository's configured tooling and lint configuration.

Do not install, upgrade, or alter dependencies merely to make validation available unless explicitly authorised.

Report commands that could not run rather than claiming that they passed.

## Generated Files and Documentation

* Do not hand-edit generated Ansible role READMEs.
* Do not hand-edit generated Terraform or OpenTofu READMEs.
* Use the repository's established documentation generator.
* Inspect generated diffs for unrelated churn.
* Do not treat generated timestamps or metadata as application logic.
* Review agents should comment on the source or generator rather than requesting a manual generated-file edit.
* Update human-maintained architecture and deployment documentation when a contract or ownership boundary changes.
* Document deliberate compatibility changes.
* Document deferred limitations.
* Do not claim live Compose, Quadlet, Traefik, Infisical, PostgreSQL, NetBox, Proxmox, Docker, or Podman validation from static tests.

A generated-file difference should only block a change when it demonstrates:

* stale generated documentation;
* an incorrect generator input;
* unintended generator churn;
* a broken generation workflow;
* a real mismatch between documented and implemented contracts.

## Review Severity Guidance

Review agents should classify findings according to their demonstrated impact.

Data-loss, security, secret-handling, compatibility, and operational correctness defects remain blocking regardless of their original review classification. Minor stylistic observations must not indefinitely delay focused pull requests.

### Blocking or high priority

Examples include:

* secret exposure;
* destructive data or state behaviour;
* broken service lifecycle;
* invalid infrastructure replacement;
* loss of idempotence with operational impact;
* a regression affecting existing supported services;
* a configuration path that can disconnect or render a managed host unreachable;
* cross-service secret or fact leakage;
* silently ignored unsupported fields;
* a safety or validation task that can be skipped;
* incorrect runtime ownership that causes duplicate or conflicting operations.

### Normal actionable findings

Examples include:

* inconsistent normalisation;
* a reversible setting that only converges in one direction;
* an explicit override ignored by related consumers;
* missing validation for a supported input;
* tests that do not cover an affected behaviour;
* inconsistent use of normalised OpenTofu locals.

### Non-blocking observations

Examples include:

* optional naming improvements;
* unrelated pre-existing code;
* speculative refactors;
* broad documentation expansion;
* generic docstring coverage;
* style preferences already handled by formatters or linters.

Review comments should explain the failure mode, affected behaviour, and repository rule involved.

## Implementation Completion Report

At the end of an implementation task, the implementation agent must:

1. Summarise the behaviour changed.
2. List the changed files, grouped by purpose.
3. State which compatibility behaviour was preserved.
4. Identify intentional behaviour differences.
5. List exactly which checks ran and their results.
6. State which checks could not run.
7. State whether any live host, provider, API, database, secret store, or external service was contacted.
8. List remaining limitations and the next safe validation steps.
9. Confirm whether anything was committed, pushed, deployed, applied, or posted to a pull request.
10. Report any review thread-resolution actions (which CodeRabbit threads were replied to and resolved, with relevant commit SHA and validation evidence, and any threads left open for operator assessment with the reason), or confirm none were modified.
11. Suggest appropriate commit titles when no commit was requested.

Do not describe a partial implementation as finished.

Stop at the requested phase boundary and document deferred work rather than implementing it implicitly.
