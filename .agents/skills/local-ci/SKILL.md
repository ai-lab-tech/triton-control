---
name: local-ci
description: Validate Triton Control changes before a commit or push, diagnose failing local hooks or GitHub Actions checks, and repair the underlying issue. Use for manual CI troubleshooting and agent-driven Git operations.
---

# Local CI

Start with `git status --short --branch`, `git diff` and `git diff --cached`. Preserve the user's staging choices. Commit or push only when requested.

1. Check `git config --get core.hooksPath`. With `.githooks` enabled, normal commits and pushes run the checks. See CONTRIBUTING.md for setup. Respect existing hook managers.
2. Stage only intended changes. Use `make check-commit` for a preview before committing. Inspect the staged diff again because Prettier may update fully staged files. If a partly staged file needs formatting, preserve its unstaged hunks and stage the intended formatting selectively.
3. Diagnose the first failing task in `scripts/ci-check.sh`. Fix the cause and rerun the task. Recheck the relevant snapshot after restaging. For OpenAPI changes run `python scripts/export_openapi.py` from triton-backend with its virtual environment active. Copy openapi.json to triton-frontend/openapi/triton-backend/openapi.json and run `npm run generate:api` in triton-frontend. Review and stage both specs.
4. Use `make check-push` to preview committed changes against the upstream. The push hook reads actual ref updates. If a push check fails, preserve published history, fix the failure, commit the correction and retry the authorized push. Stop if blocked by missing access, an unrelated failure or a decision about user changes.
5. After pushing, verify the remote SHA and inspect GitHub Actions for that SHA with `gh run list --commit <sha>` when available. Follow affected runs with `gh run watch <id> --exit-status`. Report pending, skipped or inaccessible checks separately from passing checks. Keep credentials and secret findings out of logs and replies.
