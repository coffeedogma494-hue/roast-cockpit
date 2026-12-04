#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
VENV_PY="$SCRIPT_DIR/.venv/bin/python3"
BRIDGE_PY="$SCRIPT_DIR/phidget_bridge.py"

# Apple Silicon에서 Rosetta 셸로 열려 있어도 네이티브 arm64로 강제 실행
if [[ "$(uname -s)" == "Darwin" ]] && [[ "$(sysctl -in hw.optional.arm64 2>/dev/null || echo 0)" == "1" ]] && [[ "$(uname -m)" != "arm64" ]]; then
  exec arch -arm64 "$0" "$@"
fi

if [[ -x "$VENV_PY" ]]; then
  exec "$VENV_PY" "$BRIDGE_PY" "$@"
else
  exec python3 "$BRIDGE_PY" "$@"
fi
