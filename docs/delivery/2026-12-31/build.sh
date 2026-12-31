#!/usr/bin/env bash
# Build the report, the guide and the slides from latex/: bash build.sh [--local]
# Uses Docker, with pinned versions. --local uses the LaTeX of this computer: quicker to try a change.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

case "${1:-}" in
  --local)
    for tool in pdflatex pdftoppm python3; do
      command -v "$tool" >/dev/null || { echo "Missing: $tool. Start Docker and run: bash build.sh" >&2; exit 1; }
    done
    python3 -c 'import pptx' 2>/dev/null || { echo "Missing: python3-pptx. Start Docker and run: bash build.sh" >&2; exit 1; }
    exec python3 -B build.py ;;
  '') ;;
  *) echo "Usage: bash build.sh [--local]" >&2; exit 2 ;;
esac

if ! docker info >/dev/null 2>&1; then
  echo "Docker is not installed or not started. Start it, or run: bash build.sh --local" >&2
  exit 1
fi
echo "Preparing the Docker image. The first time takes a few minutes."
docker build --tag cirrus-latex .
mkdir -p build
options=(--rm --user "$(id -u):$(id -g)" --volume "$PWD:/docs" --env "CIRRUS_BUILD_DIR=$PWD/build")
if [[ -n ${GITHUB_STEP_SUMMARY:-} ]]; then
  options+=(--volume "$GITHUB_STEP_SUMMARY:/summary.md" --env GITHUB_STEP_SUMMARY=/summary.md)
fi
exec docker run "${options[@]}" cirrus-latex
