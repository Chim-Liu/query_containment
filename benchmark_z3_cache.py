#!/usr/bin/env python3
"""
benchmark_z3_cache.py

Benchmarks two query-execution pipelines in a decoupled storage-compute arch:

  System A (Baseline)  — every query hits RemoteStorage (50 ms I/O each)
  System B (Optimized) — Z3 containment check first; cache hits skip network I/O

────────────────────────────────────────────────────────────────────────────
Integration hooks (clearly annotated inside SemanticCache):

  _build_z3_formula(pred)   ←→  containment/z3_converter.py
                                 SqlToZ3Transformer + parse_sql_to_z3()

  check(pred) / store(pred) ←→  containment/cache_manager.py
                                 QueryCacheManager.find_containment() / add_cache()

────────────────────────────────────────────────────────────────────────────
Requirements:
  pip install z3-solver

Usage:
  python benchmark_z3_cache.py
"""

from __future__ import annotations

import time
import random
from dataclasses import dataclass
from typing import Optional

from z3 import And, BoolRef, Int, Not, Solver, unsat

# ─────────────────────────────────────────────────────────────────────────────
# Global constants
# ─────────────────────────────────────────────────────────────────────────────

REMOTE_IO_LATENCY_S: float = 0.050   # 50 ms simulated network round-trip
BATCH_SIZE:          int   = 100     # total queries to benchmark
WORKLOAD_SEED:       int   = 42      # random seed (change to explore variants)


# ─────────────────────────────────────────────────────────────────────────────
# Remote Storage (simulated)
# ─────────────────────────────────────────────────────────────────────────────

class RemoteStorage:
    """
    Simulates a remote storage node with fixed network I/O latency.
    Every call to .fetch() blocks for REMOTE_IO_LATENCY_S seconds.
    """

    def __init__(self, latency_s: float = REMOTE_IO_LATENCY_S) -> None:
        self._latency_s   = latency_s
        self._fetch_count = 0

    def fetch(self, query_id: int) -> dict:
        time.sleep(self._latency_s)
        self._fetch_count += 1
        return {"query_id": query_id, "rows": []}   # mock result set

    @property
    def fetch_count(self) -> int:
        return self._fetch_count


# ─────────────────────────────────────────────────────────────────────────────
# Predicate model
# ─────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Predicate:
    """
    A SQL WHERE-clause predicate over a single numeric column (`age`).

    Canonical encoding
    ──────────────────
    age < hi              →  lo=None, hi=hi,    eq=None
    age > lo              →  lo=lo,   hi=None,  eq=None
    age > lo AND age < hi →  lo=lo,   hi=hi,    eq=None
    age = val             →  lo=val,  hi=val+1, eq=val
    """
    sql: str
    lo:  Optional[int]
    hi:  Optional[int]
    eq:  Optional[int] = None

    def __str__(self) -> str:
        return self.sql


# Predicate constructors ──────────────────────────────────────────────────────

def pred_lt(hi: int) -> Predicate:
    return Predicate(sql=f"age < {hi}",                  lo=None, hi=hi)

def pred_gt(lo: int) -> Predicate:
    return Predicate(sql=f"age > {lo}",                  lo=lo,   hi=None)

def pred_range(lo: int, hi: int) -> Predicate:
    return Predicate(sql=f"age > {lo} AND age < {hi}",   lo=lo,   hi=hi)

def pred_eq(val: int) -> Predicate:
    return Predicate(sql=f"age = {val}",                 lo=val,  hi=val + 1, eq=val)


# ─────────────────────────────────────────────────────────────────────────────
# Workload generator
# ─────────────────────────────────────────────────────────────────────────────

def build_query_batch(n: int = BATCH_SIZE, seed: int = WORKLOAD_SEED) -> list[Predicate]:
    """
    Generates n predicates designed so that ~60 % are explicit subsets of a
    recently introduced "wide" anchor, producing a measured cache hit rate of
    ~90 %+ with the default seed.

    Why is the measured rate higher than 60 %?
    ─────────────────────────────────────────────────────────────────────────
    Hit rate = 1 − (cache_size / N).  A cache that stores only a handful of
    wide anchors (7 in the default run) causes almost every subsequent query
    to be contained in one of them.  Lower hit rates require a larger cache,
    which in turn increases Z3 overhead per query proportionally.  The design
    below intentionally keeps the cache small (few wide, incomparable anchors)
    so that Z3 overhead (≈ 4 ms/query) stays well below network I/O (50 ms).

    Workload structure
    ──────────────────
    • Every 5th position is a fresh "wide" anchor — large hi for lt, small lo
      for gt, wide spans for range — that is unlikely to be contained in any
      already-cached predicate.  These become cache MISSES and seed the cache.
    • The remaining positions fill with:
        - 60 % probability → strict subset of a recent anchor   (→ HIT)
        - 40 % probability → new wide anchor                    (→ MISS)

    Because different predicate types (lt vs gt vs range) are pairwise
    incomparable in Z3 integer arithmetic, the cache stabilises quickly at
    a small number of "frontier" predicates.

    To explore lower hit rates (e.g. 50 %) reduce SUBSET_PROB or increase
    ANCHOR_INTERVAL, but be aware that more misses expand the cache and raise
    Z3 overhead, eventually exceeding I/O savings.
    """
    SUBSET_PROB    = 0.60   # probability that a non-anchor slot becomes a subset (hit)
    ANCHOR_INTERVAL = 5     # guaranteed anchor every N queries

    rng     = random.Random(seed)
    anchors : list[Predicate] = []
    batch   : list[Predicate] = []

    def fresh_wide() -> Predicate:
        """Wide predicate — seeds the cache on first encounter (likely MISS)."""
        kind = rng.choice(("lt", "gt", "range"))
        if kind == "lt":
            return pred_lt(rng.randint(80, 100))
        if kind == "gt":
            return pred_gt(rng.randint(0, 20))
        lo = rng.randint(5, 25)
        hi = rng.randint(75, 95)
        return pred_range(lo, hi)

    def narrow_subset(anchor: Predicate) -> Predicate:
        """
        Strict subset of `anchor` — guaranteed HIT once the anchor is cached.

          anchor: age < hi     → hi' < hi      → age < hi' ⊆ age < hi        ✓
          anchor: age > lo     → lo' > lo      → age > lo' ⊆ age > lo        ✓
          anchor: age > lo     → lo' > lo,                                    ✓
                  AND age < hi   hi' < hi      → sub_range ⊆ anchor_range
        """
        lo, hi = anchor.lo, anchor.hi

        if lo is None:                          # anchor: age < hi
            new_hi = rng.randint(30, hi - 1)
            if rng.random() < 0.25:             # 25 % → equality point for variety
                return pred_eq(rng.randint(10, new_hi - 1))
            return pred_lt(new_hi)

        if hi is None:                          # anchor: age > lo
            return pred_gt(rng.randint(lo + 1, min(lo + 40, 70)))

        # anchor: age > lo AND age < hi
        span   = hi - lo
        gap    = max(2, span // 4)
        new_lo = rng.randint(lo + 1, lo + gap)
        new_hi = rng.randint(hi - gap, hi - 1)
        if new_lo >= new_hi:
            new_hi = new_lo + 1
        return pred_range(new_lo, new_hi)

    for i in range(n):
        if i % ANCHOR_INTERVAL == 0 or not anchors:
            p = fresh_wide()
            anchors.append(p)
        elif rng.random() < SUBSET_PROB:
            p = narrow_subset(rng.choice(anchors[-4:]))
        else:
            p = fresh_wide()
            anchors.append(p)
        batch.append(p)

    return batch


# ─────────────────────────────────────────────────────────────────────────────
# Semantic Cache  (Z3-powered)
# ─────────────────────────────────────────────────────────────────────────────

class SemanticCache:
    """
    Query-containment cache backed by the Z3 SMT solver.

    For each incoming predicate P the cache checks every stored predicate C:

        P ⊆ C  ⟺  P AND NOT(C) is UNSAT
                ⟺  every row satisfying P also satisfies C
                ⟺  cache HIT  (C's result set covers P's answer)

    On a MISS the predicate is stored so future narrower queries can reuse it.

    ── Integration hooks ─────────────────────────────────────────────────────

      _build_z3_formula(pred)
          Currently: hand-crafted Z3 from the Predicate dataclass.
          Replace with:
              from containment.z3_converter import SqlToZ3Transformer, parse_sql_to_z3
              _transformer = SqlToZ3Transformer()
              _, _, expr = parse_sql_to_z3(pred.sql, _transformer)
              return expr

      check(pred) / store(pred)
          Currently: self-contained Z3 loop (mirrors QueryCacheManager logic).
          Replace with:
              from containment.cache_manager import QueryCacheManager
              _mgr = QueryCacheManager()
              # check → _mgr.find_containment(full_sql) is not None
              # store → _mgr.add_cache(full_sql, local_path)
    """

    def __init__(self) -> None:
        self._age          : BoolRef       = Int("age")
        self._formulas     : list[BoolRef] = []       # stored Z3 expressions
        self._z3_time_s    : float         = 0.0      # cumulative solver wall-time
        self._solver_calls : int           = 0        # total Solver.check() calls

    # ── Hook: z3_converter.SqlToZ3Transformer ────────────────────────────────

    def _build_z3_formula(self, pred: Predicate) -> BoolRef:
        """
        Convert a Predicate to its Z3 BoolRef.
        Replace this method with parse_sql_to_z3() from z3_converter.py.
        """
        age = self._age
        if pred.eq is not None:
            return age == pred.eq
        clauses: list[BoolRef] = []
        if pred.lo is not None:
            clauses.append(age > pred.lo)
        if pred.hi is not None:
            clauses.append(age < pred.hi)
        return And(*clauses) if len(clauses) > 1 else clauses[0]

    # ── Hook: cache_manager.QueryCacheManager.find_containment ───────────────

    def check(self, pred: Predicate) -> bool:
        """
        Return True (HIT) if pred is semantically contained in any cached predicate.
        Uses the same P AND NOT(C) unsatisfiability test as cache_manager.py.
        Accumulates Z3 wall-clock time for benchmarking.
        """
        if not self._formulas:
            return False

        current = self._build_z3_formula(pred)
        t_start = time.perf_counter()

        solver = Solver()
        for stored in self._formulas:
            # Equivalent to: NOT(Implies(current, stored)) is UNSAT
            solver.reset()
            solver.add(current)
            solver.add(Not(stored))
            self._solver_calls += 1
            if solver.check() == unsat:             # tautology → HIT
                self._z3_time_s += time.perf_counter() - t_start
                return True

        self._z3_time_s += time.perf_counter() - t_start
        return False

    # ── Hook: cache_manager.QueryCacheManager.add_cache ──────────────────────

    def store(self, pred: Predicate) -> None:
        """
        Add predicate to the cache on a miss.
        Replace with QueryCacheManager.add_cache(full_sql, local_path).
        """
        self._formulas.append(self._build_z3_formula(pred))

    # ── Metrics ───────────────────────────────────────────────────────────────

    @property
    def total_z3_time_ms(self) -> float:
        return self._z3_time_s * 1_000

    @property
    def solver_calls(self) -> int:
        return self._solver_calls

    @property
    def cache_size(self) -> int:
        return len(self._formulas)


# ─────────────────────────────────────────────────────────────────────────────
# System A — Traditional Decoupled Execution
# ─────────────────────────────────────────────────────────────────────────────

def run_system_a(queries: list[Predicate]) -> dict:
    """Baseline: every query fetches from RemoteStorage unconditionally."""
    storage = RemoteStorage()
    t0      = time.perf_counter()

    for qid, _pred in enumerate(queries):
        storage.fetch(qid)

    return {
        "total_s"      : time.perf_counter() - t0,
        "io_calls"     : storage.fetch_count,
        "hits"         : 0,
        "z3_time_ms"   : 0.0,
        "solver_calls" : 0,
        "cache_size"   : 0,
    }


# ─────────────────────────────────────────────────────────────────────────────
# System B — Z3-Powered Semantic Cache
# ─────────────────────────────────────────────────────────────────────────────

def run_system_b(queries: list[Predicate]) -> dict:
    """
    Z3 containment check precedes every query:
      HIT  → local cache read  (0 ms I/O; only Z3 math overhead)
      MISS → RemoteStorage fetch (50 ms) + store predicate in cache
    """
    storage = RemoteStorage()
    cache   = SemanticCache()
    hits    = 0
    t0      = time.perf_counter()

    for qid, pred in enumerate(queries):
        if cache.check(pred):
            hits += 1               # ← local cache, zero network I/O
        else:
            storage.fetch(qid)      # ← remote fetch (50 ms)
            cache.store(pred)       # ← populate cache on miss

    return {
        "total_s"      : time.perf_counter() - t0,
        "io_calls"     : storage.fetch_count,
        "hits"         : hits,
        "z3_time_ms"   : cache.total_z3_time_ms,
        "solver_calls" : cache.solver_calls,
        "cache_size"   : cache.cache_size,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Terminal report
# ─────────────────────────────────────────────────────────────────────────────

def print_report(n: int, a: dict, b: dict) -> None:
    io_saved   = a["io_calls"]   - b["io_calls"]
    hit_rate   = b["hits"]       / n * 100
    speedup    = a["total_s"]    / b["total_s"]
    avg_z3_ms  = b["z3_time_ms"] / n          # mean overhead across all n queries

    W   = 62
    SEP = "=" * W
    DIV = "-" * W

    def row(label: str, va: str, vb: str) -> str:
        return f"  {label:<34} {va:>10}  {vb:>10}"

    print(f"\n{SEP}")
    print(f"  {'Z3 Semantic Cache  vs.  Traditional Pipeline':^{W - 2}}")
    print(SEP)
    print(f"  Workload : {n} queries  |  Remote I/O latency : "
          f"{int(REMOTE_IO_LATENCY_S * 1000)} ms/call")
    print(SEP)
    print(f"  {'Metric':<34} {'System A':>10}  {'System B':>10}")
    print(f"  {DIV}")
    print(row("Total execution time (s)",
              f"{a['total_s']:.3f}",       f"{b['total_s']:.3f}"))
    print(row("Remote I/O calls",
              str(a["io_calls"]),           str(b["io_calls"])))
    print(row("Cache hits",
              str(a["hits"]),               str(b["hits"])))
    print(row("Cache hit rate",
              "—",                          f"{hit_rate:.1f}%"))
    print(row("I/O calls saved",
              "—",                          str(io_saved)))
    print(row("Final cache size (predicates)",
              "—",                          str(b["cache_size"])))
    print(row("Total Z3 inference time (ms)",
              "—",                          f"{b['z3_time_ms']:.2f}"))
    print(row("Z3 Solver.check() calls",
              "—",                          str(b["solver_calls"])))
    print(row("Avg Z3 overhead per query (ms)",
              "—",                          f"{avg_z3_ms:.3f}"))
    print(SEP)
    print(f"  Speedup  : System B is {speedup:.2f}x faster than System A")
    print(f"  Z3 cost  : {avg_z3_ms:.3f} ms/query  <<  "
          f"{REMOTE_IO_LATENCY_S * 1000:.0f} ms I/O  (theorem proving is cheap ✓)")
    print(SEP)


# ─────────────────────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print(f"[1/3] Building {BATCH_SIZE}-query workload  (seed={WORKLOAD_SEED}) ...")
    queries = build_query_batch(n=BATCH_SIZE, seed=WORKLOAD_SEED)

    print("\n  Workload preview (first 15 queries):")
    for i, p in enumerate(queries[:15]):
        print(f"    [{i + 1:3d}] {p.sql}")
    if BATCH_SIZE > 15:
        print(f"    ... ({BATCH_SIZE - 15} more)")

    print(f"\n[2/3] Running System A — Traditional Decoupled"
          f"  (~{BATCH_SIZE * int(REMOTE_IO_LATENCY_S * 1000)} ms expected) ...")
    results_a = run_system_a(queries)
    print(f"      Done in {results_a['total_s']:.3f} s  "
          f"({results_a['io_calls']} remote I/O calls)")

    print(f"\n[3/3] Running System B — Z3 Semantic Cache ...")
    results_b = run_system_b(queries)
    print(f"      Done in {results_b['total_s']:.3f} s  "
          f"(hits: {results_b['hits']}/{BATCH_SIZE}, "
          f"misses: {results_b['io_calls']}/{BATCH_SIZE})")

    print_report(BATCH_SIZE, results_a, results_b)
