#!/bin/bash
# Fail unless the tests run on the current Home Assistant: when Python is too old
# for it, pip silently installs an older release instead of reporting an error.
set -euo pipefail

expected=$(curl -fsS --retry 3 https://pypi.org/pypi/pytest-homeassistant/json | jq -er .info.version)
installed=$(python -c "from homeassistant.const import __version__; print(__version__)")

echo "Home Assistant: installed $installed, expected $expected"
if [ "$installed" != "$expected" ]; then
  echo "::error::Tests would run on Home Assistant $installed instead of $expected"
  exit 1
fi
