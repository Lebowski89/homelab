## Workflows

| Workflow | Purpose |
|---|---|
| `lint.yml` | Plans a positive-allowlist change-aware profile (Renovate tag, docs, CI utility, ordinary service, isolated role, or full regression) and runs gated `ansible-lint`, `yamllint`, `ruff`, Molecule, and sharded pytest with verified offline collections. |
| `ansible-collections-refresh.yml` | Trusted manual dependency refresh and content-addressed bundle release asset publish. |
| `checkov.yml` | Runs security scanning for Terraform/OpenTofu, Ansible, GitHub Actions, and Dockerfiles. |
| `secrets-check.yml` | Checks for forbidden private files and runs Gitleaks detection. |
| `tofu-check.yml` | Runs `tofu fmt`, `tofu init`, and `tofu validate`. |
| `alerting-config-validation.yml` | Validates Prometheus alert rules and Alertmanager configuration. |
| `coderabbit-review-retry.yml` | Assesses rate-limited CodeRabbit reviews and submits deferred review requests from trusted `main`. |
| Docs workflows | Regenerates Ansible role docs and Terraform/OpenTofu module docs. |
