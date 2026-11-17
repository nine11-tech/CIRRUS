#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
command -v python3 >/dev/null
python3 -c 'import sys; assert sys.version_info >= (3,12), "Python 3.12+ required"'
if [[ ! -e .env ]]; then
  (umask 077; set -o noclobber; cat .env.example > .env)
fi
python3 scripts/checks/preflight.py
python3 scripts/checks/validate.py
