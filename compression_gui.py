#!/usr/bin/env python3
"""
Compressed Memory Interactive Benchmarker (PySide6 GUI)
=======================================================
Interactive desktop GUI for testing custom data sizes, page-by-page vs.
single-block compression, custom synthetic workloads or real files, tunable
compression codecs/levels, fixed-budget RAM pool & bypass modeling, 4 live
interactive Matplotlib charts (with one-click PNG export), JSON/CSV export,
Light/Dark themes, and read-only Linux zram/zswap telemetry.

Run:
    python3 compression_gui.py
"""

from __future__ import annotations

import bz2
import csv
import hashlib
import json
import lzma
import math
import platform
import random
import statistics
import struct
import sys
import time
import zlib
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from PySide6 import QtCore, QtGui, QtWidgets

import matplotlib
matplotlib.use("QtAgg")
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg, NavigationToolbar2QT
from matplotlib.figure import Figure
from matplotlib.ticker import FixedLocator, FuncFormatter

# Reuse strictly read-only host inspection from data/memory_compression_sim.py
ROOT_DIR = Path(__file__).resolve().parent
DATA_DIR = ROOT_DIR / "data"
if str(DATA_DIR) not in sys.path:
    sys.path.insert(0, str(DATA_DIR))

try:
    from memory_compression_sim import read_only_host_inspection
except Exception:
    read_only_host_inspection = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Color Tokens & Themes (Light matches the presentation deck; Dark option)
# ---------------------------------------------------------------------------
THEMES: dict[str, dict[str, str]] = {
    "light": {
        "bg": "#eef2f6",
        "card": "#ffffff",
        "surface_alt": "#f8fafc",
        "input_bg": "#f8fafc",
        "input_focus_bg": "#ffffff",
        "border": "#dce4ee",
        "border_strong": "#cbd5e1",
        "text": "#0f2a44",
        "text_muted": "#64748b",
        "navy": "#0f2a44",
        "blue": "#2563eb",
        "blue_hover": "#1d4ed8",
        "blue_soft": "#eff6ff",
        "teal": "#0d9488",
        "teal_soft": "#e6f6f4",
        "orange": "#f59e0b",
        "red": "#dc2626",
        "red_hover": "#b91c1c",
        "purple": "#7c3aed",
        "grey": "#94a3b8",
        "grid": "#e2e8f0",
        "tab_bg": "#e2e8f0",
        "tab_hover": "#cbd5e1",
        "scroll_thumb": "#cbd5e1",
        "scroll_hover": "#94a3b8",
        "win_highlight": "#ecfdf5",
        "table_alt": "#f8fafc",
        "table_sel": "#dbeafe",
        "chart_bg": "#ffffff",
    },
    "dark": {
        "bg": "#0b1220",
        "card": "#121d30",
        "surface_alt": "#16233a",
        "input_bg": "#18263e",
        "input_focus_bg": "#1d2e4a",
        "border": "#22334d",
        "border_strong": "#2f4466",
        "text": "#e2e8f0",
        "text_muted": "#94a3b8",
        "navy": "#0f2a44",
        "blue": "#3b82f6",
        "blue_hover": "#2563eb",
        "blue_soft": "#172a4a",
        "teal": "#14b8a6",
        "teal_soft": "#102e34",
        "orange": "#fbbf24",
        "red": "#ef4444",
        "red_hover": "#dc2626",
        "purple": "#a78bfa",
        "grey": "#64748b",
        "grid": "#24344d",
        "tab_bg": "#18263e",
        "tab_hover": "#243859",
        "scroll_thumb": "#334155",
        "scroll_hover": "#475569",
        "win_highlight": "#102f2b",
        "table_alt": "#152238",
        "table_sel": "#1e3a5f",
        "chart_bg": "#121d30",
    },
}

PLAIN_FMT = FuncFormatter(lambda v, _: f"{v:g}")


def codec_color(codec_key: str, theme: dict[str, str]) -> str:
    return {
        "lz4": theme["purple"],
        "zstd": theme["teal"],
        "zlib": theme["blue"],
        "brotli": "#0284c7",
        "bz2": theme["orange"],
        "lzma": theme["red"],
    }.get(codec_key, theme["blue"])


# ---------------------------------------------------------------------------
# Compression Codec Registry (Python 3.10–3.14+ cross-distro compatible)
# ---------------------------------------------------------------------------
@dataclass
class CodecBackend:
    key: str
    display_name: str
    min_level: int
    max_level: int
    default_level: int
    is_heavy: bool
    source: str
    make_pair: Callable[[int], tuple[Callable[[bytes], bytes], Callable[[bytes], bytes]]]


def discover_codecs() -> dict[str, CodecBackend]:
    """Discover all available compression backends in the current Python runtime."""
    backends: dict[str, CodecBackend] = {}

    # Optional LZ4 (block)
    try:
        import lz4.block as _lz4_block  # type: ignore

        def _make_lz4(level: int) -> tuple[Callable[[bytes], bytes], Callable[[bytes], bytes]]:
            if level <= 0:
                return (
                    lambda b: _lz4_block.compress(b),
                    lambda b: _lz4_block.decompress(b),
                )
            return (
                lambda b, lvl=level: _lz4_block.compress(b, mode="high_compression", compression=lvl),
                lambda b: _lz4_block.decompress(b),
            )

        backends["lz4"] = CodecBackend(
            key="lz4",
            display_name="lz4",
            min_level=0,
            max_level=12,
            default_level=0,
            is_heavy=False,
            source="lz4.block",
            make_pair=_make_lz4,
        )
    except ImportError:
        pass

    # Zstandard: PEP 784 stdlib (3.14+) -> zstandard -> pyzstd
    zstd_loaded = False
    try:
        import compression.zstd as _stdlib_zstd  # type: ignore

        def _make_stdlib_zstd(level: int) -> tuple[Callable[[bytes], bytes], Callable[[bytes], bytes]]:
            return (
                lambda b, lvl=level: _stdlib_zstd.compress(b, level=lvl),
                lambda b: _stdlib_zstd.decompress(b),
            )

        ver = getattr(_stdlib_zstd, "zstd_version", "")
        backends["zstd"] = CodecBackend(
            key="zstd",
            display_name="zstd",
            min_level=1,
            max_level=22,
            default_level=3,
            is_heavy=False,
            source=f"stdlib compression.zstd {ver}".strip(),
            make_pair=_make_stdlib_zstd,
        )
        zstd_loaded = True
    except ImportError:
        pass

    if not zstd_loaded:
        try:
            import zstandard as _ext_zstd  # type: ignore

            def _make_ext_zstd(level: int) -> tuple[Callable[[bytes], bytes], Callable[[bytes], bytes]]:
                cctx = _ext_zstd.ZstdCompressor(level=level)
                dctx = _ext_zstd.ZstdDecompressor()
                return (
                    lambda b, _c=cctx: _c.compress(b),
                    lambda b, _d=dctx: _d.decompress(b),
                )

            backends["zstd"] = CodecBackend(
                key="zstd",
                display_name="zstd",
                min_level=1,
                max_level=22,
                default_level=3,
                is_heavy=False,
                source=f"zstandard {getattr(_ext_zstd, '__version__', '')}".strip(),
                make_pair=_make_ext_zstd,
            )
            zstd_loaded = True
        except ImportError:
            pass

    if not zstd_loaded:
        try:
            import pyzstd as _pyzstd  # type: ignore

            def _make_pyzstd(level: int) -> tuple[Callable[[bytes], bytes], Callable[[bytes], bytes]]:
                return (
                    lambda b, lvl=level: _pyzstd.compress(b, lvl),
                    lambda b: _pyzstd.decompress(b),
                )

            backends["zstd"] = CodecBackend(
                key="zstd",
                display_name="zstd",
                min_level=1,
                max_level=22,
                default_level=3,
                is_heavy=False,
                source=f"pyzstd {getattr(_pyzstd, '__version__', '')}".strip(),
                make_pair=_make_pyzstd,
            )
        except ImportError:
            pass

    # stdlib zlib
    backends["zlib"] = CodecBackend(
        key="zlib",
        display_name="zlib",
        min_level=1,
        max_level=9,
        default_level=6,
        is_heavy=False,
        source=f"stdlib zlib ({zlib.ZLIB_VERSION})",
        make_pair=lambda lvl: (
            lambda b, _l=lvl: zlib.compress(b, level=_l),
            lambda b: zlib.decompress(b),
        ),
    )

    # Optional brotli
    try:
        import brotli as _brotli  # type: ignore

        backends["brotli"] = CodecBackend(
            key="brotli",
            display_name="brotli",
            min_level=0,
            max_level=11,
            default_level=4,
            is_heavy=True,
            source="brotli",
            make_pair=lambda lvl: (
                lambda b, _l=lvl: _brotli.compress(b, quality=_l),
                lambda b: _brotli.decompress(b),
            ),
        )
    except ImportError:
        pass

    # stdlib bz2
    backends["bz2"] = CodecBackend(
        key="bz2",
        display_name="bz2",
        min_level=1,
        max_level=9,
        default_level=9,
        is_heavy=True,
        source="stdlib bz2",
        make_pair=lambda lvl: (
            lambda b, _l=lvl: bz2.compress(b, compresslevel=_l),
            lambda b: bz2.decompress(b),
        ),
    )

    # stdlib lzma
    backends["lzma"] = CodecBackend(
        key="lzma",
        display_name="lzma",
        min_level=0,
        max_level=9,
        default_level=6,
        is_heavy=True,
        source="stdlib lzma",
        make_pair=lambda lvl: (
            lambda b, _l=lvl: lzma.compress(b, preset=_l),
            lambda b: lzma.decompress(b),
        ),
    )

    return backends


# ---------------------------------------------------------------------------
# Synthetic Data Generators & Math Helpers
# ---------------------------------------------------------------------------
def round_up(val: int, quantum: int) -> int:
    if quantum <= 1:
        return val
    return ((val + quantum - 1) // quantum) * quantum


def format_bytes(n: float) -> str:
    if n < 1024:
        return f"{n:,.0f} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.2f} KiB"
    if n < 1024 * 1024 * 1024:
        return f"{n / (1024 * 1024):.2f} MiB"
    return f"{n / (1024 * 1024 * 1024):.2f} GiB"


def _format_bytes_compact(n: float) -> str:
    if n == 0:
        return "0"
    if n < 1024:
        return f"{n:.0f} B"
    if n < 1024 * 1024:
        val = n / 1024
        return f"{val:g} KiB" if abs(val - round(val)) < 1e-2 else f"{val:.1f} KiB"
    val = n / (1024 * 1024)
    return f"{val:g} MiB" if abs(val - round(val)) < 1e-2 else f"{val:.2f} MiB"


def compute_shannon_entropy(chunks: list[bytes], exact_limit_bytes: int = 8 * 1024 * 1024) -> float:
    """
    Empirical byte-level Shannon entropy in bits/byte (0.0 .. 8.0).
    Uses exact C-level counting over the full dataset up to 8 MiB, and
    uniformly strided sampling across the entire dataset above 8 MiB
    (avoiding prefix bias on heterogeneous files or mixed single-block buffers).
    """
    total_len = sum(len(c) for c in chunks)
    if total_len == 0:
        return 0.0

    counts = [0] * 256
    sampled_total = 0

    if total_len <= exact_limit_bytes:
        for c in chunks:
            if not c:
                continue
            for b_val in range(256):
                cnt = c.count(b_val)
                if cnt:
                    counts[b_val] += cnt
            sampled_total += len(c)
    else:
        # Uniformly strided 32 KiB windows across the full byte stream (~2 MiB total sample)
        target_windows = 64
        window_size = 32 * 1024
        if len(chunks) >= target_windows:
            step = len(chunks) / target_windows
            for i in range(target_windows):
                piece = chunks[int(i * step)][:window_size]
                for b_val in range(256):
                    cnt = piece.count(b_val)
                    if cnt:
                        counts[b_val] += cnt
                sampled_total += len(piece)
        else:
            # Few very large chunks (e.g., 1 large single block): stride inside each chunk
            for c in chunks:
                if not c:
                    continue
                win_for_chunk = max(1, int(round(target_windows * (len(c) / total_len))))
                stride = max(1, len(c) // win_for_chunk)
                for w_i in range(win_for_chunk):
                    start = min(w_i * stride, max(0, len(c) - window_size))
                    piece = c[start : start + window_size]
                    for b_val in range(256):
                        cnt = piece.count(b_val)
                        if cnt:
                            counts[b_val] += cnt
                    sampled_total += len(piece)

    if sampled_total == 0:
        return 0.0
    ent = 0.0
    for cnt in counts:
        if cnt:
            p = cnt / sampled_total
            ent -= p * math.log2(p)
    return ent


def _gen_zero_chunk(size: int, _idx: int, _seed: int) -> bytes:
    return b"\x00" * size


def _gen_repeated_text_chunk(size: int, idx: int, _seed: int) -> bytes:
    services = ("auth-gw", "kv-cache", "sched-api", "ingest-worker", "pg-pool", "tls-proxy")
    paths = ("/v1/session", "/v1/metrics", "/v2/events/batch", "/healthz", "/v1/query", "/v2/blobs")
    statuses = (200, 200, 200, 201, 204, 304, 429, 503)
    levels = ("INFO", "INFO", "INFO", "DEBUG", "WARN")
    regions = ("us-east", "eu-west", "ap-south")

    parts: list[bytes] = []
    cur = 0
    line_no = 0
    base_ts = 1795166400 + idx * 37
    while cur < size:
        svc = services[(idx + line_no) % len(services)]
        path = paths[(idx * 3 + line_no) % len(paths)]
        status = statuses[(idx + line_no * 5) % len(statuses)]
        lvl = levels[(idx + line_no) % len(levels)]
        reg = regions[(idx + line_no // 4) % len(regions)]
        lat_ms = 4 + ((idx * 7 + line_no * 13) % 45)
        req_id = f"{(idx * 97 + line_no * 31) & 0xFFFF:04x}"
        uid = 1000 + ((idx * 11 + line_no * 3) % 120)
        bytes_tx = 256 + ((line_no * 64 + idx * 16) % 2048)
        line = (
            f'{{"ts":{base_ts + line_no},"lvl":"{lvl}","svc":"{svc}","reg":"{reg}",'
            f'"req":"{req_id}","uid":{uid},"path":"{path}","code":{status},'
            f'"ms":{lat_ms},"bytes":{bytes_tx}}}\n'
        ).encode("ascii")
        parts.append(line)
        cur += len(line)
        line_no += 1
    return b"".join(parts)[:size]


_REC_STRUCT = struct.Struct("<QIfffhHI")  # 32 bytes per record


def _gen_structured_numeric_chunk(size: int, idx: int, _seed: int) -> bytes:
    n_recs = (size + _REC_STRUCT.size - 1) // _REC_STRUCT.size
    buf = bytearray(n_recs * _REC_STRUCT.size)
    base_ms = 1795166400000 + idx * 128000
    sensor_base = (idx % 16) * 100
    offset = 0
    for r_idx in range(n_recs):
        ts_ms = base_ms + r_idx * 1000
        sid = sensor_base + (r_idx % 8)
        temp = round(21.5 + 0.05 * ((idx + r_idx) % 40), 2)
        volt = round(3.30 + 0.01 * ((r_idx % 10) - 5), 3)
        press = round(101.25 + 0.02 * ((idx * 3 + r_idx) % 25), 2)
        delta_mv = ((r_idx * 7 + idx) % 21) - 10
        flags = (r_idx & 0x3) | ((idx & 0x7) << 4)
        seq_tag = ((idx << 8) | r_idx) & 0xFFFFFFFF
        _REC_STRUCT.pack_into(buf, offset, ts_ms, sid, temp, volt, press, delta_mv, flags, seq_tag)
        offset += _REC_STRUCT.size
    return bytes(buf[:size])


def _gen_high_entropy_chunk(size: int, idx: int, seed: int) -> bytes:
    if size <= 4096:
        n_hashes = (size + 31) // 32
        parts = [
            hashlib.sha256(f"entropy-{seed}-{idx}-{c}".encode("ascii")).digest()
            for c in range(n_hashes)
        ]
        return b"".join(parts)[:size]
    rng = random.Random(f"entropy-{seed}-{idx}")
    return rng.randbytes(size)


def _gen_entropy_gotcha_chunk(size: int, _idx: int, _seed: int) -> bytes:
    pattern = bytes(range(256))
    reps = (size // 256) + 1
    return (pattern * reps)[:size]


@dataclass
class WorkloadConfig:
    source_kind: str
    total_bytes: int
    page_by_page: bool
    page_size: int
    seed: int
    mix_zero_pct: int = 15
    mix_text_pct: int = 35
    mix_numeric_pct: int = 30
    mix_random_pct: int = 20
    file_path: str = ""
    file_use_full: bool = True
    custom_text: str = ""
    custom_text_exact: bool = False


@dataclass
class CodecRunSpec:
    codec_key: str
    level: int
    label: str


@dataclass
class PoolConfig:
    budget_mib: float = 64.0
    slot_quantum_bytes: int = 64
    metadata_bytes: int = 64
    bypass_enabled: bool = True
    bypass_threshold_pct: float = 87.5


@dataclass
class BenchmarkRow:
    codec_key: str
    level: int
    label: str
    chunks_tested: int
    repeats: int
    total_orig_bytes: int
    total_comp_bytes: int
    mean_orig_bytes: float
    mean_comp_bytes: float
    min_comp_bytes: int
    max_comp_bytes: int
    compression_ratio: float
    space_savings_pct: float
    mean_comp_us: float
    median_comp_us: float
    p95_comp_us: float
    mean_decomp_us: float
    median_decomp_us: float
    p95_decomp_us: float
    comp_throughput_mbps: float
    decomp_throughput_mbps: float
    verified: bool
    bypassed_pct: float
    pool_pages_with_bypass: int
    pool_mib_with_bypass: float
    pool_mult_with_bypass: float
    pool_pages_no_bypass: int
    pool_mib_no_bypass: float
    pool_mult_no_bypass: float
    cpu_ms_per_mib_gained: float | None


def build_chunks(cfg: WorkloadConfig, cancel_cb: Callable[[], bool]) -> tuple[list[bytes], str]:
    """Generate or load byte chunks according to WorkloadConfig."""
    if cfg.source_kind == "file":
        p = Path(cfg.file_path)
        if not p.is_file():
            raise FileNotFoundError(f"Selected file does not exist: {cfg.file_path}")
        raw = p.read_bytes()
        if not raw:
            raise ValueError("Selected file is empty (0 bytes).")
        if not cfg.file_use_full and len(raw) > cfg.total_bytes:
            raw = raw[: cfg.total_bytes]
        desc = f"File: {p.name} ({format_bytes(len(raw))})"
        chunks = [raw[i : i + cfg.page_size] for i in range(0, len(raw), cfg.page_size)] if cfg.page_by_page else [raw]
        return chunks, desc

    if cfg.source_kind == "custom_text":
        raw_txt = cfg.custom_text.encode("utf-8")
        if not raw_txt:
            raise ValueError("Custom text input is empty. Type or paste some text first.")
        if cfg.custom_text_exact:
            raw = raw_txt
        else:
            reps = (cfg.total_bytes // len(raw_txt)) + 1
            raw = (raw_txt * reps)[: cfg.total_bytes]
        desc = f"Custom text ({format_bytes(len(raw))})"
        chunks = [raw[i : i + cfg.page_size] for i in range(0, len(raw), cfg.page_size)] if cfg.page_by_page else [raw]
        return chunks, desc

    total = max(1, cfg.total_bytes)
    psize = max(64, cfg.page_size)
    # Generate using identical page-granularity units for both Page-by-Page and Single-Block
    # so switching modes compares the exact same byte stream apples-to-apples (zero tiling artifact).
    n_full, rem = divmod(total, psize)
    unit_sizes = [psize] * n_full + ([rem] if rem else [])

    generators = {
        "all_zero": _gen_zero_chunk,
        "repeated_text": _gen_repeated_text_chunk,
        "structured_numeric": _gen_structured_numeric_chunk,
        "high_entropy": _gen_high_entropy_chunk,
        "entropy_gotcha": _gen_entropy_gotcha_chunk,
    }

    if cfg.source_kind in generators:
        gen = generators[cfg.source_kind]
        chunks: list[bytes] = []
        for idx, sz in enumerate(unit_sizes):
            if idx % 64 == 0 and cancel_cb():
                raise InterruptedError("Cancelled during dataset generation.")
            chunks.append(gen(sz, idx, cfg.seed))
        label_map = {
            "all_zero": "All-Zero",
            "repeated_text": "Repeated JSON Text",
            "structured_numeric": "Structured Numeric",
            "high_entropy": "High-Entropy Random",
            "entropy_gotcha": "Entropy Gotcha (0..255 repeated)",
        }
        if not cfg.page_by_page:
            return [b"".join(chunks)], f"Synthetic: {label_map[cfg.source_kind]} (single block)"
        return chunks, f"Synthetic: {label_map[cfg.source_kind]}"

    if cfg.source_kind == "mixed_realistic":
        weights = [15, 35, 30, 20]
        mix_label = "Mixed Realistic (15/35/30/20)"
    else:
        weights = [cfg.mix_zero_pct, cfg.mix_text_pct, cfg.mix_numeric_pct, cfg.mix_random_pct]
        if sum(weights) <= 0:
            raise ValueError("Custom mix percentages cannot all be 0%.")
        mix_label = f"Custom Mix ({weights[0]}/{weights[1]}/{weights[2]}/{weights[3]})"

    w_sum = sum(weights)
    fracs = [w / w_sum for w in weights]
    kind_fns = [
        _gen_zero_chunk,
        _gen_repeated_text_chunk,
        _gen_structured_numeric_chunk,
        _gen_high_entropy_chunk,
    ]
    rng = random.Random(cfg.seed)

    if len(unit_sizes) > 1:
        n_chunks = len(unit_sizes)
        counts = [int(round(n_chunks * f)) for f in fracs]
        diff = n_chunks - sum(counts)
        largest_i = max(range(4), key=lambda i: weights[i])
        counts[largest_i] = max(0, counts[largest_i] + diff)

        kind_sequence: list[int] = []
        for k_idx, cnt in enumerate(counts):
            kind_sequence.extend([k_idx] * cnt)
        rng.shuffle(kind_sequence)

        chunks = []
        for idx, (sz, k_idx) in enumerate(zip(unit_sizes, kind_sequence)):
            if idx % 64 == 0 and cancel_cb():
                raise InterruptedError("Cancelled during dataset generation.")
            chunks.append(kind_fns[k_idx](sz, idx, cfg.seed))
        if not cfg.page_by_page:
            return [b"".join(chunks)], f"Synthetic: {mix_label} (single block)"
        return chunks, f"Synthetic: {mix_label}"

    # Very small buffer (<= 1 page): compose proportional byte segments
    seg_sizes = [int(round(total * f)) for f in fracs]
    diff = total - sum(seg_sizes)
    largest_i = max(range(4), key=lambda i: weights[i])
    seg_sizes[largest_i] = max(0, seg_sizes[largest_i] + diff)
    segments = [kind_fns[k_idx](sz, k_idx, cfg.seed) for k_idx, sz in enumerate(seg_sizes) if sz > 0]
    suffix = " (single block)" if not cfg.page_by_page else ""
    return [b"".join(segments)], f"Synthetic: {mix_label}{suffix}"


def percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * (pct / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


def compute_pool_metrics(
    orig_lens: list[int],
    comp_lens: list[int],
    mean_comp_us: float,
    pool: PoolConfig,
) -> dict:
    budget_bytes = pool.budget_mib * 1024.0 * 1024.0
    mean_orig = sum(orig_lens) / len(orig_lens)

    with_bypass_slots: list[int] = []
    no_bypass_slots: list[int] = []
    bypass_count = 0

    for olen, clen in zip(orig_lens, comp_lens):
        thresh = int(olen * (pool.bypass_threshold_pct / 100.0))
        naive_slot = round_up(clen, pool.slot_quantum_bytes) + pool.metadata_bytes
        no_bypass_slots.append(naive_slot)

        if pool.bypass_enabled and (clen >= thresh or naive_slot >= olen):
            with_bypass_slots.append(olen)
            bypass_count += 1
        else:
            with_bypass_slots.append(naive_slot)

    mean_slot_wb = sum(with_bypass_slots) / len(with_bypass_slots)
    mean_slot_nb = sum(no_bypass_slots) / len(no_bypass_slots)

    pages_wb = budget_bytes / mean_slot_wb
    pages_nb = budget_bytes / mean_slot_nb
    mib_wb = (pages_wb * mean_orig) / (1024.0 * 1024.0)
    mib_nb = (pages_nb * mean_orig) / (1024.0 * 1024.0)
    mult_wb = mib_wb / pool.budget_mib
    mult_nb = mib_nb / pool.budget_mib

    net_mib_gained = mib_wb - pool.budget_mib
    if net_mib_gained > 0.05:
        total_comp_ms = (pages_wb * mean_comp_us) / 1000.0
        cpu_ms_per_mib = total_comp_ms / net_mib_gained
    else:
        cpu_ms_per_mib = None

    return {
        "bypassed_pct": (bypass_count / len(orig_lens)) * 100.0,
        "pool_pages_with_bypass": round(pages_wb),
        "pool_mib_with_bypass": round(mib_wb, 2),
        "pool_mult_with_bypass": round(mult_wb, 3),
        "pool_pages_no_bypass": round(pages_nb),
        "pool_mib_no_bypass": round(mib_nb, 2),
        "pool_mult_no_bypass": round(mult_nb, 3),
        "cpu_ms_per_mib_gained": round(cpu_ms_per_mib, 3) if cpu_ms_per_mib is not None else None,
    }


# ---------------------------------------------------------------------------
# Background Worker (QThread)
# ---------------------------------------------------------------------------
class BenchmarkWorker(QtCore.QObject):
    progress = QtCore.Signal(int, str)
    finished = QtCore.Signal(dict)
    failed = QtCore.Signal(str)

    def __init__(
        self,
        workload: WorkloadConfig,
        specs: list[CodecRunSpec],
        backends: dict[str, CodecBackend],
        repeats: int,
        cap_heavy_repeats: bool,
        pool: PoolConfig,
    ) -> None:
        super().__init__()
        self.workload = workload
        self.specs = specs
        self.backends = backends
        self.repeats = repeats
        self.cap_heavy_repeats = cap_heavy_repeats
        self.pool = pool
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def _is_cancelled(self) -> bool:
        return self._cancelled

    @QtCore.Slot()
    def run(self) -> None:
        try:
            self.progress.emit(2, "Building workload dataset...")
            chunks, desc = build_chunks(self.workload, self._is_cancelled)
            if self._cancelled:
                self.failed.emit("Benchmark cancelled.")
                return

            entropy = compute_shannon_entropy(chunks)
            orig_lens = [len(c) for c in chunks]
            total_orig = sum(orig_lens)
            mean_orig = total_orig / len(chunks)

            rows: list[BenchmarkRow] = []
            raw_comp_lens_map: dict[str, list[int]] = {}
            total_steps = max(1, len(self.specs))

            for s_idx, spec in enumerate(self.specs):
                if self._cancelled:
                    self.failed.emit("Benchmark cancelled.")
                    return

                backend = self.backends[spec.codec_key]
                comp_fn, decomp_fn = backend.make_pair(spec.level)
                eff_repeats = self.repeats
                if self.cap_heavy_repeats and backend.is_heavy:
                    eff_repeats = min(eff_repeats, 2 if spec.codec_key != "lzma" else 1)
                if backend.is_heavy and total_orig >= 4 * 1024 * 1024:
                    eff_repeats = 1

                base_pct = int(5 + (s_idx / total_steps) * 90)
                self.progress.emit(base_pct, f"Verifying {spec.label} ({len(chunks):,} chunk(s))...")

                compressed_chunks: list[bytes] = []
                verified = True
                for c_idx, chunk in enumerate(chunks):
                    if c_idx % 32 == 0 and self._cancelled:
                        self.failed.emit("Benchmark cancelled.")
                        return
                    comp = comp_fn(chunk)
                    compressed_chunks.append(comp)
                    if decomp_fn(comp) != chunk:
                        verified = False

                comp_lens = [len(c) for c in compressed_chunks]
                raw_comp_lens_map[spec.label] = comp_lens
                total_comp = sum(comp_lens)
                mean_comp = total_comp / len(comp_lens)
                ratio = total_orig / total_comp if total_comp > 0 else 0.0
                savings_pct = (1.0 - (total_comp / total_orig)) * 100.0 if total_orig > 0 else 0.0

                comp_times_us: list[float] = []
                decomp_times_us: list[float] = []
                # Measure every chunk up to 16,384 chunks; above that, use batch timing for exact
                # mean/throughput plus an evenly strided 2,048-chunk sample for true median/p95.
                measure_each = len(chunks) <= 16384

                self.progress.emit(
                    min(95, base_pct + int(30 / total_steps)),
                    f"Benchmarking {spec.label} compress ({eff_repeats}×)...",
                )
                t_comp_start = time.perf_counter_ns()
                for _ in range(eff_repeats):
                    if self._cancelled:
                        self.failed.emit("Benchmark cancelled.")
                        return
                    if measure_each:
                        for c_idx, chunk in enumerate(chunks):
                            if c_idx % 128 == 0 and self._cancelled:
                                self.failed.emit("Benchmark cancelled.")
                                return
                            t0 = time.perf_counter_ns()
                            _ = comp_fn(chunk)
                            t1 = time.perf_counter_ns()
                            comp_times_us.append((t1 - t0) / 1000.0)
                    else:
                        for c_idx, chunk in enumerate(chunks):
                            if c_idx % 256 == 0 and self._cancelled:
                                self.failed.emit("Benchmark cancelled.")
                                return
                            _ = comp_fn(chunk)
                t_comp_end = time.perf_counter_ns()

                self.progress.emit(
                    min(97, base_pct + int(60 / total_steps)),
                    f"Benchmarking {spec.label} decompress ({eff_repeats}×)...",
                )
                t_dec_start = time.perf_counter_ns()
                for _ in range(eff_repeats):
                    if self._cancelled:
                        self.failed.emit("Benchmark cancelled.")
                        return
                    if measure_each:
                        for c_idx, cbuf in enumerate(compressed_chunks):
                            if c_idx % 128 == 0 and self._cancelled:
                                self.failed.emit("Benchmark cancelled.")
                                return
                            t0 = time.perf_counter_ns()
                            _ = decomp_fn(cbuf)
                            t1 = time.perf_counter_ns()
                            decomp_times_us.append((t1 - t0) / 1000.0)
                    else:
                        for c_idx, cbuf in enumerate(compressed_chunks):
                            if c_idx % 256 == 0 and self._cancelled:
                                self.failed.emit("Benchmark cancelled.")
                                return
                            _ = decomp_fn(cbuf)
                t_dec_end = time.perf_counter_ns()

                total_calls = eff_repeats * len(chunks)
                if measure_each:
                    sum_c_us = max(sum(comp_times_us), 1e-6)
                    sum_d_us = max(sum(decomp_times_us), 1e-6)
                    mean_c_us = sum_c_us / len(comp_times_us)
                    mean_d_us = sum_d_us / len(decomp_times_us)
                    comp_times_us.sort()
                    decomp_times_us.sort()
                    med_c_us = statistics.median(comp_times_us)
                    p95_c_us = percentile(comp_times_us, 95)
                    med_d_us = statistics.median(decomp_times_us)
                    p95_d_us = percentile(decomp_times_us, 95)
                    # Exact mathematical consistency: decimal MB/s = total_bytes / total_measured_us
                    comp_mbps = (total_orig * eff_repeats) / sum_c_us
                    decomp_mbps = (total_orig * eff_repeats) / sum_d_us
                else:
                    comp_elapsed_us = max((t_comp_end - t_comp_start) / 1000.0, 1e-6)
                    dec_elapsed_us = max((t_dec_end - t_dec_start) / 1000.0, 1e-6)
                    mean_c_us = comp_elapsed_us / total_calls
                    mean_d_us = dec_elapsed_us / total_calls
                    comp_mbps = (total_orig * eff_repeats) / comp_elapsed_us
                    decomp_mbps = (total_orig * eff_repeats) / dec_elapsed_us
                    # True strided per-chunk sample (2,048 chunks) for honest median & p95
                    step = len(chunks) / 2048.0
                    s_comp: list[float] = []
                    s_dec: list[float] = []
                    for i in range(2048):
                        idx_s = int(i * step)
                        t0 = time.perf_counter_ns()
                        _ = comp_fn(chunks[idx_s])
                        t1 = time.perf_counter_ns()
                        s_comp.append((t1 - t0) / 1000.0)
                        t2 = time.perf_counter_ns()
                        _ = decomp_fn(compressed_chunks[idx_s])
                        t3 = time.perf_counter_ns()
                        s_dec.append((t3 - t2) / 1000.0)
                    s_comp.sort()
                    s_dec.sort()
                    med_c_us = statistics.median(s_comp)
                    p95_c_us = percentile(s_comp, 95)
                    med_d_us = statistics.median(s_dec)
                    p95_d_us = percentile(s_dec, 95)

                pool_m = compute_pool_metrics(orig_lens, comp_lens, mean_c_us, self.pool)

                rows.append(
                    BenchmarkRow(
                        codec_key=spec.codec_key,
                        level=spec.level,
                        label=spec.label,
                        chunks_tested=len(chunks),
                        repeats=eff_repeats,
                        total_orig_bytes=total_orig,
                        total_comp_bytes=total_comp,
                        mean_orig_bytes=round(mean_orig, 2),
                        mean_comp_bytes=round(mean_comp, 2),
                        min_comp_bytes=min(comp_lens),
                        max_comp_bytes=max(comp_lens),
                        compression_ratio=round(ratio, 3),
                        space_savings_pct=round(savings_pct, 2),
                        mean_comp_us=round(mean_c_us, 3),
                        median_comp_us=round(med_c_us, 3),
                        p95_comp_us=round(p95_c_us, 3),
                        mean_decomp_us=round(mean_d_us, 3),
                        median_decomp_us=round(med_d_us, 3),
                        p95_decomp_us=round(p95_d_us, 3),
                        comp_throughput_mbps=round(comp_mbps, 2),
                        decomp_throughput_mbps=round(decomp_mbps, 2),
                        verified=verified,
                        bypassed_pct=round(pool_m["bypassed_pct"], 2),
                        pool_pages_with_bypass=pool_m["pool_pages_with_bypass"],
                        pool_mib_with_bypass=pool_m["pool_mib_with_bypass"],
                        pool_mult_with_bypass=pool_m["pool_mult_with_bypass"],
                        pool_pages_no_bypass=pool_m["pool_pages_no_bypass"],
                        pool_mib_no_bypass=pool_m["pool_mib_no_bypass"],
                        pool_mult_no_bypass=pool_m["pool_mult_no_bypass"],
                        cpu_ms_per_mib_gained=pool_m["cpu_ms_per_mib_gained"],
                    )
                )

            self.progress.emit(100, "Done.")
            self.finished.emit({
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "python_version": platform.python_version(),
                "workload_description": desc,
                "workload": asdict(self.workload),
                "pool": asdict(self.pool),
                "total_orig_bytes": total_orig,
                "chunks_tested": len(chunks),
                "shannon_entropy_bpb": round(entropy, 3),
                "orig_lens": orig_lens,
                "comp_lens_map": raw_comp_lens_map,
                "rows": rows,
            })
        except InterruptedError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:
            self.failed.emit(f"{exc.__class__.__name__}: {exc}")


# ---------------------------------------------------------------------------
# UI Helper Widgets
# ---------------------------------------------------------------------------
def add_subtle_shadow(widget: QtWidgets.QWidget, blur: int = 16, y_off: int = 2, alpha: int = 22) -> None:
    eff = QtWidgets.QGraphicsDropShadowEffect(widget)
    eff.setBlurRadius(blur)
    eff.setOffset(0, y_off)
    eff.setColor(QtGui.QColor(15, 42, 68, alpha))
    widget.setGraphicsEffect(eff)


class SidebarCard(QtWidgets.QFrame):
    """Clean elevated card replacing boxy QGroupBox borders."""

    def __init__(self, step_num: str, title: str, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sidebarCard")
        self.outer = QtWidgets.QVBoxLayout(self)
        self.outer.setContentsMargins(14, 12, 14, 14)
        self.outer.setSpacing(8)

        hdr = QtWidgets.QHBoxLayout()
        hdr.setSpacing(8)
        badge = QtWidgets.QLabel(step_num)
        badge.setObjectName("stepBadge")
        badge.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        badge.setFixedSize(22, 22)
        title_lbl = QtWidgets.QLabel(title)
        title_lbl.setObjectName("cardTitle")
        hdr.addWidget(badge)
        hdr.addWidget(title_lbl, 1)
        self.outer.addLayout(hdr)

        divider = QtWidgets.QFrame()
        divider.setObjectName("cardDivider")
        divider.setFrameShape(QtWidgets.QFrame.Shape.HLine)
        divider.setFixedHeight(1)
        self.outer.addWidget(divider)

        self.body = QtWidgets.QVBoxLayout()
        self.body.setContentsMargins(0, 2, 0, 0)
        self.body.setSpacing(7)
        self.outer.addLayout(self.body)


class ChartPanel(QtWidgets.QWidget):
    def __init__(self, slug: str, placeholder: str, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.slug = slug
        self.placeholder = placeholder
        self.figure = Figure(figsize=(9, 5), dpi=110, facecolor="white")
        self.canvas = FigureCanvasQTAgg(self.figure)
        self.toolbar = NavigationToolbar2QT(self.canvas, self)
        self.toolbar.setObjectName("chartToolbar")
        self.toolbar.setIconSize(QtCore.QSize(18, 18))

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 10)
        layout.setSpacing(6)
        layout.addWidget(self.toolbar)
        layout.addWidget(self.canvas, 1)

    def clear_with_placeholder(self, theme: dict[str, str]) -> None:
        self.figure.clear()
        self.figure.patch.set_facecolor(theme["chart_bg"])
        ax = self.figure.add_subplot(111)
        ax.set_facecolor(theme["chart_bg"])
        ax.set_axis_off()
        ax.text(
            0.5, 0.5, self.placeholder,
            ha="center", va="center", fontsize=12.5, color=theme["text_muted"],
        )
        self.canvas.draw_idle()


class NumericTableItem(QtWidgets.QTableWidgetItem):
    def __init__(self, text: str, sort_value: float) -> None:
        super().__init__(text)
        self._sort_value = sort_value

    def __lt__(self, other: QtWidgets.QTableWidgetItem) -> bool:
        if isinstance(other, NumericTableItem):
            return self._sort_value < other._sort_value
        return super().__lt__(other)


def _paint_spinbox_symbols(widget: QtWidgets.QAbstractSpinBox) -> None:
    """Paint crisp anti-aliased '+' (increase) and '−' (decrease) glyphs onto spinbox buttons."""
    opt = QtWidgets.QStyleOptionSpinBox()
    widget.initStyleOption(opt)
    up_rect = widget.style().subControlRect(
        QtWidgets.QStyle.ComplexControl.CC_SpinBox,
        opt,
        QtWidgets.QStyle.SubControl.SC_SpinBoxUp,
        widget,
    )
    down_rect = widget.style().subControlRect(
        QtWidgets.QStyle.ComplexControl.CC_SpinBox,
        opt,
        QtWidgets.QStyle.SubControl.SC_SpinBoxDown,
        widget,
    )
    painter = QtGui.QPainter(widget)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    color = widget.palette().color(QtGui.QPalette.ColorRole.Text)
    if not widget.isEnabled():
        color.setAlpha(95)
    pen = QtGui.QPen(
        color,
        1.7,
        QtCore.Qt.PenStyle.SolidLine,
        QtCore.Qt.PenCapStyle.RoundCap,
    )
    painter.setPen(pen)

    if up_rect.isValid():
        ux, uy = up_rect.center().x(), up_rect.center().y()
        painter.drawLine(QtCore.QPointF(ux - 3.5, uy), QtCore.QPointF(ux + 3.5, uy))
        painter.drawLine(QtCore.QPointF(ux, uy - 3.5), QtCore.QPointF(ux, uy + 3.5))
    if down_rect.isValid():
        dx, dy = down_rect.center().x(), down_rect.center().y()
        painter.drawLine(QtCore.QPointF(dx - 3.5, dy), QtCore.QPointF(dx + 3.5, dy))
    painter.end()


class CleanSpinBox(QtWidgets.QSpinBox):
    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        _paint_spinbox_symbols(self)


class CleanDoubleSpinBox(QtWidgets.QDoubleSpinBox):
    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        _paint_spinbox_symbols(self)


# ---------------------------------------------------------------------------
# Main Application Window
# ---------------------------------------------------------------------------
class CompressionBenchWindow(QtWidgets.QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Compressed Memory Benchmarker — zram / zswap Trade-Off Explorer")
        self.resize(1460, 900)
        self.setMinimumSize(1120, 700)

        self.theme_name = "light"
        self.backends = discover_codecs()
        self.last_result: dict | None = None
        self._worker_thread: QtCore.QThread | None = None
        self._worker: BenchmarkWorker | None = None
        self._codec_rows: list[dict] = []
        self._preset_buttons: list[tuple[QtWidgets.QPushButton, int, int]] = []

        self._build_ui()
        self._apply_theme("light")
        self._populate_default_codecs()
        self._update_size_summary()
        self._refresh_host_telemetry()

    @property
    def theme(self) -> dict[str, str]:
        return THEMES[self.theme_name]

    def _toggle_theme(self) -> None:
        self._apply_theme("dark" if self.theme_name == "light" else "light")

    def _apply_theme(self, name: str) -> None:
        self.theme_name = name
        t = THEMES[name]
        self.theme_btn.setText("☀  Light" if name == "dark" else "☾  Dark")

        self.setStyleSheet(f"""
            QMainWindow, QWidget {{
                background-color: {t["bg"]};
                color: {t["text"]};
                font-family: "Noto Sans", "Inter", "DejaVu Sans", "Liberation Sans", sans-serif;
                font-size: 13px;
            }}
            QLabel {{
                background: transparent;
                color: {t["text"]};
            }}
            QFrame#heroHeader {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 #0b1f35, stop:0.55 #0f2a44, stop:1 #0d4a55
                );
                border-radius: 12px;
            }}
            QLabel#envPill {{
                background-color: rgba(255, 255, 255, 0.11);
                color: #5eead4;
                border: 1px solid rgba(94, 234, 212, 0.30);
                border-radius: 14px;
                padding: 5px 12px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton#themeBtn {{
                background-color: rgba(255, 255, 255, 0.12);
                color: #f8fafc;
                border: 1px solid rgba(255, 255, 255, 0.22);
                border-radius: 14px;
                padding: 5px 12px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton#themeBtn:hover {{
                background-color: rgba(255, 255, 255, 0.22);
            }}
            QFrame#sidebarCard {{
                background-color: {t["card"]};
                border: 1px solid {t["border"]};
                border-radius: 11px;
            }}
            QLabel#stepBadge {{
                background-color: {t["blue_soft"]};
                color: {t["blue"]};
                border-radius: 11px;
                font-size: 11px;
                font-weight: 800;
            }}
            QLabel#cardTitle {{
                color: {t["text"]};
                font-size: 13px;
                font-weight: 700;
            }}
            QFrame#cardDivider {{
                background-color: {t["border"]};
                border: none;
            }}
            QFrame#actionBox {{
                background-color: {t["card"]};
                border: 1px solid {t["border"]};
                border-radius: 11px;
            }}
            QFrame#kpiCard, QFrame#kpiCardTeal, QFrame#kpiCardOrange, QFrame#kpiCardNavy {{
                background-color: {t["card"]};
                border: 1px solid {t["border"]};
                border-radius: 11px;
            }}
            QFrame#kpiCard {{ border-top: 4px solid {t["blue"]}; }}
            QFrame#kpiCardTeal {{ border-top: 4px solid {t["teal"]}; }}
            QFrame#kpiCardOrange {{ border-top: 4px solid {t["orange"]}; }}
            QFrame#kpiCardNavy {{ border-top: 4px solid {t["purple"] if name == "dark" else t["navy"]}; }}
            QLabel#kpiTitle {{
                color: {t["text_muted"]};
                font-size: 11px;
                font-weight: 700;
                letter-spacing: 0.4px;
            }}
            QLabel#kpiValue {{
                color: {t["text"]};
                font-size: 19px;
                font-weight: 800;
            }}
            QLabel#kpiSub {{
                color: {t["text_muted"]};
                font-size: 11px;
            }}
            QPushButton {{
                background-color: {t["surface_alt"]};
                border: 1px solid {t["border_strong"]};
                border-radius: 7px;
                padding: 5px 10px;
                color: {t["text"]};
                font-weight: 600;
                font-size: 12px;
            }}
            QPushButton:hover {{
                background-color: {t["blue_soft"]};
                border-color: {t["blue"]};
                color: {t["blue"]};
            }}
            QPushButton:disabled {{
                color: {t["text_muted"]};
                background-color: {t["surface_alt"]};
                border-color: {t["border"]};
            }}
            QPushButton[presetActive="true"] {{
                background-color: {t["blue_soft"]};
                border: 1.5px solid {t["blue"]};
                color: {t["blue"]};
            }}
            QPushButton#runBtn {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {t["blue"]}, stop:1 {t["teal"]});
                color: white;
                border: none;
                border-radius: 8px;
                padding: 10px 16px;
                font-size: 14px;
                font-weight: 700;
            }}
            QPushButton#runBtn:hover {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {t["blue_hover"]}, stop:1 {t["teal"]});
            }}
            QPushButton#runBtn:disabled {{
                background: {t["border_strong"]};
                color: {t["text_muted"]};
            }}
            QPushButton#cancelBtn {{
                background-color: {t["red"]};
                color: white;
                border: none;
                border-radius: 8px;
                padding: 10px 14px;
                font-size: 13px;
                font-weight: 700;
            }}
            QPushButton#cancelBtn:hover {{
                background-color: {t["red_hover"]};
            }}
            QPushButton#cancelBtn:disabled {{
                background-color: {t["border"]};
                color: {t["text_muted"]};
            }}
            QPushButton#removeRowBtn {{
                background: transparent;
                border: 1px solid transparent;
                border-radius: 5px;
                color: {t["text_muted"]};
                padding: 2px;
                font-weight: 700;
            }}
            QPushButton#removeRowBtn:hover {{
                background-color: rgba(220, 38, 38, 0.12);
                color: {t["red"]};
            }}
            QLineEdit, QComboBox, QPlainTextEdit {{
                background-color: {t["input_bg"]};
                border: 1px solid {t["border_strong"]};
                border-radius: 7px;
                padding: 5px 8px;
                color: {t["text"]};
                selection-background-color: {t["blue"]};
                selection-color: white;
            }}
            QSpinBox, QDoubleSpinBox {{
                background-color: {t["input_bg"]};
                border: 1px solid {t["border_strong"]};
                border-radius: 7px;
                padding: 5px 24px 5px 8px;
                color: {t["text"]};
                selection-background-color: {t["blue"]};
                selection-color: white;
            }}
            QSpinBox::up-button, QDoubleSpinBox::up-button {{
                subcontrol-origin: border;
                subcontrol-position: top right;
                width: 22px;
                border-left: 1px solid {t["border_strong"]};
                border-top-right-radius: 6px;
                background-color: {t["surface_alt"]};
            }}
            QSpinBox::down-button, QDoubleSpinBox::down-button {{
                subcontrol-origin: border;
                subcontrol-position: bottom right;
                width: 22px;
                border-left: 1px solid {t["border_strong"]};
                border-top: 1px solid {t["border_strong"]};
                border-bottom-right-radius: 6px;
                background-color: {t["surface_alt"]};
            }}
            QSpinBox::up-button:hover, QSpinBox::down-button:hover,
            QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {{
                background-color: {t["blue_soft"]};
            }}
            QSpinBox::up-arrow, QSpinBox::down-arrow,
            QDoubleSpinBox::up-arrow, QDoubleSpinBox::down-arrow {{
                image: none;
                width: 0px;
                height: 0px;
            }}
            QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus {{
                background-color: {t["input_focus_bg"]};
                border: 1.5px solid {t["blue"]};
            }}
            QLabel#mutedLabel {{
                color: {t["text_muted"]};
                font-size: 11.5px;
            }}
            QLabel#accentLabel {{
                color: {t["teal"]};
                font-size: 12px;
                font-weight: 600;
            }}
            QComboBox QAbstractItemView {{
                background-color: {t["card"]};
                color: {t["text"]};
                border: 1px solid {t["border_strong"]};
                selection-background-color: {t["blue_soft"]};
                selection-color: {t["blue"]};
                outline: 0;
            }}
            QCheckBox {{
                background: transparent;
                spacing: 6px;
                color: {t["text"]};
            }}
            QSlider::groove:horizontal {{
                height: 6px;
                border-radius: 3px;
                background: {t["border"]};
            }}
            QSlider::sub-page:horizontal {{
                height: 6px;
                border-radius: 3px;
                background: {t["teal"]};
            }}
            QSlider::handle:horizontal {{
                background: {t["card"]};
                border: 2px solid {t["teal"]};
                width: 14px;
                height: 14px;
                margin: -5px 0;
                border-radius: 8px;
            }}
            QTabWidget::pane {{
                border: 1px solid {t["border"]};
                border-radius: 11px;
                background: {t["card"]};
                top: -1px;
            }}
            QTabBar::tab {{
                background: {t["tab_bg"]};
                color: {t["text_muted"]};
                padding: 8px 15px;
                margin-right: 5px;
                margin-bottom: 4px;
                border-radius: 8px;
                font-weight: 600;
                font-size: 12.5px;
            }}
            QTabBar::tab:hover {{
                background: {t["tab_hover"]};
                color: {t["text"]};
            }}
            QTabBar::tab:selected {{
                background: {t["navy"] if name == "light" else t["blue"]};
                color: white;
            }}
            QTableWidget {{
                background-color: {t["card"]};
                alternate-background-color: {t["table_alt"]};
                gridline-color: {t["border"]};
                border: none;
                border-radius: 10px;
                selection-background-color: {t["table_sel"]};
                selection-color: {t["text"]};
                outline: 0;
            }}
            QTableWidget::item {{
                padding: 4px 10px;
                border-bottom: 1px solid {t["border"]};
            }}
            QHeaderView::section {{
                background-color: {t["navy"]};
                color: #f8fafc;
                padding: 8px 10px;
                border: none;
                border-right: 1px solid rgba(255, 255, 255, 0.10);
                font-weight: 700;
                font-size: 12px;
            }}
            QProgressBar {{
                border: none;
                border-radius: 6px;
                text-align: center;
                background: {t["border"]};
                color: {t["text"]};
                font-size: 11px;
                font-weight: 700;
                height: 16px;
            }}
            QProgressBar::chunk {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {t["blue"]}, stop:1 {t["teal"]});
                border-radius: 6px;
            }}
            QToolBar#chartToolbar {{
                background-color: {t["surface_alt"]};
                border: 1px solid {t["border"]};
                border-radius: 8px;
                padding: 2px 6px;
                spacing: 4px;
            }}
            QSplitter::handle {{
                background-color: transparent;
                width: 8px;
            }}
            QScrollArea {{
                background: transparent;
                border: none;
            }}
            QScrollBar:vertical {{
                background: transparent;
                width: 8px;
                margin: 2px 0;
            }}
            QScrollBar::handle:vertical {{
                background: {t["scroll_thumb"]};
                border-radius: 4px;
                min-height: 28px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: {t["scroll_hover"]};
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: none;
                height: 0px;
            }}
            QScrollBar:horizontal {{
                background: transparent;
                height: 8px;
                margin: 0 2px;
            }}
            QScrollBar::handle:horizontal {{
                background: {t["scroll_thumb"]};
                border-radius: 4px;
                min-width: 28px;
            }}
            QScrollBar::handle:horizontal:hover {{
                background: {t["scroll_hover"]};
            }}
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
            QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
                background: none;
                width: 0px;
            }}
            QLabel#hostBanner {{
                background-color: {t["teal_soft"]};
                border-left: 5px solid {t["teal"]};
                border-radius: 8px;
                padding: 12px 14px;
                color: {t["text"]};
                font-size: 13px;
            }}
        """)

        # Re-theme charts & placeholders
        if self.last_result:
            self._render_all_results()
        else:
            for cp in self._all_chart_panels():
                cp.clear_with_placeholder(t)

    def _all_chart_panels(self) -> list[ChartPanel]:
        return [self.chart_size, self.chart_fault_race, self.chart_cpu, self.chart_pool]

    # ------------------------------------------------------------------
    # Build UI
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        root_layout = QtWidgets.QVBoxLayout(central)
        root_layout.setContentsMargins(12, 12, 12, 12)
        root_layout.setSpacing(10)

        # Hero Gradient Header
        header = QtWidgets.QFrame()
        header.setObjectName("heroHeader")
        add_subtle_shadow(header, blur=18, y_off=3, alpha=35)
        h_lay = QtWidgets.QHBoxLayout(header)
        h_lay.setContentsMargins(18, 12, 18, 12)
        h_lay.setSpacing(12)

        title_col = QtWidgets.QVBoxLayout()
        title_col.setSpacing(2)
        title_lbl = QtWidgets.QLabel("Compressed Memory Benchmarker")
        title_lbl.setStyleSheet("color: #ffffff; font-size: 20px; font-weight: 800; background: transparent;")
        sub_lbl = QtWidgets.QLabel(
            "Custom-size page & block compression · CPU–capacity trade-off · RAM pool & bypass simulator"
        )
        sub_lbl.setStyleSheet("color: #cbd5e1; font-size: 12px; background: transparent;")
        title_col.addWidget(title_lbl)
        title_col.addWidget(sub_lbl)
        h_lay.addLayout(title_col, 1)

        env_codecs = ", ".join(self.backends.keys())
        env_badge = QtWidgets.QLabel(f"Python {platform.python_version()} · {env_codecs}")
        env_badge.setObjectName("envPill")
        h_lay.addWidget(env_badge)

        self.theme_btn = QtWidgets.QPushButton("☾  Dark")
        self.theme_btn.setObjectName("themeBtn")
        self.theme_btn.setCursor(QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
        self.theme_btn.clicked.connect(self._toggle_theme)
        h_lay.addWidget(self.theme_btn)

        root_layout.addWidget(header)

        # Main Splitter
        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        root_layout.addWidget(splitter, 1)

        # ---- LEFT SIDEBAR ----
        left_container = QtWidgets.QWidget()
        left_outer = QtWidgets.QVBoxLayout(left_container)
        left_outer.setContentsMargins(0, 0, 2, 0)
        left_outer.setSpacing(10)

        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll_content = QtWidgets.QWidget()
        self.controls_layout = QtWidgets.QVBoxLayout(scroll_content)
        self.controls_layout.setContentsMargins(2, 2, 6, 8)
        self.controls_layout.setSpacing(10)

        self.controls_layout.addWidget(self._build_size_card())
        self.controls_layout.addWidget(self._build_workload_card())
        self.controls_layout.addWidget(self._build_codecs_card())
        self.controls_layout.addWidget(self._build_pool_card())
        self.controls_layout.addStretch(1)

        scroll.setWidget(scroll_content)
        left_outer.addWidget(scroll, 1)

        # Sticky Action Bar
        action_box = QtWidgets.QFrame()
        action_box.setObjectName("actionBox")
        add_subtle_shadow(action_box, blur=14, y_off=2, alpha=18)
        a_lay = QtWidgets.QVBoxLayout(action_box)
        a_lay.setContentsMargins(12, 12, 12, 12)
        a_lay.setSpacing(8)

        btn_row = QtWidgets.QHBoxLayout()
        btn_row.setSpacing(8)
        self.run_btn = QtWidgets.QPushButton("▶   Run Benchmark")
        self.run_btn.setObjectName("runBtn")
        self.run_btn.setCursor(QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
        self.run_btn.clicked.connect(self.start_benchmark)
        self.cancel_btn = QtWidgets.QPushButton("Cancel")
        self.cancel_btn.setObjectName("cancelBtn")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.cancel_benchmark)
        btn_row.addWidget(self.run_btn, 1)
        btn_row.addWidget(self.cancel_btn)
        a_lay.addLayout(btn_row)

        self.progress_bar = QtWidgets.QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        a_lay.addWidget(self.progress_bar)

        self.status_label = QtWidgets.QLabel("Ready — choose a size, workload, and codecs, then click Run.")
        self.status_label.setObjectName("mutedLabel")
        self.status_label.setWordWrap(True)
        a_lay.addWidget(self.status_label)

        export_grid = QtWidgets.QGridLayout()
        export_grid.setSpacing(6)
        self.export_json_btn = QtWidgets.QPushButton("Export JSON")
        self.export_json_btn.setEnabled(False)
        self.export_json_btn.clicked.connect(self.export_json)
        self.export_csv_btn = QtWidgets.QPushButton("Export CSV")
        self.export_csv_btn.setEnabled(False)
        self.export_csv_btn.clicked.connect(self.export_csv)
        self.save_chart_btn = QtWidgets.QPushButton("Save Active Chart")
        self.save_chart_btn.setEnabled(False)
        self.save_chart_btn.clicked.connect(self.save_active_chart)
        self.save_all_charts_btn = QtWidgets.QPushButton("Save All Charts (4 PNGs)")
        self.save_all_charts_btn.setEnabled(False)
        self.save_all_charts_btn.clicked.connect(self.save_all_charts)

        export_grid.addWidget(self.export_json_btn, 0, 0)
        export_grid.addWidget(self.export_csv_btn, 0, 1)
        export_grid.addWidget(self.save_chart_btn, 1, 0)
        export_grid.addWidget(self.save_all_charts_btn, 1, 1)
        a_lay.addLayout(export_grid)

        left_outer.addWidget(action_box)
        splitter.addWidget(left_container)

        # ---- RIGHT PANEL ----
        right_container = QtWidgets.QWidget()
        right_lay = QtWidgets.QVBoxLayout(right_container)
        right_lay.setContentsMargins(2, 0, 0, 0)
        right_lay.setSpacing(10)

        # KPI Cards Row
        kpi_row = QtWidgets.QHBoxLayout()
        kpi_row.setSpacing(10)
        self.kpi_dataset = self._make_kpi_card("DATASET & ENTROPY", "—", "Run a benchmark to inspect", "kpiCardNavy")
        self.kpi_best_ratio = self._make_kpi_card("HIGHEST RATIO", "—", "Original ÷ compressed", "kpiCard")
        self.kpi_fastest_decomp = self._make_kpi_card("FASTEST FAULT DECODE", "—", "Mean decompression latency", "kpiCardTeal")
        self.kpi_best_pool = self._make_kpi_card("BEST POOL CAPACITY", "—", "Fixed RAM pool with bypass", "kpiCardOrange")
        for card in (self.kpi_dataset, self.kpi_best_ratio, self.kpi_fastest_decomp, self.kpi_best_pool):
            kpi_row.addWidget(card[0], 1)
        right_lay.addLayout(kpi_row)

        # Tabs
        self.tabs = QtWidgets.QTabWidget()
        right_lay.addWidget(self.tabs, 1)

        # Tab 1: Results Table
        table_wrap = QtWidgets.QWidget()
        tw_lay = QtWidgets.QVBoxLayout(table_wrap)
        tw_lay.setContentsMargins(8, 8, 8, 8)
        self.table = QtWidgets.QTableWidget()
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(True)
        self.table.setShowGrid(False)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(36)
        headers = [
            "Algorithm",
            "Orig Size",
            "Comp Size",
            "Ratio",
            "Saved %",
            "Comp Mean (µs)",
            "Comp Med / p95 (µs)",
            "Decomp Mean (µs)",
            "Decomp Med / p95 (µs)",
            "Comp MB/s",
            "Decomp MB/s",
            "Pool Chunks (Bypass)",
            "Pool Mult (Bypass)",
            "Pool Mult (No Bypass)",
            "Bypassed %",
            "CPU ms / MiB",
            "Verified",
        ]
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.horizontalHeader().setStretchLastSection(True)
        tw_lay.addWidget(self.table)
        self.tabs.addTab(table_wrap, "Results Table")

        # Tab 2..5: Interactive Charts
        self.chart_size = ChartPanel(
            "01_size_breakdown",
            "Run a benchmark to compare Original vs. Compressed Sizes",
        )
        self.tabs.addTab(self.chart_size, "Size Breakdown")

        self.chart_fault_race = ChartPanel(
            "02_fault_race",
            "Run a benchmark to plot Compression Ratio vs. Decompression Latency",
        )
        self.tabs.addTab(self.chart_fault_race, "Fault-Path Race")

        self.chart_cpu = ChartPanel(
            "03_cpu_cost",
            "Run a benchmark to plot Compression & Decompression CPU Time",
        )
        self.tabs.addTab(self.chart_cpu, "CPU Cost")

        self.chart_pool = ChartPanel(
            "04_pool_capacity",
            "Run a benchmark to plot Fixed RAM Pool Capacity (Bypass vs. No Bypass)",
        )
        self.tabs.addTab(self.chart_pool, "RAM Pool && Bypass")

        # Tab 6: Live Read-Only Host Telemetry
        self.tabs.addTab(self._build_host_tab(), "Host zram / zswap")

        splitter.addWidget(right_container)
        splitter.setSizes([420, 1020])

    def _make_kpi_card(
        self, title: str, value: str, subtitle: str, obj_name: str
    ) -> tuple[QtWidgets.QFrame, QtWidgets.QLabel, QtWidgets.QLabel]:
        frame = QtWidgets.QFrame()
        frame.setObjectName(obj_name)
        add_subtle_shadow(frame, blur=14, y_off=2, alpha=16)
        lay = QtWidgets.QVBoxLayout(frame)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(3)

        t = QtWidgets.QLabel(title)
        t.setObjectName("kpiTitle")
        v = QtWidgets.QLabel(value)
        v.setObjectName("kpiValue")
        s = QtWidgets.QLabel(subtitle)
        s.setObjectName("kpiSub")
        s.setWordWrap(True)

        lay.addWidget(t)
        lay.addWidget(v)
        lay.addWidget(s)
        lay.addStretch(1)
        return frame, v, s

    def _build_size_card(self) -> SidebarCard:
        card = SidebarCard("1", "Custom Size & Chunking")
        add_subtle_shadow(card, blur=12, y_off=2, alpha=14)
        lay = card.body

        # Quick size presets
        preset_row = QtWidgets.QHBoxLayout()
        preset_row.setSpacing(5)
        for lbl, val, unit_idx in (
            ("4 KiB", 4, 1),
            ("64 KiB", 64, 1),
            ("512 KiB", 512, 1),
            ("1 MiB", 1, 2),
            ("4 MiB", 4, 2),
            ("16 MiB", 16, 2),
        ):
            b = QtWidgets.QPushButton(lbl)
            b.setStyleSheet("padding: 4px 5px; font-size: 11px;")
            b.setCursor(QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
            b.clicked.connect(lambda _=False, v=val, u=unit_idx: self._set_size_preset(v, u))
            preset_row.addWidget(b)
            self._preset_buttons.append((b, val, unit_idx))
        lay.addLayout(preset_row)

        # Custom size spinbox + unit
        size_row = QtWidgets.QHBoxLayout()
        size_row.setSpacing(6)
        size_row.addWidget(QtWidgets.QLabel("Total size:"))
        self.size_spin = CleanSpinBox()
        self.size_spin.setRange(1, 268435456)
        self.size_spin.setValue(4)
        self.size_spin.valueChanged.connect(self._update_size_summary)
        self.size_unit = QtWidgets.QComboBox()
        self.size_unit.addItems(["Bytes", "KiB", "MiB"])
        self.size_unit.setCurrentIndex(2)
        self.size_unit.currentIndexChanged.connect(self._update_size_summary)
        size_row.addWidget(self.size_spin, 1)
        size_row.addWidget(self.size_unit)
        lay.addLayout(size_row)

        # Chunking mode
        mode_row = QtWidgets.QHBoxLayout()
        mode_row.setSpacing(6)
        self.chunk_mode = QtWidgets.QComboBox()
        self.chunk_mode.addItems(["Page-by-Page (OS swap style)", "Single Block (whole buffer)"])
        self.chunk_mode.currentIndexChanged.connect(self._update_size_summary)
        mode_row.addWidget(QtWidgets.QLabel("Mode:"))
        mode_row.addWidget(self.chunk_mode, 1)
        lay.addLayout(mode_row)

        # Page size
        page_row = QtWidgets.QHBoxLayout()
        page_row.setSpacing(6)
        self.page_size_lbl = QtWidgets.QLabel("Page size:")
        self.page_size_combo = QtWidgets.QComboBox()
        self.page_size_combo.addItem("4 KiB (4,096 B — x86 default)", 4096)
        self.page_size_combo.addItem("8 KiB (8,192 B)", 8192)
        self.page_size_combo.addItem("16 KiB (16,384 B — ARM64)", 16384)
        self.page_size_combo.addItem("64 KiB (65,536 B)", 65536)
        self.page_size_combo.addItem("Custom bytes...", -1)
        self.page_size_combo.currentIndexChanged.connect(self._update_size_summary)
        self.custom_page_spin = CleanSpinBox()
        self.custom_page_spin.setRange(64, 4 * 1024 * 1024)
        self.custom_page_spin.setValue(4096)
        self.custom_page_spin.setSuffix(" B")
        self.custom_page_spin.setVisible(False)
        self.custom_page_spin.valueChanged.connect(self._update_size_summary)
        page_row.addWidget(self.page_size_lbl)
        page_row.addWidget(self.page_size_combo, 1)
        page_row.addWidget(self.custom_page_spin)
        lay.addLayout(page_row)

        self.size_summary_lbl = QtWidgets.QLabel("")
        self.size_summary_lbl.setObjectName("accentLabel")
        self.size_summary_lbl.setWordWrap(True)
        lay.addWidget(self.size_summary_lbl)
        return card

    def _build_workload_card(self) -> SidebarCard:
        card = SidebarCard("2", "Data Source & Workload")
        add_subtle_shadow(card, blur=12, y_off=2, alpha=14)
        lay = card.body

        self.workload_combo = QtWidgets.QComboBox()
        self.workload_combo.addItem("Synthetic: Mixed Realistic (15/35/30/20)", "mixed_realistic")
        self.workload_combo.addItem("Synthetic: Custom Mix Sliders", "custom_mix")
        self.workload_combo.addItem("Synthetic: All-Zero Pages", "all_zero")
        self.workload_combo.addItem("Synthetic: Repeated Text (JSON logs)", "repeated_text")
        self.workload_combo.addItem("Synthetic: Structured Numeric (Sensor structs)", "structured_numeric")
        self.workload_combo.addItem("Synthetic: High-Entropy Random (SHA-256)", "high_entropy")
        self.workload_combo.addItem("Synthetic: Entropy Gotcha (0..255 repeated)", "entropy_gotcha")
        self.workload_combo.addItem("Local File (browse...)", "file")
        self.workload_combo.addItem("Custom Text (type / paste)", "custom_text")
        self.workload_combo.currentIndexChanged.connect(self._on_workload_changed)
        lay.addWidget(self.workload_combo)

        # Seed row
        self.seed_widget = QtWidgets.QWidget()
        seed_row = QtWidgets.QHBoxLayout(self.seed_widget)
        seed_row.setContentsMargins(0, 0, 0, 0)
        seed_row.setSpacing(6)
        seed_row.addWidget(QtWidgets.QLabel("RNG Seed:"))
        self.seed_spin = CleanSpinBox()
        self.seed_spin.setRange(0, 2_000_000_000)
        self.seed_spin.setValue(20261121)
        seed_row.addWidget(self.seed_spin, 1)
        lay.addWidget(self.seed_widget)

        # Custom Mix sliders
        self.mix_widget = QtWidgets.QWidget()
        m_lay = QtWidgets.QGridLayout(self.mix_widget)
        m_lay.setContentsMargins(0, 4, 0, 0)
        m_lay.setSpacing(6)
        self.mix_spins: dict[str, QtWidgets.QSpinBox] = {}
        defaults = [("Zero", "zero", 15), ("Text", "text", 35), ("Numeric", "numeric", 30), ("Random", "random", 20)]
        for row_i, (lbl, key, val) in enumerate(defaults):
            m_lay.addWidget(QtWidgets.QLabel(lbl), row_i, 0)
            sl = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
            sl.setRange(0, 100)
            sl.setValue(val)
            sp = CleanSpinBox()
            sp.setRange(0, 100)
            sp.setValue(val)
            sp.setSuffix("%")
            sp.setFixedWidth(78)
            sl.valueChanged.connect(sp.setValue)
            sp.valueChanged.connect(sl.setValue)
            sp.valueChanged.connect(self._update_mix_total)
            m_lay.addWidget(sl, row_i, 1)
            m_lay.addWidget(sp, row_i, 2)
            self.mix_spins[key] = sp
        self.mix_total_lbl = QtWidgets.QLabel("Sum: 100% (normalized automatically if ≠ 100%)")
        self.mix_total_lbl.setStyleSheet("color: #0d9488; font-size: 11px; font-weight: 600;")
        m_lay.addWidget(self.mix_total_lbl, 4, 0, 1, 3)
        self.mix_widget.setVisible(False)
        lay.addWidget(self.mix_widget)

        # Local File sub-panel
        self.file_widget = QtWidgets.QWidget()
        f_lay = QtWidgets.QVBoxLayout(self.file_widget)
        f_lay.setContentsMargins(0, 4, 0, 0)
        f_lay.setSpacing(6)
        f_row = QtWidgets.QHBoxLayout()
        self.file_edit = QtWidgets.QLineEdit()
        self.file_edit.setPlaceholderText("Choose any file on disk...")
        browse_btn = QtWidgets.QPushButton("Browse...")
        browse_btn.clicked.connect(self._browse_file)
        f_row.addWidget(self.file_edit, 1)
        f_row.addWidget(browse_btn)
        f_lay.addLayout(f_row)
        self.file_full_chk = QtWidgets.QCheckBox("Use entire file (uncheck to slice to Total Size)")
        self.file_full_chk.setChecked(True)
        f_lay.addWidget(self.file_full_chk)
        self.file_widget.setVisible(False)
        lay.addWidget(self.file_widget)

        # Custom Text sub-panel
        self.text_widget = QtWidgets.QWidget()
        t_lay = QtWidgets.QVBoxLayout(self.text_widget)
        t_lay.setContentsMargins(0, 4, 0, 0)
        t_lay.setSpacing(6)
        self.custom_text_edit = QtWidgets.QPlainTextEdit()
        self.custom_text_edit.setPlaceholderText("Type or paste text to compress...")
        self.custom_text_edit.setMaximumHeight(90)
        self.custom_text_edit.setPlainText(
            "Operating Systems compressed memory test: zram and zswap trade CPU cycles for RAM headroom.\n"
        )
        self.text_exact_chk = QtWidgets.QCheckBox("Use exact text length (uncheck to tile to Total Size)")
        self.text_exact_chk.setChecked(False)
        t_lay.addWidget(self.custom_text_edit)
        t_lay.addWidget(self.text_exact_chk)
        self.text_widget.setVisible(False)
        lay.addWidget(self.text_widget)

        return card

    def _build_codecs_card(self) -> SidebarCard:
        card = SidebarCard("3", "Compression Algorithms & Levels")
        add_subtle_shadow(card, blur=12, y_off=2, alpha=14)
        lay = card.body

        q_row = QtWidgets.QHBoxLayout()
        q_row.setSpacing(5)
        for lbl, fn in (
            ("Deck Defaults", self._populate_default_codecs),
            ("Fast Only", self._select_fast_only),
            ("zstd Sweep", self._populate_zstd_sweep),
            ("+ Add", self._add_custom_codec_row),
        ):
            btn = QtWidgets.QPushButton(lbl)
            btn.setStyleSheet("padding: 4px 6px; font-size: 11px;")
            btn.setCursor(QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
            btn.clicked.connect(fn)
            q_row.addWidget(btn)
        lay.addLayout(q_row)

        self.codec_rows_container = QtWidgets.QVBoxLayout()
        self.codec_rows_container.setSpacing(5)
        lay.addLayout(self.codec_rows_container)

        rep_row = QtWidgets.QHBoxLayout()
        rep_row.setSpacing(6)
        rep_row.addWidget(QtWidgets.QLabel("Repeats:"))
        self.repeats_spin = CleanSpinBox()
        self.repeats_spin.setRange(1, 50)
        self.repeats_spin.setValue(5)
        self.repeats_spin.setFixedWidth(74)
        rep_row.addWidget(self.repeats_spin)
        self.cap_heavy_chk = QtWidgets.QCheckBox("Cap bz2/lzma ≤ 2×")
        self.cap_heavy_chk.setChecked(True)
        self.cap_heavy_chk.setToolTip("Prevents slow archive codecs from taking minutes on large buffers.")
        rep_row.addWidget(self.cap_heavy_chk, 1)
        lay.addLayout(rep_row)

        return card

    def _build_pool_card(self) -> SidebarCard:
        card = SidebarCard("4", "Fixed RAM Pool & Bypass Model")
        add_subtle_shadow(card, blur=12, y_off=2, alpha=14)
        grid = QtWidgets.QGridLayout()
        grid.setSpacing(6)

        grid.addWidget(QtWidgets.QLabel("RAM Pool Budget:"), 0, 0)
        self.pool_mib_spin = CleanDoubleSpinBox()
        self.pool_mib_spin.setRange(1.0, 65536.0)
        self.pool_mib_spin.setDecimals(1)
        self.pool_mib_spin.setValue(64.0)
        self.pool_mib_spin.setSuffix(" MiB")
        self.pool_mib_spin.valueChanged.connect(self._recompute_pool_live)
        grid.addWidget(self.pool_mib_spin, 0, 1)

        grid.addWidget(QtWidgets.QLabel("Slot Quantum:"), 1, 0)
        self.quantum_spin = CleanSpinBox()
        self.quantum_spin.setRange(1, 4096)
        self.quantum_spin.setValue(64)
        self.quantum_spin.setSuffix(" B")
        self.quantum_spin.valueChanged.connect(self._recompute_pool_live)
        grid.addWidget(self.quantum_spin, 1, 1)

        grid.addWidget(QtWidgets.QLabel("Metadata / Chunk:"), 2, 0)
        self.meta_spin = CleanSpinBox()
        self.meta_spin.setRange(0, 1024)
        self.meta_spin.setValue(64)
        self.meta_spin.setSuffix(" B")
        self.meta_spin.valueChanged.connect(self._recompute_pool_live)
        grid.addWidget(self.meta_spin, 2, 1)

        self.bypass_chk = QtWidgets.QCheckBox("Bypass if ≥")
        self.bypass_chk.setChecked(True)
        self.bypass_chk.stateChanged.connect(self._recompute_pool_live)
        grid.addWidget(self.bypass_chk, 3, 0)

        self.bypass_pct_spin = CleanDoubleSpinBox()
        self.bypass_pct_spin.setRange(50.0, 100.0)
        self.bypass_pct_spin.setSingleStep(2.5)
        self.bypass_pct_spin.setDecimals(1)
        self.bypass_pct_spin.setValue(87.5)
        self.bypass_pct_spin.setSuffix("%")
        self.bypass_pct_spin.setToolTip("87.5% of a 4096 B page = 3584 B (matching the slides).")
        self.bypass_pct_spin.valueChanged.connect(self._recompute_pool_live)
        grid.addWidget(self.bypass_pct_spin, 3, 1)

        card.body.addLayout(grid)
        hint = QtWidgets.QLabel("Updates table & charts live without re-running compression.")
        hint.setObjectName("mutedLabel")
        hint.setWordWrap(True)
        card.body.addWidget(hint)
        return card

    def _build_host_tab(self) -> QtWidgets.QWidget:
        tab = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(tab)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)

        top = QtWidgets.QHBoxLayout()
        info = QtWidgets.QLabel(
            "Strictly read-only inspection of /proc/swaps, /proc/meminfo, /sys/block/zram*, and /sys/module/zswap/parameters/*."
        )
        info.setObjectName("mutedLabel")
        refresh_btn = QtWidgets.QPushButton("↻  Refresh Live Telemetry")
        refresh_btn.setCursor(QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
        refresh_btn.clicked.connect(self._refresh_host_telemetry)
        top.addWidget(info, 1)
        top.addWidget(refresh_btn)
        lay.addLayout(top)

        self.host_summary_lbl = QtWidgets.QLabel("")
        self.host_summary_lbl.setObjectName("hostBanner")
        self.host_summary_lbl.setWordWrap(True)
        lay.addWidget(self.host_summary_lbl)

        self.host_text = QtWidgets.QPlainTextEdit()
        self.host_text.setReadOnly(True)
        self.host_text.setStyleSheet(
            'font-family: "JetBrains Mono", "DejaVu Sans Mono", "Noto Sans Mono", monospace; font-size: 12px;'
        )
        lay.addWidget(self.host_text, 1)
        return tab

    # ------------------------------------------------------------------
    # Dynamic Codec Row Management
    # ------------------------------------------------------------------
    def _clear_codec_rows(self) -> None:
        while self.codec_rows_container.count():
            item = self.codec_rows_container.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._codec_rows.clear()

    def _append_codec_row(self, codec_key: str, level: int, checked: bool = True) -> None:
        if codec_key not in self.backends:
            return
        row_widget = QtWidgets.QWidget()
        row_lay = QtWidgets.QHBoxLayout(row_widget)
        row_lay.setContentsMargins(0, 0, 0, 0)
        row_lay.setSpacing(6)

        chk = QtWidgets.QCheckBox()
        chk.setChecked(checked)

        combo = QtWidgets.QComboBox()
        for k, b in self.backends.items():
            combo.addItem(b.display_name, k)
        combo.setCurrentIndex(combo.findData(codec_key))

        lvl_lbl = QtWidgets.QLabel("lvl")
        lvl_lbl.setObjectName("mutedLabel")
        lvl_spin = CleanSpinBox()
        backend = self.backends[codec_key]
        lvl_spin.setRange(backend.min_level, backend.max_level)
        lvl_spin.setValue(max(backend.min_level, min(backend.max_level, level)))
        lvl_spin.setFixedWidth(74)

        def _on_codec_change(_idx: int, c=combo, sp=lvl_spin) -> None:
            key = c.currentData()
            bk = self.backends[key]
            sp.setRange(bk.min_level, bk.max_level)
            sp.setValue(bk.default_level)

        combo.currentIndexChanged.connect(_on_codec_change)

        rm_btn = QtWidgets.QPushButton("✕")
        rm_btn.setObjectName("removeRowBtn")
        rm_btn.setFixedSize(26, 26)
        entry = {"widget": row_widget, "chk": chk, "combo": combo, "spin": lvl_spin}
        rm_btn.clicked.connect(lambda _=False, e=entry: self._remove_codec_row(e))

        row_lay.addWidget(chk)
        row_lay.addWidget(combo, 1)
        row_lay.addWidget(lvl_lbl)
        row_lay.addWidget(lvl_spin)
        row_lay.addWidget(rm_btn)

        self._codec_rows.append(entry)
        self.codec_rows_container.addWidget(row_widget)

    def _remove_codec_row(self, entry: dict) -> None:
        if len(self._codec_rows) <= 1:
            return
        self._codec_rows.remove(entry)
        w = entry["widget"]
        self.codec_rows_container.removeWidget(w)
        w.deleteLater()

    def _populate_default_codecs(self) -> None:
        self._clear_codec_rows()
        if "lz4" in self.backends:
            self._append_codec_row("lz4", 0, True)
        if "zstd" in self.backends:
            self._append_codec_row("zstd", 1, True)
            self._append_codec_row("zstd", 3, True)
        self._append_codec_row("zlib", 1, True)
        self._append_codec_row("zlib", 6, True)
        self._append_codec_row("bz2", 9, True)
        self._append_codec_row("lzma", 6, True)

    def _select_fast_only(self) -> None:
        for entry in self._codec_rows:
            key = entry["combo"].currentData()
            entry["chk"].setChecked(not self.backends[key].is_heavy)

    def _populate_zstd_sweep(self) -> None:
        if "zstd" not in self.backends:
            QtWidgets.QMessageBox.information(self, "zstd unavailable", "No zstd module is installed.")
            return
        self._clear_codec_rows()
        for lvl in (1, 3, 6, 9, 15, 19):
            self._append_codec_row("zstd", lvl, True)

    def _add_custom_codec_row(self) -> None:
        default_key = "zstd" if "zstd" in self.backends else "zlib"
        self._append_codec_row(default_key, self.backends[default_key].default_level, True)

    # ------------------------------------------------------------------
    # UI Signal Handlers
    # ------------------------------------------------------------------
    def _set_size_preset(self, value: int, unit_idx: int) -> None:
        self.size_unit.blockSignals(True)
        self.size_spin.blockSignals(True)
        self.size_unit.setCurrentIndex(unit_idx)
        self.size_spin.setValue(value)
        self.size_unit.blockSignals(False)
        self.size_spin.blockSignals(False)
        self._update_size_summary()

    def _current_total_bytes(self) -> int:
        mult = (1, 1024, 1024 * 1024)[self.size_unit.currentIndex()]
        return self.size_spin.value() * mult

    def _current_page_size(self) -> int:
        val = self.page_size_combo.currentData()
        if val == -1:
            return self.custom_page_spin.value()
        return int(val)

    def _update_size_summary(self) -> None:
        page_mode = self.chunk_mode.currentIndex() == 0
        self.page_size_lbl.setVisible(page_mode)
        self.page_size_combo.setVisible(page_mode)
        self.custom_page_spin.setVisible(page_mode and self.page_size_combo.currentData() == -1)

        cur_val = self.size_spin.value()
        cur_unit = self.size_unit.currentIndex()
        for btn, p_val, p_unit in self._preset_buttons:
            is_match = (cur_val == p_val and cur_unit == p_unit)
            if btn.property("presetActive") != is_match:
                btn.setProperty("presetActive", is_match)
                btn.style().unpolish(btn)
                btn.style().polish(btn)

        total = self._current_total_bytes()
        if page_mode:
            psize = self._current_page_size()
            n_full, rem = divmod(total, psize)
            n_chunks = n_full + (1 if rem else 0)
            extra = f" (+ 1 partial {rem:,} B)" if rem else ""
            self.size_summary_lbl.setText(
                f"Buffer: {format_bytes(total)} → {n_chunks:,} chunk(s) × {psize:,} B{extra}"
            )
        else:
            self.size_summary_lbl.setText(
                f"Buffer: {format_bytes(total)} → 1 contiguous block ({total:,} B)"
            )

    def _on_workload_changed(self) -> None:
        kind = self.workload_combo.currentData()
        self.mix_widget.setVisible(kind == "custom_mix")
        self.file_widget.setVisible(kind == "file")
        self.text_widget.setVisible(kind == "custom_text")
        self.seed_widget.setVisible(kind not in ("file", "custom_text", "all_zero", "entropy_gotcha"))

    def _update_mix_total(self) -> None:
        tot = sum(sp.value() for sp in self.mix_spins.values())
        color = self.theme["teal"] if tot == 100 else self.theme["orange"]
        self.mix_total_lbl.setStyleSheet(f"color: {color}; font-size: 11px; font-weight: 600;")
        self.mix_total_lbl.setText(f"Sum: {tot}% (normalized automatically if ≠ 100%)")

    def _browse_file(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Choose a file to benchmark", str(ROOT_DIR))
        if path:
            self.file_edit.setText(path)

    def _collect_pool_config(self) -> PoolConfig:
        return PoolConfig(
            budget_mib=self.pool_mib_spin.value(),
            slot_quantum_bytes=self.quantum_spin.value(),
            metadata_bytes=self.meta_spin.value(),
            bypass_enabled=self.bypass_chk.isChecked(),
            bypass_threshold_pct=self.bypass_pct_spin.value(),
        )

    def _collect_codec_specs(self) -> list[CodecRunSpec]:
        specs: list[CodecRunSpec] = []
        seen_labels: Counter[str] = Counter()
        for entry in self._codec_rows:
            if not entry["chk"].isChecked():
                continue
            key = entry["combo"].currentData()
            lvl = entry["spin"].value()
            base_label = f"{self.backends[key].display_name} (lvl {lvl})"
            seen_labels[base_label] += 1
            label = base_label if seen_labels[base_label] == 1 else f"{base_label} #{seen_labels[base_label]}"
            specs.append(CodecRunSpec(codec_key=key, level=lvl, label=label))
        return specs

    # ------------------------------------------------------------------
    # Benchmark Execution
    # ------------------------------------------------------------------
    def start_benchmark(self) -> None:
        specs = self._collect_codec_specs()
        if not specs:
            QtWidgets.QMessageBox.warning(self, "No algorithms selected", "Enable at least one compression algorithm.")
            return

        total_bytes = self._current_total_bytes()
        if total_bytes > 128 * 1024 * 1024:
            reply = QtWidgets.QMessageBox.question(
                self,
                "Large buffer warning",
                f"You selected {format_bytes(total_bytes)}. This may use significant RAM and time. Continue?",
            )
            if reply != QtWidgets.QMessageBox.StandardButton.Yes:
                return

        workload = WorkloadConfig(
            source_kind=self.workload_combo.currentData(),
            total_bytes=total_bytes,
            page_by_page=(self.chunk_mode.currentIndex() == 0),
            page_size=self._current_page_size(),
            seed=self.seed_spin.value(),
            mix_zero_pct=self.mix_spins["zero"].value(),
            mix_text_pct=self.mix_spins["text"].value(),
            mix_numeric_pct=self.mix_spins["numeric"].value(),
            mix_random_pct=self.mix_spins["random"].value(),
            file_path=self.file_edit.text().strip(),
            file_use_full=self.file_full_chk.isChecked(),
            custom_text=self.custom_text_edit.toPlainText(),
            custom_text_exact=self.text_exact_chk.isChecked(),
        )
        pool = self._collect_pool_config()

        self.run_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.progress_bar.setValue(0)
        self.status_label.setText("Starting benchmark...")

        self._worker_thread = QtCore.QThread(self)
        self._worker = BenchmarkWorker(
            workload=workload,
            specs=specs,
            backends=self.backends,
            repeats=self.repeats_spin.value(),
            cap_heavy_repeats=self.cap_heavy_chk.isChecked(),
            pool=pool,
        )
        self._worker.moveToThread(self._worker_thread)
        self._worker_thread.started.connect(self._worker.run)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished.connect(self._on_finished)
        self._worker.failed.connect(self._on_failed)
        self._worker.finished.connect(self._cleanup_worker)
        self._worker.failed.connect(self._cleanup_worker)
        self._worker_thread.start()

    def cancel_benchmark(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            self.status_label.setText("Cancelling...")
            self.cancel_btn.setEnabled(False)

    def _cleanup_worker(self) -> None:
        if self._worker_thread is not None:
            self._worker_thread.quit()
            self._worker_thread.wait(3000)
            self._worker_thread.deleteLater()
            self._worker_thread = None
        if self._worker is not None:
            self._worker.deleteLater()
            self._worker = None
        self.run_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)

    @QtCore.Slot(int, str)
    def _on_progress(self, pct: int, msg: str) -> None:
        self.progress_bar.setValue(pct)
        self.status_label.setText(msg)

    @QtCore.Slot(str)
    def _on_failed(self, err: str) -> None:
        self.progress_bar.setValue(0)
        self.status_label.setText(err)
        if "cancelled" not in err.lower():
            QtWidgets.QMessageBox.critical(self, "Benchmark Error", err)

    @QtCore.Slot(dict)
    def _on_finished(self, payload: dict) -> None:
        self.last_result = payload
        self.export_json_btn.setEnabled(True)
        self.export_csv_btn.setEnabled(True)
        self.save_chart_btn.setEnabled(True)
        self.save_all_charts_btn.setEnabled(True)
        self.status_label.setText(
            f"Done: {len(payload['rows'])} codec(s) on {format_bytes(payload['total_orig_bytes'])} "
            f"({payload['chunks_tested']:,} chunk(s), entropy {payload['shannon_entropy_bpb']:.3f} bits/byte)."
        )
        self._render_all_results()

    def _recompute_pool_live(self) -> None:
        self.bypass_pct_spin.setEnabled(self.bypass_chk.isChecked())
        if not self.last_result:
            return
        pool = self._collect_pool_config()
        self.last_result["pool"] = asdict(pool)
        orig_lens = self.last_result["orig_lens"]
        comp_map = self.last_result["comp_lens_map"]
        for row in self.last_result["rows"]:
            pm = compute_pool_metrics(orig_lens, comp_map[row.label], row.mean_comp_us, pool)
            row.bypassed_pct = round(pm["bypassed_pct"], 2)
            row.pool_pages_with_bypass = pm["pool_pages_with_bypass"]
            row.pool_mib_with_bypass = pm["pool_mib_with_bypass"]
            row.pool_mult_with_bypass = pm["pool_mult_with_bypass"]
            row.pool_pages_no_bypass = pm["pool_pages_no_bypass"]
            row.pool_mib_no_bypass = pm["pool_mib_no_bypass"]
            row.pool_mult_no_bypass = pm["pool_mult_no_bypass"]
            row.cpu_ms_per_mib_gained = pm["cpu_ms_per_mib_gained"]
        self._render_all_results()

    # ------------------------------------------------------------------
    # Rendering Results (KPIs, Table, 4 Charts)
    # ------------------------------------------------------------------
    def _render_all_results(self) -> None:
        if not self.last_result:
            return
        rows: list[BenchmarkRow] = self.last_result["rows"]
        if not rows:
            return

        total_b = self.last_result["total_orig_bytes"]
        chunks_n = self.last_result["chunks_tested"]
        ent = self.last_result["shannon_entropy_bpb"]
        self.kpi_dataset[1].setText(f"{format_bytes(total_b)} · H={ent:.2f}")
        self.kpi_dataset[2].setText(f"{chunks_n:,} chunk(s) · {self.last_result['workload_description']}")

        best_r = max(rows, key=lambda r: r.compression_ratio)
        self.kpi_best_ratio[1].setText(f"{best_r.compression_ratio:.2f}× ({best_r.space_savings_pct:.1f}%)")
        self.kpi_best_ratio[2].setText(f"{best_r.label} → {format_bytes(best_r.total_comp_bytes)}")

        fastest_d = min(rows, key=lambda r: r.mean_decomp_us)
        self.kpi_fastest_decomp[1].setText(f"{fastest_d.mean_decomp_us:.2f} µs")
        self.kpi_fastest_decomp[2].setText(f"{fastest_d.label} ({fastest_d.decomp_throughput_mbps:,.0f} MB/s)")

        best_p = max(rows, key=lambda r: r.pool_mult_with_bypass)
        pool_mib = self.last_result["pool"]["budget_mib"]
        self.kpi_best_pool[1].setText(f"{best_p.pool_mult_with_bypass:.2f}× ({best_p.pool_mib_with_bypass:.0f} MiB)")
        self.kpi_best_pool[2].setText(f"{best_p.label} · {best_p.pool_pages_with_bypass:,} chunks in {pool_mib:.0f} MiB")

        self._render_table(rows, best_r.label, fastest_d.label)
        self._render_size_chart(rows)
        self._render_fault_race_chart(rows)
        self._render_cpu_chart(rows)
        self._render_pool_chart(rows)

    def _render_table(self, rows: list[BenchmarkRow], best_ratio_lbl: str, fastest_dec_lbl: str) -> None:
        t = self.theme
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(rows))
        for r_idx, r in enumerate(rows):
            cpu_str = f"{r.cpu_ms_per_mib_gained:.2f}" if r.cpu_ms_per_mib_gained is not None else "—"
            cpu_val = r.cpu_ms_per_mib_gained if r.cpu_ms_per_mib_gained is not None else 1e12

            algo_item = QtWidgets.QTableWidgetItem(f"●  {r.label}")
            algo_item.setForeground(QtGui.QColor(codec_color(r.codec_key, t)))

            items: list[QtWidgets.QTableWidgetItem] = [
                algo_item,
                NumericTableItem(format_bytes(r.total_orig_bytes), r.total_orig_bytes),
                NumericTableItem(format_bytes(r.total_comp_bytes), r.total_comp_bytes),
                NumericTableItem(f"{r.compression_ratio:.3f}×", r.compression_ratio),
                NumericTableItem(f"{r.space_savings_pct:.2f}%", r.space_savings_pct),
                NumericTableItem(f"{r.mean_comp_us:.2f}", r.mean_comp_us),
                NumericTableItem(f"{r.median_comp_us:.2f} / {r.p95_comp_us:.2f}", r.median_comp_us),
                NumericTableItem(f"{r.mean_decomp_us:.2f}", r.mean_decomp_us),
                NumericTableItem(f"{r.median_decomp_us:.2f} / {r.p95_decomp_us:.2f}", r.median_decomp_us),
                NumericTableItem(f"{r.comp_throughput_mbps:,.1f}", r.comp_throughput_mbps),
                NumericTableItem(f"{r.decomp_throughput_mbps:,.1f}", r.decomp_throughput_mbps),
                NumericTableItem(f"{r.pool_pages_with_bypass:,}", r.pool_pages_with_bypass),
                NumericTableItem(f"{r.pool_mult_with_bypass:.3f}×", r.pool_mult_with_bypass),
                NumericTableItem(f"{r.pool_mult_no_bypass:.3f}×", r.pool_mult_no_bypass),
                NumericTableItem(f"{r.bypassed_pct:.1f}%", r.bypassed_pct),
                NumericTableItem(cpu_str, cpu_val),
                QtWidgets.QTableWidgetItem("✓ PASS" if r.verified else "✗ FAIL"),
            ]
            for c_idx, item in enumerate(items):
                if 0 < c_idx < len(items) - 1:
                    item.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
                if c_idx == 0:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                # Subtle highlight on best ratio & fastest decompress cells
                if c_idx == 3 and r.label == best_ratio_lbl:
                    item.setBackground(QtGui.QColor(t["win_highlight"]))
                    f = item.font()
                    f.setBold(True)
                    item.setFont(f)
                if c_idx == 7 and r.label == fastest_dec_lbl:
                    item.setBackground(QtGui.QColor(t["win_highlight"]))
                    f = item.font()
                    f.setBold(True)
                    item.setFont(f)
                if c_idx == len(items) - 1:
                    item.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                    item.setForeground(QtGui.QColor(t["teal"] if r.verified else t["red"]))
                    f = item.font()
                    f.setBold(True)
                    item.setFont(f)
                self.table.setItem(r_idx, c_idx, item)
        self.table.resizeColumnsToContents()
        self.table.setSortingEnabled(True)

    def _style_axes(self, fig: Figure, ax) -> None:
        t = self.theme
        fig.patch.set_facecolor(t["chart_bg"])
        ax.set_facecolor(t["chart_bg"])
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_color(t["border_strong"])
        ax.spines["bottom"].set_color(t["border_strong"])
        ax.tick_params(colors=t["text"], labelsize=10)
        ax.xaxis.label.set_color(t["text"])
        ax.yaxis.label.set_color(t["text"])
        ax.title.set_color(t["text"])

    def _render_size_chart(self, rows: list[BenchmarkRow]) -> None:
        t = self.theme
        fig = self.chart_size.figure
        fig.clear()
        ax = fig.add_subplot(111)
        self._style_axes(fig, ax)

        orig_bytes = self.last_result["total_orig_bytes"]
        # Sort smallest compressed size at top, plus Uncompressed baseline at bottom
        ordered = sorted(rows, key=lambda r: r.total_comp_bytes)
        labels = [r.label for r in ordered] + ["Original (uncompressed)"]
        sizes = [r.total_comp_bytes for r in ordered] + [orig_bytes]
        colors = [codec_color(r.codec_key, t) for r in ordered] + [t["grey"]]
        y = list(range(len(labels))[::-1])

        ax.barh(y, sizes, color=colors, height=0.58, zorder=3)
        ax.axvline(orig_bytes, color=t["text"], ls="--", lw=1.2, alpha=0.65, zorder=2)

        max_s = max(sizes)
        for yi, sz, row_opt in zip(y, sizes, [*ordered, None]):
            if row_opt is None:
                txt = f"{format_bytes(sz)}  (baseline)"
            else:
                txt = f"{format_bytes(sz)}  ({row_opt.compression_ratio:.2f}× · {row_opt.space_savings_pct:+.1f}% saved)"
            ax.text(
                sz + max_s * 0.015, yi, txt,
                va="center", fontsize=9.5, fontweight="bold", color=t["text"],
            )

        ax.set_yticks(y)
        ax.set_yticklabels(labels, fontweight="bold")
        x_lim = max_s * 1.48
        ax.set_xlim(0, x_lim)
        # Clean, non-overlapping ticks anchored on orig_bytes (0%, 25%, 50%, 75%, 100%, 125%)
        tick_step = orig_bytes / 4.0
        ticks = [i * tick_step for i in range(6) if i * tick_step <= x_lim * 0.96]
        if len(ticks) < 3:
            ticks = [0, orig_bytes * 0.5, orig_bytes]
        ax.xaxis.set_major_locator(FixedLocator(ticks))
        ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: _format_bytes_compact(v)))
        ax.set_xlabel("Total size — smaller is better", fontweight="bold", color=t["text"])
        ax.set_title(
            f"Compressed Size vs. Original — {self.last_result['workload_description']}",
            fontsize=11.5, fontweight="bold", pad=12, loc="left", color=t["text"],
        )
        ax.grid(axis="x", color=t["grid"], ls="--", lw=0.8, zorder=0)
        fig.tight_layout()
        self.chart_size.canvas.draw_idle()

    def _render_fault_race_chart(self, rows: list[BenchmarkRow]) -> None:
        t = self.theme
        fig = self.chart_fault_race.figure
        fig.clear()
        ax = fig.add_subplot(111)
        self._style_axes(fig, ax)

        xs = [max(r.mean_decomp_us, 1e-3) for r in rows]
        ys = [r.compression_ratio for r in rows]
        ax.set_xscale("log")
        x_min = min(xs) * 0.45
        x_max = max(xs) * 2.6
        ax.set_xlim(x_min, x_max)
        y_span = max(ys) - min(ys)
        pad = max(0.22, y_span * 0.32)
        y_lo = max(0.0, min(ys) - pad)
        y_hi = max(ys) + pad
        ax.set_ylim(y_lo, y_hi)

        log_min, log_max = math.log10(x_min), math.log10(x_max)
        log_span = max(log_max - log_min, 1e-6)
        y_range = max(y_hi - y_lo, 1e-6)

        placed: list[tuple[float, float]] = []
        candidates = [
            (10, 8, "left"),
            (10, -24, "left"),
            (-10, 8, "right"),
            (-10, -24, "right"),
            (12, 24, "left"),
            (12, -38, "left"),
            (-12, 24, "right"),
            (-12, -38, "right"),
        ]

        order = sorted(range(len(rows)), key=lambda i: (-ys[i], xs[i]))
        for idx in order:
            r = rows[idx]
            c = codec_color(r.codec_key, t)
            ax.scatter(xs[idx], ys[idx], s=190, color=c, edgecolors=t["chart_bg"], linewidths=1.8, zorder=4)

            nx = (math.log10(xs[idx]) - log_min) / log_span
            ny = (ys[idx] - y_lo) / y_range

            best_cand = candidates[0]
            best_score = -1e9
            for dx, dy, ha in candidates:
                lx = nx + (0.09 if ha == "left" else -0.09)
                ly = ny + (dy / 360.0)
                penalty = -10.0 if (lx < 0.04 or lx > 0.96 or ly < 0.05 or ly > 0.95) else 0.0
                min_dist = min(math.hypot((lx - px) * 1.4, (ly - py) * 2.2) for px, py in placed) if placed else 1.0
                if min_dist + penalty > best_score:
                    best_score = min_dist + penalty
                    best_cand = (dx, dy, ha)

            dx, dy, ha = best_cand
            placed.append((nx + (0.09 if ha == "left" else -0.09), ny + (dy / 360.0)))
            ax.annotate(
                f"{r.label}\n({r.compression_ratio:.2f}×, {r.mean_decomp_us:.1f} µs)",
                (xs[idx], ys[idx]),
                textcoords="offset points",
                xytext=(dx, dy),
                fontsize=9,
                fontweight="bold",
                color=t["text"],
                ha=ha,
                arrowprops=dict(arrowstyle="-", color=t["text_muted"], lw=0.8) if abs(dy) > 16 else None,
            )

        xticks = [v for v in (0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 5000) if x_min <= v <= x_max]
        if xticks:
            ax.xaxis.set_major_locator(FixedLocator(xticks))
            ax.xaxis.set_major_formatter(PLAIN_FMT)

        ax.axhline(1.0, color=t["grey"], ls="--", lw=1.2, zorder=2)
        ax.set_xlabel("Mean decompression time per chunk (µs, log scale) — lower is better", fontweight="bold", color=t["text"])
        ax.set_ylabel("Compression ratio (original ÷ compressed) — higher is better", fontweight="bold", color=t["text"])
        ax.set_title(f"Page-Fault Race — {self.last_result['workload_description']}", fontsize=11.5, fontweight="bold", pad=12, color=t["text"])
        ax.grid(color=t["grid"], ls="--", lw=0.8, zorder=0)
        fig.tight_layout()
        self.chart_fault_race.canvas.draw_idle()

    def _render_cpu_chart(self, rows: list[BenchmarkRow]) -> None:
        t = self.theme
        fig = self.chart_cpu.figure
        fig.clear()
        ax = fig.add_subplot(111)
        self._style_axes(fig, ax)

        x = list(range(len(rows)))
        cv = [max(r.mean_comp_us, 1e-3) for r in rows]
        dv = [max(r.mean_decomp_us, 1e-3) for r in rows]
        w = 0.36
        ax.bar([i - w / 2 for i in x], cv, w, color=t["blue"], label="Compress (mean µs)", zorder=3)
        ax.bar([i + w / 2 for i in x], dv, w, color=t["teal"], label="Decompress (mean µs)", zorder=3)
        ax.set_yscale("log")
        ax.set_xticks(x)
        ax.set_xticklabels([r.label for r in rows], rotation=12, ha="right", fontweight="bold")

        for i, v in enumerate(cv):
            ax.text(i - w / 2, v * 1.15, f"{v:.0f}" if v >= 10 else f"{v:.1f}", ha="center", fontsize=9, fontweight="bold", color=t["text"])
        for i, v in enumerate(dv):
            ax.text(i + w / 2, v * 1.15, f"{v:.0f}" if v >= 10 else f"{v:.1f}", ha="center", fontsize=9, fontweight="bold", color=t["text"])

        y_min = min(cv + dv) * 0.5
        y_max = max(cv + dv) * 2.8
        ax.set_ylim(y_min, y_max)
        ax.set_ylabel("µs per chunk (log scale) — lower is better", fontweight="bold", color=t["text"])
        ax.set_title(
            f"Compression vs. Decompression CPU Cost — {self.last_result['workload_description']}",
            fontsize=11.5, fontweight="bold", pad=12, color=t["text"],
        )
        leg = ax.legend(frameon=False, loc="upper left")
        for text_obj in leg.get_texts():
            text_obj.set_color(t["text"])
        ax.grid(axis="y", color=t["grid"], ls="--", lw=0.8, zorder=0)
        fig.tight_layout()
        self.chart_cpu.canvas.draw_idle()

    def _render_pool_chart(self, rows: list[BenchmarkRow]) -> None:
        t = self.theme
        fig = self.chart_pool.figure
        fig.clear()
        ax = fig.add_subplot(111)
        self._style_axes(fig, ax)

        x = list(range(len(rows)))
        nb = [r.pool_mult_no_bypass for r in rows]
        wb = [r.pool_mult_with_bypass for r in rows]
        w = 0.36
        ax.bar([i - w / 2 for i in x], nb, w, color=t["red"], alpha=0.86, label="No bypass", zorder=3)
        wb_label = (
            f"With bypass (≥ {self.bypass_pct_spin.value():.1f}%)"
            if self.bypass_chk.isChecked()
            else "Active policy (bypass OFF)"
        )
        ax.bar([i + w / 2 for i in x], wb, w, color=t["teal"], label=wb_label, zorder=3)
        ax.axhline(1.0, color=t["text"], ls="--", lw=1.2, alpha=0.7, label="Uncompressed baseline (1.00×)", zorder=2)

        max_v = max(nb + wb + [1.1])
        for i, (a, b) in enumerate(zip(nb, wb)):
            ax.text(i - w / 2, a + max_v * 0.02, f"{a:.2f}×", ha="center", fontsize=9, color=t["text_muted"])
            ax.text(i + w / 2, b + max_v * 0.02, f"{b:.2f}×", ha="center", fontsize=9.5, color=t["text"], fontweight="bold")

        ax.set_xticks(x)
        ax.set_xticklabels([r.label for r in rows], rotation=12, ha="right", fontweight="bold")
        ax.set_ylim(0, max_v * 1.2)
        pool_mib = self.last_result["pool"]["budget_mib"]
        ax.set_ylabel(f"Capacity multiplier ({pool_mib:.0f} MiB RAM pool)", fontweight="bold", color=t["text"])
        ax.set_title(
            f"Fixed {pool_mib:.0f} MiB Pool Capacity (quantum {self.quantum_spin.value()} B, metadata {self.meta_spin.value()} B)",
            fontsize=11.5, fontweight="bold", pad=12, color=t["text"],
        )
        leg = ax.legend(frameon=False, loc="upper left")
        for text_obj in leg.get_texts():
            text_obj.set_color(t["text"])
        ax.grid(axis="y", color=t["grid"], ls="--", lw=0.8, zorder=0)
        fig.tight_layout()
        self.chart_pool.canvas.draw_idle()

    # ------------------------------------------------------------------
    # Host Telemetry Tab
    # ------------------------------------------------------------------
    def _refresh_host_telemetry(self) -> None:
        if read_only_host_inspection is None:
            self.host_summary_lbl.setText("Host inspection helper unavailable (data/memory_compression_sim.py not found).")
            self.host_text.setPlainText("")
            return
        try:
            info = read_only_host_inspection()
        except Exception as exc:
            self.host_summary_lbl.setText(f"Could not read host telemetry: {exc}")
            return

        zrams = info.get("zram_devices", [])
        zswap = info.get("zswap_parameters", {})
        parts = [
            f"<b>Host:</b> {info.get('hostname', '?')} · <b>Kernel:</b> {info.get('kernel_release', '?')}",
            f"<b>zswap:</b> enabled={zswap.get('enabled', 'N/A')} (compressor={zswap.get('compressor', 'N/A')}, max_pool={zswap.get('max_pool_percent', 'N/A')}%)",
        ]
        if zrams:
            z0 = zrams[0]
            mm = z0.get("mm_stat_parsed", {})
            if mm:
                orig_mib = mm.get("orig_data_size_bytes", 0) / (1024 * 1024)
                comp_mib = mm.get("compr_data_size_bytes", 0) / (1024 * 1024)
                used_mib = mm.get("mem_used_total_bytes", 0) / (1024 * 1024)
                pr = mm.get("payload_compression_ratio", "N/A")
                er = mm.get("effective_compression_ratio", "N/A")
                parts.append(
                    f"<b>{z0['device']}:</b> stored {orig_mib:.2f} MiB → compressed {comp_mib:.2f} MiB · "
                    f"RAM used {used_mib:.2f} MiB · <b>Payload ratio:</b> {pr}× · <b>Effective ratio:</b> {er}×"
                )
        else:
            parts.append("<b>zram:</b> no active /sys/block/zram* device detected on this machine.")

        self.host_summary_lbl.setText("<br>".join(parts))
        self.host_text.setPlainText(json.dumps(info, indent=2))

    # ------------------------------------------------------------------
    # Exports
    # ------------------------------------------------------------------
    def export_json(self) -> None:
        if not self.last_result:
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Export Benchmark Results (JSON)", str(ROOT_DIR / "custom_bench_results.json"), "JSON (*.json)"
        )
        if not path:
            return
        out_obj = {k: v for k, v in self.last_result.items() if k not in ("orig_lens", "comp_lens_map", "rows")}
        out_obj["results"] = [asdict(r) for r in self.last_result["rows"]]
        Path(path).write_text(json.dumps(out_obj, indent=2), encoding="utf-8")
        self.status_label.setText(f"Saved JSON to {path}")

    def export_csv(self) -> None:
        if not self.last_result:
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Export Benchmark Results (CSV)", str(ROOT_DIR / "custom_bench_results.csv"), "CSV (*.csv)"
        )
        if not path:
            return
        rows = [asdict(r) for r in self.last_result["rows"]]
        if not rows:
            return
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        self.status_label.setText(f"Saved CSV to {path}")

    def save_active_chart(self) -> None:
        widget = self.tabs.currentWidget()
        if not isinstance(widget, ChartPanel):
            QtWidgets.QMessageBox.information(
                self,
                "Select a chart tab",
                "Switch to a chart tab first (Size Breakdown, Fault-Path Race, CPU Cost, or RAM Pool & Bypass), "
                "or click 'Save All Charts (4 PNGs)'.",
            )
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Chart PNG", str(ROOT_DIR / f"{widget.slug}.png"), "PNG Image (*.png)"
        )
        if not path:
            return
        widget.figure.savefig(path, dpi=200, facecolor=widget.figure.get_facecolor())
        self.status_label.setText(f"Saved chart PNG to {path}")

    def save_all_charts(self) -> None:
        if not self.last_result:
            return
        out_dir = QtWidgets.QFileDialog.getExistingDirectory(
            self, "Select folder to save all 4 charts (200 DPI PNG)", str(ROOT_DIR)
        )
        if not out_dir:
            return
        out_path = Path(out_dir)
        saved: list[str] = []
        for panel in self._all_chart_panels():
            fpath = out_path / f"{panel.slug}.png"
            panel.figure.savefig(fpath, dpi=200, facecolor=panel.figure.get_facecolor())
            saved.append(fpath.name)
        self.status_label.setText(f"Saved {len(saved)} PNG charts into {out_dir}")


def main() -> int:
    app = QtWidgets.QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("Compressed Memory Benchmarker")
    win = CompressionBenchWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
