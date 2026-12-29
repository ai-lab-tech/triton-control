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

## Playwright smoke tests

For frontend, backend runtime or shared CI changes, verify that the push summary includes
`frontend-smoke` (or its successful cache hit). Commit checks and documentation-only
updates do not run it. The check starts disposable PostgreSQL, mock Triton, the API,
Angular and the same Git and S3 fixtures as the PR workflow. Plain `npm run test:smoke`
skips the publishing scenarios without those fixtures. Never seed a development or
production database. Follow the setup and port requirements in CONTRIBUTING.md.
Fix failures and retry the outgoing snapshot. After creating or updating a PR, check
its pull_request runs separately because feature branch pushes skip the remote smoke job.

## Optimizing CI

- Measure the slowest path before editing. Separate local commit, push, queue
  and Actions job times. Compare cold runs with cold runs and retries with
  retries on comparable machines. Label estimates and skipped checks.
- Remove redundant work first. Limit test selection to proven dependencies.
  For uncertain changes run the full relevant suite. Keep full coverage gates
  on GitHub and never promote partial results to full baselines.
- Cache successful checks only. Verify invalidation for changed inputs, tools
  and environment, partial failures and retries against different remote refs.
  Restore required generated files in each isolated snapshot.
- Parallelize independent fixtures only. Check CPU and memory contention,
  wait for every process and verify that each failure breaks the job.
  Compare wall time and runner minutes after the change. Report unverified
  improvements explicitly.
