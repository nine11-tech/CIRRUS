#!/usr/bin/env bash
# Build the report, the guide and the slides: bash construire.sh [--docker]
# Uses the tools of this computer, or Docker when a tool is missing. --docker always uses Docker.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

case "${1:-}" in
  '' | --docker) ;;
  *) echo "Usage: bash construire.sh [--docker]" >&2; exit 2 ;;
esac

missing=()
python=''
for candidate in python3 python3.14 python3.13 python3.12; do
  if "$candidate" -c 'import sys; raise SystemExit(sys.version_info < (3, 12))' 2>/dev/null; then
    python=$candidate
    break
  fi
done
if [[ -z $python ]]; then
  missing+=("Python 3.12 or newer (package: python3)")
else
  "$python" -c 'import ensurepip, venv' 2>/dev/null || missing+=("Python venv (package: python3-venv)")
  "$python" -c 'import ctypes.util as u; raise SystemExit(not (u.find_library("pango-1.0") and u.find_library("pangoft2-1.0")))' \
    2>/dev/null || missing+=("Pango (packages: libpango-1.0-0 libpangoft2-1.0-0)")
fi
command -v dot >/dev/null || missing+=("Graphviz (package: graphviz)")
if ! command -v fc-match >/dev/null; then
  missing+=("fontconfig (package: fontconfig)")
elif ! fc-match -f '%{family}' Arial | grep -Eq 'Liberation Sans|Arial'; then
  missing+=("Liberation fonts (package: fonts-liberation)")
fi

if [[ ${1:-} != --docker && ${#missing[@]} -eq 0 ]]; then
  key=$({ "$python" -V; cat requirements.lock; } | sha256sum | cut -c1-12)
  venv=${XDG_CACHE_HOME:-$HOME/.cache}/cirrus-docs-$key
  if [[ ! -f $venv/ready ]]; then
    echo "First run: installing the Python tools in $venv"
    "$python" -m venv --clear "$venv"
    "$venv/bin/python" -m pip install --quiet --disable-pip-version-check --require-hashes -r requirements.lock
    touch "$venv/ready"
  fi
  exec "$venv/bin/python" -B construire.py
fi

if docker info >/dev/null 2>&1; then
  if [[ ${1:-} != --docker ]]; then
    echo "Missing on this computer, so Docker is used:"
    printf -- '- %s\n' "${missing[@]}"
  fi
  echo "Preparing the Docker image. The first time takes a few minutes."
  docker build --tag cirrus-docs .
  mkdir -p build
  options=(--rm --user "$(id -u):$(id -g)" --volume "$PWD:/docs" --env "CIRRUS_BUILD_DIR=$PWD/build")
  if [[ -n ${GITHUB_STEP_SUMMARY:-} ]]; then
    options+=(--volume "$GITHUB_STEP_SUMMARY:/summary.md" --env GITHUB_STEP_SUMMARY=/summary.md)
  fi
  exec docker run "${options[@]}" cirrus-docs
fi

{
  if [[ ${#missing[@]} -gt 0 ]]; then
    echo "Cannot build. Missing on this computer:"
    printf -- '- %s\n' "${missing[@]}"
    echo "- Docker, which can replace all of them, is not installed or not started"
    echo
    echo "On Ubuntu 24.04 or WSL, install the tools with:"
    echo "  sudo apt update && sudo apt install python3 python3-venv graphviz fontconfig fonts-liberation libpango-1.0-0 libpangoft2-1.0-0"
    echo "Or start Docker, then run this command again."
  else
    echo "Cannot build: Docker is not installed or not started."
  fi
} >&2
exit 1
