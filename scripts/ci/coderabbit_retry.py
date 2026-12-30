#!/usr/bin/env python3
"""Assess and submit deferred CodeRabbit review requests for pull requests."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

CODERABBIT_BOT_LOGIN = "coderabbitai[bot]"
CODERABBIT_BOT_ID = 136622811
GITHUB_ACTIONS_BOT_LOGIN = "github-actions[bot]"
GITHUB_ACTIONS_BOT_ID = 41898282

RATE_LIMIT_START = "<!-- This is an auto-generated comment: rate limited by coderabbit.ai -->"
RATE_LIMIT_END = "<!-- end of auto-generated comment: rate limited by coderabbit.ai -->"
SKIP_REVIEW_MARKER = "<!-- This is an auto-generated comment: skip review by coderabbit.ai -->"
SKIP_REVIEW_HEADING = "## Review skipped"
REVIEW_COMPLETION_MARKERS = (
    "<!-- This is an auto-generated comment by CodeRabbit for review status -->",
    "<!-- coderabbit-review-publication ",
    "<!-- actionable-findings-layout:",
)
WALKTHROUGH_IN_PROGRESS_MARKERS = (
    "<!-- walkthrough_in_progress -->",
    "Currently processing new changes",
)
RETRY_MARKER_PREFIX = "<!-- homelab-coderabbit-retry:"
RISK_COVERAGE_RE = re.compile(r"<!--\s*final_review_risk_coverage:\s*(?P<json>.*?)\s*-->", re.DOTALL)
COMMIT_RANGE_RE = re.compile(
    r"Reviewing files that changed from the base of the PR and between "
    r"([0-9a-fA-F]{40,64}) and ([0-9a-fA-F]{40,64})"
)
SHA_RE = re.compile(r"^[0-9a-fA-F]{40,64}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
MANUAL_REVIEW_LINE_RE = re.compile(r"^[ \t]*@coderabbitai[ \t]+(?:full[ \t]+)?review(?:[ \t]|$)", re.IGNORECASE)
WAIT_UNIT_RE = re.compile(
    r"(?P<value>\d+)\s*(?P<unit>hours?|hrs?|h|minutes?|mins?|min|m|seconds?|secs?|sec|s)\b",
    re.IGNORECASE,
)
WAIT_CONNECTOR_RE = re.compile(r"^[\s,]*(?:and\s+)?$", re.IGNORECASE)
WAIT_KEYWORDS = (
    "next included review available in",
    "available in",
    "please wait",
    "try again in",
    "retry in",
    "resets in",
    "reset in",
    "wait",
)
WAIT_KEYWORD_RE = re.compile(
    r"\b(?:"
    + "|".join(r"\s+".join(re.escape(part) for part in keyword.split()) for keyword in sorted(WAIT_KEYWORDS, key=len, reverse=True))
    + r")\b",
    re.IGNORECASE,
)
LESS_THAN_MINUTE_RE = re.compile(r"(?:less\s+than\s+(?:a|1)\s+minute|< ?1\s*minute|under\s+(?:a|1)\s+minute)", re.IGNORECASE)
LINK_NEXT_RE = re.compile(r'<(?P<url>[^>]+)>\s*;\s*rel="?next"?\b')
DOCSIBLE_SUBJECT_PREFIXES = (
    "docs(ansible): regenerate role docs",
    "docs(terraform):",
    "docs(tofu):",
)
ACTIVE_WORKFLOW_RUN_STATUSES = ("in_progress", "queued", "waiting", "requested", "pending")
NON_SUCCESS_WORKFLOW_RUN_CONCLUSIONS = ("failure", "cancelled", "timed_out", "action_required", "stale")
WORKFLOW_RUN_QUERY_STATUSES = (*ACTIVE_WORKFLOW_RUN_STATUSES, *NON_SUCCESS_WORKFLOW_RUN_CONCLUSIONS)
WORKFLOW_NON_SUCCESS_CONCLUSIONS = (*NON_SUCCESS_WORKFLOW_RUN_CONCLUSIONS, "startup_failure", None)
FENCE_OPEN_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")


class CoderabbitRetryError(RuntimeError):
    """Base error for conservative retry-automation failures."""


class GitHubApiError(CoderabbitRetryError):
    """A GitHub API request failed without a usable response."""

    def __init__(self, message: str, *, status_code: int | None = None, rate_limited: bool = False) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.rate_limited = rate_limited


class InvalidResponseError(GitHubApiError):
    """A GitHub API response was malformed or had an unexpected shape."""


class PaginationTruncatedError(GitHubApiError):
    """Pagination did not terminate within the configured page bound."""


class AmbiguousSubmissionError(CoderabbitRetryError):
    """A review-comment POST may have succeeded despite an error."""


class MalformedRetryStateError(CoderabbitRetryError):
    """A trusted retry-state marker is malformed or unsupported."""


class ReviewMetadataError(CoderabbitRetryError):
    """CodeRabbit review metadata needed for a decision is malformed."""


@dataclass(frozen=True)
class RetryConfig:
    cooldown_minutes: int = 65
    max_attempts_per_head: int = 3
    settle_minutes: int = 10
    opt_out_label: str = "coderabbit:skip"
    require_label: str = ""


@dataclass(frozen=True)
class RetryMarker:
    attempt: int
    head_sha: str
    rate_limit_comment_id: int
    rate_limit_observed_at: datetime
    requested_at: datetime
    run_id: str


@dataclass
class PullRequestAssessment:
    pr_number: int
    head_sha: str | None
    decision: str
    reason: str
    attempts_for_head: int = 0
    rate_limit_observed_at: datetime | None = None
    reported_wait_seconds: int | None = None
    rate_limit_comment_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "pr_number": self.pr_number,
            "head_sha": self.head_sha,
            "decision": self.decision,
            "reason": self.reason,
            "attempts_for_head": self.attempts_for_head,
            "rate_limit_observed_at": (format_utc(self.rate_limit_observed_at) if self.rate_limit_observed_at is not None else None),
            "reported_wait_seconds": self.reported_wait_seconds,
            "rate_limit_comment_id": self.rate_limit_comment_id,
        }


@dataclass(frozen=True)
class RepositoryRetryState:
    cooldown_active: bool
    observed_retry_run_ids: frozenset[str]


@dataclass
class AssessmentReport:
    examined: int
    eligible_count: int
    live_enabled: bool
    would_post: bool
    decision_reason: str
    selected: PullRequestAssessment | None
    pull_requests: list[PullRequestAssessment]
    blocking_run_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "examined": self.examined,
            "eligible_count": self.eligible_count,
            "live_enabled": self.live_enabled,
            "would_post": self.would_post,
            "decision_reason": self.decision_reason,
            "blocking_run_id": self.blocking_run_id,
            "selected": self.selected.to_dict() if self.selected is not None else None,
            "pull_requests": [item.to_dict() for item in self.pull_requests],
        }


@dataclass(frozen=True)
class SubmitResult:
    status: str
    reason: str
    pr_number: int
    head_sha: str | None = None
    attempt: int | None = None
    comment_id: int | None = None
    blocking_run_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "submission_status": self.status,
            "reason": self.reason,
            "pr_number": self.pr_number,
            "head_sha": self.head_sha,
            "attempt": self.attempt,
            "comment_id": self.comment_id,
        }
        if self.blocking_run_id is not None:
            result["blocking_run_id"] = self.blocking_run_id
        return result


def parse_iso8601_utc(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def format_utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def is_authentic_bot(user: object, expected_login: str, expected_id: int) -> bool:
    if not isinstance(user, dict):
        return False
    if user.get("login") != expected_login:
        return False
    user_id = user.get("id")
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id != expected_id:
        return False
    user_type = user.get("type")
    return user_type is None or user_type == "Bot"


def _is_bot_user(user: object) -> bool:
    if not isinstance(user, dict):
        return False
    if user.get("type") == "Bot":
        return True
    login = user.get("login")
    return isinstance(login, str) and login.endswith("[bot]")


def _comment_body(comment: dict[str, Any]) -> str:
    body = comment.get("body")
    return body if isinstance(body, str) else ""


def _comment_observed_at(comment: dict[str, Any]) -> datetime | None:
    return parse_iso8601_utc(comment.get("updated_at") or comment.get("created_at"))


def _is_authentic_coderabbit(comment: dict[str, Any]) -> bool:
    return is_authentic_bot(comment.get("user"), CODERABBIT_BOT_LOGIN, CODERABBIT_BOT_ID)


def _is_authentic_actions(comment: dict[str, Any]) -> bool:
    return is_authentic_bot(comment.get("user"), GITHUB_ACTIONS_BOT_LOGIN, GITHUB_ACTIONS_BOT_ID)


def extract_rate_limit_text(body: str) -> tuple[bool, str | None]:
    if not isinstance(body, str):
        return False, None
    if SKIP_REVIEW_MARKER in body or SKIP_REVIEW_HEADING in body:
        return False, None
    start = body.find(RATE_LIMIT_START)
    if start != -1:
        end = body.find(RATE_LIMIT_END, start + len(RATE_LIMIT_START))
        if end == -1:
            return True, None
        return True, body[start + len(RATE_LIMIT_START) : end]
    if re.search(r"review limit reached|rate limit exceeded", body, re.IGNORECASE):
        return True, body
    return False, None


def _parse_duration_tokens(text: str) -> tuple[int, int] | None:
    offset = 0
    while offset < len(text) and text[offset].isspace():
        offset += 1
    if offset < len(text) and text[offset] == "-":
        return None
    if text[offset : offset + 4].lower() == "for ":
        offset += 4
        while offset < len(text) and text[offset].isspace():
            offset += 1
        if offset < len(text) and text[offset] == "-":
            return None
    match = WAIT_UNIT_RE.match(text, offset)
    if match is None:
        return None
    total = 0
    count = 0
    position = offset
    current: re.Match[str] | None = match
    end = offset
    while current is not None:
        if count > 0:
            gap = text[position : current.start()]
            if WAIT_CONNECTOR_RE.fullmatch(gap) is None:
                break
        value = int(current.group("value"))
        unit = current.group("unit").lower()
        if unit.startswith("h"):
            total += value * 3600
        elif unit.startswith("m"):
            total += value * 60
        else:
            total += value
        count += 1
        position = current.end()
        end = position
        current = WAIT_UNIT_RE.search(text, position)
    if count == 0:
        return None
    return total, end


def _tokens_to_seconds(text: str) -> int | None:
    parsed = _parse_duration_tokens(text)
    return parsed[0] if parsed is not None else None


def parse_wait_seconds(text: str | None) -> int | None:
    if not isinstance(text, str):
        return None
    cleaned = text.replace("**", "").replace("*", "").replace("`", "")
    if not cleaned.strip():
        return None
    if LESS_THAN_MINUTE_RE.search(cleaned):
        return 60
    for keyword_match in WAIT_KEYWORD_RE.finditer(cleaned):
        remainder = cleaned[keyword_match.end() :].lstrip(" :\t\r\n")
        seconds = _tokens_to_seconds(remainder)
        if seconds is not None:
            return seconds
    trimmed = cleaned.strip().strip(".,;:!?").strip()
    parsed = _parse_duration_tokens(trimmed)
    if parsed is not None:
        seconds, end = parsed
        if trimmed[end:].strip(".,;:!? \t\r\n") == "":
            return seconds
    return None


def body_has_manual_review_request(body: str) -> bool:
    if not isinstance(body, str):
        return False
    fence_char: str | None = None
    fence_len = 0
    for raw_line in body.splitlines():
        line = raw_line.rstrip("\r")
        if fence_char is not None:
            leading = line.lstrip(" \t")
            if leading.startswith(fence_char * fence_len):
                run_len = 0
                for character in leading:
                    if character != fence_char:
                        break
                    run_len += 1
                if run_len >= fence_len and leading[run_len:].strip(" \t") == "":
                    fence_char = None
                    fence_len = 0
            continue
        opening = FENCE_OPEN_RE.match(line)
        if opening is not None:
            marker = opening.group(1)
            info = opening.group(2)
            if marker[0] == "`" and "`" in info:
                continue
            fence_char = marker[0]
            fence_len = len(marker)
            continue
        if MANUAL_REVIEW_LINE_RE.match(line) is not None:
            return True
    return False


def _validate_retry_marker(data: object) -> RetryMarker:
    if not isinstance(data, dict):
        raise MalformedRetryStateError("retry state marker payload is not a JSON object")
    attempt = data.get("attempt")
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt <= 0:
        raise MalformedRetryStateError("retry state marker has an invalid attempt")
    head_sha = data.get("head_sha")
    if not isinstance(head_sha, str) or SHA_RE.fullmatch(head_sha) is None:
        raise MalformedRetryStateError("retry state marker has an invalid head_sha")
    comment_id = data.get("rate_limit_comment_id")
    if isinstance(comment_id, bool) or not isinstance(comment_id, int) or comment_id <= 0:
        raise MalformedRetryStateError("retry state marker has an invalid rate_limit_comment_id")
    observed_at = parse_iso8601_utc(data.get("rate_limit_observed_at"))
    requested_at = parse_iso8601_utc(data.get("requested_at"))
    if observed_at is None or requested_at is None:
        raise MalformedRetryStateError("retry state marker has a missing or malformed timestamp")
    run_id = data.get("run_id")
    if not isinstance(run_id, str) or not run_id.strip():
        raise MalformedRetryStateError("retry state marker has an invalid run_id")
    return RetryMarker(
        attempt=attempt,
        head_sha=head_sha.lower(),
        rate_limit_comment_id=comment_id,
        rate_limit_observed_at=observed_at,
        requested_at=requested_at,
        run_id=run_id,
    )


def parse_retry_markers(body: str) -> list[RetryMarker]:
    if RETRY_MARKER_PREFIX not in body:
        return []
    markers: list[RetryMarker] = []
    position = 0
    while True:
        start = body.find(RETRY_MARKER_PREFIX, position)
        if start == -1:
            break
        end = body.find("-->", start + len(RETRY_MARKER_PREFIX))
        if end == -1:
            raise MalformedRetryStateError("retry state marker is missing its closing delimiter")
        inner = body[start + len(RETRY_MARKER_PREFIX) : end].strip()
        match = re.fullmatch(r"v1\s+(\{.*\})", inner, re.DOTALL)
        if match is None:
            raise MalformedRetryStateError("retry state marker has an unsupported version or malformed body")
        try:
            data = json.loads(match.group(1))
        except (TypeError, ValueError) as error:
            raise MalformedRetryStateError("retry state marker JSON is malformed") from error
        markers.append(_validate_retry_marker(data))
        position = end + 3
    return markers


def parse_pr_retry_markers(comments: list[Any]) -> list[tuple[RetryMarker, datetime]]:
    entries: list[tuple[RetryMarker, datetime]] = []
    for comment in comments:
        if not isinstance(comment, dict):
            raise InvalidResponseError("GitHub API returned a non-object issue comment")
        if not _is_authentic_actions(comment):
            continue
        body = comment.get("body")
        if not isinstance(body, str) or RETRY_MARKER_PREFIX not in body:
            continue
        markers = parse_retry_markers(body)
        created_at = parse_iso8601_utc(comment.get("created_at"))
        if created_at is None:
            raise MalformedRetryStateError("retry state comment has a missing or malformed created_at")
        for marker in markers:
            entries.append((marker, created_at))
    return entries


def _within_cooldown(timestamp: datetime, now: datetime, delta: timedelta) -> bool:
    return now - timestamp < delta


def scan_repository_retry_state_details(comments: list[Any], *, now: datetime, config: RetryConfig) -> RepositoryRetryState:
    delta = timedelta(minutes=config.cooldown_minutes)
    cooldown_active = False
    observed_retry_run_ids: set[str] = set()
    for comment in comments:
        if not isinstance(comment, dict):
            raise InvalidResponseError("GitHub API returned a non-object issue comment")
        body = _comment_body(comment)
        if _is_authentic_actions(comment):
            if RETRY_MARKER_PREFIX in body:
                markers = parse_retry_markers(body)
                created_at = parse_iso8601_utc(comment.get("created_at"))
                if created_at is None:
                    raise MalformedRetryStateError("retry state comment has a missing or malformed created_at")
                for marker in markers:
                    observed_retry_run_ids.add(marker.run_id)
                    if _within_cooldown(created_at, now, delta) or _within_cooldown(marker.requested_at, now, delta):
                        cooldown_active = True
            continue
        if _is_bot_user(comment.get("user")):
            continue
        if not body_has_manual_review_request(body):
            continue
        timestamp = _comment_observed_at(comment)
        if timestamp is None:
            raise InvalidResponseError("manual review request comment has a missing or malformed timestamp")
        if _within_cooldown(timestamp, now, delta):
            cooldown_active = True
    return RepositoryRetryState(
        cooldown_active=cooldown_active,
        observed_retry_run_ids=frozenset(observed_retry_run_ids),
    )


def scan_repository_retry_state(comments: list[Any], *, now: datetime, config: RetryConfig) -> bool:
    return scan_repository_retry_state_details(comments, now=now, config=config).cooldown_active


def _fetch_workflow_run_jobs(client: Any, run_id: int) -> list[dict[str, Any]]:
    jobs = client.list_workflow_run_jobs(run_id)
    if not isinstance(jobs, list):
        raise InvalidResponseError("GitHub API returned a non-list workflow run jobs payload")
    for job in jobs:
        if not isinstance(job, dict):
            raise InvalidResponseError("GitHub API returned a non-object workflow run job")
    return jobs


def check_recent_submission_runs(
    client: Any,
    *,
    workflow_file: str,
    current_run_id: int | None,
    ack_failed_run_id: int,
    observed_retry_run_ids: set[str] | frozenset[str],
    branch: str = "main",
) -> tuple[str | None, int | None]:
    if isinstance(ack_failed_run_id, bool) or not isinstance(ack_failed_run_id, int) or ack_failed_run_id < 0:
        raise ValueError("ack_failed_run_id must be a non-negative integer")
    if current_run_id is not None and (isinstance(current_run_id, bool) or not isinstance(current_run_id, int) or current_run_id <= 0):
        raise ValueError("current_run_id must be a positive integer or None")
    runs_by_id: dict[int, dict[str, Any]] = {}
    for status in WORKFLOW_RUN_QUERY_STATUSES:
        runs = client.list_workflow_runs(workflow_file, branch=branch, status=status)
        if not isinstance(runs, list):
            raise InvalidResponseError("GitHub API returned a non-list workflow runs payload")
        for run in runs:
            if not isinstance(run, dict):
                raise InvalidResponseError("GitHub API returned a non-object workflow run")
            raw_run_id = run.get("id")
            if isinstance(raw_run_id, bool) or not isinstance(raw_run_id, int) or raw_run_id <= 0:
                raise InvalidResponseError("GitHub API returned a workflow run without a valid id")
            runs_by_id.setdefault(raw_run_id, run)
    for run_id in sorted(runs_by_id, reverse=True):
        if current_run_id is not None and run_id == current_run_id:
            continue
        run = runs_by_id[run_id]
        run_status = run.get("status")
        if not isinstance(run_status, str):
            raise InvalidResponseError("GitHub API returned a workflow run without a string status")
        if run_status != "completed" or run_status in ACTIVE_WORKFLOW_RUN_STATUSES:
            return "submission_run_in_progress", run_id
        if run_id <= ack_failed_run_id:
            continue
        conclusion = run.get("conclusion")
        if conclusion not in WORKFLOW_NON_SUCCESS_CONCLUSIONS:
            continue
        jobs = _fetch_workflow_run_jobs(client, run_id)
        request_jobs = [job for job in jobs if job.get("name") == "request_review"]
        assess_jobs = [job for job in jobs if job.get("name") == "assess"]
        request_job = request_jobs[-1] if request_jobs else None
        assess_job = assess_jobs[-1] if assess_jobs else None
        if jobs:
            if request_job is not None and request_job.get("status") == "completed" and request_job.get("conclusion") == "skipped":
                continue
            if (
                request_job is None
                and assess_job is not None
                and assess_job.get("conclusion")
                in {
                    "failure",
                    "cancelled",
                    "timed_out",
                }
            ):
                continue
        if request_job is not None and request_job.get("status") == "completed" and request_job.get("conclusion") == "success":
            continue
        if str(run_id) in observed_retry_run_ids:
            continue
        return "unresolved_submission_attempt", run_id
    return None, None


def _validate_labels(pr: dict[str, Any]) -> list[str] | None:
    labels = pr.get("labels")
    if not isinstance(labels, list):
        return None
    names: list[str] = []
    for label in labels:
        if not isinstance(label, dict) or not isinstance(label.get("name"), str):
            return None
        names.append(label["name"])
    return names


def _head_sha_from_pr(pr: dict[str, Any]) -> str | None:
    head = pr.get("head")
    if not isinstance(head, dict):
        return None
    sha = head.get("sha")
    if not isinstance(sha, str) or SHA_RE.fullmatch(sha) is None:
        return None
    return sha.lower()


def _commit_timestamp(entry: dict[str, Any]) -> datetime | None:
    commit_data = entry.get("commit")
    if not isinstance(commit_data, dict):
        return None
    for field in ("committer", "author"):
        identity = commit_data.get(field)
        if isinstance(identity, dict):
            timestamp = parse_iso8601_utc(identity.get("date"))
            if timestamp is not None:
                return timestamp
    return None


def _find_head_commit(commits: list[dict[str, Any]], head_sha: str) -> tuple[int | None, datetime | None]:
    for index, entry in enumerate(commits):
        sha = entry.get("sha")
        if isinstance(sha, str) and sha.lower() == head_sha:
            return index, _commit_timestamp(entry)
    return None, None


def is_docsible_commit(entry: dict[str, Any]) -> bool:
    top_level_author = entry.get("author")
    if top_level_author is not None and not is_authentic_bot(
        top_level_author,
        GITHUB_ACTIONS_BOT_LOGIN,
        GITHUB_ACTIONS_BOT_ID,
    ):
        return False
    commit_data = entry.get("commit")
    if not isinstance(commit_data, dict):
        return False
    author = commit_data.get("author")
    if not isinstance(author, dict):
        return False
    is_actions_author = (
        author.get("name") == "github-actions[bot]" or author.get("email") == "41898282+github-actions[bot]@users.noreply.github.com"
    )
    if not is_actions_author:
        return False
    message = commit_data.get("message")
    if not isinstance(message, str) or not message:
        return False
    subject = message.splitlines()[0].strip()
    return subject.startswith(DOCSIBLE_SUBJECT_PREFIXES)


def _is_completed_review_body(body: str) -> bool:
    return any(marker in body for marker in REVIEW_COMPLETION_MARKERS)


def extract_risk_coverage_markers(comments: list[Any]) -> list[tuple[str, str]]:
    markers: list[tuple[str, str]] = []
    for comment in comments:
        if not isinstance(comment, dict):
            raise InvalidResponseError("GitHub API returned a non-object issue comment")
        if not _is_authentic_coderabbit(comment):
            continue
        body = _comment_body(comment)
        for match in RISK_COVERAGE_RE.finditer(body):
            try:
                data = json.loads(match.group("json"))
            except (TypeError, ValueError) as error:
                raise ReviewMetadataError("risk coverage marker JSON is malformed") from error
            if not isinstance(data, dict):
                raise ReviewMetadataError("risk coverage marker is not a JSON object")
            covered = data.get("coveredCommitId")
            kind = data.get("kind")
            if not isinstance(covered, str) or SHA_RE.fullmatch(covered) is None or not isinstance(kind, str):
                raise ReviewMetadataError("risk coverage marker is missing valid coveredCommitId or kind")
            markers.append((covered.lower(), kind))
    return markers


def _has_active_coderabbit_check_run(check_runs: list[Any]) -> bool:
    for check_run in check_runs:
        if not isinstance(check_run, dict):
            raise InvalidResponseError("GitHub API returned a non-object check run")
        name = check_run.get("name")
        app = check_run.get("app")
        app_slug = app.get("slug") if isinstance(app, dict) else None
        is_coderabbit = (isinstance(name, str) and name.lower() == "coderabbit") or (
            isinstance(app_slug, str) and app_slug.lower() == "coderabbitai"
        )
        if is_coderabbit and check_run.get("status") != "completed":
            return True
    return False


def _manual_request_timestamps(comments: list[dict[str, Any]]) -> list[datetime]:
    timestamps: list[datetime] = []
    for comment in comments:
        if _is_bot_user(comment.get("user")):
            continue
        if not body_has_manual_review_request(_comment_body(comment)):
            continue
        timestamp = _comment_observed_at(comment)
        if timestamp is None:
            raise ReviewMetadataError("manual review request comment has a missing or malformed timestamp")
        timestamps.append(timestamp)
    return timestamps


def _skip_review_entries(comments: list[dict[str, Any]]) -> list[tuple[datetime, int]]:
    entries: list[tuple[datetime, int]] = []
    for comment in comments:
        if not _is_authentic_coderabbit(comment):
            continue
        body = _comment_body(comment)
        if SKIP_REVIEW_MARKER not in body and SKIP_REVIEW_HEADING not in body:
            continue
        timestamp = _comment_observed_at(comment)
        comment_id = comment.get("id")
        if timestamp is None or isinstance(comment_id, bool) or not isinstance(comment_id, int) or comment_id <= 0:
            raise ReviewMetadataError("skip-review notice has a missing or malformed timestamp or id")
        entries.append((timestamp, comment_id))
    return entries


def _skipped(
    pr_number: int,
    head_sha: str | None,
    reason: str,
    *,
    attempts: int = 0,
    observed: datetime | None = None,
    wait_seconds: int | None = None,
    comment_id: int | None = None,
) -> PullRequestAssessment:
    return PullRequestAssessment(
        pr_number=pr_number,
        head_sha=head_sha,
        decision="skipped",
        reason=reason,
        attempts_for_head=attempts,
        rate_limit_observed_at=observed,
        reported_wait_seconds=wait_seconds,
        rate_limit_comment_id=comment_id,
    )


def evaluate_pr(
    pr: dict[str, Any],
    *,
    client: Any,
    now: datetime,
    config: RetryConfig,
    global_cooldown_active: bool,
) -> PullRequestAssessment:
    if not isinstance(pr, dict):
        raise InvalidResponseError("GitHub API returned a non-object pull request")
    raw_number = pr.get("number")
    if isinstance(raw_number, bool) or not isinstance(raw_number, int) or raw_number <= 0:
        return _skipped(0, None, "unknown_review_state")
    pr_number = raw_number
    head_sha = _head_sha_from_pr(pr)
    state = pr.get("state")
    merged = pr.get("merged")
    merged_at = pr.get("merged_at")
    if not isinstance(state, str) or (merged is not None and not isinstance(merged, bool)):
        return _skipped(pr_number, head_sha, "unknown_review_state")
    if state != "open" or merged is True or merged_at is not None:
        return _skipped(pr_number, head_sha, "pr_not_open")
    draft = pr.get("draft")
    if not isinstance(draft, bool):
        return _skipped(pr_number, head_sha, "unknown_review_state")
    if draft:
        return _skipped(pr_number, head_sha, "pr_draft")
    labels = _validate_labels(pr)
    if labels is None or head_sha is None:
        return _skipped(pr_number, head_sha, "unknown_review_state")
    if config.opt_out_label and config.opt_out_label in labels:
        return _skipped(pr_number, head_sha, "opted_out_label")
    if config.require_label and config.require_label not in labels:
        return _skipped(pr_number, head_sha, "missing_required_label")

    commits = client.list_pull_commits(pr_number)
    if not isinstance(commits, list):
        raise InvalidResponseError("GitHub API returned a non-list pull request commits payload")
    for entry in commits:
        if not isinstance(entry, dict):
            raise InvalidResponseError("GitHub API returned a non-object pull request commit")
    head_index, head_commit_time = _find_head_commit(commits, head_sha)
    if head_index is None or head_commit_time is None:
        return _skipped(pr_number, head_sha, "unknown_review_state")
    pr_updated_at_raw = pr.get("updated_at")
    if pr_updated_at_raw is not None:
        pr_updated_at = parse_iso8601_utc(pr_updated_at_raw)
        if pr_updated_at is None:
            return _skipped(pr_number, head_sha, "unknown_review_state")
        if now - pr_updated_at < timedelta(minutes=config.settle_minutes):
            return _skipped(pr_number, head_sha, "pr_recently_updated")
    if now - head_commit_time < timedelta(minutes=config.settle_minutes):
        return _skipped(pr_number, head_sha, "pr_recently_updated")

    check_runs = client.list_commit_check_runs(head_sha)
    if not isinstance(check_runs, list):
        raise InvalidResponseError("GitHub API returned a non-list check runs payload")
    if _has_active_coderabbit_check_run(check_runs):
        return _skipped(pr_number, head_sha, "coderabbit_review_in_progress")

    comments = client.list_pull_issue_comments(pr_number)
    if not isinstance(comments, list):
        raise InvalidResponseError("GitHub API returned a non-list issue comments payload")
    for comment in comments:
        if not isinstance(comment, dict):
            raise InvalidResponseError("GitHub API returned a non-object issue comment")
    reviews = client.list_pull_reviews(pr_number)
    if not isinstance(reviews, list):
        raise InvalidResponseError("GitHub API returned a non-list pull request reviews payload")
    for review in reviews:
        if not isinstance(review, dict):
            raise InvalidResponseError("GitHub API returned a non-object pull request review")

    try:
        retry_entries = parse_pr_retry_markers(comments)
    except MalformedRetryStateError:
        return _skipped(pr_number, head_sha, "malformed_retry_state")
    coderabbit_comments = [comment for comment in comments if _is_authentic_coderabbit(comment)]

    for comment in coderabbit_comments:
        body = _comment_body(comment)
        if SKIP_REVIEW_MARKER in body or SKIP_REVIEW_HEADING in body:
            continue
        is_rate_limited, _ = extract_rate_limit_text(body)
        if is_rate_limited:
            continue
        if any(marker in body for marker in WALKTHROUGH_IN_PROGRESS_MARKERS):
            return _skipped(pr_number, head_sha, "coderabbit_review_in_progress")

    reviewed_commits: set[str] = set()
    for review in reviews:
        if not is_authentic_bot(review.get("user"), CODERABBIT_BOT_LOGIN, CODERABBIT_BOT_ID):
            continue
        commit_id = review.get("commit_id")
        body = review.get("body")
        if not isinstance(commit_id, str) or SHA_RE.fullmatch(commit_id) is None:
            continue
        if isinstance(body, str) and _is_completed_review_body(body):
            reviewed_commits.add(commit_id.lower())
    try:
        coverage_markers = extract_risk_coverage_markers(comments)
    except ReviewMetadataError:
        return _skipped(pr_number, head_sha, "unknown_review_state")
    for covered_commit_id, kind in coverage_markers:
        if kind == "reviewed":
            reviewed_commits.add(covered_commit_id)
    if head_sha in reviewed_commits:
        return _skipped(pr_number, head_sha, "already_reviewed_current_head")

    for index, entry in enumerate(commits[: head_index + 1]):
        sha = entry.get("sha")
        if not isinstance(sha, str) or SHA_RE.fullmatch(sha) is None or sha.lower() not in reviewed_commits:
            continue
        if all(is_docsible_commit(later) for later in commits[index + 1 : head_index + 1]):
            return _skipped(pr_number, head_sha, "docsible_only_since_last_review")

    rate_limit_entries: list[tuple[datetime, int, dict[str, Any], str | None]] = []
    for comment in coderabbit_comments:
        body = _comment_body(comment)
        if SKIP_REVIEW_MARKER in body or SKIP_REVIEW_HEADING in body:
            continue
        is_rate_limited, block = extract_rate_limit_text(body)
        if not is_rate_limited:
            continue
        observed_at = _comment_observed_at(comment)
        comment_id = comment.get("id")
        if observed_at is None or isinstance(comment_id, bool) or not isinstance(comment_id, int) or comment_id <= 0:
            return _skipped(pr_number, head_sha, "unknown_review_state")
        rate_limit_entries.append((observed_at, comment_id, comment, block))
    if not rate_limit_entries:
        return _skipped(pr_number, head_sha, "not_rate_limited")
    observed, rate_limit_comment_id, _rate_limit_comment, rate_limit_block = max(rate_limit_entries, key=lambda item: (item[0], item[1]))
    try:
        skip_entries = _skip_review_entries(comments)
    except ReviewMetadataError:
        return _skipped(pr_number, head_sha, "unknown_review_state")
    if skip_entries:
        skip_observed, skip_comment_id = max(skip_entries, key=lambda item: (item[0], item[1]))
        if (skip_observed, skip_comment_id) >= (observed, rate_limit_comment_id):
            return _skipped(
                pr_number,
                head_sha,
                "review_skipped_by_coderabbit",
                observed=observed,
                comment_id=rate_limit_comment_id,
            )
    wait_seconds = parse_wait_seconds(rate_limit_block)
    if wait_seconds is None:
        return _skipped(
            pr_number,
            head_sha,
            "rate_limit_wait_unparseable",
            observed=observed,
            comment_id=rate_limit_comment_id,
        )
    range_matches = COMMIT_RANGE_RE.findall(rate_limit_block or "")
    if not range_matches:
        return _skipped(
            pr_number,
            head_sha,
            "rate_limit_head_unverified",
            observed=observed,
            wait_seconds=wait_seconds,
            comment_id=rate_limit_comment_id,
        )
    if any(target.lower() != head_sha for _, target in range_matches):
        return _skipped(
            pr_number,
            head_sha,
            "rate_limit_head_mismatch",
            observed=observed,
            wait_seconds=wait_seconds,
            comment_id=rate_limit_comment_id,
        )

    attempts_for_head = 0
    automated_outstanding = False
    for marker, comment_created_at in retry_entries:
        if marker.head_sha != head_sha:
            continue
        attempts_for_head += 1
        if marker.requested_at >= observed or comment_created_at >= observed:
            automated_outstanding = True
    if automated_outstanding:
        return _skipped(
            pr_number,
            head_sha,
            "automated_request_outstanding",
            attempts=attempts_for_head,
            observed=observed,
            wait_seconds=wait_seconds,
            comment_id=rate_limit_comment_id,
        )

    try:
        manual_timestamps = _manual_request_timestamps(comments)
    except ReviewMetadataError:
        return _skipped(
            pr_number,
            head_sha,
            "unknown_review_state",
            attempts=attempts_for_head,
            observed=observed,
            wait_seconds=wait_seconds,
            comment_id=rate_limit_comment_id,
        )
    for timestamp in manual_timestamps:
        if timestamp >= observed:
            return _skipped(
                pr_number,
                head_sha,
                "manual_request_outstanding",
                attempts=attempts_for_head,
                observed=observed,
                wait_seconds=wait_seconds,
                comment_id=rate_limit_comment_id,
            )

    if attempts_for_head >= config.max_attempts_per_head:
        return _skipped(
            pr_number,
            head_sha,
            "retry_budget_exhausted",
            attempts=attempts_for_head,
            observed=observed,
            wait_seconds=wait_seconds,
            comment_id=rate_limit_comment_id,
        )
    effective_wait_seconds = max(config.cooldown_minutes * 60, wait_seconds)
    if now - observed < timedelta(seconds=effective_wait_seconds):
        return _skipped(
            pr_number,
            head_sha,
            "pr_cooldown_active",
            attempts=attempts_for_head,
            observed=observed,
            wait_seconds=wait_seconds,
            comment_id=rate_limit_comment_id,
        )
    if global_cooldown_active:
        return _skipped(
            pr_number,
            head_sha,
            "global_cooldown_active",
            attempts=attempts_for_head,
            observed=observed,
            wait_seconds=wait_seconds,
            comment_id=rate_limit_comment_id,
        )
    return PullRequestAssessment(
        pr_number=pr_number,
        head_sha=head_sha,
        decision="eligible",
        reason="eligible",
        attempts_for_head=attempts_for_head,
        rate_limit_observed_at=observed,
        reported_wait_seconds=wait_seconds,
        rate_limit_comment_id=rate_limit_comment_id,
    )


def validate_repo(repo: str) -> str:
    if not isinstance(repo, str) or REPO_RE.fullmatch(repo) is None:
        raise ValueError("invalid repository; expected owner/name")
    return repo


def assess_repository(
    client: Any,
    *,
    repo: str,
    config: RetryConfig,
    now: datetime,
    pr_number: int | None = None,
    live_enabled: bool = False,
    workflow_file: str = "",
    current_run_id: int | None = None,
    ack_failed_run_id: int = 0,
) -> AssessmentReport:
    validate_repo(repo)
    since = now - timedelta(minutes=max(config.cooldown_minutes * 2, 180))
    repo_comments = client.list_repo_issue_comments(since=since)
    if not isinstance(repo_comments, list):
        raise InvalidResponseError("GitHub API returned a non-list repository issue comments payload")
    retry_state = scan_repository_retry_state_details(repo_comments, now=now, config=config)
    global_cooldown_active = retry_state.cooldown_active
    if workflow_file:
        inhibit_reason, blocking_run_id = check_recent_submission_runs(
            client,
            workflow_file=workflow_file,
            current_run_id=current_run_id,
            ack_failed_run_id=ack_failed_run_id,
            observed_retry_run_ids=retry_state.observed_retry_run_ids,
            branch="main",
        )
        if inhibit_reason is not None:
            return AssessmentReport(
                examined=0,
                eligible_count=0,
                live_enabled=live_enabled,
                would_post=False,
                decision_reason=inhibit_reason,
                selected=None,
                pull_requests=[],
                blocking_run_id=blocking_run_id,
            )
    if pr_number is not None:
        pr = client.get_pull(pr_number)
        if not isinstance(pr, dict):
            raise InvalidResponseError("GitHub API returned a non-object pull request")
        pull_requests = [pr]
    else:
        fetched = client.list_open_pull_requests()
        if not isinstance(fetched, list):
            raise InvalidResponseError("GitHub API returned a non-list pull requests payload")
        pull_requests = []
        for item in fetched:
            if not isinstance(item, dict):
                raise InvalidResponseError("GitHub API returned a non-object pull request")
            pull_requests.append(item)
    results = [
        evaluate_pr(
            pr,
            client=client,
            now=now,
            config=config,
            global_cooldown_active=global_cooldown_active,
        )
        for pr in pull_requests
    ]
    results.sort(key=lambda item: (item.pr_number, item.head_sha or ""))
    eligible = [item for item in results if item.decision == "eligible"]
    eligible.sort(
        key=lambda item: (
            item.attempts_for_head,
            item.rate_limit_observed_at or datetime.max.replace(tzinfo=UTC),
            item.pr_number,
        )
    )
    selected: PullRequestAssessment | None = None
    if eligible:
        selected = eligible[0]
        selected.decision = "selected"
        selected.reason = "selected_for_retry"
        for deferred in eligible[1:]:
            deferred.decision = "deferred"
            deferred.reason = "deferred_single_request_limit"
    eligible_count = len(eligible)
    would_post = selected is not None and live_enabled
    if selected is not None:
        decision_reason = "selected_for_retry"
    elif len(results) == 1:
        decision_reason = results[0].reason
    elif not results:
        decision_reason = "no_open_pull_requests"
    else:
        decision_reason = "no_eligible_pull_requests"
    return AssessmentReport(
        examined=len(results),
        eligible_count=eligible_count,
        live_enabled=live_enabled,
        would_post=would_post,
        decision_reason=decision_reason,
        selected=selected,
        pull_requests=results,
    )


def build_retry_comment_body(
    *,
    attempt: int,
    head_sha: str,
    rate_limit_comment_id: int,
    rate_limit_observed_at: datetime,
    requested_at: datetime,
    run_id: str,
) -> str:
    payload = {
        "attempt": attempt,
        "head_sha": head_sha,
        "rate_limit_comment_id": rate_limit_comment_id,
        "rate_limit_observed_at": format_utc(rate_limit_observed_at),
        "requested_at": format_utc(requested_at),
        "run_id": run_id,
    }
    marker = json.dumps(payload, separators=(",", ":"), ensure_ascii=True)
    return f"@coderabbitai review\n\n{RETRY_MARKER_PREFIX}v1 {marker} -->"


def _pre_post_revalidate(
    client: Any,
    *,
    pr_number: int,
    expected_head_sha: str,
    config: RetryConfig,
    now: datetime,
    observed: datetime,
    rate_limit_comment_id: int,
    workflow_file: str,
    current_run_id: int | None,
    ack_failed_run_id: int,
) -> tuple[str | None, int | None]:
    since = now - timedelta(minutes=max(config.cooldown_minutes * 2, 180))
    latest_repo_comments = client.list_repo_issue_comments(since=since)
    if not isinstance(latest_repo_comments, list):
        raise InvalidResponseError("GitHub API returned a non-list repository issue comments payload")
    retry_state = scan_repository_retry_state_details(latest_repo_comments, now=now, config=config)
    if retry_state.cooldown_active:
        return "global_cooldown_active", None
    if workflow_file:
        inhibit_reason, blocking_run_id = check_recent_submission_runs(
            client,
            workflow_file=workflow_file,
            current_run_id=current_run_id,
            ack_failed_run_id=ack_failed_run_id,
            observed_retry_run_ids=retry_state.observed_retry_run_ids,
            branch="main",
        )
        if inhibit_reason is not None:
            return inhibit_reason, blocking_run_id

    latest_comments = client.list_pull_issue_comments(pr_number)
    if not isinstance(latest_comments, list):
        raise InvalidResponseError("GitHub API returned a non-list issue comments payload")
    for comment in latest_comments:
        if not isinstance(comment, dict):
            raise InvalidResponseError("GitHub API returned a non-object issue comment")
    try:
        retry_entries = parse_pr_retry_markers(latest_comments)
    except MalformedRetryStateError:
        return "malformed_retry_state", None
    attempts_for_head = 0
    automated_outstanding = False
    for marker, comment_created_at in retry_entries:
        if marker.head_sha != expected_head_sha:
            continue
        attempts_for_head += 1
        if marker.requested_at >= observed or comment_created_at >= observed:
            automated_outstanding = True
    if automated_outstanding:
        return "automated_request_outstanding", None
    if attempts_for_head >= config.max_attempts_per_head:
        return "retry_budget_exhausted", None
    try:
        manual_timestamps = _manual_request_timestamps(latest_comments)
    except ReviewMetadataError:
        return "unknown_review_state", None
    if any(timestamp >= observed for timestamp in manual_timestamps):
        return "manual_request_outstanding", None
    try:
        skip_entries = _skip_review_entries(latest_comments)
    except ReviewMetadataError:
        return "unknown_review_state", None
    if skip_entries:
        skip_observed, skip_comment_id = max(skip_entries, key=lambda item: (item[0], item[1]))
        if (skip_observed, skip_comment_id) >= (observed, rate_limit_comment_id):
            return "review_skipped_by_coderabbit", None
    coderabbit_comments = [comment for comment in latest_comments if _is_authentic_coderabbit(comment)]
    for comment in coderabbit_comments:
        body = _comment_body(comment)
        if SKIP_REVIEW_MARKER in body or SKIP_REVIEW_HEADING in body:
            continue
        is_rate_limited, _ = extract_rate_limit_text(body)
        if is_rate_limited:
            continue
        if any(marker in body for marker in WALKTHROUGH_IN_PROGRESS_MARKERS):
            return "coderabbit_review_in_progress", None

    latest_check_runs = client.list_commit_check_runs(expected_head_sha)
    if not isinstance(latest_check_runs, list):
        raise InvalidResponseError("GitHub API returned a non-list check runs payload")
    if _has_active_coderabbit_check_run(latest_check_runs):
        return "coderabbit_review_in_progress", None

    latest_pr = client.get_pull(pr_number)
    if not isinstance(latest_pr, dict):
        raise InvalidResponseError("GitHub API returned a non-object pull request")
    state = latest_pr.get("state")
    merged = latest_pr.get("merged")
    merged_at = latest_pr.get("merged_at")
    if not isinstance(state, str) or (merged is not None and not isinstance(merged, bool)):
        return "unknown_review_state", None
    if state != "open" or merged is True or merged_at is not None:
        return "pr_not_open", None
    draft = latest_pr.get("draft")
    if not isinstance(draft, bool):
        return "unknown_review_state", None
    if draft:
        return "pr_draft", None
    if _head_sha_from_pr(latest_pr) != expected_head_sha:
        return "head_sha_changed", None
    labels = _validate_labels(latest_pr)
    if labels is None:
        return "unknown_review_state", None
    if config.opt_out_label and config.opt_out_label in labels:
        return "opted_out_label", None
    if config.require_label and config.require_label not in labels:
        return "missing_required_label", None
    updated_at_raw = latest_pr.get("updated_at")
    if updated_at_raw is not None:
        updated_at = parse_iso8601_utc(updated_at_raw)
        if updated_at is None:
            return "unknown_review_state", None
        if now - updated_at < timedelta(minutes=config.settle_minutes):
            return "pr_recently_updated", None
    return None, None


def submit_retry(
    client: Any,
    *,
    pr_number: int,
    expected_head_sha: str,
    config: RetryConfig,
    now: datetime,
    run_id: str,
    workflow_file: str = "",
    current_run_id: int | None = None,
    ack_failed_run_id: int = 0,
) -> SubmitResult:
    if isinstance(pr_number, bool) or not isinstance(pr_number, int) or pr_number <= 0:
        raise ValueError("pr_number must be a positive integer")
    if SHA_RE.fullmatch(expected_head_sha) is None:
        raise ValueError("expected_head_sha must be 40-64 hex characters")
    expected_head_sha = expected_head_sha.lower()
    pr = client.get_pull(pr_number)
    if not isinstance(pr, dict):
        raise InvalidResponseError("GitHub API returned a non-object pull request")
    actual_head_sha = _head_sha_from_pr(pr)
    if actual_head_sha != expected_head_sha:
        return SubmitResult("skipped", "head_sha_changed", pr_number, actual_head_sha)
    since = now - timedelta(minutes=max(config.cooldown_minutes * 2, 180))
    repo_comments = client.list_repo_issue_comments(since=since)
    if not isinstance(repo_comments, list):
        raise InvalidResponseError("GitHub API returned a non-list repository issue comments payload")
    retry_state = scan_repository_retry_state_details(repo_comments, now=now, config=config)
    if workflow_file:
        inhibit_reason, blocking_run_id = check_recent_submission_runs(
            client,
            workflow_file=workflow_file,
            current_run_id=current_run_id,
            ack_failed_run_id=ack_failed_run_id,
            observed_retry_run_ids=retry_state.observed_retry_run_ids,
            branch="main",
        )
        if inhibit_reason is not None:
            return SubmitResult(
                "skipped",
                inhibit_reason,
                pr_number,
                actual_head_sha,
                blocking_run_id=blocking_run_id,
            )
    assessment = evaluate_pr(
        pr,
        client=client,
        now=now,
        config=config,
        global_cooldown_active=retry_state.cooldown_active,
    )
    if assessment.decision != "eligible":
        return SubmitResult("skipped", assessment.reason, pr_number, assessment.head_sha)
    if assessment.head_sha != expected_head_sha:
        return SubmitResult("skipped", "head_sha_changed", pr_number, assessment.head_sha)
    if assessment.rate_limit_comment_id is None or assessment.rate_limit_observed_at is None:
        raise CoderabbitRetryError("eligible assessment is missing rate-limit state")
    attempt = assessment.attempts_for_head + 1
    body = build_retry_comment_body(
        attempt=attempt,
        head_sha=expected_head_sha,
        rate_limit_comment_id=assessment.rate_limit_comment_id,
        rate_limit_observed_at=assessment.rate_limit_observed_at,
        requested_at=now,
        run_id=run_id,
    )
    pre_post_reason, blocking_run_id = _pre_post_revalidate(
        client,
        pr_number=pr_number,
        expected_head_sha=expected_head_sha,
        config=config,
        now=now,
        observed=assessment.rate_limit_observed_at,
        rate_limit_comment_id=assessment.rate_limit_comment_id,
        workflow_file=workflow_file,
        current_run_id=current_run_id,
        ack_failed_run_id=ack_failed_run_id,
    )
    if pre_post_reason is not None:
        return SubmitResult(
            "skipped",
            pre_post_reason,
            pr_number,
            expected_head_sha,
            blocking_run_id=blocking_run_id,
        )
    comment = client.post_issue_comment(pr_number, body)
    if not isinstance(comment, dict):
        raise AmbiguousSubmissionError("GitHub API POST returned an unexpected comment payload; outcome is ambiguous")
    raw_comment_id = comment.get("id")
    comment_id = raw_comment_id if isinstance(raw_comment_id, int) and not isinstance(raw_comment_id, bool) else None
    return SubmitResult(
        status="posted",
        reason="posted",
        pr_number=pr_number,
        head_sha=expected_head_sha,
        attempt=attempt,
        comment_id=comment_id,
    )


def _header_value(headers: Any, name: str) -> str | None:
    if headers is None:
        return None
    getter = getattr(headers, "get", None)
    if callable(getter):
        value = getter(name)
        if value is not None:
            return value if isinstance(value, str) else str(value)
    items = getattr(headers, "items", None)
    if callable(items):
        lower_name = name.lower()
        for key, value in items():
            if isinstance(key, str) and key.lower() == lower_name:
                return value if isinstance(value, str) else str(value)
    return None


def _parse_next_link(link_header: str | None) -> str | None:
    if not isinstance(link_header, str):
        return None
    for match in LINK_NEXT_RE.finditer(link_header):
        return match.group("url")
    return None


def _url_origin(url: str) -> tuple[str, str, int | None] | None:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    hostname = parts.hostname.lower() if isinstance(parts.hostname, str) else None
    if not scheme or not hostname or parts.username is not None or parts.password is not None:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    return scheme, hostname, port


class GitHubClient:
    def __init__(
        self,
        token: str,
        repo: str,
        *,
        timeout: float = 20.0,
        max_pages: int = 20,
        api_base: str = "https://api.github.com",
        opener: Callable[..., Any] | None = None,
    ) -> None:
        self.repo = validate_repo(repo)
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
            raise ValueError("timeout must be positive")
        if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages <= 0:
            raise ValueError("max_pages must be a positive integer")
        self._token = token
        self.timeout = float(timeout)
        self.max_pages = max_pages
        self.api_base = api_base.rstrip("/")
        self._open = opener or urllib.request.urlopen

    def __repr__(self) -> str:
        return f"GitHubClient(repo={self.repo!r}, max_pages={self.max_pages!r})"

    def _request_json(
        self,
        method: str,
        url: str,
        *,
        data: dict[str, Any] | None = None,
        ambiguous_on_failure: bool = False,
    ) -> tuple[Any, Any]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "homelab-coderabbit-retry",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        body_bytes: bytes | None = None
        if data is not None:
            headers["Content-Type"] = "application/json"
            body_bytes = json.dumps(data).encode("utf-8")
        request = urllib.request.Request(url, data=body_bytes, headers=headers, method=method)
        try:
            response = self._open(request, timeout=self.timeout)
        except urllib.error.HTTPError as error:
            code = error.code if isinstance(error.code, int) else None
            if ambiguous_on_failure and code is not None and code >= 500:
                raise AmbiguousSubmissionError(f"GitHub API {method} failed with HTTP {code}; submission outcome is ambiguous") from None
            rate_limited = code in (403, 429)
            message = f"GitHub API {method} failed with HTTP {code}"
            if rate_limited:
                message += " (rate limit or forbidden)"
            raise GitHubApiError(message, status_code=code, rate_limited=rate_limited) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            if ambiguous_on_failure:
                raise AmbiguousSubmissionError(
                    f"GitHub API {method} failed with a network or timeout error; submission outcome is ambiguous"
                ) from None
            raise GitHubApiError(f"GitHub API {method} failed with a network or timeout error") from None
        try:
            try:
                raw = response.read()
            except (TimeoutError, OSError, urllib.error.URLError):
                if ambiguous_on_failure:
                    raise AmbiguousSubmissionError(
                        f"GitHub API {method} response failed while reading; submission outcome is ambiguous"
                    ) from None
                raise GitHubApiError(f"GitHub API {method} response failed while reading") from None
            status = getattr(response, "status", 200)
            if not isinstance(status, int):
                status = 200
            if status >= 500:
                if ambiguous_on_failure:
                    raise AmbiguousSubmissionError(f"GitHub API {method} failed with HTTP {status}; submission outcome is ambiguous")
                raise GitHubApiError(f"GitHub API {method} failed with HTTP {status}", status_code=status)
            if status >= 400:
                rate_limited = status in (403, 429)
                message = f"GitHub API {method} failed with HTTP {status}"
                if rate_limited:
                    message += " (rate limit or forbidden)"
                raise GitHubApiError(message, status_code=status, rate_limited=rate_limited)
            response_headers = getattr(response, "headers", None)
            try:
                text = raw.decode("utf-8")
            except (AttributeError, UnicodeDecodeError):
                if ambiguous_on_failure:
                    raise AmbiguousSubmissionError(
                        f"GitHub API {method} returned an undecodable response; submission outcome is ambiguous"
                    ) from None
                raise InvalidResponseError(f"GitHub API {method} returned an undecodable response") from None
            try:
                payload = json.loads(text)
            except (TypeError, ValueError):
                if ambiguous_on_failure:
                    raise AmbiguousSubmissionError(f"GitHub API {method} returned invalid JSON; submission outcome is ambiguous") from None
                raise InvalidResponseError(f"GitHub API {method} returned invalid JSON") from None
            return payload, response_headers
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()

    def _request_paginated(self, path: str, *, item_key: str | None = None) -> list[Any]:
        url = f"{self.api_base}{path}"
        items: list[Any] = []
        pages = 0
        while True:
            if pages >= self.max_pages:
                raise PaginationTruncatedError(f"GitHub API pagination exceeded {self.max_pages} pages")
            payload, headers = self._request_json("GET", url)
            pages += 1
            if item_key is None:
                if not isinstance(payload, list):
                    raise InvalidResponseError("GitHub API returned a non-list paginated payload")
                items.extend(payload)
            else:
                if not isinstance(payload, dict):
                    raise InvalidResponseError("GitHub API returned a non-object paginated payload")
                page_items = payload.get(item_key)
                if not isinstance(page_items, list):
                    raise InvalidResponseError(f"GitHub API payload is missing the {item_key} list")
                items.extend(page_items)
            next_url = _parse_next_link(_header_value(headers, "Link"))
            if next_url is None:
                return items
            if pages >= self.max_pages:
                raise PaginationTruncatedError(f"GitHub API pagination exceeded {self.max_pages} pages")
            resolved_next_url = urllib.parse.urljoin(url, next_url)
            api_origin = _url_origin(self.api_base)
            next_origin = _url_origin(resolved_next_url)
            if api_origin is None or next_origin is None or next_origin != api_origin:
                raise InvalidResponseError("GitHub API pagination link did not match the configured API origin")
            url = resolved_next_url

    def _request_single(self, path: str) -> dict[str, Any]:
        payload, _ = self._request_json("GET", f"{self.api_base}{path}")
        if not isinstance(payload, dict):
            raise InvalidResponseError("GitHub API returned a non-object response")
        return payload

    def get_pull(self, pr_number: int) -> dict[str, Any]:
        return self._request_single(f"/repos/{self.repo}/pulls/{pr_number}")

    def list_open_pull_requests(self) -> list[Any]:
        return self._request_paginated(f"/repos/{self.repo}/pulls?state=open&per_page=100")

    def list_pull_commits(self, pr_number: int) -> list[Any]:
        return self._request_paginated(f"/repos/{self.repo}/pulls/{pr_number}/commits?per_page=100")

    def list_pull_reviews(self, pr_number: int) -> list[Any]:
        return self._request_paginated(f"/repos/{self.repo}/pulls/{pr_number}/reviews?per_page=100")

    def list_pull_issue_comments(self, pr_number: int) -> list[Any]:
        return self._request_paginated(f"/repos/{self.repo}/issues/{pr_number}/comments?per_page=100")

    def list_commit_check_runs(self, head_sha: str) -> list[Any]:
        return self._request_paginated(
            f"/repos/{self.repo}/commits/{head_sha}/check-runs?per_page=100",
            item_key="check_runs",
        )

    def list_repo_issue_comments(self, since: datetime) -> list[Any]:
        since_text = urllib.parse.quote(format_utc(since), safe=":-Z")
        return self._request_paginated(f"/repos/{self.repo}/issues/comments?sort=created&direction=desc&per_page=100&since={since_text}")

    def list_workflow_runs(self, workflow_file: str, *, branch: str = "main", status: str) -> list[Any]:
        workflow = urllib.parse.quote(workflow_file, safe="")
        branch_text = urllib.parse.quote(branch, safe="-._~")
        status_text = urllib.parse.quote(status, safe="-._~")
        return self._request_paginated(
            f"/repos/{self.repo}/actions/workflows/{workflow}/runs?branch={branch_text}&status={status_text}&per_page=100",
            item_key="workflow_runs",
        )

    def list_workflow_run_jobs(self, run_id: int) -> list[Any]:
        if isinstance(run_id, bool) or not isinstance(run_id, int) or run_id <= 0:
            raise ValueError("run_id must be a positive integer")
        return self._request_paginated(
            f"/repos/{self.repo}/actions/runs/{run_id}/jobs?per_page=100",
            item_key="jobs",
        )

    def post_issue_comment(self, pr_number: int, body: str) -> dict[str, Any]:
        path = f"/repos/{self.repo}/issues/{pr_number}/comments"
        payload, _ = self._request_json(
            "POST",
            f"{self.api_base}{path}",
            data={"body": body},
            ambiguous_on_failure=True,
        )
        if not isinstance(payload, dict):
            raise AmbiguousSubmissionError("GitHub API POST returned an unexpected comment payload; submission outcome is ambiguous")
        return payload


def render_report(report: AssessmentReport) -> str:
    lines = [
        f"Examined {report.examined} pull request(s); "
        f"eligible={report.eligible_count}; live_enabled={'true' if report.live_enabled else 'false'}"
    ]
    for item in report.pull_requests:
        details = f"PR #{item.pr_number}: {item.decision} reason={item.reason}"
        if item.attempts_for_head:
            details += f" attempts={item.attempts_for_head}"
        if item.rate_limit_observed_at is not None:
            details += f" rate_limit_observed_at={format_utc(item.rate_limit_observed_at)}"
        if item.reported_wait_seconds is not None:
            details += f" reported_wait_seconds={item.reported_wait_seconds}"
        lines.append(details)
    if report.selected is not None:
        lines.append(
            f"Selected PR #{report.selected.pr_number} head={report.selected.head_sha} attempts={report.selected.attempts_for_head}"
        )
    else:
        lines.append("Selected: none")
    lines.append(f"would_post={'true' if report.would_post else 'false'} decision_reason={report.decision_reason}")
    if report.blocking_run_id is not None:
        lines.append(f"blocking_run_id={report.blocking_run_id}")
    return "\n".join(lines)


def _write_github_output(path: Path, values: dict[str, str]) -> None:
    for key, value in values.items():
        if "\n" in value or "\r" in value:
            raise ValueError(f"unsafe newline in GitHub output value for {key}")
    with path.open("a", encoding="utf-8") as handle:
        for key, value in values.items():
            handle.write(f"{key}={value}\n")


def _positive_int(value: str) -> int:
    if re.fullmatch(r"[1-9][0-9]*", value) is None:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return int(value)


def _non_negative_int(value: str) -> int:
    if re.fullmatch(r"[0-9]+", value) is None:
        raise argparse.ArgumentTypeError("must be a non-negative integer")
    return int(value)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    def add_common_arguments(target: argparse.ArgumentParser) -> None:
        target.add_argument("--repo", required=True)
        target.add_argument("--cooldown-minutes", type=_non_negative_int, default=65)
        target.add_argument("--max-attempts-per-head", type=_positive_int, default=3)
        target.add_argument("--settle-minutes", type=_non_negative_int, default=10)
        target.add_argument("--opt-out-label", default="coderabbit:skip")
        target.add_argument("--require-label", default="")
        target.add_argument("--workflow-file", default="")
        target.add_argument("--current-run-id", type=_positive_int, default=None)
        target.add_argument("--ack-failed-run-id", type=_non_negative_int, default=0)
        target.add_argument("--json", action="store_true")

    assess_parser = subparsers.add_parser("assess", help="Assess pull requests without posting comments")
    add_common_arguments(assess_parser)
    assess_parser.add_argument("--pr-number", type=_positive_int, default=None)
    assess_parser.add_argument("--live-enabled", choices=("true", "false"), default="false")
    assess_parser.add_argument("--github-output", type=Path, default=None)

    submit_parser = subparsers.add_parser("submit", help="Revalidate and submit one review request")
    add_common_arguments(submit_parser)
    submit_parser.add_argument("--execute", action="store_true")
    submit_parser.add_argument("--pr-number", type=_positive_int, required=True)
    submit_parser.add_argument("--expected-head-sha", required=True)
    submit_parser.add_argument("--github-output", type=Path, default=None)
    return parser


def _config_from_args(args: argparse.Namespace) -> RetryConfig:
    return RetryConfig(
        cooldown_minutes=args.cooldown_minutes,
        max_attempts_per_head=args.max_attempts_per_head,
        settle_minutes=args.settle_minutes,
        opt_out_label=args.opt_out_label,
        require_label=args.require_label,
    )


def _main_assess(args: argparse.Namespace) -> int:
    try:
        repo = validate_repo(args.repo)
        config = _config_from_args(args)
        live_enabled = args.live_enabled == "true"
        client = GitHubClient(token=os.environ.get("GITHUB_TOKEN", ""), repo=repo)
        report = assess_repository(
            client,
            repo=repo,
            config=config,
            now=datetime.now(UTC),
            pr_number=args.pr_number,
            live_enabled=live_enabled,
            workflow_file=args.workflow_file,
            current_run_id=args.current_run_id,
            ack_failed_run_id=args.ack_failed_run_id,
        )
    except (CoderabbitRetryError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        if args.github_output is not None:
            with contextlib.suppress(OSError, ValueError):
                _write_github_output(
                    args.github_output,
                    {
                        "should_post": "false",
                        "selected_pr": "",
                        "selected_head_sha": "",
                        "decision_reason": "fail_closed_error",
                    },
                )
        return 2
    if args.json:
        print(json.dumps(report.to_dict(), sort_keys=True))
    else:
        print(render_report(report))
    if args.github_output is not None:
        selected = report.selected
        try:
            _write_github_output(
                args.github_output,
                {
                    "should_post": "true" if report.would_post else "false",
                    "selected_pr": str(selected.pr_number) if selected is not None else "",
                    "selected_head_sha": (selected.head_sha or "") if selected is not None else "",
                    "decision_reason": report.decision_reason,
                },
            )
        except (OSError, ValueError) as error:
            print(f"error: unable to write GitHub outputs: {error}", file=sys.stderr)
            return 2
    return 0


def _emit_submit_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, sort_keys=True))


def _refuse_submit(args: argparse.Namespace, reason: str, message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    if args.json:
        _emit_submit_json({"pr_number": args.pr_number, "reason": reason, "submission_status": "refused"})
    else:
        print('submission_status="refused"')
    return 2


def _main_submit(args: argparse.Namespace) -> int:
    if not args.execute:
        return _refuse_submit(args, "execute_required", "--execute is required to submit a review request")
    if os.environ.get("CODERABBIT_RETRY_ENABLED") != "true":
        return _refuse_submit(args, "automation_disabled", "CODERABBIT_RETRY_ENABLED must be 'true'; refusing to post")
    event_name = os.environ.get("EVENT_NAME", "")
    in_gha = os.environ.get("GITHUB_ACTIONS") == "true"
    if in_gha or event_name:
        if event_name == "workflow_dispatch":
            if os.environ.get("DISPATCH_MODE") != "live":
                return _refuse_submit(
                    args,
                    "dispatch_mode_not_live",
                    "workflow_dispatch submission requires DISPATCH_MODE=live; refusing to post",
                )
        elif event_name == "schedule":
            if os.environ.get("SCHEDULE_ENABLED") != "true":
                return _refuse_submit(
                    args,
                    "schedule_not_enabled",
                    "scheduled submission requires SCHEDULE_ENABLED=true; refusing to post",
                )
        else:
            return _refuse_submit(
                args,
                "unsupported_event_name",
                "unsupported workflow event for submission; refusing to post",
            )
    try:
        repo = validate_repo(args.repo)
        if SHA_RE.fullmatch(args.expected_head_sha) is None:
            raise ValueError("expected_head_sha must be 40-64 hex characters")
        config = _config_from_args(args)
        client = GitHubClient(token=os.environ.get("GITHUB_TOKEN", ""), repo=repo)
        result = submit_retry(
            client,
            pr_number=args.pr_number,
            expected_head_sha=args.expected_head_sha,
            config=config,
            now=datetime.now(UTC),
            run_id=os.environ.get("GITHUB_RUN_ID") or "local",
            workflow_file=args.workflow_file,
            current_run_id=args.current_run_id,
            ack_failed_run_id=args.ack_failed_run_id,
        )
    except AmbiguousSubmissionError as error:
        print(f"error: {error}", file=sys.stderr)
        if args.json:
            _emit_submit_json(
                {
                    "pr_number": args.pr_number,
                    "reason": "ambiguous_submission",
                    "submission_status": "ambiguous",
                }
            )
        else:
            print('submission_status="ambiguous"')
        return 3
    except (CoderabbitRetryError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        if args.json:
            _emit_submit_json(
                {
                    "pr_number": args.pr_number,
                    "reason": "api_or_state_error",
                    "submission_status": "failed",
                }
            )
        else:
            print('submission_status="failed"')
        return 2
    if result.status == "posted":
        if args.json:
            _emit_submit_json(result.to_dict())
        else:
            print('submission_status="posted"')
            print(f"pr_number={result.pr_number} head_sha={result.head_sha} attempt={result.attempt}")
            if result.comment_id is not None:
                print(f"comment_id={result.comment_id}")
        return 0
    if args.json:
        _emit_submit_json(result.to_dict())
    else:
        print(f"revalidation_skipped:{result.reason}")
        if result.blocking_run_id is not None:
            print(f"blocking_run_id={result.blocking_run_id}")
        print('submission_status="skipped"')
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "assess":
        return _main_assess(args)
    if args.command == "submit":
        return _main_submit(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
