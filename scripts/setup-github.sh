#!/usr/bin/env bash
# Put the CapRover deploy secrets into the GitHub environment `caprover` of this repo.
#
#   CAPROVER_SERVER=https://captain.example.com \
#   CAPROVER_APP_NAME=caprover-mcp \
#   CAPROVER_APP_TOKEN=<App Token from CapRover -> app -> Deployment> \
#     scripts/setup-github.sh
#
# Unset values are skipped (set them later in Settings -> Environments -> caprover). Safe to re-run.
# Type the token in your own terminal; do not paste it into chats or commit it.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="$(git -C "${ROOT}" remote get-url origin | sed -E 's#^(git@github\.com:|https://github\.com/)##; s#\.git$##')"
GH_ENV=caprover
gh auth status >/dev/null

gh api --silent -X PUT "repos/${REPO}/environments/${GH_ENV}"
echo "Environment ${GH_ENV} on ${REPO}:"
for name in CAPROVER_SERVER CAPROVER_APP_NAME CAPROVER_APP_TOKEN; do
  if [[ -n "${!name:-}" ]]; then
    gh secret set "${name}" --repo "${REPO}" --env "${GH_ENV}" --body "${!name}"
  else
    echo "  - ${name} skipped (not set)"
  fi
done
echo "Done. Push to main (or run the Deploy workflow) to deploy."
