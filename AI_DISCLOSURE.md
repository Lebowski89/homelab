---
disclosure-default: ai-assisted
models-used:
  - gpt-5.6
  - gemini
  - deepseek-v4.1-flash
providers:
  - OpenAI
  - Google
  - DeepSeek
scope: |
  This repository contains human-written, AI-assisted, and substantially
  AI-generated contributions across architecture and planning, Python
  libraries, plugins and tests, Ansible roles and service definitions,
  infrastructure and OpenTofu configuration, container runtime integration,
  systemd and operational tooling, CI and development automation, and
  documentation, troubleshooting and migration assistance. Historical OpenAI
  and Codex contributions remain in the repository alongside current
  workflows. Human maintainers own the architecture, review changes and
  approve deployments; automated tests, static checks and independent reviews
  are used routinely, but not every historical AI-generated line has been
  manually audited line by line and not all AI-generated changes have received
  live validation on production systems.
last-updated: 2026-12-31
---

# AI Disclosure

This repository follows the
[ai-disclosure convention](https://github.com/ggfevans/ai-disclosure).
Per-file `SPDX-AI-Disclosure:` headers and any existing per-file overrides
take precedence over `disclosure-default`.

## Model providers

- OpenAI
- Google
- DeepSeek

## Development clients and agent workflows

- **ChatGPT (OpenAI):** architectural planning, research, implementation
  prompts, independent assessment and strategic guidance.
- **Gemini Antigravity (Google):** local lead agent for repository inspection,
  task decomposition, delegation, implementation supervision and independent
  validation.
- **DeepSeek V4.1 Flash through OpenCode Go (DeepSeek / OpenCode Go client):**
  primary implementation agent for code, tests, documentation and routine
  corrections.
- **Codex (OpenAI):** complex implementation, debugging, migration assistance
  and security-critical reviews; historical OpenAI and Codex contributions
  remain in the repository.

## Automated review services

- **CodeRabbit:** automated pull request assessment. This is a review service,
  not a model provider.

## Human maintainer

The human maintainer retains overall project ownership, architectural
decisions, operational authority, final review, merges and deployment
approval.

## Scope of AI contributions

AI tools have been used for:

1. Architecture and planning.
2. Python libraries, plugins and tests.
3. Ansible roles and service definitions.
4. Infrastructure and OpenTofu configuration.
5. Container runtime integration.
6. systemd and operational tooling.
7. CI and development automation.
8. Documentation, troubleshooting and migration assistance.

## Human oversight

This repository contains human-written, AI-assisted and substantially
AI-generated contributions. Automated tests, static checks and independent
reviews are used routinely, but not every historical AI-generated line has
been manually audited line by line, and not all AI-generated changes have
received live validation on production systems.
