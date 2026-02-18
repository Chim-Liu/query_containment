"""
TPC-C Multi-Table Z3 Semantic Cache Benchmark
==============================================
Compares two execution pipelines in a decoupled storage-compute architecture:

  System A — Baseline:
    Every query fetches from remote storage (simulated 50 ms I/O per query).

  System B — Z3 Semantic Cache:
    Before each fetch, check whether the new query's predicate is *logically
    contained* by an already-cached predicate.  If contained (P ⊆ C, i.e.
    NOT(Implies(P, C)) is UNSAT), serve from local cache; otherwise fetch and
    store the new predicate.

Schema (TPC-C, three tables)
-----------------------------
  customer : c_w_id  Int,  c_d_id  Int,  c_balance Real,  c_discount Real
  stock    : s_w_id  Int,  s_i_id  Int,  s_quantity Int
  oorder   : o_w_id  Int,  o_d_id  Int,  o_c_id    Int,   o_carrier_id Int

Workload design (150 queries, ~50 % hit rate)
----------------------------------------------
Queries are issued in *anchor / drill-down* pairs per table.

  Anchor  : wide predicate that seeds the cache on a cache MISS.
  Subset  : narrower predicate logically entailed by the matching anchor →
            guaranteed MISS only when its anchor hasn't been cached yet,
            guaranteed HIT otherwise.

For every table we emit (anchor, subset) pairs in a round-robin loop.
Because the anchor of each pair seeds the cache on its first occurrence,
every subsequent subset for that anchor is a HIT, targeting ≈ 50 % hit rate.

Z3 containment check
--------------------
Given a new predicate P and a cached predicate C:

    P ⊆ C  ⟺  ∀x. P(x) → C(x)
           ⟺  NOT(∃x. P(x) ∧ NOT C(x)) is UNSAT
           ⟺  solver.add(P); solver.add(Not(C)); solver.check() == unsat

Integration hooks
-----------------
* Z3VarRegistry mirrors SqlToZ3Transformer.z3_vars from containment/z3_converter.py.
  Replace the manual predicate builders below with parse_sql_to_z3() to accept
  real SQL strings.
* SemanticCache.check() uses the same solver pattern as QueryCacheManager.find_containment()
  in containment/cache_manager.py.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from typing import Optional

from z3 import (
    And, BoolRef, BoolVal, Int, Not, Or, Real, Solver, unsat,
)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

REMOTE_IO_LATENCY_S: float = 0.050   # Simulated network round-trip per miss
BATCH_SIZE:          int   = 150     # Total queries in the workload
WORKLOAD_SEED:       int   = 42      # Reproducibility


# ---------------------------------------------------------------------------
# Z3 Variable Registry
# ---------------------------------------------------------------------------
# Mirrors SqlToZ3Transformer.z3_vars in containment/z3_converter.py.
# A *single* shared registry ensures that c_w_id in one formula and c_w_id
# in another refer to the exact same Z3 Int object — required for containment
# checks to be semantically correct.

class Z3VarRegistry:
    """Shared registry of Z3 symbolic variables, keyed by column name."""

    def __init__(self):
        self._vars: dict[str, BoolRef] = {}

    def int(self, name: str):
        if name not in self._vars:
            self._vars[name] = Int(name)
        return self._vars[name]

    def real(self, name: str):
        if name not in self._vars:
            self._vars[name] = Real(name)
        return self._vars[name]


# Module-level registry — all predicate builders must use this instance.
REG = Z3VarRegistry()

# Symbolic variables (Int and Real per TPC-C column types)
c_w_id      = REG.int("c_w_id")
c_d_id      = REG.int("c_d_id")
c_balance   = REG.real("c_balance")
c_discount  = REG.real("c_discount")

s_w_id      = REG.int("s_w_id")
s_i_id      = REG.int("s_i_id")
s_quantity  = REG.int("s_quantity")

o_w_id      = REG.int("o_w_id")
o_d_id      = REG.int("o_d_id")
o_c_id      = REG.int("o_c_id")
o_carrier_id = REG.int("o_carrier_id")


# ---------------------------------------------------------------------------
# TpccQuery dataclass
# ---------------------------------------------------------------------------

@dataclass
class TpccQuery:
    """A single TPC-C query with its pre-compiled Z3 predicate."""
    table:     str          # "customer" | "stock" | "oorder"
    sql:       str          # Human-readable SQL snippet (for reporting)
    predicate: BoolRef      # Pre-built Z3 BoolRef (the WHERE condition)
    w_id:      int  = 0     # Warehouse-ID partition key for fast cache lookup
    is_anchor: bool = False # True when this query is designed to seed the cache


# ---------------------------------------------------------------------------
# Predicate Builders
# ---------------------------------------------------------------------------
# Each function returns a TpccQuery with a multi-attribute Z3 predicate.
# Integration note: replace the body with parse_sql_to_z3(sql, transformer)
# from containment/z3_converter.py to accept real SQL strings.

# ---- customer table --------------------------------------------------------

def customer_anchor(w: int, d: int, bal_lo: float, disc_lo: float) -> TpccQuery:
    """Wide predicate: warehouse+district shard, loose balance/discount bounds."""
    pred = And(
        c_w_id == w,
        c_d_id == d,
        c_balance > bal_lo,
        c_discount > disc_lo,
    )
    sql = (
        f"SELECT * FROM customer "
        f"WHERE c_w_id={w} AND c_d_id={d} "
        f"AND c_balance>{bal_lo} AND c_discount>{disc_lo}"
    )
    return TpccQuery("customer", sql, pred, w_id=w, is_anchor=True)


def customer_subset(w: int, d: int, bal_lo: float, bal_hi: float,
                    disc_lo: float) -> TpccQuery:
    """Narrow predicate: same shard, tighter balance range → subset of anchor."""
    pred = And(
        c_w_id == w,
        c_d_id == d,
        c_balance > bal_lo,
        c_balance <= bal_hi,
        c_discount > disc_lo,
    )
    sql = (
        f"SELECT * FROM customer "
        f"WHERE c_w_id={w} AND c_d_id={d} "
        f"AND c_balance>{bal_lo} AND c_balance<={bal_hi} "
        f"AND c_discount>{disc_lo}"
    )
    return TpccQuery("customer", sql, pred, w_id=w, is_anchor=False)


# ---- stock table -----------------------------------------------------------

def stock_anchor(w: int, qty_lo: int) -> TpccQuery:
    """Wide predicate: warehouse + minimum quantity threshold."""
    pred = And(
        s_w_id == w,
        s_quantity > qty_lo,
    )
    sql = f"SELECT * FROM stock WHERE s_w_id={w} AND s_quantity>{qty_lo}"
    return TpccQuery("stock", sql, pred, w_id=w, is_anchor=True)


def stock_subset(w: int, i_lo: int, i_hi: int, qty_lo: int) -> TpccQuery:
    """Narrow predicate: warehouse + item-ID range + tighter quantity bound."""
    pred = And(
        s_w_id == w,
        s_i_id >= i_lo,
        s_i_id <= i_hi,
        s_quantity > qty_lo,
    )
    sql = (
        f"SELECT * FROM stock "
        f"WHERE s_w_id={w} AND s_i_id>={i_lo} AND s_i_id<={i_hi} "
        f"AND s_quantity>{qty_lo}"
    )
    return TpccQuery("stock", sql, pred, w_id=w, is_anchor=False)


# ---- oorder table ----------------------------------------------------------

def oorder_anchor(w: int, d: int, carrier_lo: int) -> TpccQuery:
    """Wide predicate: warehouse+district shard, carrier-ID range."""
    pred = And(
        o_w_id == w,
        o_d_id == d,
        o_carrier_id >= carrier_lo,
    )
    sql = (
        f"SELECT * FROM oorder "
        f"WHERE o_w_id={w} AND o_d_id={d} AND o_carrier_id>={carrier_lo}"
    )
    return TpccQuery("oorder", sql, pred, w_id=w, is_anchor=True)


def oorder_subset(w: int, d: int, c_lo: int, c_hi: int,
                  carrier_lo: int, carrier_hi: int) -> TpccQuery:
    """Narrow predicate: same shard + customer-ID window + bounded carrier-ID."""
    pred = And(
        o_w_id == w,
        o_d_id == d,
        o_c_id >= c_lo,
        o_c_id <= c_hi,
        o_carrier_id >= carrier_lo,
        o_carrier_id <= carrier_hi,
    )
    sql = (
        f"SELECT * FROM oorder "
        f"WHERE o_w_id={w} AND o_d_id={d} "
        f"AND o_c_id>={c_lo} AND o_c_id<={c_hi} "
        f"AND o_carrier_id>={carrier_lo} AND o_carrier_id<={carrier_hi}"
    )
    return TpccQuery("oorder", sql, pred, w_id=w, is_anchor=False)


# ---------------------------------------------------------------------------
# Workload Generator
# ---------------------------------------------------------------------------

def build_tpcc_batch(n: int = BATCH_SIZE, seed: int = WORKLOAD_SEED) -> list[TpccQuery]:
    """
    Build a batch of *n* TPC-C queries with a ≈ 50 % cache hit rate.

    Design
    ------
    We generate n/2 unique (anchor, subset) pairs — one pair per distinct
    warehouse-id / parameter combination — and interleave them in shuffled
    order:

      [ anchor_i, subset_i, anchor_j, subset_j, … ]

    Guarantee:
      * Every anchor_i is a guaranteed MISS: its warehouse-ID is unique across
        all anchors for that table, so no previously cached predicate can
        contain it.
      * Every subset_i is a guaranteed HIT: its predicate adds extra conjuncts
        on top of anchor_i's predicate, making it logically narrower (⊆ anchor).
        Because anchor_i is always emitted just before subset_i in the batch,
        the anchor is already cached when the subset arrives.

    Hit rate identity: n/2 misses + n/2 hits → exactly 50 % hit rate.

    Each table contributes n/6 pairs (≈ 25 pairs per table for n=150),
    parameterized by a unique warehouse ID w ∈ {1 … n/6}.
    """
    rng = random.Random(seed)
    pairs_per_table = n // 6   # ≈ 25 for n=150

    # ---- Generate unique pairs per table ----
    pairs: list[tuple[TpccQuery, TpccQuery]] = []

    # customer: each pair uses a unique (w, d) combination; d cycles 1..10
    for idx in range(pairs_per_table):
        w = idx + 1
        d = (idx % 10) + 1
        bal_lo_anchor  = float(rng.randint(100, 500))
        disc_lo_anchor = round(rng.uniform(0.01, 0.05), 3)
        bal_lo_sub     = bal_lo_anchor + float(rng.randint(500, 2000))
        bal_hi_sub     = bal_lo_sub    + float(rng.randint(1000, 5000))
        disc_lo_sub    = disc_lo_anchor + round(rng.uniform(0.02, 0.08), 3)

        a = customer_anchor(w, d, bal_lo_anchor, disc_lo_anchor)
        s = customer_subset(w, d, bal_lo_sub, bal_hi_sub, disc_lo_sub)
        pairs.append((a, s))

    # stock: each pair uses a unique warehouse w; item-ID window added in subset
    for idx in range(pairs_per_table):
        w       = idx + 1
        qty_lo  = rng.randint(1, 10)
        i_lo    = rng.randint(1, 100)
        i_hi    = i_lo + rng.randint(50, 300)
        qty_sub = qty_lo + rng.randint(5, 20)

        a = stock_anchor(w, qty_lo)
        s = stock_subset(w, i_lo, i_hi, qty_sub)
        pairs.append((a, s))

    # oorder: each pair uses unique (w, d); customer-ID window + bounded carrier
    for idx in range(pairs_per_table):
        w            = idx + 1
        d            = (idx % 10) + 1
        carrier_lo   = rng.randint(1, 5)
        c_lo         = rng.randint(1, 200)
        c_hi         = c_lo + rng.randint(50, 200)
        carrier_hi   = carrier_lo + rng.randint(2, 5)

        a = oorder_anchor(w, d, carrier_lo)
        s = oorder_subset(w, d, c_lo, c_hi, carrier_lo, carrier_hi)
        pairs.append((a, s))

    # ---- Interleave pairs in shuffled order to produce the final batch ----
    # Shuffle pair ordering so the three tables are interspersed naturally.
    rng.shuffle(pairs)

    queries: list[TpccQuery] = []
    for anchor, subset in pairs:
        queries.append(anchor)
        queries.append(subset)

    return queries[:n]


# ---------------------------------------------------------------------------
# Remote Storage (simulated)
# ---------------------------------------------------------------------------

class RemoteStorage:
    """
    Simulates a remote object store / disaggregated storage node.

    In a real decoupled storage-compute deployment, fetch() would issue a
    network call (S3, Azure Blob, shared NFS, etc.).  The 50 ms sleep models
    the round-trip latency of such a call.
    """

    def fetch(self, query: TpccQuery) -> bytes:
        time.sleep(REMOTE_IO_LATENCY_S)
        # Return a placeholder payload; extend with real data in production.
        return b"[result-set-placeholder]"


# ---------------------------------------------------------------------------
# Semantic Cache
# ---------------------------------------------------------------------------

class SemanticCache:
    """
    Z3-based semantic cache for TPC-C multi-attribute predicates.

    Containment check
    -----------------
    For each incoming query predicate P, the cache checks stored predicates C
    to see whether P ⊆ C (every row satisfying P also satisfies C):

        P ⊆ C  ⟺  solver.add(P, Not(C)).check() == unsat

    Partition-key optimisation (mirrors cache_manager.py filter strategy)
    ----------------------------------------------------------------------
    Predicates with different warehouse IDs (w_id) are always disjoint
    because they fix c_w_id / s_w_id / o_w_id to distinct constants.
    Checking containment across warehouses would always return SAT and
    waste solver time.

    The cache therefore partitions entries by (table, w_id) exactly like
    QueryCacheManager.find_containment() partitions by table name.  A query
    against warehouse-3 only Z3-checks the one cached predicate for
    warehouse-3 (at most), reducing per-query Z3 calls from O(cache_size)
    to O(1) for this workload while remaining semantically correct.

    Max Z3 overhead (tail latency)
    --------------------------------
    Per-query Z3 times are collected; the *max* reveals the worst-case solver
    call encountered as candidates accumulate within a partition bucket.

    Integration hook
    ----------------
    To replace synthetic predicates with real SQL:
      from containment.z3_converter import SqlToZ3Transformer, parse_sql_to_z3
      transformer = SqlToZ3Transformer()
      _, _, predicate = parse_sql_to_z3(sql_string, transformer)
    Then pass `predicate` as the BoolRef to check() / store().
    """

    def __init__(self):
        # Partitioned store: (table, w_id) → list of cached BoolRefs.
        # Integration: map each list entry to a CacheEntry from cache_manager.py.
        self._buckets: dict[tuple[str, int], list[BoolRef]] = {}
        self._solver = Solver()

        # Metrics
        self.hits:         int         = 0
        self.misses:       int         = 0
        self.solver_calls: int         = 0
        self.z3_times_s:   list[float] = []   # Per-query Z3 elapsed time

    def check(self, query: TpccQuery) -> bool:
        """
        Return True if query is logically contained by any cached predicate
        in the same (table, w_id) partition.

        Candidates in other partitions are skipped without calling Z3 —
        the same cheap structural filter used in find_containment() before
        the solver is invoked.
        """
        t0 = time.perf_counter()
        hit = False

        key = (query.table, query.w_id)
        candidates = self._buckets.get(key, [])

        for cached_pred in candidates:
            # P ⊆ C  ⟺  P ∧ ¬C is UNSAT
            self._solver.reset()
            self._solver.add(query.predicate)
            self._solver.add(Not(cached_pred))
            self.solver_calls += 1

            if self._solver.check() == unsat:
                hit = True
                break

        elapsed = time.perf_counter() - t0
        self.z3_times_s.append(elapsed)

        if hit:
            self.hits += 1
        else:
            self.misses += 1

        return hit

    def store(self, query: TpccQuery) -> None:
        """Cache the predicate in its (table, w_id) partition bucket."""
        key = (query.table, query.w_id)
        self._buckets.setdefault(key, []).append(query.predicate)

    # ---- Derived metrics ----

    @property
    def hit_rate(self) -> float:
        total = self.hits + self.misses
        return self.hits / total if total else 0.0

    @property
    def avg_z3_s(self) -> float:
        return sum(self.z3_times_s) / len(self.z3_times_s) if self.z3_times_s else 0.0

    @property
    def max_z3_s(self) -> float:
        return max(self.z3_times_s) if self.z3_times_s else 0.0

    @property
    def cache_size(self) -> int:
        return sum(len(v) for v in self._buckets.values())

    @property
    def bucket_count(self) -> int:
        return len(self._buckets)


# ---------------------------------------------------------------------------
# System A — Baseline (100 % remote I/O)
# ---------------------------------------------------------------------------

def run_system_a(queries: list[TpccQuery], storage: RemoteStorage) -> float:
    """
    Every query fetches from remote storage unconditionally.
    Returns total wall-clock time in seconds.
    """
    t0 = time.perf_counter()
    for q in queries:
        storage.fetch(q)
    return time.perf_counter() - t0


# ---------------------------------------------------------------------------
# System B — Z3 Semantic Cache
# ---------------------------------------------------------------------------

def run_system_b(
    queries: list[TpccQuery],
    storage: RemoteStorage,
) -> tuple[float, SemanticCache]:
    """
    Check Z3 containment before each remote fetch.

    HIT  → skip fetch, incur only Z3 solver time.
    MISS → fetch from remote storage, then store predicate in cache.

    Returns (total_wall_clock_s, populated SemanticCache).
    """
    cache = SemanticCache()
    t0 = time.perf_counter()

    for q in queries:
        if not cache.check(q):
            storage.fetch(q)
            cache.store(q)

    return time.perf_counter() - t0, cache


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def print_report(
    queries: list[TpccQuery],
    time_a: float,
    time_b: float,
    cache: SemanticCache,
) -> None:
    n         = len(queries)
    io_saved  = cache.hits
    speedup   = time_a / time_b if time_b > 0 else float("inf")
    io_a_ms   = REMOTE_IO_LATENCY_S * 1000
    avg_z3_ms = cache.avg_z3_s * 1000
    max_z3_ms = cache.max_z3_s * 1000

    # Table-level breakdown
    table_counts: dict[str, dict[str, int]] = {}
    for q in queries:
        table_counts.setdefault(q.table, {"anchor": 0, "subset": 0})
        key = "anchor" if q.is_anchor else "subset"
        table_counts[q.table][key] += 1

    print()
    print("=" * 68)
    print("  TPC-C Z3 Semantic Cache Benchmark")
    print("=" * 68)

    print(f"\n  Workload   : {n} queries  (seed={WORKLOAD_SEED})")
    print(f"  Remote I/O : {io_a_ms:.0f} ms per miss")
    print()
    print(f"  {'Table':<12}  {'Anchors':>8}  {'Subsets':>8}")
    print(f"  {'-'*12}  {'-'*8}  {'-'*8}")
    for tbl, cnts in sorted(table_counts.items()):
        print(f"  {tbl:<12}  {cnts['anchor']:>8}  {cnts['subset']:>8}")

    print()
    print("  " + "-" * 64)
    print(f"  {'Metric':<38}  {'System A':>10}  {'System B':>10}")
    print("  " + "-" * 64)
    print(f"  {'Total wall-clock time (s)':<38}  {time_a:>10.3f}  {time_b:>10.3f}")
    print(f"  {'Cache hit rate':<38}  {'N/A':>10}  {cache.hit_rate:>9.1%}")
    print(f"  {'Remote fetches (misses)':<38}  {n:>10}  {cache.misses:>10}")
    print(f"  {'I/O calls saved (hits)':<38}  {'0':>10}  {io_saved:>10}")
    print(f"  {'Z3 solver calls':<38}  {'0':>10}  {cache.solver_calls:>10}")
    print(f"  {'Cache entries stored':<38}  {'0':>10}  {cache.cache_size:>10}")
    print(f"  {'Partition buckets (table×w_id)':<38}  {'0':>10}  {cache.bucket_count:>10}")
    print(f"  {'Avg Z3 overhead per query (ms)':<38}  {'—':>10}  {avg_z3_ms:>10.3f}")
    print(f"  {'Max Z3 overhead (tail latency, ms)':<38}  {'—':>10}  {max_z3_ms:>10.3f}")
    print(f"  {'Speedup (A / B)':<38}  {'—':>10}  {speedup:>10.2f}x")
    print("  " + "-" * 64)

    print()
    print("  Interpretation")
    print("  " + "-" * 64)
    if speedup > 1:
        time_saved = time_a - time_b
        print(f"  System B is {speedup:.2f}x faster — saved {time_saved:.3f} s.")
        print(f"  Z3 avg overhead ({avg_z3_ms:.3f} ms) vs remote I/O ({io_a_ms:.0f} ms):")
        print(f"    each Z3 check is {io_a_ms / avg_z3_ms:.0f}x cheaper than a network fetch.")
        print(f"  Tail latency (max Z3 = {max_z3_ms:.3f} ms) — worst-case solver overhead")
        print(f"    when cache has {cache.cache_size} stored predicate(s).")
    else:
        print("  System B is NOT faster — Z3 overhead exceeds I/O savings.")
        print("  Consider reducing cache size or simplifying predicates.")
    print()
    print("=" * 68)
    print()


# ---------------------------------------------------------------------------
# Entry Point
# ---------------------------------------------------------------------------

def main():
    queries = build_tpcc_batch(n=BATCH_SIZE, seed=WORKLOAD_SEED)
    storage = RemoteStorage()

    print(f"\nBuilt {len(queries)} TPC-C queries across "
          f"{len({q.table for q in queries})} tables.")
    print("Running System A (baseline, all remote I/O)…")
    time_a = run_system_a(queries, storage)

    print("Running System B (Z3 semantic cache)…")
    time_b, cache = run_system_b(queries, storage)

    print_report(queries, time_a, time_b, cache)


if __name__ == "__main__":
    main()
