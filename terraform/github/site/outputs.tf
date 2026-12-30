output "repository_name" {
  value = github_repository.site.name
}

output "repository_full_name" {
  value = github_repository.site.full_name
}

output "repository_ssh_clone_url" {
  value = github_repository.site.ssh_clone_url
}

output "repository_http_clone_url" {
  value = github_repository.site.http_clone_url
}

output "main_ruleset_id" {
  value = length(github_repository_ruleset.site) > 0 ? github_repository_ruleset.site[0].ruleset_id : null
}
