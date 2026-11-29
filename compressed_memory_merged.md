---
marp: true
theme: default
paginate: true
math: mathjax
size: 16:9
style: |
  :root { --navy:#0f2a44; --blue:#2563eb; --teal:#0d9488; --orange:#f59e0b; --red:#dc2626; --muted:#64748b; }
  section { background:#f8fafc; color:var(--navy); font-family:"Noto Sans","DejaVu Sans","Liberation Sans",sans-serif; font-size:26px; padding:52px 64px 56px; }
  h1 { font-size:44px; color:var(--navy); margin:0 0 18px; line-height:1.15; }
  h2 { font-size:28px; color:var(--navy); margin:0 0 8px; }
  .kicker { font-size:15px; letter-spacing:.12em; text-transform:uppercase; color:var(--blue); font-weight:700; margin-bottom:4px; }
  strong { color:var(--navy); }
  footer { font-size:13px; color:var(--muted); }
  section::after { font-size:14px; color:var(--muted); }
  .cols { display:grid; grid-template-columns:repeat(3,1fr); gap:20px; margin-bottom:16px; }
  .cols2 { display:grid; grid-template-columns:1fr 1fr; gap:24px; }
  .cols4 { display:grid; grid-template-columns:repeat(4,1fr); gap:16px; }
  .card { background:#fff; border-radius:10px; padding:16px 20px; border-top:5px solid var(--blue); box-shadow:0 1px 3px rgba(15,42,68,.12); font-size:22px; line-height:1.35; }
  .card h3 { margin:0 0 6px; font-size:25px; color:var(--navy); }
  .t { border-top-color:var(--teal); } .o { border-top-color:var(--orange); } .r { border-top-color:var(--red); }
  .note { background:#e6f6f4; border-left:6px solid var(--teal); padding:12px 18px; border-radius:6px; font-size:22px; margin-top:18px; }
  .warn { background:#fff7ed; border-left:6px solid var(--orange); padding:12px 18px; border-radius:6px; font-size:22px; margin-top:18px; }
  .big { font-size:48px; font-weight:800; color:var(--blue); line-height:1.1; }
  .src { position:absolute; bottom:22px; left:64px; right:120px; font-size:13px; color:var(--muted); }
  table { font-size:21px; border-collapse:collapse; width:100%; display:table; }
  th strong { color:#fff; }
  section.lead p.sub { font-size:34px; color:#5eead4; margin-top:0; }
  th { background:var(--navy); color:#fff; text-align:left; padding:8px 12px; }
  td { background:#fff; padding:7px 12px; border-bottom:1px solid #e2e8f0; }
  ul { margin-top:6px; } li { margin:4px 0; }
  img { display:block; margin:0 auto; }
  section.method { font-size:23px; }
  section.method table { font-size:20px; }
  section.lead { background:linear-gradient(135deg,#0b1f35 0%,#0f2a44 55%,#0d4a55 100%); color:#fff; justify-content:center; }
  section.lead h1 { color:#fff; font-size:66px; margin-bottom:6px; }
  section.lead p { color:#cbd5e1; }
  section.lead .kicker { color:#5eead4; }
  section.lead footer, section.lead::after { color:#94a3b8; }
  section.part { background:var(--navy); color:#fff; justify-content:center; }
  section.part h1 { color:#fff; font-size:56px; }
  section.part p { color:#cbd5e1; font-size:28px; }
  section.part .kicker { color:#fbbf24; }
  section.closing { background:linear-gradient(135deg,#0b1f35 0%,#0f2a44 55%,#0d4a55 100%); color:#fff; justify-content:center; align-items:center; text-align:center; }
  section.closing .kicker { color:#5eead4; margin-bottom:14px; }
  section.closing h1 { color:#fff; font-size:74px; margin:0; letter-spacing:-0.01em; }
  section.closing .bar { width:72px; height:4px; background:#5eead4; border-radius:2px; margin:24px auto; }
  section.closing p { color:#cbd5e1; font-size:26px; margin:0; }
---

<!-- _class: lead -->
<!-- _paginate: false -->

<div class="kicker">Operating Systems · Theory + Practical Investigation</div>

# Compressed Memory

<p class="sub">zram, zswap, and the CPU–capacity trade-off</p>

Keep cold pages in RAM — but spend CPU cycles to make them smaller.

<!-- Speaker: Two parts. Part I: how the kernel uses compression under memory pressure. Part II: what a reproducible 4 KiB page experiment shows about when it pays off. -->

---

<div class="kicker">Part I · The core idea</div>

# Trade CPU work for memory headroom

<div class="cols">
<div class="card"><h3>Capacity</h3>Compressed cold pages take fewer bytes, so a fixed RAM pool holds more logical pages.</div>
<div class="card t"><h3>Latency</h3>Decompressing (µs) can beat a storage fault (100 µs – 10 ms), but it is still extra work.</div>
<div class="card o"><h3>Risk</h3>Incompressible data burns CPU, can grow slightly, and returns almost no capacity.</div>
</div>

<div class="note"><strong>Compression does not create memory.</strong> It changes the cost of keeping a page: bytes, CPU time, metadata, and fault latency.</div>

<!-- Speaker: the whole talk is about when this trade is worth it. -->

---

<div class="kicker">Part I · Memory pressure</div>

# Reclaim creates the opportunity

<div class="cols4">
<div class="card"><h3>1 · Pressure</h3>Free memory falls below watermarks; reclaim starts.</div>
<div class="card"><h3>2 · File pages</h3>Clean cache is dropped; dirty data is written back.</div>
<div class="card"><h3>3 · Anonymous</h3>Heap and stack have no file backing — they must be swapped.</div>
<div class="card"><h3>4 · Reuse</h3>A later access faults the page back in.</div>
</div>

<div class="note"><strong>The design choice:</strong> pay for storage I/O — or turn cold anonymous pages into smaller objects that stay in RAM.</div>

<div class="src">Source: Linux kernel documentation, “Concepts overview” [1].</div>

---

<div class="kicker">Part I · Four mechanisms</div>

# RAM, disk swap, zram, and zswap

| Mechanism | Where the cold page lives | Fault path |
|---|---|---|
| **Plain RAM** | Uncompressed page frame | Normal access |
| **Disk swap** | Swap partition / file on SSD or HDD | Major fault + storage I/O |
| **zram** | Compressed object in a RAM block device | Decompress |
| **zswap** | Compressed RAM cache in front of disk swap | Hit: decompress · Miss: I/O |

<div class="warn">“Compressed RAM” is the strategy. <strong>zram</strong> and <strong>zswap</strong> are two different Linux integrations of it.</div>

<div class="src">Sources: Linux kernel zram and zswap documentation [2][3].</div>

---

<div class="kicker">Part I · Linux zram</div>

# zram: the swap device <em>is</em> compressed RAM

![w:1050px](diagrams/zram.png)

<div class="cols">
<div class="card"><h3>Block interface</h3>Swap writes to <code>/dev/zramX</code> like a disk.</div>
<div class="card t"><h3>No disk needed</h3>Optional writeback device exists, but RAM is the backing.</div>
<div class="card o"><h3>Zero pages</h3><code>same_pages</code> stores a flag, not data.</div>
</div>

<div class="src">Source: Linux kernel zram documentation [2].</div>

---

<div class="kicker">Part I · Linux zswap</div>

# zswap: a compressed cache with a disk escape route

![w:1000px](diagrams/zswap.png)

<div class="cols">
<div class="card"><h3>Cache hit</h3>Page is in the pool → decompress, no storage read.</div>
<div class="card t"><h3>Bounded pool</h3>Capped by <code>max_pool_percent</code>; LRU evicts to disk.</div>
<div class="card o"><h3>Rejects</h3>Incompressible pages go straight to the backing swap.</div>
</div>

<div class="src">Source: Linux kernel zswap documentation [3]. A backing swap device is mandatory.</div>

---

<div class="kicker">Part I · Choosing a mechanism</div>

# zram vs zswap: choose by the failure path

| Question | zram | zswap |
|---|---|---|
| Backing disk required? | **No** (optional writeback) | **Yes** — it is the fallback |
| Pool full? | Device fills; no spill unless writeback | LRU evicts to disk |
| Incompressible pages? | Stored as-is (“huge” pages) | Rejected to disk |
| Natural fit | Phones, embedded, diskless, laptops | Desktops / servers with real swap |

<div class="note">Ask first: <strong>“Where does the page go when compression fails or the pool is full?”</strong> The answer picks the mechanism.</div>

---

<div class="kicker">Part I · Beyond Linux</div>

# Windows shares the principle, not the interface

<div class="cols2">
<div class="card t"><h3>Shared principle</h3>

- Retains trimmed pages in an in-RAM **Compression Store** (Windows 10+)
- Reduces hard page faults to `pagefile.sys` using the same CPU-for-RAM trade-off
- Visible in Task Manager (*Compressed*) and via `Get-MMAgent`

</div>
<div class="card o"><h3>Key differences</h3>

- Integrated into the Memory Manager — not a block device (`zram`) or swap cache (`zswap`)
- No public codec selection or `mm_stat`-style allocator breakdown
- Do not assume identical eviction policies or byte-for-byte accounting

</div>
</div>

<div class="note"><strong>Architectural parallel:</strong> Linux and Windows both compress cold pages in RAM to avoid slower disk paging — only the interface and observability differ.</div>

<div class="src">Sources: Microsoft Learn, “Memory Compression in Windows 10 RTM” and Get-MMAgent documentation [4].</div>

---

<div class="kicker">Part I · Metrics</div>

# Ratio sets the capacity ceiling

$$
r = \frac{S}{C} \qquad \text{saved} = \left(1-\frac{1}{r}\right)\times 100\%
$$

<div class="cols">
<div class="card"><h3>r = 1</h3>0 % saved — no gain</div>
<div class="card t"><h3>r = 3</h3>66.7 % saved</div>
<div class="card o"><h3>r = 10</h3>90 % saved</div>
</div>

$$
N \approx \left\lfloor \frac{B}{\bar{c} + m} \right\rfloor
$$

<p style="font-size:21px;margin-bottom:6px">For a mixed pool, average the <strong>compressed bytes</strong>, not the ratios.</p>
<p style="font-size:18px;color:#64748b;margin-top:0"><strong>S</strong> = original size · <strong>C</strong> = compressed size · <strong>B</strong> = RAM budget · <strong>c̄</strong> = mean compressed size · <strong>m</strong> = per-page metadata/allocator cost</p>

---

<div class="kicker">Part I · CPU and latency</div>

# The payoff is a race against the fault path

$$
T_{\text{RAM hit}} \approx T_{\text{lookup}} + T_{\text{decompress}}
\qquad
T_{\text{disk fault}} \approx T_{\text{queue}} + T_{\text{storage I/O}}
$$

<div class="cols">
<div class="card"><h3>Store path</h3>Compression runs during reclaim — it can delay freeing memory.</div>
<div class="card t"><h3>Fault path</h3>Decompression is <strong>synchronous</strong>: the application waits for it.</div>
<div class="card o"><h3>System cost</h3>Metadata, allocator slack, locking, and cache effects are not free.</div>
</div>

<div class="note">So <strong>decompression speed matters more than compression speed</strong> — and ratio only matters if the page is actually reused.</div>

---

<!-- _class: part -->

<div class="kicker">Part II · Practical investigation</div>

# What do the measurements say?

Synthetic 4 KiB pages · 6 compressor settings · a 64 MiB pool model · read-only host inspection

---

<!-- _class: method -->

<div class="kicker">Part II · Method</div>

# A reproducible 4 KiB page experiment

<div class="cols2">
<div>

- **400 pages** per pattern + **1,000-page mix** (15 % zero · 35 % text · 30 % numeric · 20 % random)
- Each page compressed **independently** (no shared dictionary)
- **6 settings, 4 libraries:** zstd 1/3, zlib 1/6, bz2 9, lzma
- Every page round-trip verified
- 64 MiB pool model (**16,384** uncompressed pages): 64 B slots + 64 B metadata, pages ≥ 3584 B stored raw

</div>
<div>

| Pattern | Entropy (bits/byte) |
|---|---|
| All-zero | 0.00 |
| Repeated text (JSON logs) | 4.77 |
| Structured numeric | 5.76 |
| High-entropy (SHA-256 stream) | 8.00 |
| Mixed | 6.16 |

</div>
</div>

<div class="warn"><strong>Scope:</strong> user-space Python 3.14 libraries, not the kernel's code path. LZ4 was <strong>not available</strong> and was not tested.</div>

---

<div class="kicker">Part II · Result 1</div>

# Redundancy decides the value

![w:900px](charts/ratio_by_pattern.png)

<div class="note">Zero and text pages compress dramatically. Random pages <strong>don't compress at all</strong> — entropy is a good first predictor.</div>

<div class="src">zstd level 3, 400 pages per pattern. Data: sim_results.json.</div>

---

<div class="kicker">Part II · Result 2</div>

# Fast compressors win the page-fault race

![w:820px](charts/mixed_ratio_vs_latency.png)

<div class="note">On the mixed workload, <strong>zstd 1 is both faster and higher-ratio than zstd 3</strong>. bz2 is slower <em>and</em> worse.</div>

<div class="src">Mixed workload, mean per-page decompression time. zstd/zlib: 8–15 repeats; bz2: 2; lzma: 1 — treat the heavy compressors as rough.</div>

---

<div class="kicker">Part II · Result 3</div>

# Heavy compressors cost far more than they return

![w:860px](charts/mixed_cpu.png)

<div class="note"><strong>lzma vs zstd 3:</strong> +13 % ratio (2.83× vs 2.51×) for <strong>80× the compression CPU</strong> and 5× slower decompression.</div>

<div class="src">Mixed workload, mean µs per 4 KiB page. Python call overhead included.</div>

---

<div class="kicker">Part II · Result 4</div>

# Fixed 64 MiB budget: logical pages retained

![w:880px](charts/budget_pages.png)

<div class="note">Vs. <strong>16,384 uncompressed pages</strong>, zstd 3 retains <strong>39,327 mixed</strong> (154 MiB) and <strong>73,289 text</strong> pages. Off-scale: <strong>All-zero</strong> reaches <strong>524,288 pages</strong> (2,048 MiB · 32×) under the 128 B slot floor.</div>

<div class="src">64 MiB pool model (64 B slot + 64 B metadata, bypass ≥ 3584 B). zstd 1 on mixed reaches 40,914 pages (2.50×). Data: sim_results.json.</div>

---

<div class="kicker">Part II · Result 5</div>

# Capacity depends on what share of pages compress

![w:820px](charts/sweep.png)

<div class="note">At 50 % compressible, zstd 3 holds <strong>24,544 pages (1.50×</strong> vs. 16,384 uncompressed). lzma reaches 65,139 (3.98×) at 100 % — at <strong>~60× more CPU per MiB gained</strong> (254 vs 4.2 ms/MiB).</div>

---

<div class="kicker">Part II · Result 6</div>

# Incompressible pages must be rejected

<div class="cols2">
<div>

![w:620px](charts/bypass.png)

</div>
<div>

- Storing random pages compressed **loses** capacity: headers + metadata exceed 4096 B
- bz2 drops to **0.88×** (**14,354** vs. 16,384 pages)
- Storing pages ≥ 3584 B raw keeps all **16,384 pages** (**1.00×**)
- Real kernels do the same: zswap **rejects** poorly compressing pages to disk; zram stores them raw as “huge” pages

</div>
</div>

<div class="src">High-entropy pattern, 64 MiB pool model. Note: y-axis starts at 0.80.</div>

---

<div class="kicker">Part II · Read-only host snapshots</div>

# Real zram accounting exposes hidden overhead

| Snapshot (zram0, zstd) | Stored | Compressed | RAM used | Payload ratio | **Effective ratio** |
|---|---|---|---|---|---|
| Snapshot 1 (light load) | 2.63 MiB | 0.60 MiB | 1.55 MiB | 4.39× | **1.70×** |
| Snapshot 2 (near-idle) | 0.55 MiB | 0.12 MiB | 0.96 MiB | 4.62× | **0.57×** |

<div class="cols2" style="margin-top:20px">
<div class="card r"><h3>Why Snapshot 2 is &lt; 1×</h3>
<code>zsmalloc</code> reserves whole slab pages per size class plus metadata. At 0.55 MiB stored, <strong>0.84 MiB of fixed overhead</strong> dwarfs the 0.12 MiB compressed payload — using <em>more</em> RAM than raw data.
</div>
<div class="card t"><h3>Takeaway for measurement</h3>
Payload ratio alone (4.62×) is misleading — always measure <code>mem_used_total</code>. This fixed overhead dominates near idle, then amortizes as real memory pressure fills the pool.
</div>
</div>

<div class="src">Sources: /sys/block/zram0/mm_stat (orig_data_size, compr_data_size, mem_used_total). zswap present but disabled (enabled=N). No settings changed.</div>

---

<div class="kicker">Part II · Synthesis</div>

# When is the CPU cost justified?

| Workload | Evidence | Verdict |
|---|---|---|
| **Zero / repeated text** | 216× / 4.95×, ≤ 8.3 µs compress | Strong win |
| **Structured numeric** | 2.37×, 13.5 µs compress | Worth it under pressure |
| **Random / encrypted** | 1.00×, compression wasted | Reject / bypass |
| **Mixed (realistic-ish)** | 2.40× pool (2.51× raw) with zstd 3, 3 µs decompress | Good if memory is tight |
| **Heavy algorithms** | +13 % ratio, 80× CPU | Not for the fault path |

<div class="note"><strong>Rule of thumb:</strong> fast compressor (zstd/LZ4-class) + bypass for incompressible pages + enough cold, reused data.</div>

---

<div class="kicker">Conclusions · Limits</div>

# What this investigation does — and doesn't — show

<div class="cols2">
<div class="card t"><h3>Supported</h3>

- Data redundancy sets the ceiling
- Decompression speed matters most
- Incompressible pages need a bypass
- Real overhead can erase the gain

</div>
<div class="card o"><h3>Not shown</h3>

- Synthetic pages ≠ real application memory
- User-space libraries ≠ kernel zstd / LZ4
- No locking, faults, or concurrency
- Host snapshots were near-idle, not a load test

</div>
</div>

<div class="note"><strong>Bottom line:</strong> compressed memory pays off when pages are compressible, cold, and later reused — it is not a substitute for RAM.</div>

---

<!-- _class: closing -->
<!-- _paginate: false -->

# Thank you
