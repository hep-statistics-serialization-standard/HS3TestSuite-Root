#!/bin/bash
set -euo pipefail

fixture_dir="${1:?usage: generate-fixtures <fixture-dir>}"
: "${GITHUB_WORKSPACE:?GITHUB_WORKSPACE must be set}"

# The suite root is named explicitly rather than taken from the working directory.
exec python3 "$GITHUB_WORKSPACE/.hs3suite/tools/build_manifest_and_expected.py" \
  -r "$GITHUB_WORKSPACE" -e -f "$fixture_dir"
