resource "github_repository" "site" {
  #checkov:skip=CKV_GIT_5:Solo-maintainer repository; branch protection does not require additional approving reviewers.
  #checkov:skip=CKV_GIT_6:Signed commits are not required for this personal repository.

  name        = var.repository_name
  description = var.repository_description
  visibility  = var.repository_visibility

  has_issues      = var.has_issues
  has_projects    = var.has_projects
  has_wiki        = var.has_wiki
  has_discussions = var.has_discussions

  allow_merge_commit = false
  allow_rebase_merge = false
  allow_squash_merge = true

  delete_branch_on_merge = true

  squash_merge_commit_title   = "PR_TITLE"
  squash_merge_commit_message = "BLANK"

  auto_init = false

  archive_on_destroy = true

  lifecycle {
    prevent_destroy = true

    ignore_changes = [
      homepage_url,
      topics,
      merge_commit_message,
      merge_commit_title,
    ]
  }
}

resource "github_repository_vulnerability_alerts" "site" {
  repository = github_repository.site.name
  enabled    = true
}

# Branch rulesets are not enforced on private repositories on GitHub Free.
# Enable only when the current plan supports them; no paid feature is required.
resource "github_repository_ruleset" "site" {
  count = var.enable_branch_protection ? 1 : 0

  name        = "main clean history"
  repository  = github_repository.site.name
  target      = "branch"
  enforcement = "active"

  conditions {
    ref_name {
      include = ["~DEFAULT_BRANCH"]
      exclude = []
    }
  }

  rules {
    deletion         = true
    non_fast_forward = true

    required_linear_history = true

    pull_request {
      allowed_merge_methods             = ["squash"]
      required_approving_review_count   = 0
      required_review_thread_resolution = true
      dismiss_stale_reviews_on_push     = false
      require_code_owner_review         = false
      require_last_push_approval        = false
    }
  }
}
