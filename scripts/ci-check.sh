#!/usr/bin/env bash
# Run from any directory. GitHub and local snapshots use these same commands.
set -euo pipefail
script_dir=$(cd "$(dirname "$0")" && pwd)
if [[ ${1:-} == --snapshot ]]; then shift; else cd "$(dirname "$0")/.."; fi
task=${1:?missing check name}
shift
echo "==> $task"
case "$task" in
  hook-tests) python3 scripts/test_local_ci.py ;;
  openapi)
    cd triton-backend
    original=$(mktemp)
    trap 'rm -f "$original"' EXIT
    cp openapi.json "$original"
    python scripts/export_openapi.py
    if ! cmp -s "$original" openapi.json || ! cmp -s openapi.json ../triton-frontend/openapi/triton-backend/openapi.json; then
      echo 'OpenAPI is stale. Run from triton-backend with the dev environment active:' >&2
      echo 'python scripts/export_openapi.py && cp openapi.json ../triton-frontend/openapi/triton-backend/openapi.json' >&2
      exit 1
    fi ;;
  backend-added-tests)
    cd triton-backend
    python -m unittest -v --durations 10 "$@" ;;
  backend-tests)
    cd triton-backend
    if [[ ${1:-1} == 1 ]]; then
      coverage run -m unittest discover -s tests -p "test_*.py" -v --durations 10
    else
      python "$script_dir/backend_workers.py" "$1"
    fi
    coverage report --fail-under=75
    python scripts/coverage_summary.py ;;
  backend-types) cd triton-backend; mypy app/ tests/ scripts/ main.py ;;
  backend-lint) cd triton-backend; if (( ! $# )); then set -- app/ main.py; fi; ruff check "$@" ;;
  backend-imports) cd triton-backend; lint-imports ;;
  backend-security) cd triton-backend; bandit -r app/ main.py ;;
  extension-tests) cd code-server-extensions/triton-deploy; npm test ;;
  generate) cd triton-frontend; npm run generate:api ;;
  frontend-audit) cd triton-frontend; npm audit --audit-level=moderate --omit=dev ;;
  frontend-lint)
    cd triton-frontend
    if (( $# )); then node_modules/.bin/eslint -- "$@"; else npm run lint; fi ;;
  format)
    cd triton-frontend
    if (( $# )); then node_modules/.bin/prettier --write --ignore-unknown -- "$@"; else npm run format:check; fi ;;
  frontend-types) cd triton-frontend; node_modules/.bin/tsc --noEmit -p tsconfig.app.json ;;
  frontend-tests) cd triton-frontend; npm test -- --watch=false --browsers=ChromeHeadless --code-coverage ;;
  frontend-smoke) python3 scripts/frontend_smoke.py ;;
  frontend-build) cd triton-frontend; npm run build ;;
  helm)
    helm lint charts/triton-control --set app.existingSecret=lint-secret
    helm lint charts/triton-control --set app.existingSecret=lint-secret -f charts/triton-control/values-production.yaml ;;
  *) echo "Unknown check: $task" >&2; exit 2 ;;
esac
