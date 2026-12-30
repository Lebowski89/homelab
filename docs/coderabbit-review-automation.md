# CodeRabbit Review Automation

This repository combines a repository-level CodeRabbit configuration with a
conservative GitHub Actions workflow that retries deferred CodeRabbit reviews
after a rate limit. The automation is opt-in, read-only by default, and fails
closed on API or state ambiguity.

## Repository configuration (`.coderabbit.yaml`)

`.coderabbit.yaml` uses CodeRabbit Schema V2 and keeps reviews focused and
low-noise:

- `reviews.profile: "chill"` with summaries enabled and optional prose disabled.
- `reviews.auto_review.enabled: true`, `drafts: false`, and
  `labels: ["!coderabbit:skip"]`; Renovate, Dependabot, and GitHub Actions bots
  are ignored by `ignore_usernames`.
- `reviews.auto_incremental_review: false` intentionally preserves free-tier
  review capacity between iterative pushes. A review runs for a new non-draft PR
  once it is ready; additional review passes are requested manually with
  `@coderabbitai review` (or `@coderabbitai full review`), or by the deferred
  retry workflow after an observed rate-limit notice.
- `reviews.review_status: true` and `reviews.commit_status: true` are required
  so CodeRabbit emits the status notices and `CodeRabbit` check run used by the
  retry workflow.
- `knowledge_base.code_guidelines.enabled: true` lets CodeRabbit discover and
  apply the repository's `**/AGENTS.md` guidance natively. `path_instructions`
  adds concise, path-specific review emphasis without duplicating `AGENTS.md`.
- Broad `path_filters` exclusions are deliberately avoided so implementation and
  generated documentation remain reviewable.

## Retry workflow (`.github/workflows/coderabbit-review-retry.yml`)

The workflow runs on a schedule at `17,47 * * * *` and on manual
`workflow_dispatch`. Both jobs run only on trusted `main` in
`Lebowski89/homelab`, check out `main` with `persist-credentials: false`, and
never check out or execute pull-request head code.

### Eligibility

The `assess` job is read-only. It scans open pull requests and requires a current
head commit that is still associated with an authentic CodeRabbit rate-limit
notice. A PR is skipped when it is:

- closed or merged (`pr_not_open`) or a draft (`pr_draft`);
- labeled with the opt-out label (`opted_out_label`) or missing an optional
  required label (`missing_required_label`);
- updated more recently than the settle window (`pr_recently_updated`, default
  10 minutes);
- already actively reviewing or already reviewed for the current head
  (`coderabbit_review_in_progress`, `already_reviewed_current_head`);
- only changed by Docsible/automated docs commits since its last completed
  review (`docsible_only_since_last_review`);
- missing an authentic rate-limit signal (`not_rate_limited`), rate-limited for
  a different head (`rate_limit_head_mismatch`), or carrying an unparseable wait
  duration (`rate_limit_wait_unparseable`);
- carrying malformed trusted retry state (`malformed_retry_state`);
- waiting on a manual or automated request (`manual_request_outstanding`,
  `automated_request_outstanding`), or out of retry budget
  (`retry_budget_exhausted`);
- still inside its per-PR cooldown (`pr_cooldown_active`, using
  `max(65 minutes, CodeRabbit-reported wait)`) or the repository-wide cooldown
  (`global_cooldown_active`, 65 minutes from the last automated retry or manual
  request anywhere in the repository).

Spoofed bot identities, skipped-review comments, generic mentions of rate
limits, empty-body inline CodeRabbit thread replies, and commands inside fenced
code blocks are ignored. Malformed or ambiguous trusted state, API errors,
pagination truncation, timeouts, and rate-limit responses fail closed.

### Fairness, budget, and state

Among eligible PRs, at most one request is submitted per run. Candidates are
ordered deterministically by fewest attempts for the current head, then oldest
rate-limit timestamp, then lowest PR number. Other eligible PRs are logged as
`deferred_single_request_limit` for a later run.

The retry budget is three automated requests per head commit; a new head commit
starts a fresh count. Durable state is stored in the submitted GitHub issue
comment itself, using the versioned marker
`<!-- homelab-coderabbit-retry:v1 {...} -->`. Only markers authored by the
authentic `github-actions[bot]` are trusted. An existing automated request for
the same head at or after the observed rate-limit timestamp causes the PR to be
skipped as `automated_request_outstanding`, even if CodeRabbit has not yet
responded. The review command is always the first line, plain text:
`@coderabbitai review`.

Live submission (`submit`) revalidates the PR immediately before posting and
skips with `revalidation_skipped:<reason>` if anything changed. A POST timeout,
network failure, or 5xx response is treated as ambiguous and is never retried
automatically.

### Labels

- `coderabbit:skip` opts a PR out of automated retry.
- Repository variable `CODERABBIT_RETRY_REQUIRE_LABEL` optionally requires an
  additional label for opt-in operation when non-empty.
- Labels are not created automatically by this workflow. If optional labels do
  not exist on a PR, assessment behaves safely: the opt-out simply does not
  match, and a configured required label causes `missing_required_label`.

## Operator usage

### Dry run (default)

Run the workflow manually with `mode: dry-run` (the default). Optionally set
`pr_number` to a single positive PR number. The assessment logs examined count,
eligible count, per-PR decision codes, the selected PR, cooldowns/retry budget
decisions, and `would_post`, without posting any comment. It never prints raw PR
bodies, comment content, or tokens.

### Enabling and disabling live automation

Repository variables control all live behavior:

- `CODERABBIT_RETRY_ENABLED`: must be `"true"` for any `request_review`
  submission. Unset or any other value keeps the workflow dry-run only.
- `CODERABBIT_RETRY_SCHEDULE_ENABLED`: must be `"true"` for scheduled assessment
  and scheduled live submission. Unset disables scheduled runs; manual
  `workflow_dispatch` assessment still works.
- Optional tuning variables: `CODERABBIT_RETRY_COOLDOWN_MINUTES` (default `65`),
  `CODERABBIT_RETRY_MAX_ATTEMPTS_PER_HEAD` (default `3`),
  `CODERABBIT_RETRY_SETTLE_MINUTES` (default `10`),
  `CODERABBIT_RETRY_OPT_OUT_LABEL` (default `coderabbit:skip`), and
  `CODERABBIT_RETRY_REQUIRE_LABEL` (default empty).

For a controlled live check, set `CODERABBIT_RETRY_ENABLED=true` with
`CODERABBIT_RETRY_SCHEDULE_ENABLED` still unset/false, then manually dispatch
`mode: live` (optionally with `pr_number`). Once verified, set
`CODERABBIT_RETRY_SCHEDULE_ENABLED=true` to enable scheduled runs.

To disable non-destructively, set either variable to `false` or delete it.
Setting `CODERABBIT_RETRY_ENABLED=false` prevents all posting; setting
`CODERABBIT_RETRY_SCHEDULE_ENABLED=false` also stops scheduled jobs. No PR
branches, secrets, or CodeRabbit configuration are modified. Existing retry
comments are harmless audit records and can remain; reverting the workflow or
script commit is optional and does not require cleanup.

### Reading workflow logs

The `assess` job emits one decision line per PR and a summary with
`would_post`, `decision_reason`, selected PR, selected head SHA, and outputs
`should_post`, `selected_pr`, `selected_head_sha`, and `decision_reason`.
Common reason codes:

`selected_for_retry`, `deferred_single_request_limit`, `no_open_pull_requests`,
`no_eligible_pull_requests`, `fail_closed_error`, plus the skip codes listed
above. Live `request_review` logs either `submission_status="posted"`, a
`revalidation_skipped:<reason>` line with `submission_status="skipped"`, or a
non-zero failure with `submission_status="ambiguous"` / `"failed"`.

## Troubleshooting: CodeRabbit ignoring bot comments

Known risk: CodeRabbit may ignore or deprioritize `@coderabbitai review`
requests authored by `github-actions[bot]`. The workflow handles this safely:
the first submission is recorded in a trusted comment marker, subsequent runs
see `automated_request_outstanding`, the retry budget prevents loops, and global
cooldown bounds repository-wide activity. We intentionally do not silently add a
personal access token or other elevated credential to work around this. If the
bot-authored command is not honored, validate supported alternatives (for
example, an explicitly approved and documented GitHub App credential or a
maintainer-operated supported CodeRabbit mechanism) at Gate Q2-C2 before
considering any change. Manual maintainer requests remain available at any time.

## Interaction with Docsible and automated commits

Docsible and documentation workflows can push `github-actions[bot]` commits with
subjects beginning `docs(ansible): regenerate role docs`, `docs(terraform):`, or
`docs(tofu):`. The assessor recognizes these commits:

- If every commit after a completed review through the current head is a
  Docsible/auto-doc commit, the PR is skipped as
  `docsible_only_since_last_review`.
- A Docsible commit after a rate-limited older head is skipped as
  `rate_limit_head_mismatch` (or `not_rate_limited` if no current rate-limit
  notice exists).
- An initial unreviewed PR where Docsible committed before CodeRabbit
  rate-limited the current head is eligible once cooldown expires.

The workflow never pushes commits or modifies PR branches, so it cannot trigger
Docsible itself.

## Commissioning gates

- **Q2-C0 — Offline validation:** land `.coderabbit.yaml`, script, workflow,
  tests, and docs with `CODERABBIT_RETRY_ENABLED` and
  `CODERABBIT_RETRY_SCHEDULE_ENABLED` unset. Validate offline tests, Ruff,
  yamllint, workflow static checks, and `git diff --check`.
- **Q2-C1 — Merge and read-only dry run:** merge the reviewed preparation and
  manually dispatch `mode: dry-run` on trusted `main` (optionally for a known
  PR). Verify logs, decision codes, and that no comment was posted; keep both
  enable variables unset.
- **Q2-C2 — Single controlled live review request:** on an approved test/known
  rate-limited PR, set `CODERABBIT_RETRY_ENABLED=true` (schedule still disabled)
  and dispatch `mode: live`. Confirm CodeRabbit responds to the bot comment. If
  it ignores `github-actions[bot]`, stop and evaluate supported alternatives as
  described above rather than adding an undocumented credential.
- **Q2-C3 — Scheduled automation enablement:** after confirming revalidation,
  idempotence, marker state, cooldown enforcement, and that a second run reports
  `automated_request_outstanding` without posting again, set
  `CODERABBIT_RETRY_SCHEDULE_ENABLED=true`.
- **Q2-C4 — Observation and operational acceptance:** monitor the first
  scheduled cycles, confirm cooldown, retry-budget, and single-request deferral
  behavior, and roll back non-destructively by clearing the enable variable(s)
  if behavior is unexpected.

## Expected limitations of the free OSS tier

CodeRabbit's free OSS tier has limited included review capacity and variable
queue times. A PR may remain rate-limited longer than the reported wait, review
availability may change, and comment wording or formatting may change. The
parser therefore recognizes the documented observed formats, fails closed when
a wait cannot be parsed, and requires explicit head-commit evidence. The
workflow does not bypass rate limits, create credentials, guarantee review
completion, or replace maintainer judgment for unresolved review threads.
