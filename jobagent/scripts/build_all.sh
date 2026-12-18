#!/usr/bin/env bash
# build_all — one command to build every artifact across the unified jobagent.
#
# Layers:
#   1. polisher (ajaas): render canonical + extended resumes and default cover
#      letter -> HTML + PDF at project root.
#   2. brain (Stealth): install deps + typecheck.
#   3. hands (submit): build the real CDP submission engine (release).
#   4. profile sync: canonical profile.json -> Stealth Profile bundle.
#
# Usage: bash jobagent/scripts/build_all.sh  [--no-pdf]

set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

PDF_FLAG=""
if [[ "${1:-}" == "--no-pdf" ]]; then PDF_FLAG="--no-pdf"; fi

echo "=== [1/4] polisher (ajaas) — render resume(s) + default cover ==="
python -m ajaas.orchestration.build $PDF_FLAG

echo ""
echo "=== [2/4] brain (Stealth) — deps + typecheck ==="
if [[ ! -d Scout/node_modules ]]; then
  (cd Scout && npm install)
fi
(cd Scout && npx tsc --noEmit)

echo ""
echo "=== [3/4] hands (submit) — build release CDP engine ==="
(cd jobagent/submit && cargo build --release)

echo ""
echo "=== [4/4] profile sync — canonical -> Scout bundle ==="
python jobagent/scripts/sync_profile.py

echo ""
echo "✔ Build complete. All artifacts current."
echo "  Resumes:      $ROOT/Timothy_Roessel_Resume{,_Extended}.{html,pdf}"
echo "  Scout:        cd $ROOT/Scout && npm run dev"
echo "  Submit engine: $ROOT/jobagent/submit/target/release/submit.exe"