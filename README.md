# Compressed Memory: `zram`, `zswap`, and the CPU–Capacity Trade-Off

Operating Systems theory + reproducible practical investigation of 4 KiB page compression, fixed-budget RAM pool capacity modeling, and read-only Linux swap telemetry.

## Repository Contents

| Path | Description |
|---|---|
| `compressed_memory_merged.md` | 22-slide Marp presentation source |
| `compressed_memory_merged.pdf` | Pre-built PDF slide deck |
| `data/memory_compression_sim.py` | Synthetic 4 KiB page benchmark, 64 MiB pool model, and read-only Linux host check |
| `data/sim_results.json` | Recorded benchmark & host telemetry dataset used in the slides |
| `data/host_snapshot_2026-11-18.json` | Earlier read-only `/sys/block/zram0/mm_stat` host snapshot |
| `make_charts.py` | Matplotlib script generating all 6 presentation charts in `charts/` |
| `compression_gui.py` | Interactive PySide6 desktop GUI for custom-size compression testing, pool modeling & live telemetry |
| `charts/` | Pre-rendered 200 DPI chart PNGs |
| `diagrams/` | Mermaid sources (`zram.mmd`, `zswap.mmd`) and pre-rendered PNGs |
| `reproduce.sh` | One-command cross-distro reproduction script |
| `requirements.txt` | Python dependencies for CLI/charts (`matplotlib`, plus `zstandard` on Python < 3.14) |
| `requirements-gui.txt` | Optional GUI dependencies (`PySide6` + `requirements.txt`) |

---

## Reproducing on Ubuntu / Debian (22.04 LTS, 24.04 LTS, or newer)

### 1. Install system prerequisites

For **benchmarks + charts** (Python 3.10+):
```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip
```

To also **export the PDF slide deck** (requires Node.js + a Chromium/Chrome browser + standard fonts):
```bash
sudo apt install -y nodejs npm fonts-noto-core fonts-dejavu-core chromium-browser || \
sudo apt install -y nodejs npm fonts-noto-core fonts-dejavu-core chromium
```

### 2. Set up Python environment & run

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Full pipeline: run simulator -> redraw charts -> export PDF
./reproduce.sh
```

*(Alternative without `pip` on Ubuntu: `sudo apt install -y python3-matplotlib python3-zstandard` and run `./reproduce.sh` directly.)*

### Useful options

```bash
./reproduce.sh --skip-sim   # Redraw charts & PDF from committed data/sim_results.json
./reproduce.sh --no-pdf     # Run simulator & redraw charts only (headless / no browser needed)
./reproduce.sh --diagrams   # Also re-render diagrams/*.png from diagrams/*.mmd via Mermaid CLI
```

Or run each step manually:
```bash
python3 data/memory_compression_sim.py
python3 make_charts.py
npx -y @marp-team/marp-cli compressed_memory_merged.md --pdf --allow-local-files
```

---

## Interactive Desktop GUI (`compression_gui.py`)

Test custom buffer sizes (bytes / KiB / MiB), page-by-page vs. single-block modes, synthetic mixes, local files, custom text, tunable compression levels, live RAM pool / bypass modeling, **4 live interactive charts** (*Size Breakdown*, *Fault-Path Race*, *CPU Cost*, *RAM Pool & Bypass* — exportable as 200 DPI PNGs individually or all at once), JSON/CSV export, Light/Dark themes, and read-only host `zram`/`zswap` telemetry:

```bash
# Inside your venv (or with system PySide6 + matplotlib already installed):
pip install -r requirements-gui.txt
python3 compression_gui.py
```

*(On Ubuntu 24.04, if Qt6 complains about a missing XCB cursor plugin, install `sudo apt install -y libxcb-cursor0`.)*

---

## Cross-Machine Reproducibility Notes

- **Python versions (3.10 – 3.14+):** The committed `data/sim_results.json` was recorded on Python 3.14 using PEP 784 stdlib `compression.zstd`. On Python 3.10–3.13 (e.g., Ubuntu 22.04 / 24.04), `data/memory_compression_sim.py` automatically falls back to `zstandard` (installed via `requirements.txt`) for both `zstd` level 1 and level 3. If `python3-lz4` / `lz4` is installed, `lz4_block` is also benchmarked and plotted automatically.
- **What stays constant vs. what changes across machines:**
  - **Deterministic:** The 4 KiB page corpus is seeded (`SEED = 20261121`), so page entropies, `zstd`/`bz2`/`lzma` compressed byte sizes, and 64 MiB pool page counts reproduce identically (`zlib` ratios can differ by ~1–3% between stock GNU `zlib` and `zlib-ng`).
  - **Machine-dependent:** Per-page compression/decompression µs latencies depend on CPU clock speed, and `host_inspection` reflects the local machine's read-only `/proc/swaps`, `/sys/block/zram*`, and `/sys/module/zswap/*` state (no root privileges required; no system settings are modified). Use `./reproduce.sh --skip-sim` if you want to regenerate charts from the exact committed dataset.
- **Ubuntu Chromium Snap / AppArmor tips:**
  - Ubuntu's Snap Chromium (`/snap/bin/chromium`) cannot access `/tmp` or hidden dot-folders; clone this repository inside your home directory (e.g., `~/compressed-memory`) rather than `/tmp`.
  - In unprivileged containers/VMs on Ubuntu 24.04 where Chromium's sandbox is blocked by AppArmor, run PDF export with `CHROME_NO_SANDBOX=1 ./reproduce.sh --skip-sim`.
