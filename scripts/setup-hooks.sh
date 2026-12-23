#!/usr/bin/env bash
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
bin=$(git rev-parse --absolute-git-dir)/local-ci/bin
mkdir -p "$bin"
export PATH="$bin:$PATH"
current=$(git config --get core.hooksPath || true)
if [[ -n $current && $current != .githooks ]]; then
  echo "Existing core.hooksPath=$current. Integrate the two .githooks scripts there before continuing." >&2
  exit 1
fi
if [[ -z $current ]]; then
  for hook in "$(git rev-parse --git-path hooks)"/*; do
    if [[ -f $hook && -x $hook && $hook != *.sample ]]; then
      echo "Existing hook $hook would be disabled. Integrate .githooks manually." >&2
      exit 1
    fi
  done
fi
for tool in python3 npm node java helm; do
  command -v "$tool" >/dev/null || { echo "Install $tool first. See CONTRIBUTING.md." >&2; exit 1; }
done
if ! command -v gitleaks >/dev/null; then
  if [[ $(uname -sm) != "Linux x86_64" ]]; then
    echo "Install Gitleaks 8.30.1 for your platform." >&2
    exit 1
  fi
  bash .github/scripts/scan-secrets.sh --install "$bin/gitleaks"
fi
(
  cd triton-backend
  if [[ ! -x .venv/bin/python ]]; then python3 -m venv .venv; fi
  .venv/bin/python -m pip install -e '.[dev]'
)
(
  cd triton-frontend
  npm ci --no-audit --no-fund
  npm run generate:api
  if [[ -z ${CHROME_BIN:-} ]] && ! command -v google-chrome && ! command -v chromium; then
    npx playwright install chromium
  fi
)
git config --local core.hooksPath .githooks
echo 'Enabled pre-commit and pre-push for this clone.'
