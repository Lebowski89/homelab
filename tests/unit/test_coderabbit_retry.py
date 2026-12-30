from __future__ import annotations

import copy
import io
import json
import re
import urllib.error
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.ci import coderabbit_retry as cr

REPO_ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
HEAD = "a" * 40
OTHER_HEAD = "b" * 40
OLDER_HEAD = "c" * 40
BASE_HEAD = "d" * 40
DOCSIBLE_HEAD = "e" * 40
DOCSIBLE_HEAD_TWO = "f" * 40

CODERABBIT_USER = {"login": "coderabbitai[bot]", "id": 136622811, "type": "Bot"}
ACTIONS_USER = {"login": "github-actions[bot]", "id": 41898282, "type": "Bot"}
HUMAN_USER = {"login": "maintainer", "id": 12345, "type": "User"}

REPO = "Lebowski89/homelab"
DEFAULT_WAIT = "**Next included review available in 27 minutes.**"


def iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def make_commit(
    sha: str,
    committed_at: datetime,
    *,
    message: str = "feat: change",
    author_name: str = "Maintainer",
    author_email: str = "maintainer@example.invalid",
) -> dict[str, Any]:
    return {
        "sha": sha,
        "commit": {
            "message": message,
            "author": {
                "name": author_name,
                "email": author_email,
                "date": iso(committed_at),
            },
            "committer": {
                "name": author_name,
                "email": author_email,
                "date": iso(committed_at),
            },
        },
    }


def make_docsible_commit(sha: str, committed_at: datetime, message: str = "docs(ansible): regenerate role docs") -> dict[str, Any]:
    return make_commit(
        sha,
        committed_at,
        message=message,
        author_name="github-actions[bot]",
        author_email="41898282+github-actions[bot]@users.noreply.github.com",
    )


def make_pr(
    number: int,
    head_sha: str = HEAD,
    *,
    state: str = "open",
    draft: bool = False,
    labels: list[str] | None = None,
    merged: bool = False,
    merged_at: str | None = None,
    title: str = "",
    body: str = "",
    updated_at: datetime | str | None = None,
) -> dict[str, Any]:
    pr: dict[str, Any] = {
        "number": number,
        "state": state,
        "draft": draft,
        "merged": merged,
        "merged_at": merged_at,
        "head": {"sha": head_sha},
        "labels": [{"name": name} for name in (labels or [])],
        "title": title,
        "body": body,
    }
    if updated_at is not None:
        pr["updated_at"] = updated_at if isinstance(updated_at, str) else iso(updated_at)
    return pr


def make_comment(
    comment_id: int,
    user: dict[str, Any],
    body: str,
    created_at: datetime,
    *,
    updated_at: datetime | None = None,
    issue_number: int | None = None,
) -> dict[str, Any]:
    comment: dict[str, Any] = {
        "id": comment_id,
        "user": copy.deepcopy(user),
        "body": body,
        "created_at": iso(created_at),
    }
    if updated_at is not None:
        comment["updated_at"] = iso(updated_at)
    if issue_number is not None:
        comment["issue_url"] = f"https://api.github.com/repos/{REPO}/issues/{issue_number}"
    return comment


def make_review(
    review_id: int,
    user: dict[str, Any],
    commit_id: str,
    body: str,
    submitted_at: datetime | None = None,
) -> dict[str, Any]:
    review: dict[str, Any] = {
        "id": review_id,
        "user": copy.deepcopy(user),
        "commit_id": commit_id,
        "body": body,
    }
    if submitted_at is not None:
        review["submitted_at"] = iso(submitted_at)
    return review


def rate_limit_body(
    wait_text: str = DEFAULT_WAIT,
    *,
    target_sha: str | None = None,
    base_sha: str = BASE_HEAD,
    delimited: bool = True,
) -> str:
    prefix = f"{cr.RATE_LIMIT_START}\n" if delimited else ""
    suffix = f"\n{cr.RATE_LIMIT_END}" if delimited else ""
    body = f"{prefix}{wait_text}"
    if target_sha is not None:
        body += f"\nReviewing files that changed from the base of the PR and between {base_sha} and {target_sha}."
    body += suffix
    return body


def retry_marker_body(
    *,
    attempt: int = 1,
    head_sha: str = HEAD,
    rate_limit_comment_id: int = 1001,
    observed_at: datetime | None = None,
    requested_at: datetime | None = None,
    run_id: str = "42",
) -> str:
    observed = observed_at or (NOW - timedelta(hours=2))
    requested = requested_at or observed
    return cr.build_retry_comment_body(
        attempt=attempt,
        head_sha=head_sha,
        rate_limit_comment_id=rate_limit_comment_id,
        rate_limit_observed_at=observed,
        requested_at=requested,
        run_id=run_id,
    )


class FakeGitHubClient:
    def __init__(self) -> None:
        self.pulls: dict[int, dict[str, Any]] = {}
        self.commits: dict[int, list[dict[str, Any]]] = {}
        self.reviews: dict[int, list[dict[str, Any]]] = {}
        self.comments: dict[int, list[dict[str, Any]]] = {}
        self.check_runs: dict[str, list[dict[str, Any]]] = {}
        self.repo_comments: list[dict[str, Any]] = []
        self.posted: list[tuple[int, str, dict[str, Any]]] = []
        self.post_attempts = 0
        self.post_error: Exception | None = None
        self.list_error: Exception | None = None
        self.post_created_at = NOW
        self.calls: list[str] = []
        self._next_comment_id = 900000
        self.get_pull_sequence: list[dict[str, Any]] = []
        self.repo_comments_sequence: list[list[dict[str, Any]]] = []
        self.pr_comments_sequence: dict[int, list[list[dict[str, Any]]]] = {}
        self.check_runs_sequence: list[list[dict[str, Any]]] = []
        self.workflow_runs: list[dict[str, Any]] = []
        self.workflow_run_jobs: dict[int, list[dict[str, Any]]] = {}
        self.workflow_runs_visible_after_query_call: int | None = None
        self._workflow_run_query_calls = 0

    def _raise_list_error(self) -> None:
        if self.list_error is not None:
            raise self.list_error

    def get_pull(self, pr_number: int) -> dict[str, Any]:
        self.calls.append("get_pull")
        self._raise_list_error()
        if self.get_pull_sequence:
            return copy.deepcopy(self.get_pull_sequence.pop(0))
        return copy.deepcopy(self.pulls[pr_number])

    def list_open_pull_requests(self) -> list[dict[str, Any]]:
        self.calls.append("list_open_pull_requests")
        self._raise_list_error()
        return [copy.deepcopy(pr) for _, pr in sorted(self.pulls.items()) if pr.get("state") == "open" and not pr.get("merged")]

    def list_pull_commits(self, pr_number: int) -> list[dict[str, Any]]:
        self.calls.append("list_pull_commits")
        self._raise_list_error()
        return copy.deepcopy(self.commits.get(pr_number, []))

    def list_pull_reviews(self, pr_number: int) -> list[dict[str, Any]]:
        self.calls.append("list_pull_reviews")
        self._raise_list_error()
        return copy.deepcopy(self.reviews.get(pr_number, []))

    def list_pull_issue_comments(self, pr_number: int) -> list[dict[str, Any]]:
        self.calls.append("list_pull_issue_comments")
        self._raise_list_error()
        sequence = self.pr_comments_sequence.get(pr_number)
        if sequence:
            return copy.deepcopy(sequence.pop(0))
        return copy.deepcopy(self.comments.get(pr_number, []))

    def list_commit_check_runs(self, head_sha: str) -> list[dict[str, Any]]:
        self.calls.append("list_commit_check_runs")
        self._raise_list_error()
        if self.check_runs_sequence:
            return copy.deepcopy(self.check_runs_sequence.pop(0))
        return copy.deepcopy(self.check_runs.get(head_sha, []))

    def list_workflow_runs(self, workflow_file: str, *, branch: str = "main", status: str) -> list[dict[str, Any]]:
        self.calls.append("list_workflow_runs")
        self._raise_list_error()
        self._workflow_run_query_calls += 1
        if (
            self.workflow_runs_visible_after_query_call is not None
            and self._workflow_run_query_calls < self.workflow_runs_visible_after_query_call
        ):
            return []
        runs = []
        for run in self.workflow_runs:
            run_branch = run.get("head_branch")
            if run_branch is not None and run_branch != branch:
                continue
            if status == run.get("status") or status == run.get("conclusion"):
                runs.append(copy.deepcopy(run))
        return runs

    def list_workflow_run_jobs(self, run_id: int) -> list[dict[str, Any]]:
        self.calls.append("list_workflow_run_jobs")
        self._raise_list_error()
        return copy.deepcopy(self.workflow_run_jobs.get(run_id, []))

    def list_repo_issue_comments(self, since: datetime) -> list[dict[str, Any]]:
        self.calls.append("list_repo_issue_comments")
        self._raise_list_error()
        if self.repo_comments_sequence:
            return copy.deepcopy(self.repo_comments_sequence.pop(0))
        result = []
        for comment in self.repo_comments:
            timestamp = cr.parse_iso8601_utc(comment.get("updated_at") or comment.get("created_at"))
            if timestamp is None or timestamp >= since:
                result.append(copy.deepcopy(comment))
        return result

    def post_issue_comment(self, pr_number: int, body: str) -> dict[str, Any]:
        self.calls.append("post_issue_comment")
        self.post_attempts += 1
        if self.post_error is not None:
            raise self.post_error
        self._next_comment_id += 1
        comment = make_comment(
            self._next_comment_id,
            ACTIONS_USER,
            body,
            self.post_created_at,
            issue_number=pr_number,
        )
        self.posted.append((pr_number, body, copy.deepcopy(comment)))
        self.comments.setdefault(pr_number, []).append(copy.deepcopy(comment))
        self.repo_comments.append(copy.deepcopy(comment))
        return copy.deepcopy(comment)


def add_comment(
    client: FakeGitHubClient,
    pr_number: int,
    comment: dict[str, Any],
    *,
    repo_wide: bool = True,
) -> dict[str, Any]:
    client.comments.setdefault(pr_number, []).append(comment)
    if repo_wide:
        client.repo_comments.append(copy.deepcopy(comment))
    return comment


def add_rate_limit_comment(
    client: FakeGitHubClient,
    pr_number: int,
    *,
    comment_id: int = 1001,
    observed_at: datetime = NOW - timedelta(hours=2),
    wait_text: str = DEFAULT_WAIT,
    target_sha: str | None = None,
    head_sha: str = HEAD,
    bind_head: bool = True,
    body: str | None = None,
    user: dict[str, Any] = CODERABBIT_USER,
    repo_wide: bool = True,
) -> dict[str, Any]:
    if body is None:
        effective_target_sha = target_sha if target_sha is not None else (head_sha if bind_head else None)
        body = rate_limit_body(wait_text, target_sha=effective_target_sha)
    comment = make_comment(
        comment_id,
        user,
        body,
        observed_at,
        issue_number=pr_number,
    )
    return add_comment(client, pr_number, comment, repo_wide=repo_wide)


def add_retry_comment(
    client: FakeGitHubClient,
    pr_number: int,
    *,
    comment_id: int = 2001,
    head_sha: str = HEAD,
    attempt: int = 1,
    observed_at: datetime = NOW - timedelta(hours=2),
    requested_at: datetime | None = None,
    created_at: datetime | None = None,
    run_id: str = "42",
    user: dict[str, Any] = ACTIONS_USER,
    body: str | None = None,
    repo_wide: bool = True,
) -> dict[str, Any]:
    if requested_at is None:
        requested_at = observed_at - timedelta(minutes=5)
    if created_at is None:
        created_at = requested_at
    if body is None:
        body = retry_marker_body(
            attempt=attempt,
            head_sha=head_sha,
            rate_limit_comment_id=1001,
            observed_at=observed_at,
            requested_at=requested_at,
            run_id=run_id,
        )
    comment = make_comment(
        comment_id,
        user,
        body,
        created_at,
        issue_number=pr_number,
    )
    return add_comment(client, pr_number, comment, repo_wide=repo_wide)


def setup_pr(
    client: FakeGitHubClient,
    number: int = 1,
    *,
    head_sha: str = HEAD,
    observed_at: datetime = NOW - timedelta(hours=2),
    wait_text: str = DEFAULT_WAIT,
    target_sha: str | None = None,
    bind_rate_limit_head: bool = True,
    head_commit_time: datetime | None = None,
    labels: list[str] | None = None,
    draft: bool = False,
    state: str = "open",
    merged: bool = False,
    merged_at: str | None = None,
    rate_limit: bool = True,
    rate_limit_comment_id: int | None = None,
    rate_limit_body_override: str | None = None,
    commits: list[dict[str, Any]] | None = None,
    reviews: list[dict[str, Any]] | None = None,
    comments: list[dict[str, Any]] | None = None,
    check_runs: list[dict[str, Any]] | None = None,
    title: str = "",
    body: str = "",
    pr_updated_at: datetime | str | None = None,
) -> dict[str, Any]:
    effective_updated_at: datetime | str = pr_updated_at if pr_updated_at is not None else observed_at + timedelta(minutes=5)
    pr = make_pr(
        number,
        head_sha,
        state=state,
        draft=draft,
        labels=labels,
        merged=merged,
        merged_at=merged_at,
        title=title,
        body=body,
        updated_at=effective_updated_at,
    )
    client.pulls[number] = pr
    if commits is None:
        commit_time = head_commit_time or (observed_at - timedelta(minutes=10))
        commits = [make_commit(head_sha, commit_time)]
    client.commits[number] = copy.deepcopy(commits)
    client.reviews[number] = copy.deepcopy(reviews or [])
    client.comments.setdefault(number, [])
    if comments:
        for comment in comments:
            add_comment(client, number, copy.deepcopy(comment))
    if rate_limit:
        cid = rate_limit_comment_id if rate_limit_comment_id is not None else 1000 + number
        effective_target_sha = target_sha if target_sha is not None else (head_sha if bind_rate_limit_head else None)
        add_rate_limit_comment(
            client,
            number,
            comment_id=cid,
            observed_at=observed_at,
            wait_text=wait_text,
            target_sha=effective_target_sha,
            bind_head=bind_rate_limit_head,
            body=rate_limit_body_override,
        )
    if check_runs is not None:
        client.check_runs[head_sha] = copy.deepcopy(check_runs)
    return pr


def assess_single(
    client: FakeGitHubClient,
    pr_number: int = 1,
    *,
    now: datetime = NOW,
    config: cr.RetryConfig | None = None,
    live_enabled: bool = True,
    workflow_file: str = "",
    current_run_id: int | None = None,
    ack_failed_run_id: int = 0,
) -> cr.AssessmentReport:
    return cr.assess_repository(
        client,
        repo=REPO,
        config=config or cr.RetryConfig(),
        now=now,
        pr_number=pr_number,
        live_enabled=live_enabled,
        workflow_file=workflow_file,
        current_run_id=current_run_id,
        ack_failed_run_id=ack_failed_run_id,
    )


def assess_all(
    client: FakeGitHubClient,
    *,
    now: datetime = NOW,
    config: cr.RetryConfig | None = None,
    live_enabled: bool = True,
    workflow_file: str = "",
    current_run_id: int | None = None,
    ack_failed_run_id: int = 0,
) -> cr.AssessmentReport:
    return cr.assess_repository(
        client,
        repo=REPO,
        config=config or cr.RetryConfig(),
        now=now,
        live_enabled=live_enabled,
        workflow_file=workflow_file,
        current_run_id=current_run_id,
        ack_failed_run_id=ack_failed_run_id,
    )


def evaluate_one(
    client: FakeGitHubClient,
    pr_number: int = 1,
    *,
    now: datetime = NOW,
    config: cr.RetryConfig | None = None,
    global_cooldown: bool = False,
) -> cr.PullRequestAssessment:
    pr = client.pulls[pr_number]
    return cr.evaluate_pr(
        pr,
        client=client,
        now=now,
        config=config or cr.RetryConfig(),
        global_cooldown_active=global_cooldown,
    )


class FakeResponse:
    def __init__(self, payload: Any, *, status: int = 200, link: str | None = None, raw: bytes | None = None) -> None:
        self._raw = raw if raw is not None else json.dumps(payload).encode("utf-8")
        self.status = status
        self.headers: dict[str, str] = {}
        if link is not None:
            self.headers["Link"] = link
        self.closed = False

    def read(self) -> bytes:
        return self._raw

    def close(self) -> None:
        self.closed = True


class RouterOpener:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.requests: list[Any] = []
        self.timeouts: list[Any] = []

    def __call__(self, request: Any, timeout: Any = None) -> Any:
        self.requests.append(request)
        self.timeouts.append(timeout)
        if not self.responses:
            raise AssertionError("unexpected extra HTTP request")
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


def link_next(url: str) -> str:
    return f'<{url}>; rel="next", <{url}&page=99>; rel="last"'


WORKFLOW_FILE = "coderabbit-review-retry.yml"


def make_job(name: str, *, status: str = "completed", conclusion: str | None = "success") -> dict[str, Any]:
    return {"name": name, "status": status, "conclusion": conclusion}


def add_workflow_run(
    client: FakeGitHubClient,
    run_id: int,
    *,
    status: str = "completed",
    conclusion: str | None = "failure",
    jobs: list[dict[str, Any]] | None = None,
    branch: str = "main",
) -> dict[str, Any]:
    run = {"id": run_id, "status": status, "conclusion": conclusion, "head_branch": branch}
    client.workflow_runs.append(run)
    if jobs is not None:
        client.workflow_run_jobs[run_id] = copy.deepcopy(jobs)
    return run


def set_valid_submit_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODERABBIT_RETRY_ENABLED", "true")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("DISPATCH_MODE", "live")
    monkeypatch.setenv("SCHEDULE_ENABLED", "false")


# 1. Eligible rate-limited PR becomes retryable after baseline 65m cooldown.
def test_rate_limited_pr_becomes_retryable_after_baseline_cooldown() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1, observed_at=NOW - timedelta(minutes=64), wait_text="Please wait 5 minutes")
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "pr_cooldown_active"
    assert report.would_post is False

    client = FakeGitHubClient()
    setup_pr(client, 1, observed_at=NOW - timedelta(minutes=66), wait_text="Please wait 5 minutes")
    report = assess_single(client, 1)
    assert report.selected is not None
    assert report.selected.pr_number == 1
    assert report.selected.reason == "selected_for_retry"
    assert report.would_post is True


# 2. Longer CodeRabbit-reported cooldown is respected over the 65m baseline.
def test_longer_reported_wait_extends_cooldown() -> None:
    client = FakeGitHubClient()
    setup_pr(
        client,
        1,
        observed_at=NOW - timedelta(minutes=80),
        wait_text="Next included review available in 1 hour and 30 minutes.",
    )
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "pr_cooldown_active"
    assert report.pull_requests[0].reported_wait_seconds == 5400

    client = FakeGitHubClient()
    setup_pr(
        client,
        1,
        observed_at=NOW - timedelta(minutes=91),
        wait_text="Next included review available in 1 hour and 30 minutes.",
    )
    report = assess_single(client, 1)
    assert report.selected is not None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("**Next included review available in 27 minutes.**", 1620),
        ("Next included review available in 2 hours, 5 minutes, and 10 seconds.", 7510),
        ("1 hour and 15 minutes", 4500),
        ("27 minutes", 1620),
        ("Please wait 90 minutes", 5400),
        ("less than a minute", 60),
        ("<1 minute", 60),
        ("Next included review available in -5 minutes.", None),
        ("Sorry, check back later.", None),
        ("", None),
        (None, None),
        ("await 5m", None),
        ("ansible/roles/system/10m_timer.yml", None),
        ("ansible/roles/system/10m_timer.yml and await 5m", None),
    ],
)
def test_wait_duration_parsing_variants(text: str | None, expected: int | None) -> None:
    assert cr.parse_wait_seconds(text) == expected


def test_rate_limit_block_with_metadata_and_no_wait_sentence_fails_closed() -> None:
    client = FakeGitHubClient()
    block_text = "Review processing context:\nansible/roles/system/10m_timer.yml\nawait 5m\nrun_id=12345"
    setup_pr(client, 1, wait_text=block_text)
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "rate_limit_wait_unparseable"


# 3. Global cooldown across multiple PRs, including a recent retry on a different/closed PR.
def test_global_cooldown_from_recent_retry_on_other_closed_pr() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    closed_marker = make_comment(
        5001,
        ACTIONS_USER,
        retry_marker_body(
            head_sha=OTHER_HEAD,
            observed_at=NOW - timedelta(hours=3),
            requested_at=NOW - timedelta(minutes=30),
        ),
        NOW - timedelta(minutes=30),
        issue_number=999,
    )
    client.repo_comments.append(closed_marker)
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "global_cooldown_active"


def test_global_cooldown_from_recent_manual_request_elsewhere() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    client.repo_comments.append(make_comment(5002, HUMAN_USER, "@coderabbitai review", NOW - timedelta(minutes=20), issue_number=888))
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "global_cooldown_active"


# 4. Deterministic candidate ordering.
def test_deterministic_ordering_fewest_attempts_then_oldest_rate_limit_then_pr_number() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 20, observed_at=NOW - timedelta(minutes=300))
    setup_pr(client, 10, observed_at=NOW - timedelta(minutes=200))
    add_retry_comment(
        client,
        10,
        comment_id=2001,
        observed_at=NOW - timedelta(minutes=200),
        requested_at=NOW - timedelta(minutes=260),
        created_at=NOW - timedelta(minutes=260),
    )
    report = assess_all(client)
    assert report.selected is not None
    assert report.selected.pr_number == 20  # zero attempts beats one attempt

    client = FakeGitHubClient()
    setup_pr(client, 30, observed_at=NOW - timedelta(minutes=200))
    setup_pr(client, 20, observed_at=NOW - timedelta(minutes=300))
    report = assess_all(client)
    assert report.selected is not None
    assert report.selected.pr_number == 20  # oldest rate-limit timestamp

    client = FakeGitHubClient()
    setup_pr(client, 30, observed_at=NOW - timedelta(minutes=300))
    setup_pr(client, 10, observed_at=NOW - timedelta(minutes=300))
    report = assess_all(client)
    assert report.selected is not None
    assert report.selected.pr_number == 10  # lowest PR number on a tie


# 5. Maximum one request per workflow execution.
def test_at_most_one_request_per_execution_defers_second_eligible_pr() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    setup_pr(client, 2)
    report = assess_all(client)
    assert report.examined == 2
    assert report.eligible_count == 2
    assert report.selected is not None
    assert report.selected.pr_number == 1
    by_number = {item.pr_number: item for item in report.pull_requests}
    assert by_number[1].decision == "selected"
    assert by_number[2].decision == "deferred"
    assert by_number[2].reason == "deferred_single_request_limit"


# 6. Maximum retry count (3) per head revision.
def test_retry_budget_exhausted_after_three_attempts_for_head() -> None:
    client = FakeGitHubClient()
    observed = NOW - timedelta(minutes=400)
    setup_pr(client, 1, observed_at=observed)
    for attempt in range(1, 4):
        add_retry_comment(
            client,
            1,
            comment_id=2100 + attempt,
            attempt=attempt,
            observed_at=observed,
            requested_at=observed - timedelta(minutes=30 * attempt),
            created_at=observed - timedelta(minutes=30 * attempt),
        )
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "retry_budget_exhausted"
    assert report.pull_requests[0].attempts_for_head == 3


# 7. New head revision resets retry count cleanly.
def test_new_head_resets_retry_count() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1, head_sha=HEAD)
    for attempt in range(1, 4):
        add_retry_comment(
            client,
            1,
            comment_id=2200 + attempt,
            head_sha=OTHER_HEAD,
            attempt=attempt,
            observed_at=NOW - timedelta(hours=4),
            requested_at=NOW - timedelta(hours=5, minutes=attempt),
            created_at=NOW - timedelta(hours=5, minutes=attempt),
        )
    report = assess_single(client, 1)
    assert report.selected is not None
    assert report.selected.attempts_for_head == 0


# 8. Completed review markers and empty-body inline replies.
@pytest.mark.parametrize(
    "review_body",
    [
        "<!-- This is an auto-generated comment by CodeRabbit for review status -->",
        "<!-- coderabbit-review-publication 123 -->",
        "<!-- actionable-findings-layout: compact -->",
    ],
)
def test_completed_review_status_marker_prevents_retry(review_body: str) -> None:
    client = FakeGitHubClient()
    setup_pr(
        client,
        1,
        reviews=[make_review(3001, CODERABBIT_USER, HEAD, review_body, NOW - timedelta(hours=1))],
    )
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "already_reviewed_current_head"


def test_final_review_risk_coverage_prevents_retry() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    coverage_body = f'<!-- final_review_risk_coverage:{{"coveredCommitId":"{HEAD}","kind":"reviewed"}} -->'
    add_comment(
        client,
        1,
        make_comment(3002, CODERABBIT_USER, coverage_body, NOW - timedelta(minutes=30), issue_number=1),
        repo_wide=False,
    )
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "already_reviewed_current_head"


def test_empty_body_inline_thread_reply_is_not_a_completed_review() -> None:
    client = FakeGitHubClient()
    setup_pr(
        client,
        1,
        reviews=[
            make_review(3003, CODERABBIT_USER, HEAD, "", NOW - timedelta(minutes=20)),
            make_review(3004, CODERABBIT_USER, HEAD, "Thanks, noted.", NOW - timedelta(minutes=10)),
        ],
    )
    report = assess_single(client, 1)
    assert report.selected is not None
    assert report.selected.reason == "selected_for_retry"


# 9. Active/in-progress CodeRabbit check run or summary comment.
@pytest.mark.parametrize(
    "check_run",
    [
        {"name": "CodeRabbit", "status": "in_progress", "app": {"slug": "coderabbitai"}},
        {"name": "Other", "status": "queued", "app": {"slug": "coderabbitai"}},
        {"name": "coderabbit", "status": "waiting"},
    ],
)
def test_active_coderabbit_check_run_skips_pr(check_run: dict[str, Any]) -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1, check_runs=[check_run])
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "coderabbit_review_in_progress"


def test_completed_coderabbit_check_run_does_not_block() -> None:
    client = FakeGitHubClient()
    setup_pr(
        client,
        1,
        check_runs=[{"name": "CodeRabbit", "status": "completed", "app": {"slug": "coderabbitai"}}],
    )
    report = assess_single(client, 1)
    assert report.selected is not None


def test_in_progress_summary_comment_skips_pr() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    add_comment(
        client,
        1,
        make_comment(
            3101,
            CODERABBIT_USER,
            "<!-- walkthrough_in_progress -->\nCurrently processing new changes",
            NOW - timedelta(minutes=5),
            issue_number=1,
        ),
        repo_wide=False,
    )
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "coderabbit_review_in_progress"


# 10. Manual requests, fenced commands, newer responses, and manual cooldown.
def test_outstanding_manual_request_after_rate_limit_skips_pr() -> None:
    for command in ("@coderabbitai review", "  @coderabbitai full review"):
        client = FakeGitHubClient()
        setup_pr(client, 1, observed_at=NOW - timedelta(minutes=100))
        add_comment(
            client,
            1,
            make_comment(3201, HUMAN_USER, command, NOW - timedelta(minutes=50), issue_number=1),
        )
        report = assess_single(client, 1)
        assert report.selected is None
        assert report.pull_requests[0].reason == "manual_request_outstanding"


def test_manual_request_inside_fenced_code_block_is_ignored() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1, observed_at=NOW - timedelta(minutes=100))
    add_comment(
        client,
        1,
        make_comment(
            3202,
            HUMAN_USER,
            "Example:\n```\n@coderabbitai review\n```\n",
            NOW - timedelta(minutes=50),
            issue_number=1,
        ),
    )
    report = assess_single(client, 1)
    assert report.selected is not None


@pytest.mark.parametrize("reply_kind", ["comment", "empty_review"])
def test_manual_request_remains_outstanding_despite_unrelated_coderabbit_reply(reply_kind: str) -> None:
    client = FakeGitHubClient()
    manual_at = NOW - timedelta(minutes=100)
    setup_pr(client, 1, observed_at=NOW - timedelta(minutes=200))
    add_comment(
        client,
        1,
        make_comment(3203, HUMAN_USER, "@coderabbitai review", manual_at, issue_number=1),
    )
    if reply_kind == "comment":
        add_comment(
            client,
            1,
            make_comment(3204, CODERABBIT_USER, "Acknowledged.", NOW - timedelta(minutes=90), issue_number=1),
            repo_wide=False,
        )
    else:
        client.reviews[1].append(make_review(3205, CODERABBIT_USER, HEAD, "", NOW - timedelta(minutes=90)))
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "manual_request_outstanding"


def test_newer_rate_limit_notice_supersedes_earlier_manual_request() -> None:
    client = FakeGitHubClient()
    manual_at = NOW - timedelta(minutes=100)
    setup_pr(client, 1, rate_limit=False)
    add_rate_limit_comment(
        client,
        1,
        comment_id=1001,
        observed_at=NOW - timedelta(minutes=200),
    )
    add_comment(
        client,
        1,
        make_comment(3206, HUMAN_USER, "@coderabbitai review", manual_at, issue_number=1),
    )
    add_rate_limit_comment(
        client,
        1,
        comment_id=1002,
        observed_at=NOW - timedelta(minutes=80),
    )
    report = assess_single(client, 1)
    assert report.selected is not None
    assert report.pull_requests[0].rate_limit_comment_id == 1002


# 11. Draft, closed, merged, opt-out, required label, and absent optional labels.
def test_draft_pr_is_skipped() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1, draft=True)
    report = assess_single(client, 1)
    assert report.pull_requests[0].reason == "pr_draft"


@pytest.mark.parametrize(
    ("state", "merged", "merged_at"),
    [("closed", False, None), ("open", True, None), ("closed", True, iso(NOW))],
)
def test_closed_or_merged_pr_is_skipped(state: str, merged: bool, merged_at: str | None) -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1, state=state, merged=merged, merged_at=merged_at)
    report = assess_single(client, 1)
    assert report.pull_requests[0].reason == "pr_not_open"


def test_opt_out_label_skips_pr() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1, labels=["coderabbit:skip"])
    report = assess_single(client, 1)
    assert report.pull_requests[0].reason == "opted_out_label"


def test_missing_required_label_skips_pr_and_present_required_label_allows_it() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1, labels=["unrelated"])
    report = assess_single(client, 1, config=cr.RetryConfig(require_label="coderabbit:retry"))
    assert report.pull_requests[0].reason == "missing_required_label"

    client = FakeGitHubClient()
    setup_pr(client, 2, labels=["coderabbit:retry"])
    report = assess_single(client, 2, config=cr.RetryConfig(require_label="coderabbit:retry"))
    assert report.selected is not None


# 12. Recently updated PRs within settle window.
def test_recent_commit_within_settle_window_skips_pr() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1, head_commit_time=NOW - timedelta(minutes=5))
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "pr_recently_updated"


def test_commit_at_settle_boundary_is_allowed_when_rate_limit_covers_head() -> None:
    client = FakeGitHubClient()
    setup_pr(
        client,
        1,
        observed_at=NOW - timedelta(hours=2),
        target_sha=HEAD,
        head_commit_time=NOW - timedelta(minutes=10),
    )
    report = assess_single(client, 1, config=cr.RetryConfig(settle_minutes=10))
    assert report.selected is not None


# 13. Head SHA changes between assessment and live submission.
def test_submit_revalidation_skips_when_head_changes() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    assessment = assess_single(client, 1)
    assert assessment.selected is not None
    client.pulls[1] = make_pr(1, OTHER_HEAD)
    client.commits[1] = [make_commit(OTHER_HEAD, NOW - timedelta(hours=3))]
    result = cr.submit_retry(
        client,
        pr_number=1,
        expected_head_sha=HEAD,
        config=cr.RetryConfig(),
        now=NOW,
        run_id="42",
    )
    assert result.status == "skipped"
    assert result.reason == "head_sha_changed"
    assert client.post_attempts == 0


def test_submit_revalidation_skips_when_active_review_starts() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    client.check_runs[HEAD] = [{"name": "CodeRabbit", "status": "in_progress", "app": {"slug": "coderabbitai"}}]
    result = cr.submit_retry(
        client,
        pr_number=1,
        expected_head_sha=HEAD,
        config=cr.RetryConfig(),
        now=NOW,
        run_id="42",
    )
    assert result.status == "skipped"
    assert result.reason == "coderabbit_review_in_progress"
    assert client.post_attempts == 0


def test_submit_cli_logs_revalidation_skip_without_posting(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeGitHubClient()
    setup_pr(fake, 1)
    fake.pulls[1] = make_pr(1, OTHER_HEAD)
    monkeypatch.setattr(cr, "GitHubClient", lambda **kwargs: fake)
    set_valid_submit_environment(monkeypatch)
    exit_code = cr.main(
        [
            "submit",
            "--execute",
            "--repo",
            REPO,
            "--pr-number",
            "1",
            "--expected-head-sha",
            HEAD,
        ]
    )
    assert exit_code == 0
    assert fake.post_attempts == 0
    assert "revalidation_skipped:head_sha_changed" in capsys.readouterr().out


# 14. Docsible-generated commit scenarios.
def test_docsible_commit_after_reviewed_head_is_skipped() -> None:
    client = FakeGitHubClient()
    commits = [
        make_commit(OLDER_HEAD, NOW - timedelta(hours=4)),
        make_docsible_commit(DOCSIBLE_HEAD, NOW - timedelta(hours=3)),
    ]
    setup_pr(
        client,
        1,
        head_sha=DOCSIBLE_HEAD,
        rate_limit=False,
        commits=commits,
        reviews=[
            make_review(
                4001,
                CODERABBIT_USER,
                OLDER_HEAD,
                "<!-- This is an auto-generated comment by CodeRabbit for review status -->",
                NOW - timedelta(hours=3, minutes=30),
            )
        ],
    )
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "docsible_only_since_last_review"


def test_docsible_commit_requires_authentic_bot_top_level_author_when_present() -> None:
    spoofed = make_docsible_commit(DOCSIBLE_HEAD, NOW - timedelta(hours=3))
    spoofed["author"] = copy.deepcopy(HUMAN_USER)
    assert cr.is_docsible_commit(spoofed) is False

    authentic = make_docsible_commit(DOCSIBLE_HEAD, NOW - timedelta(hours=3))
    authentic["author"] = copy.deepcopy(ACTIONS_USER)
    assert cr.is_docsible_commit(authentic) is True

    legacy_without_top_level_author = make_docsible_commit(DOCSIBLE_HEAD, NOW - timedelta(hours=3))
    assert cr.is_docsible_commit(legacy_without_top_level_author) is True


def test_docsible_commit_after_rate_limited_older_head_is_skipped() -> None:
    client = FakeGitHubClient()
    observed = NOW - timedelta(hours=2)
    commits = [
        make_commit(OLDER_HEAD, NOW - timedelta(hours=3)),
        make_docsible_commit(DOCSIBLE_HEAD, NOW - timedelta(hours=1)),
    ]
    setup_pr(
        client,
        1,
        head_sha=DOCSIBLE_HEAD,
        observed_at=observed,
        target_sha=OLDER_HEAD,
        commits=commits,
    )
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "rate_limit_head_mismatch"


def test_rate_limit_block_commit_range_ignores_older_range_outside_block() -> None:
    client = FakeGitHubClient()
    body = (
        f"{cr.RATE_LIMIT_START}\n"
        f"{DEFAULT_WAIT}\n"
        "Reviewing files that changed from the base of the PR and between "
        f"{BASE_HEAD} and {HEAD}.\n"
        f"{cr.RATE_LIMIT_END}\n"
        "Older walkthrough detail: Reviewing files that changed from the base of the PR and between "
        f"{BASE_HEAD} and {OLDER_HEAD}."
    )
    setup_pr(client, 1, rate_limit_body_override=body)
    report = assess_single(client, 1)
    assert report.selected is not None
    assert report.selected.reason == "selected_for_retry"


def test_docsible_commit_before_rate_limit_of_current_head_is_eligible() -> None:
    client = FakeGitHubClient()
    observed = NOW - timedelta(hours=2)
    commits = [
        make_commit(OLDER_HEAD, NOW - timedelta(hours=4)),
        make_docsible_commit(DOCSIBLE_HEAD_TWO, NOW - timedelta(hours=2, minutes=30)),
    ]
    setup_pr(
        client,
        1,
        head_sha=DOCSIBLE_HEAD_TWO,
        observed_at=observed,
        target_sha=DOCSIBLE_HEAD_TWO,
        commits=commits,
    )
    report = assess_single(client, 1)
    assert report.selected is not None
    assert report.selected.head_sha == DOCSIBLE_HEAD_TWO


# 15. Missing or malformed trusted retry state fails closed.
@pytest.mark.parametrize(
    "payload",
    [
        {
            "attempt": 0,
            "head_sha": HEAD,
            "rate_limit_comment_id": 1,
            "rate_limit_observed_at": iso(NOW),
            "requested_at": iso(NOW),
            "run_id": "1",
        },
        {
            "attempt": 1,
            "head_sha": "abc",
            "rate_limit_comment_id": 1,
            "rate_limit_observed_at": iso(NOW),
            "requested_at": iso(NOW),
            "run_id": "1",
        },
        {
            "attempt": 1,
            "head_sha": HEAD,
            "rate_limit_comment_id": 1,
            "rate_limit_observed_at": "not-a-time",
            "requested_at": iso(NOW),
            "run_id": "1",
        },
        {
            "attempt": True,
            "head_sha": HEAD,
            "rate_limit_comment_id": 1,
            "rate_limit_observed_at": iso(NOW),
            "requested_at": iso(NOW),
            "run_id": "1",
        },
        {"attempt": 1, "head_sha": HEAD, "rate_limit_comment_id": 1, "rate_limit_observed_at": iso(NOW), "run_id": "1"},
    ],
)
def test_malformed_retry_state_on_pr_skips_consistently(payload: dict[str, Any]) -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    body = f"<!-- homelab-coderabbit-retry:v1 {json.dumps(payload)} -->"
    add_comment(
        client,
        1,
        make_comment(4101, ACTIONS_USER, body, NOW - timedelta(hours=1), issue_number=1),
        repo_wide=False,
    )
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "malformed_retry_state"


def test_malformed_retry_state_json_and_unsupported_version_fail_closed() -> None:
    for body in (
        "<!-- homelab-coderabbit-retry:v1 {not json -->",
        f'<!-- homelab-coderabbit-retry:v2 {{"attempt":1,"head_sha":"{HEAD}"}} -->',
        '<!-- homelab-coderabbit-retry:v1 {"attempt":1',
    ):
        client = FakeGitHubClient()
        setup_pr(client, 1)
        add_comment(
            client,
            1,
            make_comment(4102, ACTIONS_USER, body, NOW - timedelta(hours=1), issue_number=1),
            repo_wide=False,
        )
        report = assess_single(client, 1)
        assert report.selected is None
        assert report.pull_requests[0].reason == "malformed_retry_state"


def test_malformed_retry_state_repository_wide_fails_closed() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    client.repo_comments.append(
        make_comment(
            4103,
            ACTIONS_USER,
            "<!-- homelab-coderabbit-retry:v1 {not json -->",
            NOW - timedelta(minutes=15),
            issue_number=999,
        )
    )
    with pytest.raises(cr.MalformedRetryStateError):
        assess_single(client, 1)


def test_malformed_retry_state_repository_wide_cli_exits_nonzero_without_posting(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake = FakeGitHubClient()
    setup_pr(fake, 1)
    fake.repo_comments.append(
        make_comment(
            4104,
            ACTIONS_USER,
            "<!-- homelab-coderabbit-retry:v1 {not json -->",
            datetime.now(UTC) - timedelta(minutes=15),
            issue_number=999,
        )
    )
    monkeypatch.setattr(cr, "GitHubClient", lambda **kwargs: fake)
    output = tmp_path / "github-output"
    exit_code = cr.main(["assess", "--repo", REPO, "--pr-number", "1", "--live-enabled", "true", "--github-output", str(output)])
    assert exit_code != 0
    assert fake.post_attempts == 0
    assert "should_post=false" in output.read_text(encoding="utf-8")


# 16. Misleading or unrecognized CodeRabbit comments.
@pytest.mark.parametrize(
    "body",
    [
        f"{cr.SKIP_REVIEW_MARKER}\n{cr.SKIP_REVIEW_HEADING}\nReview limit reached",
        f"{cr.SKIP_REVIEW_MARKER}\n{cr.RATE_LIMIT_START}\nPlease wait 5 minutes.\n{cr.RATE_LIMIT_END}",
        "We have rate limits to keep reviews fair.",
    ],
)
def test_skipped_or_generic_coderabbit_comments_are_not_rate_limit_signals(body: str) -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1, rate_limit=False)
    add_comment(
        client,
        1,
        make_comment(4201, CODERABBIT_USER, body, NOW - timedelta(hours=2), issue_number=1),
        repo_wide=False,
    )
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "not_rate_limited"


@pytest.mark.parametrize(
    "wait_text",
    ["", "Sorry, check back later.", "Next included review available in -5 minutes."],
)
def test_unparseable_rate_limit_wait_fails_closed(wait_text: str) -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1, wait_text=wait_text)
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "rate_limit_wait_unparseable"


# 17. Spoofed bot messages authored by ordinary users are ignored.
@pytest.mark.parametrize(
    "spoof_user",
    [
        {"login": "coderabbitai[bot]", "id": 136622811, "type": "User"},
        {"login": "coderabbitai[bot]", "id": 999, "type": "Bot"},
        {"login": "coderabbitai", "id": 136622811, "type": "Bot"},
        HUMAN_USER,
    ],
)
def test_spoofed_coderabbit_rate_limit_comment_is_ignored(spoof_user: dict[str, Any]) -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1, rate_limit=False)
    add_comment(
        client,
        1,
        make_comment(
            4301,
            spoof_user,
            rate_limit_body("Next included review available in 5 minutes."),
            NOW - timedelta(hours=2),
            issue_number=1,
        ),
        repo_wide=False,
    )
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "not_rate_limited"


def test_spoofed_retry_state_comment_is_ignored() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    spoof_body = (
        f"<!-- homelab-coderabbit-retry:v1 "
        f"{json.dumps({'attempt': 1, 'head_sha': HEAD, 'rate_limit_comment_id': 1001, 'rate_limit_observed_at': iso(NOW), 'requested_at': iso(NOW), 'run_id': 'x'})} -->"
    )
    add_comment(
        client,
        1,
        make_comment(4302, HUMAN_USER, spoof_body, NOW - timedelta(minutes=10), issue_number=1),
    )
    report = assess_single(client, 1)
    assert report.selected is not None


# 18. API pagination and pagination truncation fail closed.
def test_github_client_paginates_open_pulls_and_sends_required_headers() -> None:
    opener = RouterOpener(
        [
            FakeResponse([{"number": 1}], link=link_next("https://api.github.com/repos/o/r/pulls?state=open&per_page=100&page=2")),
            FakeResponse([{"number": 2}]),
        ]
    )
    client = cr.GitHubClient("secret-token", "o/r", timeout=7.5, max_pages=3, opener=opener)
    assert client.list_open_pull_requests() == [{"number": 1}, {"number": 2}]
    assert len(opener.requests) == 2
    first = opener.requests[0]
    assert first.get_method() == "GET"
    assert first.full_url.endswith("/repos/o/r/pulls?state=open&per_page=100")
    assert first.get_header("Accept") == "application/vnd.github+json"
    assert first.get_header("X-github-api-version") == "2022-11-28"
    assert first.get_header("Authorization") == "Bearer secret-token"
    assert opener.timeouts == [7.5, 7.5]


def test_github_client_paginates_comments_reviews_and_check_runs() -> None:
    opener = RouterOpener(
        [
            FakeResponse([{"id": 1}], link=link_next("https://api.github.com/comments?page=2")),
            FakeResponse([{"id": 2}]),
        ]
    )
    client = cr.GitHubClient("token", "o/r", opener=opener)
    assert client.list_pull_issue_comments(1) == [{"id": 1}, {"id": 2}]

    opener = RouterOpener(
        [
            FakeResponse([{"id": 1}], link=link_next("https://api.github.com/reviews?page=2")),
            FakeResponse([{"id": 2}]),
        ]
    )
    client = cr.GitHubClient("token", "o/r", opener=opener)
    assert client.list_pull_reviews(1) == [{"id": 1}, {"id": 2}]

    opener = RouterOpener(
        [
            FakeResponse(
                {"total_count": 2, "check_runs": [{"id": 1}]},
                link=link_next("https://api.github.com/checks?page=2"),
            ),
            FakeResponse({"total_count": 2, "check_runs": [{"id": 2}]}),
        ]
    )
    client = cr.GitHubClient("token", "o/r", opener=opener)
    assert client.list_commit_check_runs(HEAD) == [{"id": 1}, {"id": 2}]


def test_github_client_repo_comment_scan_uses_expected_query() -> None:
    opener = RouterOpener([FakeResponse([])])
    client = cr.GitHubClient("token", "o/r", opener=opener)
    assert client.list_repo_issue_comments(NOW) == []
    url = opener.requests[0].full_url
    assert "/repos/o/r/issues/comments?" in url
    assert "sort=created" in url
    assert "direction=desc" in url
    assert "per_page=100" in url
    assert "since=" in url
    assert "token" not in url


def test_github_client_workflow_run_endpoints() -> None:
    opener = RouterOpener(
        [
            FakeResponse({"workflow_runs": [{"id": 1}]}, link=link_next("https://api.github.com/workflow-runs?page=2")),
            FakeResponse({"workflow_runs": [{"id": 2}]}),
            FakeResponse({"jobs": [{"name": "request_review"}]}),
        ]
    )
    client = cr.GitHubClient("token", "o/r", opener=opener)
    assert client.list_workflow_runs(WORKFLOW_FILE, status="failure") == [{"id": 1}, {"id": 2}]
    assert client.list_workflow_run_jobs(500) == [{"name": "request_review"}]
    runs_url = opener.requests[0].full_url
    assert "/repos/o/r/actions/workflows/coderabbit-review-retry.yml/runs?" in runs_url
    assert "branch=main" in runs_url
    assert "status=failure" in runs_url
    assert "per_page=100" in runs_url
    jobs_url = opener.requests[2].full_url
    assert jobs_url.endswith("/repos/o/r/actions/runs/500/jobs?per_page=100")


def test_cross_origin_next_link_raises_invalid_response_without_second_request() -> None:
    opener = RouterOpener(
        [
            FakeResponse(
                [{"id": 1}],
                link='<https://evil.example/repos/o/r/issues/1/comments?page=2>; rel="next"',
            )
        ]
    )
    client = cr.GitHubClient("secret-token", "o/r", max_pages=3, opener=opener)
    with pytest.raises(cr.InvalidResponseError):
        client.list_pull_issue_comments(1)
    assert len(opener.requests) == 1
    assert "evil.example" not in opener.requests[0].full_url


def test_pagination_truncation_raises_and_propagates_fail_closed() -> None:
    opener = RouterOpener(
        [
            FakeResponse(
                [{"id": 1}],
                link=link_next("https://api.github.com/repos/o/r/issues/1/comments?page=2"),
            )
        ]
    )
    client = cr.GitHubClient("token", "o/r", max_pages=1, opener=opener)
    with pytest.raises(cr.PaginationTruncatedError):
        client.list_pull_issue_comments(1)
    assert len(opener.requests) == 1

    fake = FakeGitHubClient()
    setup_pr(fake, 1)
    fake.list_error = cr.PaginationTruncatedError("too many pages")
    with pytest.raises(cr.PaginationTruncatedError):
        assess_single(fake, 1)
    assert fake.post_attempts == 0


# 19. API errors, 403/429 rate limits, malformed JSON, non-object payloads, and timeouts fail closed.
def test_github_client_http_errors_and_rate_limits_fail_closed_without_token_leak() -> None:
    for code in (403, 429):
        opener = RouterOpener([urllib.error.HTTPError("https://api.github.com/x", code, "error", {}, io.BytesIO(b""))])
        client = cr.GitHubClient("very-secret-token", "o/r", opener=opener)
        with pytest.raises(cr.GitHubApiError) as excinfo:
            client.get_pull(1)
        assert excinfo.value.status_code == code
        assert excinfo.value.rate_limited is True
        assert "very-secret-token" not in str(excinfo.value)
    assert len(opener.requests) == 1


def test_github_client_timeout_invalid_json_and_bad_payloads_fail_closed() -> None:
    opener = RouterOpener([TimeoutError("timed out")])
    client = cr.GitHubClient("token", "o/r", opener=opener)
    with pytest.raises(cr.GitHubApiError):
        client.get_pull(1)

    opener = RouterOpener([FakeResponse(None, raw=b"{not json")])
    client = cr.GitHubClient("token", "o/r", opener=opener)
    with pytest.raises(cr.InvalidResponseError):
        client.get_pull(1)

    opener = RouterOpener([FakeResponse([])])
    client = cr.GitHubClient("token", "o/r", opener=opener)
    with pytest.raises(cr.InvalidResponseError):
        client.get_pull(1)

    opener = RouterOpener([FakeResponse({"not": "a list"})])
    client = cr.GitHubClient("token", "o/r", opener=opener)
    with pytest.raises(cr.InvalidResponseError):
        client.list_open_pull_requests()


def test_assess_api_error_fails_closed_without_posting(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake = FakeGitHubClient()
    setup_pr(fake, 1)
    fake.list_error = cr.GitHubApiError("GitHub API GET failed with HTTP 403", status_code=403, rate_limited=True)
    monkeypatch.setattr(cr, "GitHubClient", lambda **kwargs: fake)
    output = tmp_path / "github-output"
    exit_code = cr.main(["assess", "--repo", REPO, "--pr-number", "1", "--live-enabled", "true", "--github-output", str(output)])
    assert exit_code != 0
    assert fake.post_attempts == 0
    assert "should_post=false" in output.read_text(encoding="utf-8")


# 20. Ambiguous POST outcome never retries and reports ambiguous failure.
@pytest.mark.parametrize(
    "failure",
    [
        TimeoutError("timed out"),
        urllib.error.HTTPError("https://api.github.com/x", 502, "bad gateway", {}, io.BytesIO(b"")),
        FakeResponse({"message": "oops"}, status=503),
    ],
)
def test_post_issue_comment_never_retries_ambiguous_failures(failure: Any) -> None:
    opener = RouterOpener([failure])
    client = cr.GitHubClient("token", "o/r", opener=opener)
    with pytest.raises(cr.AmbiguousSubmissionError):
        client.post_issue_comment(1, "@coderabbitai review")
    assert len(opener.requests) == 1
    assert opener.requests[0].get_method() == "POST"


def test_submit_reports_ambiguous_submission_without_resubmitting(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeGitHubClient()
    setup_pr(fake, 1)
    fake.post_error = cr.AmbiguousSubmissionError("ambiguous outcome")
    monkeypatch.setattr(cr, "GitHubClient", lambda **kwargs: fake)
    set_valid_submit_environment(monkeypatch)
    exit_code = cr.main(
        [
            "submit",
            "--execute",
            "--repo",
            REPO,
            "--pr-number",
            "1",
            "--expected-head-sha",
            HEAD,
        ]
    )
    assert exit_code != 0
    assert fake.post_attempts == 1
    captured = capsys.readouterr()
    assert 'submission_status="ambiguous"' in captured.out


# 21. Repeated execution sees outstanding automated retry even when CodeRabbit has not updated.
def test_repeated_execution_skips_outstanding_automated_retry() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    client.post_created_at = NOW
    first = cr.submit_retry(
        client,
        pr_number=1,
        expected_head_sha=HEAD,
        config=cr.RetryConfig(),
        now=NOW,
        run_id="123",
    )
    assert first.status == "posted"
    assert first.attempt == 1
    assert len(client.posted) == 1
    posted_body = client.posted[0][1]
    assert posted_body.startswith("@coderabbitai review\n\n<!-- homelab-coderabbit-retry:v1 ")

    second_report = assess_single(client, 1, now=NOW + timedelta(seconds=1))
    assert second_report.selected is None
    assert second_report.pull_requests[0].reason == "automated_request_outstanding"
    assert second_report.pull_requests[0].attempts_for_head == 1

    second_submit = cr.submit_retry(
        client,
        pr_number=1,
        expected_head_sha=HEAD,
        config=cr.RetryConfig(),
        now=NOW + timedelta(seconds=1),
        run_id="124",
    )
    assert second_submit.status == "skipped"
    assert second_submit.reason == "automated_request_outstanding"
    assert client.post_attempts == 1


# 22. Dry-run assess mode never posts a comment.
def test_assess_never_posts_even_with_live_enabled(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake = FakeGitHubClient()
    setup_pr(fake, 1)
    monkeypatch.setattr(cr, "GitHubClient", lambda **kwargs: fake)
    output = tmp_path / "github-output"
    exit_code = cr.main(
        [
            "assess",
            "--repo",
            REPO,
            "--pr-number",
            "1",
            "--live-enabled",
            "true",
            "--github-output",
            str(output),
        ]
    )
    assert exit_code == 0
    assert fake.post_attempts == 0
    assert fake.posted == []
    rendered = output.read_text(encoding="utf-8")
    assert "should_post=true" in rendered
    assert "selected_pr=1" in rendered
    assert f"selected_head_sha={HEAD}" in rendered
    assert "decision_reason=selected_for_retry" in rendered

    dry_output = tmp_path / "github-output-dry"
    exit_code = cr.main(
        [
            "assess",
            "--repo",
            REPO,
            "--pr-number",
            "1",
            "--live-enabled",
            "false",
            "--github-output",
            str(dry_output),
        ]
    )
    assert exit_code == 0
    assert fake.post_attempts == 0
    assert "should_post=false" in dry_output.read_text(encoding="utf-8")


# 23. Disabled automation never posts.
def test_submit_requires_execute_flag_and_enabled_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_constructor(**kwargs: Any) -> Any:
        raise AssertionError("GitHubClient must not be constructed when submission is refused")

    monkeypatch.setattr(cr, "GitHubClient", fail_constructor)
    monkeypatch.setenv("CODERABBIT_RETRY_ENABLED", "true")
    assert (
        cr.main(
            [
                "submit",
                "--repo",
                REPO,
                "--pr-number",
                "1",
                "--expected-head-sha",
                HEAD,
            ]
        )
        != 0
    )

    for value in (None, "false", "1"):
        if value is None:
            monkeypatch.delenv("CODERABBIT_RETRY_ENABLED", raising=False)
        else:
            monkeypatch.setenv("CODERABBIT_RETRY_ENABLED", value)
        assert (
            cr.main(
                [
                    "submit",
                    "--execute",
                    "--repo",
                    REPO,
                    "--pr-number",
                    "1",
                    "--expected-head-sha",
                    HEAD,
                ]
            )
            != 0
        )


# 24. Untrusted PR content cannot trigger shell execution or leak into logs.
def test_untrusted_pr_content_is_not_leaked_or_treated_as_manual_request(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeGitHubClient()
    evil = "$(id) `id` '\" \nLEAKME-PR-CONTENT"
    setup_pr(fake, 1, title=evil, body=f"@coderabbitai review\n{evil}", labels=["label-$(id)"])
    add_comment(
        fake,
        1,
        make_comment(
            4401,
            HUMAN_USER,
            f"```\n@coderabbitai review\n```\n{evil}",
            NOW - timedelta(minutes=50),
            issue_number=1,
        ),
    )
    monkeypatch.setattr(cr, "GitHubClient", lambda **kwargs: fake)
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_SUPERSECRET_TOKEN")
    exit_code = cr.main(["assess", "--repo", REPO, "--pr-number", "1", "--json"])
    assert exit_code == 0
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert "LEAKME-PR-CONTENT" not in combined
    assert "ghp_SUPERSECRET_TOKEN" not in combined
    assert "$(id)" not in combined
    report = json.loads(captured.out)
    assert report["selected"]["pr_number"] == 1
    assert fake.post_attempts == 0


# Pre-POST submission revalidation and cross-run inhibition regressions.
def test_submit_success_get_pull_is_immediately_before_post() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    result = cr.submit_retry(
        client,
        pr_number=1,
        expected_head_sha=HEAD,
        config=cr.RetryConfig(),
        now=NOW,
        run_id="42",
    )
    assert result.status == "posted"
    assert client.calls.count("post_issue_comment") == 1
    post_index = client.calls.index("post_issue_comment")
    assert post_index > 0
    assert client.calls[post_index - 1] == "get_pull"


def test_submit_pre_post_revalidation_skips_head_change_during_submit() -> None:
    client = FakeGitHubClient()
    initial_pr = setup_pr(client, 1)
    changed_pr = copy.deepcopy(initial_pr)
    changed_pr["head"]["sha"] = OTHER_HEAD
    client.get_pull_sequence = [copy.deepcopy(initial_pr), changed_pr]
    result = cr.submit_retry(
        client,
        pr_number=1,
        expected_head_sha=HEAD,
        config=cr.RetryConfig(),
        now=NOW,
        run_id="42",
    )
    assert result.status == "skipped"
    assert result.reason == "head_sha_changed"
    assert client.post_attempts == 0


@pytest.mark.parametrize(
    ("changes", "expected_reason"),
    [
        ({"draft": True}, "pr_draft"),
        ({"state": "closed"}, "pr_not_open"),
        ({"labels": [{"name": "coderabbit:skip"}]}, "opted_out_label"),
    ],
)
def test_submit_pre_post_revalidation_skips_pr_state_changes(changes: dict[str, Any], expected_reason: str) -> None:
    client = FakeGitHubClient()
    initial_pr = setup_pr(client, 1)
    changed_pr = copy.deepcopy(initial_pr)
    changed_pr.update(changes)
    client.get_pull_sequence = [copy.deepcopy(initial_pr), changed_pr]
    result = cr.submit_retry(
        client,
        pr_number=1,
        expected_head_sha=HEAD,
        config=cr.RetryConfig(),
        now=NOW,
        run_id="42",
    )
    assert result.status == "skipped"
    assert result.reason == expected_reason
    assert client.post_attempts == 0


def test_submit_pre_post_revalidation_detects_new_global_cooldown_comment() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    initial_repo_comments = copy.deepcopy(client.repo_comments)
    cooldown_comment = make_comment(
        6501,
        HUMAN_USER,
        "@coderabbitai review",
        NOW - timedelta(minutes=20),
        issue_number=999,
    )
    client.repo_comments_sequence = [initial_repo_comments, initial_repo_comments + [cooldown_comment]]
    result = cr.submit_retry(
        client,
        pr_number=1,
        expected_head_sha=HEAD,
        config=cr.RetryConfig(),
        now=NOW,
        run_id="42",
    )
    assert result.status == "skipped"
    assert result.reason == "global_cooldown_active"
    assert client.post_attempts == 0


def test_submit_pre_post_revalidation_detects_new_active_check_run() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    client.check_runs_sequence = [
        [],
        [{"name": "CodeRabbit", "status": "in_progress", "app": {"slug": "coderabbitai"}}],
    ]
    result = cr.submit_retry(
        client,
        pr_number=1,
        expected_head_sha=HEAD,
        config=cr.RetryConfig(),
        now=NOW,
        run_id="42",
    )
    assert result.status == "skipped"
    assert result.reason == "coderabbit_review_in_progress"
    assert client.post_attempts == 0


def test_submit_pre_post_revalidation_rechecks_pr_comments() -> None:
    added_comments = [
        (
            make_comment(6601, HUMAN_USER, "@coderabbitai review", NOW - timedelta(minutes=10), issue_number=1),
            "manual_request_outstanding",
        ),
        (
            make_comment(
                6602,
                CODERABBIT_USER,
                f"{cr.SKIP_REVIEW_MARKER}\n{cr.SKIP_REVIEW_HEADING}",
                NOW - timedelta(minutes=10),
                issue_number=1,
            ),
            "review_skipped_by_coderabbit",
        ),
        (
            make_comment(
                6603,
                ACTIONS_USER,
                retry_marker_body(
                    attempt=1,
                    head_sha=HEAD,
                    rate_limit_comment_id=1001,
                    observed_at=NOW - timedelta(hours=2),
                    requested_at=NOW - timedelta(minutes=10),
                    run_id="77",
                ),
                NOW - timedelta(minutes=10),
                issue_number=1,
            ),
            "automated_request_outstanding",
        ),
        (
            make_comment(
                6604,
                CODERABBIT_USER,
                "<!-- walkthrough_in_progress -->\nCurrently processing new changes",
                NOW - timedelta(minutes=10),
                issue_number=1,
            ),
            "coderabbit_review_in_progress",
        ),
    ]
    for added_comment, expected_reason in added_comments:
        client = FakeGitHubClient()
        setup_pr(client, 1)
        initial_comments = copy.deepcopy(client.comments[1])
        updated_comments = copy.deepcopy(initial_comments) + [copy.deepcopy(added_comment)]
        client.pr_comments_sequence = {1: [initial_comments, updated_comments]}
        result = cr.submit_retry(
            client,
            pr_number=1,
            expected_head_sha=HEAD,
            config=cr.RetryConfig(),
            now=NOW,
            run_id="42",
        )
        assert result.status == "skipped"
        assert result.reason == expected_reason
        assert client.post_attempts == 0


def test_submit_pre_post_revalidation_rechecks_workflow_inhibition() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    add_workflow_run(
        client,
        700,
        status="completed",
        conclusion="failure",
        jobs=[make_job("assess"), make_job("request_review", conclusion="failure")],
    )
    client.workflow_runs_visible_after_query_call = len(cr.WORKFLOW_RUN_QUERY_STATUSES) + 1
    result = cr.submit_retry(
        client,
        pr_number=1,
        expected_head_sha=HEAD,
        config=cr.RetryConfig(),
        now=NOW,
        run_id="42",
        workflow_file=WORKFLOW_FILE,
        current_run_id=701,
    )
    assert result.status == "skipped"
    assert result.reason == "unresolved_submission_attempt"
    assert result.blocking_run_id == 700
    assert client.post_attempts == 0


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out"])
def test_failed_request_review_run_without_receipt_inhibits_assess_and_submit(conclusion: str) -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    add_workflow_run(
        client,
        500,
        status="completed",
        conclusion=conclusion,
        jobs=[make_job("assess"), make_job("request_review", conclusion=conclusion)],
    )
    report = assess_single(client, 1, workflow_file=WORKFLOW_FILE, current_run_id=600)
    assert report.selected is None
    assert report.would_post is False
    assert report.decision_reason == "unresolved_submission_attempt"
    assert report.blocking_run_id == 500
    assert client.post_attempts == 0

    result = cr.submit_retry(
        client,
        pr_number=1,
        expected_head_sha=HEAD,
        config=cr.RetryConfig(),
        now=NOW,
        run_id="600",
        workflow_file=WORKFLOW_FILE,
        current_run_id=600,
    )
    assert result.status == "skipped"
    assert result.reason == "unresolved_submission_attempt"
    assert result.blocking_run_id == 500
    assert result.to_dict()["blocking_run_id"] == 500
    assert client.post_attempts == 0


@pytest.mark.parametrize(
    "jobs",
    [
        [make_job("assess", conclusion="failure"), make_job("request_review", conclusion="skipped")],
        [make_job("assess", conclusion="failure")],
    ],
)
def test_failed_read_only_assess_run_does_not_inhibit(jobs: list[dict[str, Any]]) -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    add_workflow_run(client, 501, status="completed", conclusion="failure", jobs=jobs)
    report = assess_single(client, 1, workflow_file=WORKFLOW_FILE, current_run_id=600)
    assert report.selected is not None
    assert report.decision_reason == "selected_for_retry"


def test_failed_request_review_run_with_visible_comment_receipt_is_reconciled() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1, observed_at=NOW - timedelta(hours=2))
    add_workflow_run(
        client,
        502,
        status="completed",
        conclusion="failure",
        jobs=[make_job("assess"), make_job("request_review", conclusion="failure")],
    )
    add_retry_comment(
        client,
        1,
        comment_id=2101,
        head_sha=HEAD,
        attempt=1,
        observed_at=NOW - timedelta(hours=2),
        requested_at=NOW - timedelta(minutes=150),
        created_at=NOW - timedelta(minutes=150),
        run_id="502",
    )
    report = assess_single(client, 1, workflow_file=WORKFLOW_FILE, current_run_id=600)
    assert report.selected is not None
    assert report.decision_reason == "selected_for_retry"
    assert report.selected.attempts_for_head == 1

    client_outstanding = FakeGitHubClient()
    setup_pr(client_outstanding, 1, observed_at=NOW - timedelta(hours=2))
    add_workflow_run(
        client_outstanding,
        503,
        status="completed",
        conclusion="failure",
        jobs=[make_job("assess"), make_job("request_review", conclusion="failure")],
    )
    add_retry_comment(
        client_outstanding,
        1,
        comment_id=2102,
        head_sha=HEAD,
        attempt=1,
        observed_at=NOW - timedelta(hours=2),
        requested_at=NOW - timedelta(minutes=30),
        created_at=NOW - timedelta(minutes=30),
        run_id="503",
    )
    report_outstanding = assess_single(client_outstanding, 1, workflow_file=WORKFLOW_FILE, current_run_id=600)
    assert report_outstanding.decision_reason == "automated_request_outstanding"


def test_ack_failed_run_id_clears_older_inhibition_and_newer_trips_again() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    add_workflow_run(
        client,
        510,
        status="completed",
        conclusion="failure",
        jobs=[make_job("assess"), make_job("request_review", conclusion="failure")],
    )
    add_workflow_run(
        client,
        520,
        status="completed",
        conclusion="failure",
        jobs=[make_job("assess"), make_job("request_review", conclusion="failure")],
    )
    acked_report = assess_single(
        client,
        1,
        workflow_file=WORKFLOW_FILE,
        current_run_id=600,
        ack_failed_run_id=520,
    )
    assert acked_report.selected is not None
    assert acked_report.decision_reason == "selected_for_retry"

    newer_report = assess_single(
        client,
        1,
        workflow_file=WORKFLOW_FILE,
        current_run_id=600,
        ack_failed_run_id=510,
    )
    assert newer_report.selected is None
    assert newer_report.decision_reason == "unresolved_submission_attempt"
    assert newer_report.blocking_run_id == 520


def test_active_overlapping_workflow_run_inhibits_but_current_run_is_ignored() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    add_workflow_run(
        client,
        530,
        status="in_progress",
        conclusion=None,
        jobs=[make_job("assess", status="in_progress", conclusion=None)],
    )
    report = assess_single(client, 1, workflow_file=WORKFLOW_FILE, current_run_id=600)
    assert report.selected is None
    assert report.decision_reason == "submission_run_in_progress"
    assert report.blocking_run_id == 530
    assert "list_workflow_run_jobs" not in client.calls

    acked_active_report = assess_single(
        client,
        1,
        workflow_file=WORKFLOW_FILE,
        current_run_id=600,
        ack_failed_run_id=999,
    )
    assert acked_active_report.selected is None
    assert acked_active_report.decision_reason == "submission_run_in_progress"
    assert acked_active_report.blocking_run_id == 530

    result = cr.submit_retry(
        client,
        pr_number=1,
        expected_head_sha=HEAD,
        config=cr.RetryConfig(),
        now=NOW,
        run_id="600",
        workflow_file=WORKFLOW_FILE,
        current_run_id=600,
    )
    assert result.status == "skipped"
    assert result.reason == "submission_run_in_progress"
    assert result.blocking_run_id == 530
    assert client.post_attempts == 0

    current_run_report = assess_single(client, 1, workflow_file=WORKFLOW_FILE, current_run_id=530)
    assert current_run_report.selected is not None


def test_unbound_rate_limit_notice_with_newer_commit_is_unverified() -> None:
    client = FakeGitHubClient()
    setup_pr(
        client,
        1,
        observed_at=NOW - timedelta(hours=2),
        bind_rate_limit_head=False,
        head_commit_time=NOW - timedelta(hours=1),
    )
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "rate_limit_head_unverified"
    result = cr.submit_retry(
        client,
        pr_number=1,
        expected_head_sha=HEAD,
        config=cr.RetryConfig(),
        now=NOW,
        run_id="42",
    )
    assert result.status == "skipped"
    assert result.reason == "rate_limit_head_unverified"
    assert client.post_attempts == 0


def test_recent_pr_updated_at_skips_even_with_old_commit_and_matching_range() -> None:
    client = FakeGitHubClient()
    setup_pr(
        client,
        1,
        observed_at=NOW - timedelta(hours=2),
        head_commit_time=NOW - timedelta(days=1),
        pr_updated_at=NOW - timedelta(minutes=3),
    )
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "pr_recently_updated"
    result = cr.submit_retry(
        client,
        pr_number=1,
        expected_head_sha=HEAD,
        config=cr.RetryConfig(),
        now=NOW,
        run_id="42",
    )
    assert result.status == "skipped"
    assert result.reason == "pr_recently_updated"
    assert client.post_attempts == 0


def test_malformed_pr_updated_at_is_unknown_review_state() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1, pr_updated_at="not-a-timestamp")
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "unknown_review_state"


def test_newer_skip_review_notice_supersedes_rate_limit_notice() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    add_comment(
        client,
        1,
        make_comment(
            6701,
            CODERABBIT_USER,
            f"{cr.SKIP_REVIEW_MARKER}\n{cr.SKIP_REVIEW_HEADING}",
            NOW - timedelta(minutes=30),
            issue_number=1,
        ),
        repo_wide=False,
    )
    report = assess_single(client, 1)
    assert report.selected is None
    assert report.pull_requests[0].reason == "review_skipped_by_coderabbit"
    result = cr.submit_retry(
        client,
        pr_number=1,
        expected_head_sha=HEAD,
        config=cr.RetryConfig(),
        now=NOW,
        run_id="42",
    )
    assert result.status == "skipped"
    assert result.reason == "review_skipped_by_coderabbit"
    assert client.post_attempts == 0


def test_spoofed_skip_review_notice_does_not_supersede_rate_limit_notice() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    add_comment(
        client,
        1,
        make_comment(
            6702,
            HUMAN_USER,
            f"{cr.SKIP_REVIEW_MARKER}\n{cr.SKIP_REVIEW_HEADING}",
            NOW - timedelta(minutes=30),
            issue_number=1,
        ),
        repo_wide=False,
    )
    report = assess_single(client, 1)
    assert report.selected is not None


def test_unrelated_coderabbit_chat_reply_does_not_supersede_rate_limit_notice() -> None:
    client = FakeGitHubClient()
    setup_pr(client, 1)
    add_comment(
        client,
        1,
        make_comment(6703, CODERABBIT_USER, "Acknowledged.", NOW - timedelta(minutes=30), issue_number=1),
        repo_wide=False,
    )
    report = assess_single(client, 1)
    assert report.selected is not None


def test_markdown_fence_character_and_length_preservation() -> None:
    assert cr.body_has_manual_review_request("````\n```\n@coderabbitai review\n```\n````") is False
    assert cr.body_has_manual_review_request("~~~~\n~~~\n@coderabbitai review\n~~~\n~~~~") is False
    assert cr.body_has_manual_review_request("~~~~\n```\n@coderabbitai review\n```\n~~~~") is False
    assert cr.body_has_manual_review_request("````\n@coderabbitai review\n````text\n@coderabbitai review") is False
    assert cr.body_has_manual_review_request("````\ncode\n````\n@coderabbitai review") is True
    assert cr.body_has_manual_review_request("~~~~\ncode\n~~~~\n@coderabbitai review") is True


def _submit_json_invocation(*, json_output: bool = True) -> list[str]:
    args = [
        "submit",
        "--execute",
        "--repo",
        REPO,
        "--pr-number",
        "1",
        "--expected-head-sha",
        HEAD,
    ]
    if json_output:
        args.append("--json")
    return args


def test_submit_json_single_object_all_outcomes(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    # posted
    fake = FakeGitHubClient()
    setup_pr(fake, 1)
    monkeypatch.setattr(cr, "GitHubClient", lambda **kwargs: fake)
    set_valid_submit_environment(monkeypatch)
    assert cr.main(_submit_json_invocation()) == 0
    captured = capsys.readouterr()
    posted = json.loads(captured.out)
    assert posted == {
        "attempt": 1,
        "comment_id": 900001,
        "head_sha": HEAD,
        "pr_number": 1,
        "reason": "posted",
        "submission_status": "posted",
    }

    # skipped
    fake = FakeGitHubClient()
    setup_pr(fake, 1, state="closed")
    monkeypatch.setattr(cr, "GitHubClient", lambda **kwargs: fake)
    set_valid_submit_environment(monkeypatch)
    assert cr.main(_submit_json_invocation()) == 0
    skipped = json.loads(capsys.readouterr().out)
    assert skipped == {
        "attempt": None,
        "comment_id": None,
        "head_sha": HEAD,
        "pr_number": 1,
        "reason": "pr_not_open",
        "submission_status": "skipped",
    }

    # refused
    monkeypatch.setenv("CODERABBIT_RETRY_ENABLED", "false")
    assert cr.main(_submit_json_invocation()) == 2
    refused = json.loads(capsys.readouterr().out)
    assert refused == {
        "pr_number": 1,
        "reason": "automation_disabled",
        "submission_status": "refused",
    }

    # failed
    fake = FakeGitHubClient()
    setup_pr(fake, 1)
    fake.list_error = cr.GitHubApiError("API failure")
    monkeypatch.setattr(cr, "GitHubClient", lambda **kwargs: fake)
    set_valid_submit_environment(monkeypatch)
    assert cr.main(_submit_json_invocation()) == 2
    failed = json.loads(capsys.readouterr().out)
    assert failed == {
        "pr_number": 1,
        "reason": "api_or_state_error",
        "submission_status": "failed",
    }

    # ambiguous
    fake = FakeGitHubClient()
    setup_pr(fake, 1)
    fake.post_error = cr.AmbiguousSubmissionError("ambiguous outcome")
    monkeypatch.setattr(cr, "GitHubClient", lambda **kwargs: fake)
    set_valid_submit_environment(monkeypatch)
    assert cr.main(_submit_json_invocation()) == 3
    ambiguous = json.loads(capsys.readouterr().out)
    assert ambiguous == {
        "pr_number": 1,
        "reason": "ambiguous_submission",
        "submission_status": "ambiguous",
    }


def test_submit_json_includes_blocking_run_id_on_cross_run_inhibition(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeGitHubClient()
    setup_pr(fake, 1)
    add_workflow_run(
        fake,
        500,
        status="completed",
        conclusion="failure",
        jobs=[make_job("assess"), make_job("request_review", conclusion="failure")],
    )
    monkeypatch.setattr(cr, "GitHubClient", lambda **kwargs: fake)
    set_valid_submit_environment(monkeypatch)
    args = _submit_json_invocation() + [
        "--workflow-file",
        WORKFLOW_FILE,
        "--current-run-id",
        "600",
    ]
    assert cr.main(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "attempt": None,
        "blocking_run_id": 500,
        "comment_id": None,
        "head_sha": HEAD,
        "pr_number": 1,
        "reason": "unresolved_submission_attempt",
        "submission_status": "skipped",
    }


def test_submit_human_output_preserved_without_json(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeGitHubClient()
    setup_pr(fake, 1)
    monkeypatch.setattr(cr, "GitHubClient", lambda **kwargs: fake)
    set_valid_submit_environment(monkeypatch)
    assert cr.main(_submit_json_invocation(json_output=False)) == 0
    out = capsys.readouterr().out
    assert 'submission_status="posted"' in out
    assert "pr_number=1" in out
    assert f"head_sha={HEAD}" in out
    assert "attempt=1" in out


@pytest.mark.parametrize(
    ("environment", "expected_reason"),
    [
        ({"EVENT_NAME": "workflow_dispatch", "DISPATCH_MODE": "dry-run"}, "dispatch_mode_not_live"),
        ({"EVENT_NAME": "schedule", "SCHEDULE_ENABLED": "false"}, "schedule_not_enabled"),
        ({"EVENT_NAME": "pull_request"}, "unsupported_event_name"),
        ({"EVENT_NAME": None}, "unsupported_event_name"),
    ],
)
def test_submit_event_and_mode_guard_refuses_without_client(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    environment: dict[str, str | None],
    expected_reason: str,
) -> None:
    def fail_constructor(**kwargs: Any) -> Any:
        raise AssertionError("GitHubClient must not be constructed for refused submission")

    monkeypatch.setattr(cr, "GitHubClient", fail_constructor)
    monkeypatch.setenv("CODERABBIT_RETRY_ENABLED", "true")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("DISPATCH_MODE", "live")
    monkeypatch.setenv("SCHEDULE_ENABLED", "false")
    monkeypatch.setenv("EVENT_NAME", "workflow_dispatch")
    for key, value in environment.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    assert cr.main(_submit_json_invocation()) == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {
        "pr_number": 1,
        "reason": expected_reason,
        "submission_status": "refused",
    }
    assert "GitHubClient must not be constructed" not in captured.err


# 25. Workflow static security and contract tests.
def test_workflow_static_security_and_contracts() -> None:
    workflow_path = REPO_ROOT / ".github/workflows/coderabbit-review-retry.yml"
    text = workflow_path.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    assert "pull_request_target" not in text
    skip_index = text.index("# checkov:skip=CKV_GHA_7:")
    on_index = text.index("\non:\n")
    assert skip_index < on_index
    assert "trusted main" in text[skip_index:on_index]

    workflow = yaml.safe_load(text)
    triggers = workflow.get("on", workflow.get(True))
    assert set(triggers) == {"schedule", "workflow_dispatch"}
    assert triggers["schedule"] == [{"cron": "17,47 * * * *"}]
    dispatch = triggers["workflow_dispatch"]["inputs"]
    assert dispatch["mode"]["type"] == "choice"
    assert dispatch["mode"]["default"] == "dry-run"
    assert dispatch["mode"]["options"] == ["dry-run", "live"]
    assert dispatch["pr_number"]["type"] == "string"
    assert dispatch["pr_number"]["default"] == ""
    assert dispatch["pr_number"]["required"] is False
    assert workflow["permissions"] == {}
    assert workflow["concurrency"] == {"group": "coderabbit-review-retry", "cancel-in-progress": False}

    jobs = workflow["jobs"]
    assess = jobs["assess"]
    request_review = jobs["request_review"]
    assert assess["runs-on"] == "ubuntu-latest"
    assert assess["timeout-minutes"] == 10
    assert assess["permissions"] == {
        "contents": "read",
        "pull-requests": "read",
        "checks": "read",
        "actions": "read",
    }
    assert set(assess["outputs"]) == {"should_post", "selected_pr", "selected_head_sha", "decision_reason"}
    assert "github.ref == 'refs/heads/main'" in assess["if"]
    assert "github.repository == 'Lebowski89/homelab'" in assess["if"]
    assert "github.event_name == 'workflow_dispatch'" in assess["if"]
    assert "vars.CODERABBIT_RETRY_SCHEDULE_ENABLED == 'true'" in assess["if"]

    assert request_review["needs"] == ["assess"]
    assert request_review["runs-on"] == "ubuntu-latest"
    assert request_review["timeout-minutes"] == 10
    assert request_review["permissions"] == {
        "contents": "read",
        "pull-requests": "write",
        "checks": "read",
        "actions": "read",
    }
    assert "vars.CODERABBIT_RETRY_ENABLED == 'true'" in request_review["if"]
    assert "needs.assess.outputs.should_post == 'true'" in request_review["if"]
    assert "inputs.mode == 'live'" in request_review["if"]
    assert "vars.CODERABBIT_RETRY_SCHEDULE_ENABLED == 'true'" in request_review["if"]
    assert "github.ref == 'refs/heads/main'" in request_review["if"]
    assert "github.repository == 'Lebowski89/homelab'" in request_review["if"]

    for job in (assess, request_review):
        checkout_steps = [step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@")]
        assert len(checkout_steps) == 1
        checkout = checkout_steps[0]
        assert checkout["uses"] == "actions/checkout@v7.0.1"
        assert checkout["with"] == {"ref": "main", "persist-credentials": False}
        setup_steps = [step for step in job["steps"] if step.get("uses", "").startswith("actions/setup-python@")]
        assert len(setup_steps) == 1
        assert setup_steps[0]["uses"] == "actions/setup-python@v7.0.0"
        assert setup_steps[0]["with"]["python-version"] == "3.14.9"

    run_scripts = [step["run"] for job in (assess, request_review) for step in job["steps"] if "run" in step]
    assert run_scripts
    assert all("${{" not in script for script in run_scripts)
    assert any("coderabbit_retry.py assess" in script for script in run_scripts)
    submit_scripts = [script for script in run_scripts if "coderabbit_retry.py submit" in script]
    assert len(submit_scripts) == 1
    assert "--execute" in submit_scripts[0]
    assess_scripts = [script for script in run_scripts if "coderabbit_retry.py assess" in script]
    assert len(assess_scripts) == 1
    assert "^[1-9][0-9]*$" in assess_scripts[0]

    assess_step = next(step for step in assess["steps"] if step.get("id") == "assess")
    assert "SCHEDULE_ENABLED" in assess_step["env"]
    assert "SCHEDULE_ENABLED" in assess_step["run"]
    assert '[ "$EVENT_NAME" = "schedule" ] && [ "$SCHEDULE_ENABLED" = "true" ]' in assess_step["run"]
    for key in ("WORKFLOW_FILE", "CURRENT_RUN_ID", "ACK_FAILED_RUN_ID"):
        assert key in assess_step["env"]
        assert f"--{key.lower().replace('_', '-')}" in assess_step["run"]
    assert assess_step["env"]["WORKFLOW_FILE"] == WORKFLOW_FILE
    assert assess_step["env"]["CURRENT_RUN_ID"] == "${{ github.run_id }}"
    assert assess_step["env"]["ACK_FAILED_RUN_ID"] == "${{ vars.CODERABBIT_RETRY_ACK_FAILED_RUN_ID || '0' }}"
    assert "^[0-9]+$" in assess_step["run"]

    submit_step = next(step for step in request_review["steps"] if "run" in step)
    assert {
        "GITHUB_TOKEN",
        "CODERABBIT_RETRY_ENABLED",
        "EVENT_NAME",
        "DISPATCH_MODE",
        "SCHEDULE_ENABLED",
        "SELECTED_PR",
        "SELECTED_HEAD_SHA",
        "OPT_OUT_LABEL",
        "REQUIRE_LABEL",
        "WORKFLOW_FILE",
        "CURRENT_RUN_ID",
        "ACK_FAILED_RUN_ID",
    } <= set(submit_step["env"])
    for key in ("WORKFLOW_FILE", "CURRENT_RUN_ID", "ACK_FAILED_RUN_ID"):
        assert key in submit_step["env"]
        assert f"--{key.lower().replace('_', '-')}" in submit_scripts[0]
    assert submit_step["env"]["WORKFLOW_FILE"] == WORKFLOW_FILE
    assert submit_step["env"]["CURRENT_RUN_ID"] == "${{ github.run_id }}"
    assert submit_step["env"]["ACK_FAILED_RUN_ID"] == "${{ vars.CODERABBIT_RETRY_ACK_FAILED_RUN_ID || '0' }}"
    assert submit_step["env"]["EVENT_NAME"] == "${{ github.event_name }}"
    assert submit_step["env"]["DISPATCH_MODE"] == "${{ inputs.mode || '' }}"
    assert submit_step["env"]["SCHEDULE_ENABLED"] == "${{ vars.CODERABBIT_RETRY_SCHEDULE_ENABLED || 'false' }}"
    assert "^[0-9]+$" in submit_scripts[0]

    readme = (REPO_ROOT / ".github/workflows/README.md").read_text(encoding="utf-8")
    assert "`coderabbit-review-retry.yml`" in readme


def evaluate_workflow_if(expression: str, context: dict[str, str]) -> bool:
    tokens = re.findall(r"&&|\|\||\(|\)|==|'[^']*'|[A-Za-z_][A-Za-z0-9_.-]*", expression)
    position = 0

    def peek() -> str | None:
        return tokens[position] if position < len(tokens) else None

    def take() -> str:
        nonlocal position
        token = tokens[position]
        position += 1
        return token

    def literal_or_value(token: str) -> str:
        if token.startswith("'") and token.endswith("'"):
            return token[1:-1]
        return context.get(token, "")

    def parse_or() -> bool:
        value = parse_and()
        while peek() == "||":
            take()
            right = parse_and()
            value = value or right
        return value

    def parse_and() -> bool:
        value = parse_primary()
        while peek() == "&&":
            take()
            right = parse_primary()
            value = value and right
        return value

    def parse_primary() -> bool:
        if peek() == "(":
            take()
            value = parse_or()
            assert take() == ")"
            return value
        left = literal_or_value(take())
        assert take() == "=="
        right = literal_or_value(take())
        return left == right

    result = parse_or()
    assert position == len(tokens)
    return result


def _workflow_context(**overrides: str) -> dict[str, str]:
    context = {
        "github.ref": "refs/heads/main",
        "github.repository": "Lebowski89/homelab",
        "github.event_name": "workflow_dispatch",
        "inputs.mode": "live",
        "vars.CODERABBIT_RETRY_ENABLED": "true",
        "vars.CODERABBIT_RETRY_SCHEDULE_ENABLED": "false",
        "needs.assess.outputs.should_post": "true",
    }
    context.update(overrides)
    return context


def test_workflow_gate_boolean_evaluation() -> None:
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/coderabbit-review-retry.yml").read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    assess_expression = jobs["assess"]["if"]
    request_expression = jobs["request_review"]["if"]

    def evaluate(expression: str, **overrides: str) -> bool:
        return evaluate_workflow_if(expression, _workflow_context(**overrides))

    disabled_live_dispatch = _workflow_context(
        **{
            "github.event_name": "workflow_dispatch",
            "inputs.mode": "live",
            "vars.CODERABBIT_RETRY_ENABLED": "false",
            "needs.assess.outputs.should_post": "true",
        }
    )
    assert evaluate_workflow_if(assess_expression, disabled_live_dispatch) is True
    assert evaluate_workflow_if(request_expression, disabled_live_dispatch) is False

    assert (
        evaluate(
            request_expression,
            **{
                "github.event_name": "workflow_dispatch",
                "inputs.mode": "dry-run",
                "vars.CODERABBIT_RETRY_ENABLED": "true",
                "needs.assess.outputs.should_post": "true",
            },
        )
        is False
    )

    disabled_schedule = _workflow_context(
        **{
            "github.event_name": "schedule",
            "inputs.mode": "",
            "vars.CODERABBIT_RETRY_ENABLED": "true",
            "vars.CODERABBIT_RETRY_SCHEDULE_ENABLED": "false",
            "needs.assess.outputs.should_post": "true",
        }
    )
    assert evaluate_workflow_if(assess_expression, disabled_schedule) is False
    assert evaluate_workflow_if(request_expression, disabled_schedule) is False

    schedule_live_disabled = _workflow_context(
        **{
            "github.event_name": "schedule",
            "inputs.mode": "",
            "vars.CODERABBIT_RETRY_ENABLED": "false",
            "vars.CODERABBIT_RETRY_SCHEDULE_ENABLED": "true",
            "needs.assess.outputs.should_post": "true",
        }
    )
    assert evaluate_workflow_if(assess_expression, schedule_live_disabled) is True
    assert evaluate_workflow_if(request_expression, schedule_live_disabled) is False

    assert (
        evaluate(
            request_expression,
            **{
                "github.event_name": "workflow_dispatch",
                "inputs.mode": "live",
                "vars.CODERABBIT_RETRY_ENABLED": "true",
                "needs.assess.outputs.should_post": "false",
            },
        )
        is False
    )

    for overrides in ({"github.ref": "refs/heads/feature"}, {"github.repository": "other/homelab"}):
        context = _workflow_context(**overrides)
        assert evaluate_workflow_if(assess_expression, context) is False
        assert evaluate_workflow_if(request_expression, context) is False

    dry_run = _workflow_context(
        **{
            "github.event_name": "workflow_dispatch",
            "inputs.mode": "dry-run",
            "vars.CODERABBIT_RETRY_ENABLED": "false",
            "needs.assess.outputs.should_post": "false",
        }
    )
    assert evaluate_workflow_if(assess_expression, dry_run) is True
    assert evaluate_workflow_if(request_expression, dry_run) is False

    live_dispatch = _workflow_context(
        **{
            "github.event_name": "workflow_dispatch",
            "inputs.mode": "live",
            "vars.CODERABBIT_RETRY_ENABLED": "true",
            "vars.CODERABBIT_RETRY_SCHEDULE_ENABLED": "false",
            "needs.assess.outputs.should_post": "true",
        }
    )
    assert evaluate_workflow_if(assess_expression, live_dispatch) is True
    assert evaluate_workflow_if(request_expression, live_dispatch) is True

    enabled_schedule = _workflow_context(
        **{
            "github.event_name": "schedule",
            "inputs.mode": "",
            "vars.CODERABBIT_RETRY_ENABLED": "true",
            "vars.CODERABBIT_RETRY_SCHEDULE_ENABLED": "true",
            "needs.assess.outputs.should_post": "true",
        }
    )
    assert evaluate_workflow_if(assess_expression, enabled_schedule) is True
    assert evaluate_workflow_if(request_expression, enabled_schedule) is True

    mutated_expression = request_expression.replace(
        "vars.CODERABBIT_RETRY_ENABLED == 'true' &&",
        "vars.CODERABBIT_RETRY_ENABLED == 'true' ||",
        1,
    )
    assert mutated_expression != request_expression
    assert evaluate_workflow_if(mutated_expression, disabled_live_dispatch) is True


# 26. .coderabbit.yaml validity and required configuration.
def test_coderabbit_yaml_validity_and_required_configuration() -> None:
    path = REPO_ROOT / ".coderabbit.yaml"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# yaml-language-server: $schema=https://coderabbit.ai/integrations/schema.v2.json\n")
    assert text.splitlines()[1] == "---"

    from yamllint import linter
    from yamllint.config import YamlLintConfig

    lint_config = YamlLintConfig((REPO_ROOT / ".yamllint").read_text(encoding="utf-8"))
    problems = list(linter.run(text, lint_config))
    assert problems == []

    config = yaml.safe_load(text)
    assert config["language"] == "en-US"
    assert config["early_access"] is False
    reviews = config["reviews"]
    assert reviews["profile"] == "chill"
    assert reviews["high_level_summary"] is True
    assert reviews["collapse_walkthrough"] is True
    assert reviews["changed_files_summary"] is True
    assert reviews["sequence_diagrams"] is False
    assert reviews["estimate_code_review_effort"] is False
    assert reviews["poem"] is False
    assert reviews["in_progress_fortune"] is False
    assert reviews["review_status"] is True
    assert reviews["commit_status"] is True
    assert reviews["suggested_labels"] is False
    assert reviews["suggested_reviewers"] is False
    assert reviews["related_issues"] is False
    assert reviews["related_prs"] is True
    assert "path_filters" not in reviews

    auto_review = reviews["auto_review"]
    assert auto_review["enabled"] is True
    assert auto_review["auto_incremental_review"] is False
    assert auto_review["drafts"] is False
    assert "!coderabbit:skip" in auto_review["labels"]
    assert auto_review["ignore_usernames"] == ["renovate[bot]", "dependabot[bot]", "github-actions[bot]"]

    finishing_touches = reviews["finishing_touches"]
    assert finishing_touches["docstrings"]["enabled"] is False
    assert finishing_touches["unit_tests"]["enabled"] is False

    path_instructions = reviews["path_instructions"]
    assert isinstance(path_instructions, list) and path_instructions
    for entry in path_instructions:
        assert isinstance(entry["path"], str) and entry["path"]
        assert isinstance(entry["instructions"], str) and entry["instructions"].strip()
    combined_paths = "\n".join(entry["path"] for entry in path_instructions)
    combined_instructions = "\n".join(entry["instructions"] for entry in path_instructions)
    for expected in (
        "ansible/**",
        "molecule/**",
        "ansible/roles/system/**",
        "docs/*storage*",
        "tests/unit/test_storage_boot.py",
        "ansible/roles/podman*/**",
        "ansible/roles/service_*/**",
        "ansible/roles/native_services/**",
        "terraform/**",
        "opentofu/**",
        "**/*.tf",
        "scripts/**",
        "tests/**",
        "ansible/**/filter_plugins/**",
        "ansible/**/library/**",
        "ansible/action_plugins/**",
        ".github/workflows/**",
        ".github/actions/**",
    ):
        assert expected in combined_paths
    for keyword in ("no_log", "diff: false", "ZFS", "Quadlet", "infrastructure replacement", "Ruff", "shell injection"):
        assert keyword in combined_instructions

    assert config["knowledge_base"]["code_guidelines"]["enabled"] is True
    assert config["chat"]["auto_reply"] is True


def test_strict_bot_identity_validation() -> None:
    assert cr.is_authentic_bot(CODERABBIT_USER, cr.CODERABBIT_BOT_LOGIN, cr.CODERABBIT_BOT_ID)
    assert cr.is_authentic_bot(
        {"login": cr.CODERABBIT_BOT_LOGIN, "id": cr.CODERABBIT_BOT_ID}, cr.CODERABBIT_BOT_LOGIN, cr.CODERABBIT_BOT_ID
    )
    assert not cr.is_authentic_bot(None, cr.CODERABBIT_BOT_LOGIN, cr.CODERABBIT_BOT_ID)
    assert not cr.is_authentic_bot(
        {"login": cr.CODERABBIT_BOT_LOGIN, "id": True, "type": "Bot"}, cr.CODERABBIT_BOT_LOGIN, cr.CODERABBIT_BOT_ID
    )
    assert not cr.is_authentic_bot(
        {"login": cr.CODERABBIT_BOT_LOGIN, "id": cr.CODERABBIT_BOT_ID, "type": "User"},
        cr.CODERABBIT_BOT_LOGIN,
        cr.CODERABBIT_BOT_ID,
    )
