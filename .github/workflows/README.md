## Workflows

| Workflow | Purpose |
|---|---|
| `lint.yml` | Runs `ansible-lint`, `yamllint`, and `ruff` with verified offline collections. |
| `ansible-collections-refresh.yml` | Trusted manual dependency refresh and content-addressed bundle release asset publish. |
| `checkov.yml` | Runs security scanning for Terraform/OpenTofu, Ansible, GitHub Actions, and Dockerfiles. |
| `secrets-check.yml` | Checks for forbidden private files and runs Gitleaks detection. |
| `tofu-check.yml` | Runs `tofu fmt`, `tofu init`, and `tofu validate`. |
| `alerting-config-validation.yml` | Validates Prometheus alert rules and Alertmanager configuration. |
| `coderabbit-review-retry.yml` | Assesses rate-limited CodeRabbit reviews and submits deferred review requests from trusted `main`. |
| Docs workflows | Regenerates Ansible role docs and Terraform/OpenTofu module docs. |
