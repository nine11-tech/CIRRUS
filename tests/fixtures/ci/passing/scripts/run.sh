#!/usr/bin/env bash
# Print a greeting for the name given as the first argument.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
python3 -c 'import sys; from app.greet import greet; print(greet(sys.argv[1]))' "${1:-CI}"
