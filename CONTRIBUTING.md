# Contributing

Thank you for your interest in contributing to Triton Control.

## Development Model

Triton Control is an open-source project. Anyone may:

- Open issues
- Suggest features or improvements
- Submit pull requests
- Participate in discussions

Only project maintainers have permission to:

- Merge pull requests
- Push directly to protected branches
- Create releases
- Approve architectural changes

All code changes must be submitted through a pull request.

## Prerequisites

- Python 3.12
- Node.js 22 + npm
- Docker (or Podman)

## Local CI and Git hooks

Run `make setup` once per clone from the repository root. Use Bash, Make, Git,
Python 3.12 with venv and pip, Node 22 with npm, Java 17 and Helm. On Linux x86-64
setup downloads the pinned Gitleaks binary if missing. On other platforms install
Gitleaks 8.30.1 first. Provide Chrome via `CHROME_BIN` or install Chromium.
Setup falls back to Playwright Chromium when neither is available.

Setup creates or updates `triton-backend/.venv`, installs locked npm dependencies,
generates the API client and sets the clone's `core.hooksPath` to `.githooks`.
It stops if another hook manager would be displaced. Rerun after dependency
changes. Set up your GUI's PATH too if it differs from the terminal.

| Command | What it checks |
| --- | --- |
| `make check-commit` | Staged files. Scans for secrets, formats supported frontend files, runs ESLint and checks relevant backend and Helm changes. |
| `make check-push` | Committed HEAD against the upstream, or all checks without an upstream. |
| `make check` | Full local suite against the index. Stage intended changes first. |

Prettier updates fully staged files in the index and working tree after successful
checks. If a partly staged file needs formatting, review and stage the intended
hunks yourself. The hooks leave the working tree alone during tests and OpenAPI
generation. A stale OpenAPI file blocks the commit with regeneration instructions.

Pushes validate each outgoing tip against its remote ref, even when pushing a
different branch. New refs and unavailable bases trigger all local checks.
Depending on changed paths these include API generation, TypeScript, Angular
build and tests with coverage, mypy, import boundaries, Bandit, backend tests
with coverage, extension tests and both Helm configurations. Frontend push checks
run npm audit before the build and require registry access. GitHub Actions
also runs infrastructure, browser integration and additional dependency audit jobs.
Local hooks are optional for other clones and require no agent.

Frontend and backend runtime changes run `frontend-smoke` on push alongside backend
checks. This requires local Docker, Bash, curl, OpenSSL and Playwright Chromium
(`cd triton-frontend && npx playwright install chromium`). Leave loopback ports
4200, 8000, 9000, 19891 and 19892 free. If MinIO uses port 9000, set `export MOCK_TRITON_PORT=19000`
to move the mock server and its browser tests to a free port. PostgreSQL uses a disposable container
with a dynamically assigned port. The first run downloads PostgreSQL 16 Alpine
and the pinned SeaweedFS image. The PR publication fixtures cover private S3 and
Git. The optional performance browser test needs a separate writable test profile
and is excluded from this disposable setup. Documentation-only updates skip smoke.

After the initial checks, frontend and backend run in parallel. Pushes and
`make check-push` reuse successful individual lint, format, type, import, test and build
checks for up to 24 hours
in `.git/local-ci/cache/`. Keys include the group's Git tree, shared files,
the API contract, tool and dependency metadata and the environment. Secret
scanning, dependency auditing and Bandit still run whenever selected.
Frontend retries regenerate API sources whenever a downstream check needs them.

Hook-only changes run the hook suite. When a push exclusively adds top-level
backend test modules and the exact remote base has a fresh full backend test
result, only the new modules run locally. Partial results never count as a
full coverage baseline. Edits, deletions, mixed changes and cache misses run
the full affected suite. GitHub keeps its full suites and coverage gates.
Newer feature branch pushes and PR updates supersede older runs of the same
workflow and event on that branch or PR. Main pushes and manual runs are independent.
`make check` always runs the full staged tree without reading or writing this
result cache. Use it after manually changing installed dependencies.
The log includes check durations and the ten slowest backend tests.
Git hooks and Make use the same tool search order. Agent call and session IDs
do not affect the cache. Other environment changes can still cause a fresh run.

Local backend checks use two test processes by default. Each module runs in
one process. Both processes must succeed and agree on the discovered suite
before coverage is combined and the 75% threshold is applied. Set
`LOCAL_CI_WORKERS=1 make check` to reproduce sequential execution, or set
`LOCAL_CI_WORKERS` to 2, 3 or 4 to tune parallelism. Export the variable
before pushing to use the same setting as your preview. Changing this setting
invalidates backend results only. GitHub Actions keeps its sequential run.

## Repository Structure

- `triton-frontend/` - Angular frontend
- `triton-backend/` - Python FastAPI backend
- `charts/triton-control/` - Helm chart
- `docs/` - project documentation

## Local Development

Backend:

```bash
cd triton-backend
python -m venv .venv
source .venv/bin/activate  # Windows: .\.venv\Scripts\activate
pip install -e ".[dev]"
python main.py
```

Frontend:

```bash
cd triton-frontend
npm ci
npm run generate:api
npm run start:http
```

## User interface acceptance

Apply these criteria to every user-facing change, including pages, dialogs, settings, task workspaces and editor extensions. Read the linked story and walk through the task as the person who will perform it.

- Use the names people already know from the product and its published guides. Label actions with their outcome. Keep internal identifiers, generated paths and protocol details out of the normal workflow.
- Start from the user's entry point. Reuse an existing profile, team or repository by name. When only one choice is valid, apply it and show the value. When none are available, explain how the user can proceed with their permissions.
- Use the host interface's existing components for forms, dialogs, navigation, errors and primary actions. Group related inputs, reveal optional settings when relevant, and keep typed values when a recoverable error occurs.
- Show a profile's actual usage alongside its name. For example, a publish destination can reuse an S3 profile and a Git profile. Show the destination in the profile details so an administrator can understand the effect of changing it.
- Verify the task in the rendered product from its normal entry point through save and reopen. Check keyboard operation, narrow-screen layout, and relevant empty, failure and permission states. For a reported display mismatch, identify which build the affected URL serves.
- Include a screenshot or short recording of the changed workflow with test data in the PR. State which build and environment were exercised and which external services were simulated.

## Validation Before PR

Backend:

```bash
cd triton-backend
coverage run -m unittest discover -s tests -p "test_*.py" -v
coverage report --fail-under=75
mypy app/ tests/ scripts/ main.py
ruff check app/ main.py
```

Frontend:

```bash
cd triton-frontend
npm run lint
npm run format:check
npm test -- --watch=false --browsers=ChromeHeadless --code-coverage
npm run test:smoke
```

## Documentation Updates

Update docs when behavior changes:

- `README.md` for high-level workflows or setup changes
- `docs/index.md` for navigation/coverage changes
- `docs/user-guide.md` for user-visible UI/feature changes
- `docs/deployment.md` for runtime/network/deployment behavior changes
- `docs/roadmap.md` for planned (not yet released) work

## Pull Request Guidelines

- Keep PRs focused and scoped.
- Include a clear description of what changed and why.
- Reference any related issue or discussion.
- For UI changes, use the user interface acceptance criteria above.
- Add or update tests when appropriate.
- If tests were not run, state that explicitly in the PR description.
- Keep documentation updated when introducing user-facing changes.
- Be responsive to review feedback and requested changes.

## Before Opening A Pull Request

For larger features, architectural changes, or significant refactoring:

1. Open an issue or discussion first.
2. Wait for maintainer feedback and agreement on the proposed direction.
3. Submit a pull request only after the proposal has been reviewed and accepted.

Small bug fixes and documentation updates may be submitted directly as pull
requests.

## Branch Protection

The `main` branch is protected.

- Direct pushes to `main` are not allowed.
- At least one maintainer approval is required before merging.
- Maintainers may request changes or close pull requests that do not align with
  project goals.

## Code Of Conduct

All contributors must follow the [Code of Conduct](CODE_OF_CONDUCT.md). Be
respectful and constructive in all discussions and reviews.
