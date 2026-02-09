"""
Network Integration: Syncing CRDTs in a Distributed System

This shows how you'd actually deploy CRDTs in a real application
with multiple nodes communicating over a network.
"""

import json
import time
from typing import Dict, Set, Optional, Any
from dataclasses import dataclass
from datetime import datetime
from crdt_demo import LWWMap, ORSet


# ============================================================================
# Serialization Layer
# ============================================================================

class CRDTSerializer:
    """
    Handles serialization/deserialization of CRDT states for network transfer.
    
    In real apps, you'd send delta states (only what changed) rather than
    the full state each time, but this shows the basic pattern.
    """
    
    @staticmethod
    def serialize_lww_map(lww_map: LWWMap) -> dict:
        """Convert LWW-Map to JSON-serializable dict"""
        return {
            'type': 'LWWMap',
            'node_id': lww_map.node_id,
            'registers': {
                key: {
                    'value': reg.value,
                    'timestamp': reg.timestamp
                }
                for key, reg in lww_map.registers.items()
            }
        }
    
    @staticmethod
    def deserialize_lww_map(data: dict) -> LWWMap:
        """Reconstruct LWW-Map from JSON"""
        from crdt_demo import LWWRegister
        
        lww_map = LWWMap(data['node_id'])
        for key, reg_data in data['registers'].items():
            reg = LWWRegister(data['node_id'])
            reg.value = reg_data['value']
            reg.timestamp = reg_data['timestamp']
            lww_map.registers[key] = reg
        return lww_map
    
    @staticmethod
    def serialize_or_set(or_set: ORSet) -> dict:
        """Convert OR-Set to JSON-serializable dict"""
        return {
            'type': 'ORSet',
            'node_id': or_set.node_id,
            'added': {k: list(v) for k, v in or_set.added.items()},
            'removed': {k: list(v) for k, v in or_set.removed.items()}
        }
    
    @staticmethod
    def deserialize_or_set(data: dict) -> ORSet:
        """Reconstruct OR-Set from JSON"""
        or_set = ORSet(data['node_id'])
        or_set.added = {k: set(v) for k, v in data['added'].items()}
        or_set.removed = {k: set(v) for k, v in data['removed'].items()}
        return or_set


# ============================================================================
# Sync Protocol
# ============================================================================

@dataclass
class SyncMessage:
    """
    Message sent between nodes during synchronization.
    
    In production, you'd implement:
    - Version vectors to track what each node has seen
    - Delta states to only send changes
    - Compression to reduce bandwidth
    - Acknowledgments and retries
    """
    sender_id: str
    timestamp: float
    payload: Dict[str, Any]
    
    def to_json(self) -> str:
        return json.dumps({
            'sender_id': self.sender_id,
            'timestamp': self.timestamp,
            'payload': self.payload
        })
    
    @staticmethod
    def from_json(json_str: str) -> 'SyncMessage':
        data = json.loads(json_str)
        return SyncMessage(
            sender_id=data['sender_id'],
            timestamp=data['timestamp'],
            payload=data['payload']
        )


class SyncManager:
    """
    Manages synchronization between distributed nodes.
    
    This is a simplified version. In production systems like Automerge,
    Yjs, or Riak, you'd have:
    - Efficient delta synchronization
    - Vector clocks or version vectors
    - Causal ordering guarantees
    - Network partition handling
    - Tombstone garbage collection
    """
    
    def __init__(self, node_id: str):
        self.node_id = node_id
        self.last_sync_time: Dict[str, float] = {}
        
    def create_sync_message(self, crdt_state: Any) -> SyncMessage:
        """
        Create a sync message containing CRDT state.
        
        In a delta-state system, this would only include changes
        since the last sync with the target node.
        """
        # Determine CRDT type and serialize
        if isinstance(crdt_state, LWWMap):
            payload = CRDTSerializer.serialize_lww_map(crdt_state)
        elif isinstance(crdt_state, ORSet):
            payload = CRDTSerializer.serialize_or_set(crdt_state)
        else:
            raise ValueError(f"Unsupported CRDT type: {type(crdt_state)}")
        
        return SyncMessage(
            sender_id=self.node_id,
            timestamp=time.time(),
            payload=payload
        )
    
    def apply_sync_message(self, message: SyncMessage, local_crdt: Any):
        """
        Apply a received sync message to local CRDT state.
        
        This is where the magic happens - we merge the remote state
        into our local state using CRDT merge semantics.
        """
        # Deserialize the remote state
        payload = message.payload
        
        if payload['type'] == 'LWWMap':
            remote_crdt = CRDTSerializer.deserialize_lww_map(payload)
            local_crdt.merge(remote_crdt)
        elif payload['type'] == 'ORSet':
            remote_crdt = CRDTSerializer.deserialize_or_set(payload)
            local_crdt.merge(remote_crdt)
        else:
            raise ValueError(f"Unknown CRDT type: {payload['type']}")
        
        # Track when we last synced with this sender
        self.last_sync_time[message.sender_id] = message.timestamp


# ============================================================================
# Simple Peer-to-Peer Network Simulation
# ============================================================================

class NetworkSimulator:
    """
    Simulates a network where nodes can send messages to each other.
    
    In a real system, this would be replaced by:
    - WebSocket connections for real-time sync
    - HTTP endpoints for polling-based sync
    - WebRTC for peer-to-peer connections
    - Message queues (RabbitMQ, Kafka) for server-to-server
    """
    
    def __init__(self):
        self.nodes: Dict[str, 'Node'] = {}
        self.message_log: list = []
        self.network_delay = 0  # Simulated network delay in seconds
        
    def add_node(self, node: 'Node'):
        """Register a node in the network"""
        self.nodes[node.node_id] = node
        
    def broadcast(self, sender_id: str, message: SyncMessage):
        """
        Broadcast a sync message to all other nodes.
        
        In real systems, you might use:
        - Gossip protocols (random peer selection)
        - Publish-subscribe patterns
        - Structured overlays (DHT, etc.)
        """
        self.message_log.append({
            'time': time.time(),
            'sender': sender_id,
            'message': message
        })
        
        # Simulate network delay
        if self.network_delay > 0:
            time.sleep(self.network_delay)
        
        # Deliver to all other nodes
        for node_id, node in self.nodes.items():
            if node_id != sender_id:
                node.receive_message(message)
    
    def print_message_log(self):
        """Display all messages sent through the network"""
        print("Network Message Log:")
        for i, entry in enumerate(self.message_log):
            print(f"  {i+1}. {entry['sender']} -> all nodes")


class Node:
    """
    Represents a single node in the distributed system.
    Each node has its own CRDT state and can sync with others.
    """
    
    def __init__(self, node_id: str, network: NetworkSimulator):
        self.node_id = node_id
        self.network = network
        self.sync_manager = SyncManager(node_id)
        
        # Each node maintains its own CRDT instances
        self.user_profile = LWWMap(node_id)
        self.tags = ORSet(node_id)
        
        # Register with network
        network.add_node(self)
    
    def update_profile(self, key: str, value: Any):
        """Update a profile field and broadcast change"""
        self.user_profile.set(key, value)
        # In real systems, you'd batch updates or use delta states
        self._broadcast_profile_state()
    
    def add_tag(self, tag: str):
        """Add a tag and broadcast change"""
        self.tags.add(tag)
        self._broadcast_tags_state()
    
    def remove_tag(self, tag: str):
        """Remove a tag and broadcast change"""
        self.tags.remove(tag)
        self._broadcast_tags_state()
    
    def _broadcast_profile_state(self):
        """Send current profile state to all peers"""
        message = self.sync_manager.create_sync_message(self.user_profile)
        self.network.broadcast(self.node_id, message)
    
    def _broadcast_tags_state(self):
        """Send current tags state to all peers"""
        message = self.sync_manager.create_sync_message(self.tags)
        self.network.broadcast(self.node_id, message)
    
    def receive_message(self, message: SyncMessage):
        """
        Handle incoming sync message.
        This is called by the network when another node broadcasts.
        """
        # Determine which CRDT to update based on message type
        if message.payload['type'] == 'LWWMap':
            self.sync_manager.apply_sync_message(message, self.user_profile)
        elif message.payload['type'] == 'ORSet':
            self.sync_manager.apply_sync_message(message, self.tags)
    
    def print_state(self):
        """Display current state"""
        print(f"\n[{self.node_id}]")
        print(f"  Profile: {self.user_profile.to_dict()}")
        print(f"  Tags: {self.tags.elements()}")


# ============================================================================
# DEMONSTRATION: Multi-node sync
# ============================================================================

def demonstrate_network_sync():
    """
    Shows how multiple nodes sync over a simulated network
    """
    print("=" * 70)
    print("MULTI-NODE NETWORK SYNCHRONIZATION")
    print("=" * 70)
    print()
    
    # Create network
    network = NetworkSimulator()
    
    # Create three nodes
    print("Creating 3 nodes in the network...")
    node1 = Node("alice_phone", network)
    node2 = Node("alice_laptop", network)
    node3 = Node("alice_tablet", network)
    
    print("Initial state (all empty):")
    node1.print_state()
    node2.print_state()
    node3.print_state()
    print()
    
    # Make some changes
    print("-" * 70)
    print("Making changes on different nodes...")
    print("-" * 70)
    
    print("\n1. Phone sets name and email:")
    node1.update_profile("name", "Alice")
    node1.update_profile("email", "alice@example.com")
    
    print("\n2. Laptop adds tags:")
    node2.add_tag("developer")
    node2.add_tag("python")
    
    print("\n3. Tablet sets bio:")
    node3.update_profile("bio", "Software Engineer")
    node3.add_tag("remote-work")
    
    print("\n" + "-" * 70)
    print("After all changes propagated:")
    print("-" * 70)
    node1.print_state()
    node2.print_state()
    node3.print_state()
    
    print("\n✅ All nodes have converged to the same state!")
    print()
    
    # Show message log
    network.print_message_log()
    print()


def demonstrate_partition_tolerance():
    """
    Shows how CRDTs handle network partitions (split-brain scenarios)
    """
    print("=" * 70)
    print("NETWORK PARTITION TOLERANCE")
    print("=" * 70)
    print()
    
    print("Scenario: Network splits into two partitions")
    print("  Partition A: [alice_phone, alice_laptop]")
    print("  Partition B: [bob_phone]")
    print()
    
    # Create two separate networks (simulating partition)
    network_a = NetworkSimulator()
    network_b = NetworkSimulator()
    
    alice_phone = Node("alice_phone", network_a)
    alice_laptop = Node("alice_laptop", network_a)
    bob_phone = Node("bob_phone", network_b)
    
    # Initial sync - everyone gets the base state
    alice_phone.update_profile("name", "Alice")
    
    # Manually sync Bob before partition
    msg = alice_phone.sync_manager.create_sync_message(alice_phone.user_profile)
    bob_phone.receive_message(msg)
    
    print("Initial state (before partition):")
    alice_phone.print_state()
    bob_phone.print_state()
    print()
    
    print("-" * 70)
    print("Network partitioned! Nodes in different partitions can't communicate")
    print("-" * 70)
    print()
    
    # Partition A makes changes
    print("Partition A makes changes:")
    alice_phone.update_profile("email", "alice@example.com")
    alice_laptop.add_tag("golang")
    
    # Partition B makes changes
    print("Partition B makes changes:")
    bob_phone.update_profile("bio", "Backend Developer")
    bob_phone.add_tag("rust")
    
    print("\nState in Partition A:")
    alice_phone.print_state()
    alice_laptop.print_state()
    
    print("\nState in Partition B (isolated):")
    bob_phone.print_state()
    print()
    
    # Heal the partition
    print("-" * 70)
    print("Network healed! Partitions merge...")
    print("-" * 70)
    print()
    
    # Manually sync (in real system, this happens automatically)
    profile_msg = alice_phone.sync_manager.create_sync_message(alice_phone.user_profile)
    tags_msg = alice_laptop.sync_manager.create_sync_message(alice_laptop.tags)
    
    bob_phone.receive_message(profile_msg)
    bob_phone.receive_message(tags_msg)
    
    bob_profile_msg = bob_phone.sync_manager.create_sync_message(bob_phone.user_profile)
    bob_tags_msg = bob_phone.sync_manager.create_sync_message(bob_phone.tags)
    
    alice_phone.receive_message(bob_profile_msg)
    alice_phone.receive_message(bob_tags_msg)
    alice_laptop.receive_message(bob_profile_msg)
    alice_laptop.receive_message(bob_tags_msg)
    
    print("After merge:")
    alice_phone.print_state()
    bob_phone.print_state()
    
    print("\n✅ All changes from both partitions are preserved!")
    print("This is exactly the scenario that breaks traditional databases.")
    print()


if __name__ == "__main__":
    demonstrate_network_sync()
    demonstrate_partition_tolerance()
    
    print("=" * 70)
    print("REAL-WORLD DEPLOYMENT CONSIDERATIONS")
    print("=" * 70)
    print()
    print("When deploying CRDTs in production, you need to consider:")
    print()
    print("1. DELTA STATE SYNCHRONIZATION")
    print("   • Only send changes since last sync, not full state")
    print("   • Dramatically reduces bandwidth")
    print("   • Requires tracking what each peer has seen (version vectors)")
    print()
    print("2. GARBAGE COLLECTION")
    print("   • Removed items leave tombstones (metadata)")
    print("   • Need periodic cleanup when all nodes have seen the removal")
    print("   • Implement causal stability detection")
    print()
    print("3. EFFICIENT STORAGE")
    print("   • CRDTs carry more metadata than plain data")
    print("   • Use compact encodings (e.g., Automerge's columnar format)")
    print("   • Implement snapshotting for long histories")
    print()
    print("4. CAUSALITY TRACKING")
    print("   • Vector clocks or version vectors")
    print("   • Ensures causal ordering of operations")
    print("   • Prevents duplicate processing")
    print()
    print("5. EXISTING LIBRARIES TO CONSIDER:")
    print("   • Automerge: Full-featured CRDT library with rich data types")
    print("   • Yjs: High-performance CRDT for collaborative editing")
    print("   • Riak: Distributed database with built-in CRDTs")
    print("   • Redis with CRDTs: For distributed caching scenarios")
    print("   • Gun.js: Decentralized graph database with CRDTs")
    print()
    print("Don't build everything from scratch - use proven libraries!")
    print()
