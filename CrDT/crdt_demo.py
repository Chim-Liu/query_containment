"""
CRDT (Conflict-Free Replicated Data Type) Implementation
This demonstrates how CRDTs solve distributed synchronization problems
that plague traditional SQL databases.
"""

from typing import Any, Dict, Set, Optional
from dataclasses import dataclass, field
from datetime import datetime
import json


# ============================================================================
# 1. G-Counter (Grow-only Counter)
# ============================================================================
# This is the simplest CRDT. Each node can only increment its own counter.
# Merging is just taking the maximum value for each node.

class GCounter:
    """
    Grow-only Counter - can only increment, never decrement.
    Perfect for scenarios like counting page views across distributed servers.
    
    Traditional SQL problem: Two servers both read count=100, both increment to 101.
    When they sync, you lose one increment (final count is 101, not 102).
    
    CRDT solution: Each node tracks its own increments separately.
    """
    
    def __init__(self, node_id: str):
        self.node_id = node_id
        # Each node tracks how much it has incremented
        self.counts: Dict[str, int] = {}
    
    def increment(self, amount: int = 1):
        """Increment this node's counter"""
        if self.node_id not in self.counts:
            self.counts[self.node_id] = 0
        self.counts[self.node_id] += amount
    
    def value(self) -> int:
        """Get the total count across all nodes"""
        return sum(self.counts.values())
    
    def merge(self, other: 'GCounter'):
        """
        Merge another counter's state into this one.
        This is the magic: we take the maximum for each node.
        Order doesn't matter - merge(A, B) == merge(B, A)
        """
        for node_id, count in other.counts.items():
            if node_id not in self.counts:
                self.counts[node_id] = count
            else:
                # Take the maximum - assumes monotonic increases
                self.counts[node_id] = max(self.counts[node_id], count)
    
    def __repr__(self):
        return f"GCounter(node={self.node_id}, value={self.value()}, counts={self.counts})"


# ============================================================================
# 2. PN-Counter (Positive-Negative Counter)
# ============================================================================
# Supports both increments and decrements by using two G-Counters

class PNCounter:
    """
    Counter that can both increment and decrement.
    Uses two G-Counters internally: one for increments, one for decrements.
    Value = increments - decrements
    """
    
    def __init__(self, node_id: str):
        self.node_id = node_id
        self.increments = GCounter(node_id)
        self.decrements = GCounter(node_id)
    
    def increment(self, amount: int = 1):
        self.increments.increment(amount)
    
    def decrement(self, amount: int = 1):
        self.decrements.increment(amount)  # Yes, increment the decrements counter!
    
    def value(self) -> int:
        return self.increments.value() - self.decrements.value()
    
    def merge(self, other: 'PNCounter'):
        """Merge both the increment and decrement counters"""
        self.increments.merge(other.increments)
        self.decrements.merge(other.decrements)
    
    def __repr__(self):
        return f"PNCounter(node={self.node_id}, value={self.value()})"


# ============================================================================
# 3. LWW-Register (Last-Write-Wins Register)
# ============================================================================
# Stores a single value with a timestamp. Latest timestamp wins on merge.

@dataclass
class LWWRegister:
    """
    Last-Write-Wins Register - stores a single value with timestamp.
    
    Traditional SQL problem: Two nodes update the same field simultaneously.
    Which update wins? Usually whoever writes last to the database, which
    depends on network timing and can lead to lost updates.
    
    CRDT solution: Attach a timestamp to each write. When merging, the
    write with the latest timestamp wins. Deterministic across all nodes.
    """
    
    node_id: str
    value: Any = None
    timestamp: float = 0.0
    
    def set(self, value: Any):
        """Set a new value with current timestamp"""
        self.value = value
        self.timestamp = datetime.now().timestamp()
    
    def merge(self, other: 'LWWRegister'):
        """Keep the value with the latest timestamp"""
        if other.timestamp > self.timestamp:
            self.value = other.value
            self.timestamp = other.timestamp
    
    def __repr__(self):
        return f"LWWRegister(value={self.value}, timestamp={self.timestamp})"


# ============================================================================
# 4. G-Set (Grow-only Set)
# ============================================================================
# A set where you can only add elements, never remove them

class GSet:
    """
    Grow-only Set - elements can only be added.
    
    Useful for things like tags, where you never need to remove items,
    or for tracking "seen" items across distributed systems.
    """
    
    def __init__(self, node_id: str):
        self.node_id = node_id
        self.elements: Set[Any] = set()
    
    def add(self, element: Any):
        """Add an element to the set"""
        self.elements.add(element)
    
    def contains(self, element: Any) -> bool:
        """Check if element is in the set"""
        return element in self.elements
    
    def merge(self, other: 'GSet'):
        """Merge is just set union"""
        self.elements = self.elements.union(other.elements)
    
    def __repr__(self):
        return f"GSet(node={self.node_id}, elements={self.elements})"


# ============================================================================
# 5. OR-Set (Observed-Remove Set)
# ============================================================================
# A set that supports both additions and removals

class ORSet:
    """
    Observed-Remove Set - supports both add and remove operations.
    
    Traditional SQL problem: Node A adds item X, Node B removes item X.
    They happen concurrently. When synced, which wins? If add wins, you
    can't delete. If remove wins, you can't add. Both are wrong!
    
    CRDT solution: Each add gets a unique ID. Remove only removes the
    specific add operations you've seen. Concurrent add/remove means
    the add wins (because the remove hadn't observed that add yet).
    """
    
    def __init__(self, node_id: str):
        self.node_id = node_id
        # Track each element with a set of unique IDs for each add operation
        self.added: Dict[Any, Set[str]] = {}
        self.removed: Dict[Any, Set[str]] = {}
        self._next_id = 0
    
    def _generate_id(self) -> str:
        """Generate a unique ID for this add operation"""
        unique_id = f"{self.node_id}:{self._next_id}:{datetime.now().timestamp()}"
        self._next_id += 1
        return unique_id
    
    def add(self, element: Any):
        """Add an element with a unique ID"""
        unique_id = self._generate_id()
        if element not in self.added:
            self.added[element] = set()
        self.added[element].add(unique_id)
    
    def remove(self, element: Any):
        """Remove all observed instances of an element"""
        if element in self.added:
            # Remove all the add IDs we've observed
            if element not in self.removed:
                self.removed[element] = set()
            self.removed[element].update(self.added[element])
    
    def contains(self, element: Any) -> bool:
        """Element exists if it has adds that haven't been removed"""
        if element not in self.added:
            return False
        if element not in self.removed:
            return len(self.added[element]) > 0
        # Element exists if there are adds not in the removed set
        return len(self.added[element] - self.removed[element]) > 0
    
    def elements(self) -> Set[Any]:
        """Get all current elements"""
        result = set()
        for element in self.added:
            if self.contains(element):
                result.add(element)
        return result
    
    def merge(self, other: 'ORSet'):
        """Merge by taking union of all add and remove sets"""
        # Merge added sets
        for element, ids in other.added.items():
            if element not in self.added:
                self.added[element] = set()
            self.added[element].update(ids)
        
        # Merge removed sets
        for element, ids in other.removed.items():
            if element not in self.removed:
                self.removed[element] = set()
            self.removed[element].update(ids)
    
    def __repr__(self):
        return f"ORSet(node={self.node_id}, elements={self.elements()})"


# ============================================================================
# 6. LWW-Map (Last-Write-Wins Map)
# ============================================================================
# A key-value map where each value is an LWW-Register

class LWWMap:
    """
    Last-Write-Wins Map - like a distributed dictionary.
    Each key's value is an LWW-Register.
    
    This is closer to what you'd use to replace a SQL table row,
    where each field (column) can be updated independently.
    """
    
    def __init__(self, node_id: str):
        self.node_id = node_id
        self.registers: Dict[str, LWWRegister] = {}
    
    def set(self, key: str, value: Any):
        """Set a key-value pair"""
        if key not in self.registers:
            self.registers[key] = LWWRegister(self.node_id)
        self.registers[key].set(value)
    
    def get(self, key: str) -> Optional[Any]:
        """Get value for a key"""
        if key in self.registers:
            return self.registers[key].value
        return None
    
    def merge(self, other: 'LWWMap'):
        """Merge all registers from another map"""
        for key, register in other.registers.items():
            if key not in self.registers:
                self.registers[key] = LWWRegister(self.node_id)
            self.registers[key].merge(register)
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to a regular dictionary"""
        return {key: reg.value for key, reg in self.registers.items()}
    
    def __repr__(self):
        return f"LWWMap(node={self.node_id}, data={self.to_dict()})"


# ============================================================================
# DEMONSTRATION: The Problem CRDTs Solve
# ============================================================================

def demonstrate_sql_problem():
    """
    Shows the problem that happens with traditional SQL databases
    """
    print("=" * 70)
    print("TRADITIONAL SQL DATABASE PROBLEM")
    print("=" * 70)
    print()
    print("Scenario: Two servers updating a page view counter")
    print()
    print("Initial state: views = 100")
    print()
    print("Timeline:")
    print("  T1: Server A reads views = 100")
    print("  T2: Server B reads views = 100")
    print("  T3: Server A increments to 101, writes to DB")
    print("  T4: Server B increments to 101, writes to DB")
    print()
    print("Final state: views = 101 (WRONG! Should be 102)")
    print("One increment was lost due to the race condition.")
    print()


def demonstrate_crdt_solution():
    """
    Shows how CRDTs solve the distributed synchronization problem
    """
    print("=" * 70)
    print("CRDT SOLUTION")
    print("=" * 70)
    print()
    
    # Same scenario with G-Counter
    print("Scenario: Two servers using G-Counter")
    print()
    
    # Server A's view
    counter_a = GCounter("server_a")
    counter_a.increment()
    print(f"Server A increments: {counter_a}")
    
    # Server B's view (starts independent)
    counter_b = GCounter("server_b")
    counter_b.increment()
    print(f"Server B increments: {counter_b}")
    print()
    
    # Now they sync
    print("Servers sync with each other:")
    counter_a.merge(counter_b)
    counter_b.merge(counter_a)
    print(f"Server A after merge: {counter_a}")
    print(f"Server B after merge: {counter_b}")
    print()
    print("Both have value = 2 (CORRECT!)")
    print("No increments were lost, order of merging doesn't matter.")
    print()


def demonstrate_concurrent_edits():
    """
    Shows how LWW-Map handles concurrent field edits
    """
    print("=" * 70)
    print("CONCURRENT FIELD EDITS WITH LWW-MAP")
    print("=" * 70)
    print()
    print("Scenario: User profile being edited from two devices")
    print()
    
    # Device 1 (phone)
    profile_phone = LWWMap("phone")
    profile_phone.set("name", "Alice")
    profile_phone.set("email", "alice@example.com")
    profile_phone.set("age", 30)
    print(f"Phone edits name and email: {profile_phone.to_dict()}")
    
    # Device 2 (laptop) - starts with stale data
    profile_laptop = LWWMap("laptop")
    profile_laptop.set("name", "Alice Smith")  # Updating name differently
    profile_laptop.set("bio", "Software Engineer")
    print(f"Laptop edits name and bio: {profile_laptop.to_dict()}")
    print()
    
    # Devices sync
    print("Devices sync:")
    profile_phone.merge(profile_laptop)
    profile_laptop.merge(profile_phone)
    
    print(f"Phone after merge: {profile_phone.to_dict()}")
    print(f"Laptop after merge: {profile_laptop.to_dict()}")
    print()
    print("Note: The latest write to 'name' won (based on timestamp)")
    print("No data was lost - all non-conflicting fields are preserved")
    print()


def demonstrate_set_operations():
    """
    Shows how OR-Set handles concurrent add/remove
    """
    print("=" * 70)
    print("CONCURRENT ADD/REMOVE WITH OR-SET")
    print("=" * 70)
    print()
    print("Scenario: Shopping cart being modified from two devices")
    print()
    
    # Device 1
    cart1 = ORSet("device1")
    cart1.add("laptop")
    cart1.add("mouse")
    cart1.add("keyboard")
    print(f"Device 1 adds items: {cart1.elements()}")
    
    # Device 2 (offline, has old state)
    cart2 = ORSet("device2")
    cart2.add("laptop")
    cart2.add("mouse")
    cart2.remove("mouse")  # Removes mouse
    cart2.add("monitor")   # Adds monitor
    print(f"Device 2 removes mouse, adds monitor: {cart2.elements()}")
    print()
    
    # Devices sync
    print("Devices sync:")
    cart1.merge(cart2)
    cart2.merge(cart1)
    
    print(f"Device 1 after merge: {cart1.elements()}")
    print(f"Device 2 after merge: {cart2.elements()}")
    print()
    print("Note: keyboard (added only by device1) is preserved")
    print("      mouse (removed by device2) is still removed")
    print("      monitor (added by device2) is preserved")
    print()


if __name__ == "__main__":
    # Run all demonstrations
    demonstrate_sql_problem()
    demonstrate_crdt_solution()
    demonstrate_concurrent_edits()
    demonstrate_set_operations()
    
    print("=" * 70)
    print("KEY TAKEAWAYS")
    print("=" * 70)
    print()
    print("1. CRDTs are designed so merging is commutative, associative,")
    print("   and idempotent. This means:")
    print("   - Order doesn't matter: merge(A,B) = merge(B,A)")
    print("   - Grouping doesn't matter: merge(merge(A,B),C) = merge(A,merge(B,C))")
    print("   - Merging twice is safe: merge(A,B) then merge(A,B) = merge(A,B)")
    print()
    print("2. Different CRDTs make different tradeoffs:")
    print("   - G-Counter: Can only grow (simple, always correct)")
    print("   - LWW-Register: Last write wins (simple, might lose data)")
    print("   - OR-Set: Sophisticated add-wins semantics (complex, preserves intent)")
    print()
    print("3. Choose the right CRDT for your data semantics!")
    print()
