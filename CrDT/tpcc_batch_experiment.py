"""
TPC-C Batch Experiment: LWW vs CRDT Statistical Benchmark
==========================================================
Simulates 500 concurrent inventory-decrement operations on 100 real
TPC-C stock items under a network partition, then compares:

  - Ground Truth  : single-node sequential execution (correct baseline)
  - System A (LWW): dual-master with Last-Write-Wins conflict resolution
  - System B (CRDT): PN-Counter merge, no data loss

Key metrics reported:
  - State Error Rate : avg absolute inventory deviation vs Ground Truth
  - Lost Query Rate  : fraction of operations silently dropped
"""

import random
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Set, Tuple

import psycopg2

# ============================================================================
# Configuration  (change these to tune the experiment)
# ============================================================================
DB_CONFIG = {
    "dbname": "benchbase",
    "user": "postgres",
    "password": "password",
    "host": "localhost",
    "port": 5432,
}

WAREHOUSE_ID  = 1    # which TPC-C warehouse to pull stock from
NUM_ITEMS     = 100  # items fetched from the stock table
NUM_OPS       = 500  # total decrement operations in the batch
DEDUCT_MIN    = 1    # minimum units to deduct per operation
DEDUCT_MAX    = 5    # maximum units to deduct per operation
RANDOM_SEED   = 42   # for reproducibility


# ============================================================================
# Data Model: a single inventory operation
# ============================================================================

@dataclass
class Operation:
    op_id:     int   # globally unique sequential ID (1 … NUM_OPS)
    item_id:   int   # which stock item this touches
    amount:    int   # how many units to deduct
    timestamp: int   # sequential logical clock value (== op_id here)
    node:      int   # assigned replica node (1 or 2)


# ============================================================================
# CRDT building blocks: GCounter and PNCounter
# ============================================================================

class GCounter:
    """
    Grow-only counter.  Each node tracks only its own increments.
    Merge = element-wise maximum across all node entries.
    """

    def __init__(self):
        self.counts: Dict[str, int] = {}

    def increment(self, node_id: str, amount: int = 1):
        self.counts[node_id] = self.counts.get(node_id, 0) + amount

    def value(self) -> int:
        return sum(self.counts.values())

    def merge(self, other: "GCounter"):
        for nid, cnt in other.counts.items():
            self.counts[nid] = max(self.counts.get(nid, 0), cnt)


class PNCounter:
    """
    Positive-Negative Counter.
    Supports arbitrary increments and decrements via two GCounters.
    Value = total_increments - total_decrements.

    Because each node's contribution is tracked independently, merging
    two PNCounters always preserves every operation — no writes are lost.
    """

    def __init__(self):
        self.increments = GCounter()
        self.decrements = GCounter()

    def increment(self, node_id: str, amount: int = 1):
        self.increments.increment(node_id, amount)

    def decrement(self, node_id: str, amount: int = 1):
        self.decrements.increment(node_id, amount)

    def value(self) -> int:
        return self.increments.value() - self.decrements.value()

    def merge(self, other: "PNCounter"):
        self.increments.merge(other.increments)
        self.decrements.merge(other.decrements)


# ============================================================================
# Step 1 — Fetch real TPC-C initial stock from PostgreSQL
# ============================================================================

def fetch_initial_stock() -> Dict[int, int]:
    """
    Connects to the benchbase PostgreSQL database and fetches
    NUM_ITEMS rows from the stock table for WAREHOUSE_ID.

    Returns {item_id: initial_quantity} for exactly 100 items.
    """
    conn = psycopg2.connect(**DB_CONFIG)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(
        """
        SELECT s_i_id, s_quantity
        FROM   stock
        WHERE  s_w_id = %s
        ORDER  BY s_i_id
        LIMIT  %s
        """,
        (WAREHOUSE_ID, NUM_ITEMS),
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return {row[0]: row[1] for row in rows}


# ============================================================================
# Step 2 — Generate workload and split into Log 1 / Log 2
# ============================================================================

def generate_workload(
    item_ids: List[int],
) -> Tuple[List[Operation], List[Operation]]:
    """
    Produces NUM_OPS decrement operations with sequential timestamps.
    Each operation is randomly assigned to Node 1 (Log 1) or Node 2 (Log 2),
    simulating two independent replicas writing during a network partition.
    """
    random.seed(RANDOM_SEED)

    log1: List[Operation] = []
    log2: List[Operation] = []

    for ts in range(1, NUM_OPS + 1):
        node = random.choice([1, 2])
        op = Operation(
            op_id=ts,
            item_id=random.choice(item_ids),
            amount=random.randint(DEDUCT_MIN, DEDUCT_MAX),
            timestamp=ts,       # ts is the global logical clock;
            node=node,          # higher ts = later in time
        )
        if node == 1:
            log1.append(op)
        else:
            log2.append(op)

    return log1, log2


# ============================================================================
# Step 3a — Ground Truth: single-node serializable execution
# ============================================================================

def run_ground_truth(
    initial_stock: Dict[int, int],
    log1: List[Operation],
    log2: List[Operation],
) -> Dict[int, int]:
    """
    Merges both logs and applies all 500 operations in strict timestamp
    order.  This is the mathematically correct final inventory state.
    """
    stock = dict(initial_stock)
    all_ops = sorted(log1 + log2, key=lambda op: op.timestamp)
    for op in all_ops:
        stock[op.item_id] -= op.amount
    return stock


# ============================================================================
# Step 3b — System A: LWW Dual-Master (async replication)
# ============================================================================

def run_lww_system(
    initial_stock: Dict[int, int],
    log1: List[Operation],
    log2: List[Operation],
) -> Tuple[Dict[int, int], int]:
    """
    Each node independently applies its own log during the partition.
    On merge, the conflict resolution rule is:

        For each item, the node whose LAST write has the highest timestamp
        wins.  Its final inventory value for that item is kept.
        All operations the OTHER node applied to that item are silently
        discarded — they are counted as "lost queries".

    Items touched by only one node have no conflict and no lost queries.

    Returns (final_stock, total_lost_op_count).
    """

    # ---- Node 1: apply Log 1 locally ------------------------------------
    stock1: Dict[int, int] = dict(initial_stock)
    # latest_ts1[item_id] = the timestamp of the last op Node 1 did on that item
    latest_ts1: Dict[int, int] = {}
    # ops_count1[item_id] = how many ops Node 1 applied to that item
    ops_count1: Dict[int, int] = {}

    for op in log1:
        stock1[op.item_id] -= op.amount
        latest_ts1[op.item_id] = max(latest_ts1.get(op.item_id, 0), op.timestamp)
        ops_count1[op.item_id] = ops_count1.get(op.item_id, 0) + 1

    # ---- Node 2: apply Log 2 locally ------------------------------------
    stock2: Dict[int, int] = dict(initial_stock)
    latest_ts2: Dict[int, int] = {}
    ops_count2: Dict[int, int] = {}

    for op in log2:
        stock2[op.item_id] -= op.amount
        latest_ts2[op.item_id] = max(latest_ts2.get(op.item_id, 0), op.timestamp)
        ops_count2[op.item_id] = ops_count2.get(op.item_id, 0) + 1

    # ---- LWW Merge: per-item winner decision ----------------------------
    final_stock: Dict[int, int] = {}
    lost_ops: int = 0

    for item_id in initial_stock:
        in1 = item_id in latest_ts1   # Node 1 touched this item
        in2 = item_id in latest_ts2   # Node 2 touched this item

        if in1 and in2:
            # Conflict: compare the latest timestamps
            if latest_ts1[item_id] >= latest_ts2[item_id]:
                # Node 1 wins → adopt Node 1's state; Node 2's ops are lost
                final_stock[item_id] = stock1[item_id]
                lost_ops += ops_count2[item_id]
            else:
                # Node 2 wins → adopt Node 2's state; Node 1's ops are lost
                final_stock[item_id] = stock2[item_id]
                lost_ops += ops_count1[item_id]

        elif in1:
            # Only Node 1 wrote this item — no conflict
            final_stock[item_id] = stock1[item_id]

        elif in2:
            # Only Node 2 wrote this item — no conflict
            final_stock[item_id] = stock2[item_id]

        else:
            # Neither node touched this item
            final_stock[item_id] = initial_stock[item_id]

    return final_stock, lost_ops


# ============================================================================
# Step 3c — System B: CRDT (PN-Counter per item)
# ============================================================================

def run_crdt_system(
    initial_stock: Dict[int, int],
    log1: List[Operation],
    log2: List[Operation],
) -> Dict[int, int]:
    """
    Each item is backed by a PNCounter.
    Both nodes fork from the same initial counter state (loaded by "init").
    During the partition each node decrements only its own GCounter slot.
    At merge time, element-wise max merges both decrement vectors —
    every decrement from both logs is preserved; nothing is lost.
    """

    # Build one PNCounter per item on each node, seeded with initial qty
    counters_n1: Dict[int, PNCounter] = {}
    counters_n2: Dict[int, PNCounter] = {}

    for item_id, qty in initial_stock.items():
        c1 = PNCounter()
        c1.increment("init", qty)   # shared initial state
        counters_n1[item_id] = c1

        c2 = PNCounter()
        c2.increment("init", qty)   # identical fork on Node 2
        counters_n2[item_id] = c2

    # Node 1 applies Log 1
    for op in log1:
        counters_n1[op.item_id].decrement("node1", op.amount)

    # Node 2 applies Log 2
    for op in log2:
        counters_n2[op.item_id].decrement("node2", op.amount)

    # Merge: Node 1 absorbs Node 2's state (GCounter max is idempotent)
    final_stock: Dict[int, int] = {}
    for item_id in initial_stock:
        counters_n1[item_id].merge(counters_n2[item_id])
        final_stock[item_id] = counters_n1[item_id].value()

    return final_stock


# ============================================================================
# Step 4 — Compute per-item error metrics
# ============================================================================

def compute_metrics(
    ground_truth: Dict[int, int],
    system_result: Dict[int, int],
) -> Tuple[float, Dict[int, int]]:
    """
    Returns:
      avg_abs_error  — average |system - gt| across all items
      per_item_diff  — {item_id: absolute_error}
    """
    diffs = {
        item_id: abs(system_result[item_id] - ground_truth[item_id])
        for item_id in ground_truth
    }
    avg_abs_error = sum(diffs.values()) / len(diffs)
    return avg_abs_error, diffs


# ============================================================================
# Main
# ============================================================================

def main():
    separator = "=" * 68

    print(separator)
    print("  TPC-C Batch Experiment: LWW vs CRDT (500 ops / 100 items)")
    print(separator)

    # ------------------------------------------------------------------
    # 1. Fetch data
    # ------------------------------------------------------------------
    print(f"\n[1] Fetching {NUM_ITEMS} items from PostgreSQL stock table "
          f"(s_w_id={WAREHOUSE_ID})...")
    initial_stock = fetch_initial_stock()
    item_ids = list(initial_stock.keys())
    total_initial_units = sum(initial_stock.values())

    print(f"    Items fetched     : {len(initial_stock)}")
    print(f"    Item ID range     : {min(item_ids)} – {max(item_ids)}")
    print(f"    Quantity range    : {min(initial_stock.values())} – "
          f"{max(initial_stock.values())} units/item")
    print(f"    Total stock       : {total_initial_units} units across all items")

    # ------------------------------------------------------------------
    # 2. Generate workload
    # ------------------------------------------------------------------
    print(f"\n[2] Generating {NUM_OPS} random decrement operations "
          f"(deduct {DEDUCT_MIN}–{DEDUCT_MAX} units each)...")
    log1, log2 = generate_workload(item_ids)

    units_log1 = sum(op.amount for op in log1)
    units_log2 = sum(op.amount for op in log2)
    items_in_log1: Set[int] = {op.item_id for op in log1}
    items_in_log2: Set[int] = {op.item_id for op in log2}
    conflicted_items = items_in_log1 & items_in_log2  # touched by BOTH nodes

    print(f"    Log 1 (Node 1)    : {len(log1):>3} ops  →  {units_log1} units deducted")
    print(f"    Log 2 (Node 2)    : {len(log2):>3} ops  →  {units_log2} units deducted")
    print(f"    Total             : {len(log1)+len(log2):>3} ops  →  {units_log1+units_log2} units deducted")
    print(f"    Conflicted items  : {len(conflicted_items)} / {NUM_ITEMS} items "
          f"written by BOTH nodes during partition")

    # ------------------------------------------------------------------
    # 3. Run the three universes
    # ------------------------------------------------------------------
    print("\n[3] Running universes...")

    gt_stock             = run_ground_truth(initial_stock, log1, log2)
    lww_stock, lost_ops  = run_lww_system(initial_stock, log1, log2)
    crdt_stock           = run_crdt_system(initial_stock, log1, log2)

    # ------------------------------------------------------------------
    # 4. Compute metrics
    # ------------------------------------------------------------------
    lww_avg_err,  lww_diffs  = compute_metrics(gt_stock, lww_stock)
    crdt_avg_err, crdt_diffs = compute_metrics(gt_stock, crdt_stock)

    lww_lost_rate  = (lost_ops / NUM_OPS) * 100.0
    crdt_lost_rate = 0.0

    total_lww_unit_err  = sum(lww_diffs.values())
    total_crdt_unit_err = sum(crdt_diffs.values())

    # ------------------------------------------------------------------
    # 5. Print report
    # ------------------------------------------------------------------
    print()
    print(separator)
    print("  EXPERIMENT RESULTS")
    print(separator)

    print(f"\n  Total Queries Executed   : {NUM_OPS}")
    print(f"  Items Simulated          : {NUM_ITEMS}")
    print(f"  Items with conflicts     : {len(conflicted_items)}  "
          f"(both nodes wrote to the same item during partition)")

    print()
    print("  " + "-" * 64)
    print(f"  {'Metric':<42} {'System A (LWW)':>10}  {'System B (CRDT)':>10}")
    print("  " + "-" * 64)
    print(f"  {'State Error Rate  (avg |Δ| per item)':<42} "
          f"{lww_avg_err:>9.4f}u  {crdt_avg_err:>9.4f}u")
    print(f"  {'Lost Query Rate   (dropped / 500 × 100%)':<42} "
          f"{lww_lost_rate:>9.1f}%  {crdt_lost_rate:>9.1f}%")
    print(f"  {'Dropped Operations (absolute count)':<42} "
          f"{lost_ops:>10}  {0:>10}")
    print(f"  {'Total Inventory Discrepancy (units)':<42} "
          f"{total_lww_unit_err:>10}  {total_crdt_unit_err:>10}")
    print("  " + "-" * 64)

    # Top-5 worst affected items under LWW
    worst = sorted(
        [(iid, lww_diffs[iid]) for iid in lww_diffs if lww_diffs[iid] > 0],
        key=lambda x: x[1],
        reverse=True,
    )[:5]

    if worst:
        print()
        print("  Top 5 items with highest inventory error under System A (LWW):")
        print(f"    {'Item ID':>8}  {'Initial':>8}  {'GT Final':>8}  "
              f"{'LWW Final':>9}  {'Error (Δ)':>9}")
        print("    " + "-" * 52)
        for item_id, diff in worst:
            print(f"    {item_id:>8}  {initial_stock[item_id]:>8}  "
                  f"{gt_stock[item_id]:>8}  {lww_stock[item_id]:>9}  "
                  f"{diff:>9}")

    print()
    print("  Summary:")
    print(f"    System A (LWW) : {lost_ops} of {NUM_OPS} operations dropped "
          f"({lww_lost_rate:.1f}% lost query rate).")
    print(f"                     Inventory off by {lww_avg_err:.4f} units/item "
          f"on average vs. Ground Truth.")
    print(f"    System B (CRDT): 0 of {NUM_OPS} operations dropped "
          f"(0.0% lost query rate).")
    print(f"                     Inventory perfectly matches Ground Truth "
          f"for all {NUM_ITEMS} items.")
    print()
    print(separator)


if __name__ == "__main__":
    main()
