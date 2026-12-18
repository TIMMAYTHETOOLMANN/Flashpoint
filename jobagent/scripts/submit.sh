#!/usr/bin/env bash
# submit — wrapper to run the real CDP submission engine cleanly.
# Usage: bash jobagent/scripts/submit.sh --request <req.json> [--json-lines]
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SUB="$(cd "$ROOT/jobagent/submit" && pwd)"
BIN="$SUB/target/release/submit.exe"
[[ -f "$BIN" ]] || { echo "engine not built — running build_all first"; (cd "$SUB" && cargo build --release); }

# Handles .exe on Windows / bare binary elsewhere.
if [[ -f "$BIN" ]]; then
  "$BIN" "$@"
else
  "$SUB/target/release/submit" "$@"
fi