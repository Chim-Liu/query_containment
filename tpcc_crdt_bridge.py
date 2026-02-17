"""
TPC-C CRDT Bridge: Three Parallel Universes Experiment
=======================================================
Compares data consistency between:
  - Universe 0: Ground Truth (single-node, serializable)
  - Universe A: Traditional Distributed SQL (LWW dual-master)
  - Universe B: CRDT-based system (PN-Counter)

Uses real TPC-C stock data from PostgreSQL as the initial state.
"""

import sys
import copy
import random
import time
from datetime import datetime
from typing import Dict, List, Tuple

import psycopg2

# ============================================================================
# Database Configuration
# ============================================================================
DB_CONFIG = {
    "dbname": "benchbase",
    "user": "postgres",
    "password": "password",
    "host": "localhost",
    "port": 5432,
}

# Experiment parameters
TARGET_W_ID = 1       # Warehouse ID to test
TARGET_I_ID = 1       # Item ID to test (will be overridden if initial qty is too low)
MIN_INITIAL_QTY = 10  # Minimum stock quantity needed for the experiment

# Workload: concurrent inventory deductions during network partition
NODE1_SELLS = 3  # Node 1 sells 3 items during partition
NODE2_SELLS = 4  # Node 2 sells 4 items during partition


# ============================================================================
# CRDT: GCounter and PNCounter (reused from CrDT/crdt_demo.py)
# ============================================================================

class GCounter:
    """Grow-only counter. Each node tracks its own increments."""

    def __init__(self, node_id: str):
        self.node_id = node_id
        self.counts: Dict[str, int] = {}

    def increment(self, amount: int = 1):
        self.counts[self.node_id] = self.counts.get(self.node_id, 0) + amount

    def value(self) -> int:
        return sum(self.counts.values())

    def merge(self, other: "GCounter"):
        for nid, count in other.counts.items():
            self.counts[nid] = max(self.counts.get(nid, 0), count)

    def __repr__(self):
        return f"GCounter(value={self.value()}, counts={self.counts})"


class PNCounter:
    """
    Positive-Negative Counter CRDT.
    Supports both increment and decrement via two internal GCounters.
    Value = total_increments - total_decrements
    """

    def __init__(self, node_id: str):
        self.node_id = node_id
        self.increments = GCounter(node_id)
        self.decrements = GCounter(node_id)

    def increment(self, amount: int = 1):
        self.increments.increment(amount)

    def decrement(self, amount: int = 1):
        self.decrements.increment(amount)

    def value(self) -> int:
        return self.increments.value() - self.decrements.value()

    def merge(self, other: "PNCounter"):
        self.increments.merge(other.increments)
        self.decrements.merge(other.decrements)

    def __repr__(self):
        return f"PNCounter(value={self.value()}, inc={self.increments.value()}, dec={self.decrements.value()})"


# ============================================================================
# LWW Register (for System A's Last-Write-Wins conflict resolution)
# ============================================================================

class LWWRegister:
    """
    Last-Write-Wins Register.
    Stores a value with a timestamp; the latest timestamp wins on merge.
    """

    def __init__(self, value=None, timestamp: float = 0.0):
        self.value = value
        self.timestamp = timestamp

    def set(self, value, timestamp: float = None):
        ts = timestamp if timestamp is not None else time.time()
        if ts >= self.timestamp:
            self.value = value
            self.timestamp = ts

    def merge(self, other: "LWWRegister"):
        """Keep the value with the later timestamp."""
        if other.timestamp > self.timestamp:
            self.value = other.value
            self.timestamp = other.timestamp

    def __repr__(self):
        return f"LWW(value={self.value}, ts={self.timestamp:.6f})"


# ============================================================================
# Step 1: Fetch initial stock data from PostgreSQL
# ============================================================================

def fetch_initial_stock(w_id: int, i_id: int) -> Tuple[int, int, int]:
    """
    Fetch the stock quantity for a given warehouse and item.
    If the stock is below MIN_INITIAL_QTY, find a suitable item.
    Returns (s_w_id, s_i_id, s_quantity).
    """
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()

    # Try the requested item first
    cur.execute(
        "SELECT s_w_id, s_i_id, s_quantity FROM stock "
        "WHERE s_w_id = %s AND s_i_id = %s",
        (w_id, i_id),
    )
    row = cur.fetchone()

    if row and row[2] >= MIN_INITIAL_QTY:
        cur.close()
        conn.close()
        return row

    # Fall back: find an item with sufficient stock
    cur.execute(
        "SELECT s_w_id, s_i_id, s_quantity FROM stock "
        "WHERE s_w_id = %s AND s_quantity >= %s "
        "ORDER BY s_i_id LIMIT 1",
        (w_id, MIN_INITIAL_QTY),
    )
    row = cur.fetchone()
    cur.close()
    conn.close()

    if row is None:
        print(f"ERROR: No stock item with quantity >= {MIN_INITIAL_QTY} in warehouse {w_id}")
        sys.exit(1)

    return row


# ============================================================================
# Step 2: Universe 0 — Ground Truth (Serializable, Sequential)
# ============================================================================

def run_ground_truth(initial_qty: int, ops: List[Tuple[str, int]]) -> int:
    """
    Single-node serializable execution.
    All operations are applied strictly in timestamp order.
    """
    qty = initial_qty
    # ops are already sorted by timestamp
    for op_type, amount in ops:
        if op_type == "sell":
            qty -= amount
    return qty


# ============================================================================
# Step 3: Universe A — Traditional Distributed SQL (LWW Dual-Master)
# ============================================================================

def run_lww_system(
    initial_qty: int,
    node1_ops: List[Tuple[str, int]],
    node2_ops: List[Tuple[str, int]],
) -> Tuple[int, str]:
    """
    Dual-master with async replication and LWW conflict resolution.

    During partition:
      - Each node starts from the same initial_qty.
      - Each node applies its own operations locally.
    After partition heals:
      - The node whose last write has a later timestamp wins (LWW).
      - The other node's updates are silently lost.

    Returns (final_quantity, which_node_won).
    """
    # --- Partition phase ---
    # Node 1 processes its operations
    node1_reg = LWWRegister(value=initial_qty, timestamp=0.0)
    qty1 = initial_qty
    ts = 1.0
    for op_type, amount in node1_ops:
        qty1 -= amount
        node1_reg.set(qty1, timestamp=ts)
        ts += 0.1

    # Node 2 processes its operations (slightly later timestamps to simulate
    # the realistic scenario where Node 2's last write happens after Node 1's)
    node2_reg = LWWRegister(value=initial_qty, timestamp=0.0)
    qty2 = initial_qty
    ts = 1.05  # Node 2 starts slightly later
    for op_type, amount in node2_ops:
        qty2 -= amount
        node2_reg.set(qty2, timestamp=ts)
        ts += 0.1

    # --- Merge phase (network restored) ---
    # LWW: the register with the later timestamp wins entirely
    merged = LWWRegister(value=node1_reg.value, timestamp=node1_reg.timestamp)
    merged.merge(node2_reg)

    winner = "Node 2" if merged.value == node2_reg.value else "Node 1"
    return merged.value, winner


# ============================================================================
# Step 4: Universe B — CRDT-Based System (PN-Counter)
# ============================================================================

def run_crdt_system(
    initial_qty: int,
    node1_ops: List[Tuple[str, int]],
    node2_ops: List[Tuple[str, int]],
) -> int:
    """
    Two-node cluster using a PN-Counter for inventory.

    The initial stock is loaded as an increment on a shared "init" counter.
    During partition, each node decrements its own counter.
    After merge, all decrements are correctly accounted for.

    Returns the final quantity.
    """
    # Shared initial state: the initial stock is loaded once by a
    # designated "init" node before the partition occurs.
    base_counter = PNCounter("init")
    base_counter.increment(initial_qty)

    # Node 1 forks from the shared state and applies its local ops
    counter_node1 = PNCounter("node1")
    counter_node1.merge(base_counter)  # Receive the initial state
    for op_type, amount in node1_ops:
        counter_node1.decrement(amount)

    # Node 2 forks from the same shared state and applies its local ops
    counter_node2 = PNCounter("node2")
    counter_node2.merge(base_counter)  # Same initial state
    for op_type, amount in node2_ops:
        counter_node2.decrement(amount)

    # --- Merge phase ---
    # Both nodes merge each other's state
    counter_node1.merge(counter_node2)
    counter_node2.merge(counter_node1)

    # After merge, both nodes agree on the same value
    assert counter_node1.value() == counter_node2.value(), \
        "CRDT invariant violated: nodes disagree after merge!"

    return counter_node1.value()


# ============================================================================
# Step 5: Error Rate Calculation
# ============================================================================

def calc_error_rate(ground_truth: int, system_value: int, initial_qty: int) -> float:
    """
    Error rate = |system_value - ground_truth| / initial_qty * 100
    Measures how far the system's result deviates from the correct answer
    as a percentage of the initial stock.
    """
    return abs(system_value - ground_truth) / initial_qty * 100.0


# ============================================================================
# Main Experiment
# ============================================================================

def main():
    print("=" * 72)
    print("  TPC-C CRDT Bridge: Three Parallel Universes Experiment")
    print("=" * 72)
    print()

    # --- Fetch real TPC-C data ---
    print("[1] Fetching initial stock from PostgreSQL (TPC-C benchmark data)...")
    s_w_id, s_i_id, s_quantity = fetch_initial_stock(TARGET_W_ID, TARGET_I_ID)
    initial_qty = s_quantity

    print(f"    Database : benchbase (localhost:5432)")
    print(f"    Table    : stock")
    print(f"    Item     : s_w_id={s_w_id}, s_i_id={s_i_id}")
    print(f"    Initial s_quantity = {initial_qty}")
    print()

    # --- Define workloads ---
    print("[2] Simulating network partition with concurrent workloads...")
    print(f"    Node 1 sells {NODE1_SELLS} items (quantity -= {NODE1_SELLS})")
    print(f"    Node 2 sells {NODE2_SELLS} items (quantity -= {NODE2_SELLS})")
    print()

    # Operation lists: each is a list of (op_type, amount)
    node1_ops = [("sell", NODE1_SELLS)]
    node2_ops = [("sell", NODE2_SELLS)]

    # For ground truth, merge all ops in timestamp order (node1 first, then node2)
    all_ops_ordered = node1_ops + node2_ops

    # --- Run the three universes ---
    print("[3] Running the three universes...")
    print()

    # Universe 0: Ground Truth
    gt_result = run_ground_truth(initial_qty, all_ops_ordered)

    # Universe A: LWW Distributed SQL
    lww_result, lww_winner = run_lww_system(initial_qty, node1_ops, node2_ops)

    # Universe B: CRDT
    crdt_result = run_crdt_system(initial_qty, node1_ops, node2_ops)

    # --- Calculate error rates ---
    error_a = calc_error_rate(gt_result, lww_result, initial_qty)
    error_b = calc_error_rate(gt_result, crdt_result, initial_qty)

    # --- Display results ---
    expected = initial_qty - NODE1_SELLS - NODE2_SELLS

    print("    " + "-" * 64)
    print(f"    {'Universe':<35} {'Final Qty':>10} {'Error Rate':>12}")
    print("    " + "-" * 64)
    print(f"    {'Universe 0 - Ground Truth':<35} {gt_result:>10} {'(baseline)':>12}")
    print(f"    {'Universe A - LWW Distributed SQL':<35} {lww_result:>10} {error_a:>11.1f}%")
    print(f"    {'Universe B - CRDT (PN-Counter)':<35} {crdt_result:>10} {error_b:>11.1f}%")
    print("    " + "-" * 64)
    print()

    # --- Detailed analysis ---
    print("[4] Analysis:")
    print()
    print(f"    Ground Truth: {initial_qty} - {NODE1_SELLS} - {NODE2_SELLS} = {expected}")
    print()

    print(f"    System A (LWW): {lww_winner} won the conflict.")
    if lww_winner == "Node 2":
        print(f"      Node 2's final write ({initial_qty} - {NODE2_SELLS} = {initial_qty - NODE2_SELLS}) overwrote Node 1's.")
        print(f"      Node 1's sale of {NODE1_SELLS} items was LOST.")
    else:
        print(f"      Node 1's final write ({initial_qty} - {NODE1_SELLS} = {initial_qty - NODE1_SELLS}) overwrote Node 2's.")
        print(f"      Node 2's sale of {NODE2_SELLS} items was LOST.")
    print(f"      Result: {lww_result} (expected {expected}), Error = {error_a:.1f}%")
    print()

    print(f"    System B (CRDT): Both decrements correctly merged.")
    print(f"      PN-Counter: inc({initial_qty}) - dec({NODE1_SELLS}) - dec({NODE2_SELLS}) = {crdt_result}")
    print(f"      Result: {crdt_result} (expected {expected}), Error = {error_b:.1f}%")
    print()

    # --- Inventory integrity check ---
    print("[5] Inventory Integrity Check:")
    total_sold = NODE1_SELLS + NODE2_SELLS
    print(f"    Total items sold across both nodes: {total_sold}")
    print(f"    Ground Truth remaining stock     : {gt_result}")
    print(f"    System A remaining stock          : {lww_result}  {'MISMATCH' if lww_result != gt_result else 'OK'}")
    print(f"    System B remaining stock          : {crdt_result}  {'MISMATCH' if crdt_result != gt_result else 'OK'}")
    print()

    if lww_result != gt_result:
        phantom_items = lww_result - gt_result
        print(f"    WARNING: System A has {abs(phantom_items)} phantom item(s) in stock!")
        print(f"    This means {abs(phantom_items)} sale(s) were lost — revenue leakage in a real system.")
    print()

    print("=" * 72)
    print("  Experiment Complete")
    print("=" * 72)


if __name__ == "__main__":
    main()
