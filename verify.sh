#!/usr/bin/env bash
# Check the factory against its acceptance criteria and write verification-report.json.
#
#   ./verify.sh                    level L: one machine, no cluster, no model, no GitHub
#   ./verify.sh --cluster          adds level C: needs Docker, kind, kubectl and OpenTofu, and about 30 minutes
#   ./verify.sh --live             adds level G: reads GitHub with the token in GH_TOKEN
#   ./verify.sh --out FILE         write the report somewhere else
#
# Exit code 0 means that every requested check passed. A skipped check is a failure. VERIFICATION.md explains the report.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
exec "${PYTHON:-python3}" -m gates.verify "$@"
