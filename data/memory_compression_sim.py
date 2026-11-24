#!/usr/bin/env python3
"""
Memory Compression Simulator & Read-Only Linux Host Telemetry Collector
=======================================================================
Benchmarks 4 KiB (4096-byte) synthetic memory pages across realistic entropy
patterns using available Python compression libraries (including Python 3.14
stdlib `compression.zstd`, `zlib`, `bz2`, `lzma`, and optional `lz4`/`zstandard`
if installed), models a fixed 64 MiB compressed RAM pool with allocator
overhead and incompressible-page bypass, runs a workload mix sensitivity sweep,
and performs strictly read-only Linux host inspection.

Outputs: data/sim_results.json (written alongside this script)
"""

from __future__ import annotations

import argparse
import bz2
import glob
import hashlib
import json
import lzma
import math
import os
import platform
import random
import struct
import sys
import time
import zlib
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

PAGE_SIZE = 4096
BUDGET_MIB = 64
BUDGET_BYTES = BUDGET_MIB * 1024 * 1024  # 67,108,864 bytes
BUDGET_PAGES = BUDGET_BYTES // PAGE_SIZE  # 16,384 physical 4 KiB pages
METADATA_OVERHEAD_BYTES = 64
ALLOC_CLASS_QUANTUM_BYTES = 64
INCOMPRESSIBLE_THRESHOLD_BYTES = 3584  # >= 87.5% of 4096 B -> store uncompressed (bypass)
CORPUS_PAGES_PER_PATTERN = 400
MIXED_CORPUS_PAGES = 1000
SEED = 20261121


def detect_libraries() -> tuple[dict[str, dict], list[dict]]:
    """Detect available compression libraries and construct benchmark configurations."""
    availability: dict[str, dict] = {
        "python_version": platform.python_version(),
        "zlib": {
            "available": True,
            "zlib_version": zlib.ZLIB_VERSION,
            "zlibng_version": getattr(zlib, "ZLIBNG_VERSION", None),
        },
        "bz2": {"available": True},
        "lzma": {"available": True},
    }

    zstd_mod = None
    try:
        import compression.zstd as stdlib_zstd  # Python 3.14+ (PEP 784)

        zstd_mod = stdlib_zstd
        availability["compression.zstd"] = {
            "available": True,
            "zstd_version": getattr(stdlib_zstd, "zstd_version", "unknown"),
            "source": "stdlib (PEP 784)",
        }
    except ImportError:
        availability["compression.zstd"] = {"available": False}

    zstandard_pkg = None
    try:
        import zstandard as ext_zstd  # type: ignore

        zstandard_pkg = ext_zstd
        availability["zstandard"] = {
            "available": True,
            "version": getattr(ext_zstd, "__version__", "unknown"),
        }
    except ImportError:
        availability["zstandard"] = {"available": False}

    pyzstd_pkg = None
    try:
        import pyzstd as ext_pyzstd  # type: ignore

        pyzstd_pkg = ext_pyzstd
        availability["pyzstd"] = {
            "available": True,
            "version": getattr(ext_pyzstd, "__version__", "unknown"),
        }
    except ImportError:
        availability["pyzstd"] = {"available": False}

    lz4_block = None
    try:
        import lz4.block as _lz4_block  # type: ignore

        lz4_block = _lz4_block
        availability["lz4.block"] = {"available": True}
    except ImportError:
        availability["lz4.block"] = {"available": False}

    configs: list[dict] = []

    if lz4_block is not None:
        configs.append({
            "id": "lz4_block",
            "label": "LZ4 (block)",
            "role": "Ultra-fast OS swap default",
            "compress": lambda b: lz4_block.compress(b),
            "decompress": lambda b: lz4_block.decompress(b),
            "repeats": 25,
        })

    if zstd_mod is not None:
        configs.append({
            "id": "zstd_l1",
            "label": "zstd (lvl 1)",
            "role": "Fast OS-grade Zstandard",
            "compress": lambda b: zstd_mod.compress(b, level=1),
            "decompress": lambda b: zstd_mod.decompress(b),
            "repeats": 15,
        })
        configs.append({
            "id": "zstd_l3",
            "label": "zstd (lvl 3)",
            "role": "Linux zram/zswap default",
            "compress": lambda b: zstd_mod.compress(b, level=3),
            "decompress": lambda b: zstd_mod.decompress(b),
            "repeats": 15,
        })
    elif zstandard_pkg is not None:
        cctx1 = zstandard_pkg.ZstdCompressor(level=1)
        cctx3 = zstandard_pkg.ZstdCompressor(level=3)
        dctx = zstandard_pkg.ZstdDecompressor()
        configs.append({
            "id": "zstd_l1",
            "label": "zstd (lvl 1)",
            "role": "Fast OS-grade Zstandard",
            "compress": lambda b, _c=cctx1: _c.compress(b),
            "decompress": lambda b, _d=dctx: _d.decompress(b),
            "repeats": 15,
        })
        configs.append({
            "id": "zstd_l3",
            "label": "zstd (lvl 3)",
            "role": "Linux zram/zswap default",
            "compress": lambda b, _c=cctx3: _c.compress(b),
            "decompress": lambda b, _d=dctx: _d.decompress(b),
            "repeats": 15,
        })
    elif pyzstd_pkg is not None:
        configs.append({
            "id": "zstd_l1",
            "label": "zstd (lvl 1)",
            "role": "Fast OS-grade Zstandard",
            "compress": lambda b: pyzstd_pkg.compress(b, 1),
            "decompress": lambda b: pyzstd_pkg.decompress(b),
            "repeats": 15,
        })
        configs.append({
            "id": "zstd_l3",
            "label": "zstd (lvl 3)",
            "role": "Linux zram/zswap default",
            "compress": lambda b: pyzstd_pkg.compress(b, 3),
            "decompress": lambda b: pyzstd_pkg.decompress(b),
            "repeats": 15,
        })

    configs.extend([
        {
            "id": "zlib_l1",
            "label": "zlib (lvl 1)",
            "role": "Fast Deflate",
            "compress": lambda b: zlib.compress(b, level=1),
            "decompress": lambda b: zlib.decompress(b),
            "repeats": 15,
        },
        {
            "id": "zlib_l6",
            "label": "zlib (lvl 6)",
            "role": "Default Deflate",
            "compress": lambda b: zlib.compress(b, level=6),
            "decompress": lambda b: zlib.decompress(b),
            "repeats": 8,
        },
        {
            "id": "bz2",
            "label": "bz2 (lvl 9)",
            "role": "Burrows-Wheeler heavy",
            "compress": lambda b: bz2.compress(b, compresslevel=9),
            "decompress": lambda b: bz2.decompress(b),
            "repeats": 2,
        },
        {
            "id": "lzma",
            "label": "lzma (default)",
            "role": "Extreme-ratio archive",
            "compress": lambda b: lzma.compress(b),
            "decompress": lambda b: lzma.decompress(b),
            "repeats": 1,
        },
    ])

    return availability, configs


def shannon_entropy_bits_per_byte(pages: list[bytes], sample_limit: int = 100) -> float:
    """Compute empirical Shannon entropy (bits/byte, 0.0 to 8.0) across sampled pages."""
    counts: Counter[int] = Counter()
    total = 0
    for p in pages[:sample_limit]:
        counts.update(p)
        total += len(p)
    if total == 0:
        return 0.0
    entropy = 0.0
    for cnt in counts.values():
        prob = cnt / total
        entropy -= prob * math.log2(prob)
    return entropy


def generate_corpus(n_pages: int = CORPUS_PAGES_PER_PATTERN) -> dict[str, list[bytes]]:
    """Generate deterministic 4 KiB page corpora across 4 core entropy profiles."""
    rng = random.Random(SEED)

    # 1. All-Zero Pages
    zero_page = b"\x00" * PAGE_SIZE
    all_zero = [zero_page for _ in range(n_pages)]

    # 2. Repeated Text (realistic varied log/JSON lines, sliced to 4096 bytes)
    services = ["auth-gw", "kv-cache", "sched-api", "ingest-worker", "pg-pool", "tls-proxy"]
    paths = ["/v1/session", "/v1/metrics", "/v2/events/batch", "/healthz", "/v1/query", "/v2/blobs"]
    statuses = [200, 200, 200, 201, 204, 304, 429, 503]
    levels = ["INFO", "INFO", "INFO", "DEBUG", "WARN"]
    regions = ["us-east", "eu-west", "ap-south"]

    repeated_text: list[bytes] = []
    for p_idx in range(n_pages):
        chunks: list[bytes] = []
        total_len = 0
        line_no = 0
        base_ts = 1795166400 + p_idx * 37
        while total_len < PAGE_SIZE:
            svc = services[(p_idx + line_no) % len(services)]
            path = paths[(p_idx * 3 + line_no) % len(paths)]
            status = statuses[(p_idx + line_no * 5) % len(statuses)]
            lvl = levels[(p_idx + line_no) % len(levels)]
            reg = regions[(p_idx + line_no // 4) % len(regions)]
            lat_ms = 4 + ((p_idx * 7 + line_no * 13) % 45)
            req_id = f"{(p_idx * 97 + line_no * 31) & 0xFFFF:04x}"
            uid = 1000 + ((p_idx * 11 + line_no * 3) % 120)
            bytes_tx = 256 + ((line_no * 64 + p_idx * 16) % 2048)
            line = (
                f'{{"ts":{base_ts + line_no},"lvl":"{lvl}","svc":"{svc}","reg":"{reg}",'
                f'"req":"{req_id}","uid":{uid},"path":"{path}","code":{status},'
                f'"ms":{lat_ms},"bytes":{bytes_tx}}}\n'
            ).encode("ascii")
            chunks.append(line)
            total_len += len(line)
            line_no += 1
        repeated_text.append(b"".join(chunks)[:PAGE_SIZE])

    # 3. Structured Numerical Data (128 x 32-byte packed sensor/telemetry records = 4096 B)
    # Record format (<Q I f f f h H H):
    #   timestamp_ms (8B), sensor_id (4B), temp_c (4B), voltage_v (4B),
    #   pressure_kpa (4B), delta_mv (2B), flags (2B), crc_tag (2B) -> Wait: 8+4+4+4+4+2+2+4 = 32B
    # Using <Q I f f f h H I = 8+4+4+4+4+2+2+4 = 32 bytes * 128 records = 4096 bytes.
    rec_struct = struct.Struct("<QIfffhHI")
    assert rec_struct.size == 32
    records_per_page = PAGE_SIZE // rec_struct.size  # 128

    structured_numeric: list[bytes] = []
    for p_idx in range(n_pages):
        buf = bytearray(PAGE_SIZE)
        base_ms = 1795166400000 + p_idx * 128000
        sensor_base = (p_idx % 16) * 100
        offset = 0
        for r_idx in range(records_per_page):
            ts_ms = base_ms + r_idx * 1000
            sid = sensor_base + (r_idx % 8)
            temp = round(21.5 + 0.05 * ((p_idx + r_idx) % 40), 2)
            volt = round(3.30 + 0.01 * ((r_idx % 10) - 5), 3)
            press = round(101.25 + 0.02 * ((p_idx * 3 + r_idx) % 25), 2)
            delta_mv = ((r_idx * 7 + p_idx) % 21) - 10
            flags = (r_idx & 0x3) | ((p_idx & 0x7) << 4)
            seq_tag = (p_idx << 8) | r_idx
            rec_struct.pack_into(buf, offset, ts_ms, sid, temp, volt, press, delta_mv, flags, seq_tag)
            offset += rec_struct.size
        structured_numeric.append(bytes(buf))

    # 4. High-Entropy Random Data (seeded SHA-256 counter stream -> ~8.00 bits/byte)
    high_entropy: list[bytes] = []
    chunks_per_page = PAGE_SIZE // 32  # 128 * 32 = 4096 bytes
    for p_idx in range(n_pages):
        parts = [
            hashlib.sha256(f"entropy-{SEED}-{p_idx}-{c_idx}".encode("ascii")).digest()
            for c_idx in range(chunks_per_page)
        ]
        high_entropy.append(b"".join(parts))

    # 5. Mixed Realistic Workload (15% zero, 35% repeated text, 30% structured numeric, 20% high-entropy)
    n_zero = int(round(MIXED_CORPUS_PAGES * 0.15))
    n_text = int(round(MIXED_CORPUS_PAGES * 0.35))
    n_num = int(round(MIXED_CORPUS_PAGES * 0.30))
    n_rand = MIXED_CORPUS_PAGES - n_zero - n_text - n_num
    mixed_pages: list[bytes] = []
    for i in range(n_zero):
        mixed_pages.append(all_zero[i % n_pages])
    for i in range(n_text):
        mixed_pages.append(repeated_text[i % n_pages])
    for i in range(n_num):
        mixed_pages.append(structured_numeric[i % n_pages])
    for i in range(n_rand):
        mixed_pages.append(high_entropy[i % n_pages])
    rng.shuffle(mixed_pages)

    return {
        "all_zero": all_zero,
        "repeated_text": repeated_text,
        "structured_numeric": structured_numeric,
        "high_entropy": high_entropy,
        "mixed_realistic": mixed_pages,
    }


def round_up(val: int, quantum: int) -> int:
    return ((val + quantum - 1) // quantum) * quantum


def allocated_bytes_with_bypass(raw_comp_len: int) -> tuple[int, bool]:
    """
    Model zsmalloc-style slot sizing with incompressible-page bypass.
    Returns (allocated_bytes, was_bypassed).
    """
    if raw_comp_len >= INCOMPRESSIBLE_THRESHOLD_BYTES:
        return PAGE_SIZE, True
    slot = round_up(raw_comp_len, ALLOC_CLASS_QUANTUM_BYTES) + METADATA_OVERHEAD_BYTES
    if slot >= PAGE_SIZE:
        return PAGE_SIZE, True
    return slot, False


def allocated_bytes_no_bypass(raw_comp_len: int) -> int:
    """Naive model without incompressible bypass (retains expansion headers + metadata)."""
    return round_up(raw_comp_len, ALLOC_CLASS_QUANTUM_BYTES) + METADATA_OVERHEAD_BYTES


def benchmark_pair(
    pages: list[bytes],
    comp_fn: Callable[[bytes], bytes],
    decomp_fn: Callable[[bytes], bytes],
    repeats: int,
) -> dict:
    """Benchmark compression and decompression on a page list and compute exact metrics."""
    # Warm-up + full round-trip verification pass (every page)
    compressed_pages = [comp_fn(p) for p in pages]
    for orig, comp in zip(pages, compressed_pages):
        assert decomp_fn(comp) == orig, "Round-trip decompression mismatch!"

    comp_lens = [len(c) for c in compressed_pages]
    mean_comp_bytes = sum(comp_lens) / len(comp_lens)
    min_comp_bytes = min(comp_lens)
    max_comp_bytes = max(comp_lens)
    ratio = PAGE_SIZE / mean_comp_bytes
    space_savings_pct = (1.0 - (mean_comp_bytes / PAGE_SIZE)) * 100.0

    # Time compression
    t0 = time.perf_counter_ns()
    for _ in range(repeats):
        for p in pages:
            _ = comp_fn(p)
    t1 = time.perf_counter_ns()

    # Time decompression
    t2 = time.perf_counter_ns()
    for _ in range(repeats):
        for c in compressed_pages:
            _ = decomp_fn(c)
    t3 = time.perf_counter_ns()

    total_calls = repeats * len(pages)
    comp_us = (t1 - t0) / total_calls / 1000.0
    decomp_us = (t3 - t2) / total_calls / 1000.0

    # Decimal MB/s (1 MB = 1,000,000 bytes): PAGE_SIZE bytes / (us * 1e-6 s) / 1e6 = PAGE_SIZE / us
    comp_mbps = PAGE_SIZE / comp_us
    decomp_mbps = PAGE_SIZE / decomp_us

    # Budget model (per-page accurate simulation across corpus)
    bypass_allocs = []
    naive_allocs = []
    bypass_count = 0
    for clen in comp_lens:
        b_alloc, bypassed = allocated_bytes_with_bypass(clen)
        bypass_allocs.append(b_alloc)
        naive_allocs.append(allocated_bytes_no_bypass(clen))
        if bypassed:
            bypass_count += 1

    mean_alloc_bypass = sum(bypass_allocs) / len(bypass_allocs)
    mean_alloc_naive = sum(naive_allocs) / len(naive_allocs)

    logical_pages_bypass = BUDGET_BYTES / mean_alloc_bypass
    logical_pages_naive = BUDGET_BYTES / mean_alloc_naive
    mult_bypass = logical_pages_bypass / BUDGET_PAGES
    mult_naive = logical_pages_naive / BUDGET_PAGES

    return {
        "pages_tested": len(pages),
        "repeats": repeats,
        "mean_compressed_bytes": round(mean_comp_bytes, 2),
        "min_compressed_bytes": min_comp_bytes,
        "max_compressed_bytes": max_comp_bytes,
        "compression_ratio": round(ratio, 3),
        "space_savings_pct": round(space_savings_pct, 2),
        "mean_comp_us": round(comp_us, 3),
        "mean_decomp_us": round(decomp_us, 3),
        "comp_throughput_mbps": round(comp_mbps, 2),
        "decomp_throughput_mbps": round(decomp_mbps, 2),
        "decomp_speedup_vs_comp": round(comp_us / decomp_us, 2) if decomp_us > 0 else 0.0,
        "budget_model_with_bypass": {
            "mean_slot_bytes": round(mean_alloc_bypass, 2),
            "bypassed_fraction_pct": round((bypass_count / len(comp_lens)) * 100.0, 2),
            "logical_pages_retained": round(logical_pages_bypass),
            "effective_ram_mib": round((logical_pages_bypass * PAGE_SIZE) / (1024 * 1024), 2),
            "capacity_multiplier": round(mult_bypass, 3),
        },
        "budget_model_no_bypass": {
            "mean_slot_bytes": round(mean_alloc_naive, 2),
            "logical_pages_retained": round(logical_pages_naive),
            "effective_ram_mib": round((logical_pages_naive * PAGE_SIZE) / (1024 * 1024), 2),
            "capacity_multiplier": round(mult_naive, 3),
        },
    }


def compute_mix_sensitivity(results: dict) -> list[dict]:
    """
    Sweep compressible page share from 0% to 100% (split 50% repeated_text + 50% structured_numeric),
    with remaining share high_entropy, under the 64 MiB budget model.
    """
    shares = [0, 25, 50, 75, 100]
    algos_to_track = [k for k in ["zstd_l3", "zlib_l1", "zlib_l6", "lzma"] if k in results["benchmarks"]["repeated_text"]]
    sweep: list[dict] = []

    for pct in shares:
        frac = pct / 100.0
        entry: dict = {"compressible_pct": pct, "high_entropy_pct": 100 - pct, "algorithms": {}}
        for aid in algos_to_track:
            text_m = results["benchmarks"]["repeated_text"][aid]
            num_m = results["benchmarks"]["structured_numeric"][aid]
            rand_m = results["benchmarks"]["high_entropy"][aid]

            comp_slot = 0.5 * text_m["budget_model_with_bypass"]["mean_slot_bytes"] + 0.5 * num_m["budget_model_with_bypass"]["mean_slot_bytes"]
            rand_slot = rand_m["budget_model_with_bypass"]["mean_slot_bytes"]
            mean_slot = frac * comp_slot + (1.0 - frac) * rand_slot

            logical_pages = BUDGET_BYTES / mean_slot
            mult = logical_pages / BUDGET_PAGES

            # CPU microseconds spent compressing per MiB of net capacity gained above baseline
            comp_us_per_page = frac * (0.5 * text_m["mean_comp_us"] + 0.5 * num_m["mean_comp_us"]) + (1.0 - frac) * rand_m["mean_comp_us"]
            total_comp_ms = (logical_pages * comp_us_per_page) / 1000.0
            net_pages_gained = max(logical_pages - BUDGET_PAGES, 0.0)
            net_mib_gained = (net_pages_gained * PAGE_SIZE) / (1024 * 1024)
            cpu_ms_per_mib_gained = (total_comp_ms / net_mib_gained) if net_mib_gained > 0.1 else None

            entry["algorithms"][aid] = {
                "mean_slot_bytes": round(mean_slot, 2),
                "logical_pages_retained": round(logical_pages),
                "capacity_multiplier": round(mult, 3),
                "effective_ram_mib": round((logical_pages * PAGE_SIZE) / (1024 * 1024), 2),
                "total_compress_cpu_ms": round(total_comp_ms, 2),
                "cpu_ms_per_mib_gained": round(cpu_ms_per_mib_gained, 3) if cpu_ms_per_mib_gained is not None else None,
            }
        sweep.append(entry)
    return sweep


def read_only_host_inspection() -> dict:
    """Strictly read-only inspection of Linux swap/zram/zswap telemetry."""
    info: dict = {
        "read_only": True,
        "hostname": platform.node(),
        "kernel_release": platform.release(),
        "kernel_version": platform.version(),
        "machine": platform.machine(),
    }

    # /proc/swaps
    swaps_path = Path("/proc/swaps")
    if swaps_path.exists():
        raw_swaps = swaps_path.read_text(encoding="utf-8", errors="replace").splitlines()
        parsed_swaps = []
        for line in raw_swaps[1:]:
            parts = line.split()
            if len(parts) >= 5:
                try:
                    parsed_swaps.append({
                        "filename": " ".join(parts[:-4]),
                        "type": parts[-4],
                        "size_kib": int(parts[-3]),
                        "used_kib": int(parts[-2]),
                        "priority": int(parts[-1]),
                    })
                except ValueError:
                    continue
        info["proc_swaps_raw"] = raw_swaps
        info["proc_swaps"] = parsed_swaps
    else:
        info["proc_swaps_raw"] = []
        info["proc_swaps"] = []

    # /proc/meminfo (relevant memory, swap, zswap lines)
    meminfo_keys = (
        "MemTotal", "MemFree", "MemAvailable", "Buffers", "Cached",
        "SwapCached", "SwapTotal", "SwapFree", "Zswap", "Zswapped",
    )
    meminfo: dict[str, int] = {}
    meminfo_raw: list[str] = []
    meminfo_path = Path("/proc/meminfo")
    if meminfo_path.exists():
        for line in meminfo_path.read_text(encoding="utf-8", errors="replace").splitlines():
            key = line.split(":", 1)[0].strip()
            if key in meminfo_keys:
                meminfo_raw.append(line)
                val_part = line.split(":", 1)[1].strip().split()[0]
                meminfo[f"{key}_kib"] = int(val_part)
    info["proc_meminfo"] = meminfo
    info["proc_meminfo_raw"] = meminfo_raw

    # /sys/block/zram*
    zram_devices = []
    for dev_dir in sorted(glob.glob("/sys/block/zram*")):
        dev = {"device": os.path.basename(dev_dir), "path": dev_dir}
        for attr in ("disksize", "comp_algorithm", "mm_stat", "backing_dev", "initstate", "io_stat"):
            ap = Path(dev_dir) / attr
            if ap.exists():
                try:
                    dev[attr] = ap.read_text(encoding="utf-8", errors="replace").strip()
                except OSError as exc:
                    dev[attr] = f"unreadable: {exc}"
        # Parse mm_stat standard Linux kernel fields:
        # orig_data_size compr_data_size mem_used_total mem_limit mem_used_max same_pages pages_compacted huge_pages [huge_pages_since]
        if "mm_stat" in dev and not str(dev["mm_stat"]).startswith("unreadable"):
            nums = [int(x) for x in dev["mm_stat"].split()]
            field_names = [
                "orig_data_size_bytes", "compr_data_size_bytes", "mem_used_total_bytes",
                "mem_limit_bytes", "mem_used_max_bytes", "same_pages",
                "pages_compacted", "huge_pages", "huge_pages_since",
            ]
            parsed_mm = dict(zip(field_names, nums))
            if parsed_mm.get("compr_data_size_bytes", 0) > 0:
                parsed_mm["payload_compression_ratio"] = round(
                    parsed_mm["orig_data_size_bytes"] / parsed_mm["compr_data_size_bytes"], 2
                )
            if parsed_mm.get("mem_used_total_bytes", 0) > 0:
                parsed_mm["effective_compression_ratio"] = round(
                    parsed_mm["orig_data_size_bytes"] / parsed_mm["mem_used_total_bytes"], 2
                )
            zram_devices.append({**dev, "mm_stat_parsed": parsed_mm})
        else:
            zram_devices.append(dev)
    info["zram_devices"] = zram_devices

    # /sys/module/zswap/parameters/*
    zswap_params = {}
    for p in sorted(glob.glob("/sys/module/zswap/parameters/*")):
        name = os.path.basename(p)
        try:
            zswap_params[name] = Path(p).read_text(encoding="utf-8", errors="replace").strip()
        except OSError as exc:
            zswap_params[name] = f"unreadable: {exc}"
    info["zswap_parameters"] = zswap_params

    return info


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Benchmark 4 KiB page compression and collect read-only Linux swap telemetry."
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path(__file__).resolve().parent / "sim_results.json",
        help="Output JSON path (default: data/sim_results.json alongside this script).",
    )
    parser.add_argument(
        "--allow-missing-zstd",
        action="store_true",
        help="Run with stdlib codecs only if no Zstandard module is installed.",
    )
    args = parser.parse_args()

    availability, configs = detect_libraries()
    has_zstd = any(c["id"] == "zstd_l3" for c in configs)
    if not has_zstd and not args.allow_missing_zstd:
        sys.stderr.write(
            "Error: No Zstandard module found (Python < 3.14 lacks stdlib compression.zstd).\n"
            "Install dependencies first:\n"
            "  python3 -m pip install -r requirements.txt\n"
            "  # or on Ubuntu/Debian: sudo apt install python3-zstandard\n"
            "(Pass --allow-missing-zstd to run stdlib-only benchmarks without zstd.)\n"
        )
        sys.exit(1)

    corpus = generate_corpus(CORPUS_PAGES_PER_PATTERN)

    pattern_meta = {
        "all_zero": {
            "label": "All-Zero Pages",
            "short_label": "All-Zero",
            "description": "4096 zero bytes (uninitialized/cleared anonymous pages)",
            "shannon_entropy_bpb": round(shannon_entropy_bits_per_byte(corpus["all_zero"]), 3),
        },
        "repeated_text": {
            "label": "Repeated Text",
            "short_label": "Repeated Text",
            "description": "Varied structured JSON log lines sliced to 4096 B",
            "shannon_entropy_bpb": round(shannon_entropy_bits_per_byte(corpus["repeated_text"]), 3),
        },
        "structured_numeric": {
            "label": "Structured Numerical",
            "short_label": "Structured Numeric",
            "description": "128x 32B packed time-series sensor structs (4096 B)",
            "shannon_entropy_bpb": round(shannon_entropy_bits_per_byte(corpus["structured_numeric"]), 3),
        },
        "high_entropy": {
            "label": "High-Entropy Random",
            "short_label": "High-Entropy",
            "description": "Seeded SHA-256 stream simulating encrypted/compressed buffers",
            "shannon_entropy_bpb": round(shannon_entropy_bits_per_byte(corpus["high_entropy"]), 3),
        },
        "mixed_realistic": {
            "label": "Mixed Realistic (15/35/30/20)",
            "short_label": "Mixed Realistic",
            "description": "1000-page mix: 15% zero, 35% text, 30% numeric, 20% random",
            "shannon_entropy_bpb": round(shannon_entropy_bits_per_byte(corpus["mixed_realistic"], sample_limit=250), 3),
        },
    }

    benchmarks: dict[str, dict[str, dict]] = {}
    for pname, pages in corpus.items():
        benchmarks[pname] = {}
        for cfg in configs:
            benchmarks[pname][cfg["id"]] = benchmark_pair(
                pages,
                cfg["compress"],
                cfg["decompress"],
                cfg["repeats"],
            )

    results = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "parameters": {
            "page_size_bytes": PAGE_SIZE,
            "corpus_pages_per_core_pattern": CORPUS_PAGES_PER_PATTERN,
            "mixed_corpus_pages": MIXED_CORPUS_PAGES,
            "mixed_weights": {
                "all_zero": 0.15,
                "repeated_text": 0.35,
                "structured_numeric": 0.30,
                "high_entropy": 0.20,
            },
            "ram_budget_mib": BUDGET_MIB,
            "ram_budget_bytes": BUDGET_BYTES,
            "ram_budget_physical_pages": BUDGET_PAGES,
            "allocator_quantum_bytes": ALLOC_CLASS_QUANTUM_BYTES,
            "metadata_overhead_bytes": METADATA_OVERHEAD_BYTES,
            "incompressible_bypass_threshold_bytes": INCOMPRESSIBLE_THRESHOLD_BYTES,
            "throughput_unit": "decimal MB/s (1 MB = 1,000,000 bytes)",
        },
        "libraries_availability": availability,
        "libraries_tested": [
            {"id": c["id"], "label": c["label"], "role": c["role"], "repeats": c["repeats"]}
            for c in configs
        ],
        "patterns": pattern_meta,
        "benchmarks": benchmarks,
    }

    results["mix_sensitivity_sweep"] = compute_mix_sensitivity(results)
    results["host_inspection"] = read_only_host_inspection()

    out_path = args.output.resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"Wrote {out_path} ({out_path.stat().st_size} bytes)")

    # Print concise summary table to stdout
    print("\n=== Pattern Entropy (bits/byte) ===")
    for pname, meta in pattern_meta.items():
        print(f"  {pname:20s}: {meta['shannon_entropy_bpb']:.3f} bits/byte")

    print("\n=== Benchmark Summary (Size / Ratio / Comp us / Decomp us / 64MiB Pages) ===")
    for pname, algos in benchmarks.items():
        print(f"\n[{pname}]")
        for aid, m in algos.items():
            bm = m["budget_model_with_bypass"]
            nm = m["budget_model_no_bypass"]
            print(
                f"  {aid:8s}: {m['mean_compressed_bytes']:7.1f} B ({m['compression_ratio']:6.2f}x, "
                f"{m['space_savings_pct']:6.2f}% saved) | "
                f"comp={m['mean_comp_us']:7.2f}us ({m['comp_throughput_mbps']:7.1f} MB/s) | "
                f"decomp={m['mean_decomp_us']:6.2f}us ({m['decomp_throughput_mbps']:8.1f} MB/s) | "
                f"64MiB={bm['logical_pages_retained']:6d}p ({bm['capacity_multiplier']:.2f}x) "
                f"[no-bypass={nm['logical_pages_retained']:6d}p ({nm['capacity_multiplier']:.2f}x)]"
            )


if __name__ == "__main__":
    main()
