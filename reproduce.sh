#!/usr/bin/env bash
# End-to-end reproduction pipeline for Compressed Memory benchmarks, charts, diagrams, and slides.
# Usage:
#   ./reproduce.sh                 # Run simulator -> render charts -> export Marp PDF
#   ./reproduce.sh --skip-sim      # Reuse existing data/sim_results.json -> render charts -> export PDF
#   ./reproduce.sh --diagrams      # Also re-render Mermaid PNG diagrams before PDF export
#   ./reproduce.sh --no-pdf        # Run Python benchmarks & charts only (no Node.js / Chromium needed)

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

SKIP_SIM=0
RENDER_DIAGRAMS=0
EXPORT_PDF=1

for arg in "$@"; do
  case "$arg" in
    --skip-sim) SKIP_SIM=1 ;;
    --diagrams) RENDER_DIAGRAMS=1 ;;
    --no-pdf)   EXPORT_PDF=0 ;;
    -h|--help)
      sed -n '2,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "Unknown option: $arg (use --help for usage)" >&2
      exit 1
      ;;
  esac
done

PYTHON="${PYTHON:-python3}"

if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "Error: '$PYTHON' not found. On Ubuntu/Debian: sudo apt update && sudo apt install -y python3 python3-venv python3-pip" >&2
  exit 1
fi

# Verify Python dependencies upfront
"$PYTHON" - <<'PY'
import importlib.util
import sys

missing = []
if importlib.util.find_spec("matplotlib") is None:
    missing.append("matplotlib")

has_zstd = any(
    importlib.util.find_spec(mod) is not None
    for mod in ("compression.zstd", "zstandard", "pyzstd")
)
if not has_zstd:
    missing.append("zstandard")

if missing:
    sys.stderr.write(
        f"Error: Missing Python package(s): {', '.join(missing)}\n"
        "Install with:\n"
        "  python3 -m venv .venv && source .venv/bin/activate\n"
        "  pip install -r requirements.txt\n"
        "Or via system packages on Ubuntu/Debian:\n"
        "  sudo apt install -y python3-matplotlib python3-zstandard\n"
    )
    sys.exit(1)
PY

if [[ "$SKIP_SIM" -eq 0 ]]; then
  echo "[1/3] Running 4 KiB page compression simulator..."
  "$PYTHON" data/memory_compression_sim.py
else
  echo "[1/3] Skipping simulator (--skip-sim); using existing data/sim_results.json"
fi

echo "[2/3] Rendering charts into charts/..."
"$PYTHON" make_charts.py

if [[ "$RENDER_DIAGRAMS" -eq 1 ]]; then
  echo "[diagrams] Rendering Mermaid diagrams into diagrams/..."
  if command -v mmdc >/dev/null 2>&1; then
    MMDC_CMD=(mmdc)
  elif command -v npx >/dev/null 2>&1; then
    MMDC_CMD=(npx -y -p @mermaid-js/mermaid-cli mmdc)
  else
    echo "Error: Neither 'mmdc' nor 'npx' found. Install Node.js/npm to re-render .mmd diagrams." >&2
    exit 1
  fi
  "${MMDC_CMD[@]}" -i diagrams/zram.mmd  -o diagrams/zram.png  -b transparent -s 3
  "${MMDC_CMD[@]}" -i diagrams/zswap.mmd -o diagrams/zswap.png -b transparent -s 3
fi

if [[ "$EXPORT_PDF" -eq 1 ]]; then
  echo "[3/3] Exporting Marp slide deck to compressed_memory_merged.pdf..."
  if command -v marp >/dev/null 2>&1; then
    MARP_CMD=(marp)
  elif command -v npx >/dev/null 2>&1; then
    MARP_CMD=(npx -y @marp-team/marp-cli)
  else
    echo "Warning: Neither 'marp' nor 'npx' found; skipping PDF export." >&2
    echo "Install Node.js + Chromium (e.g., sudo apt install -y nodejs npm chromium-browser) or run with --no-pdf." >&2
    exit 0
  fi

  # Auto-detect Chromium/Chrome binary if BROWSER_PATH is unset
  if [[ -z "${BROWSER_PATH:-}" ]]; then
    for cand in chromium chromium-browser google-chrome-stable google-chrome /snap/bin/chromium; do
      if command -v "$cand" >/dev/null 2>&1; then
        export BROWSER_PATH="$(command -v "$cand")"
        break
      fi
    done
  fi

  "${MARP_CMD[@]}" compressed_memory_merged.md --pdf --allow-local-files -o compressed_memory_merged.pdf
  echo "Done: compressed_memory_merged.pdf"
else
  echo "[3/3] Skipping PDF export (--no-pdf)."
fi
