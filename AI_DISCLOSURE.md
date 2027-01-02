---
disclosure-default: ai-assisted
models-used:
  - gpt-5.6
  - gpt-6.2
  - gemini-neon
  - deepseek-v4.1-flash
providers:
  - OpenAI
  - Google
  - DeepSeek
scope: |
  This repository contains human-written, AI-assisted and AI-generated
  contributions. AI is used extensively for architecture, implementation,
  infrastructure automation, troubleshooting, testing, documentation,
  code review and operational planning.
last-updated: 2026-12-31
---

# AI Disclosure

This repository follows the
[ai-disclosure convention](https://github.com/ggfevans/ai-disclosure).
See per-file headers for overrides.

## AI tools and usage

| Tool | Primary usage |
| --- | --- |
| ChatGPT | Architecture, research, planning and independent review |
| Gemini Antigravity | Agent orchestration, task decomposition and implementation supervision |
| DeepSeek via OpenCode Go | Primary code implementation, testing and documentation |
| Codex | Implementation, complex debugging, migrations and security reviews |
| CodeRabbit | Automated pull request review |

[Herdr](https://herdr.dev/) is used to coordinate coding agents,
manage sessions and support delegated development workflows.
