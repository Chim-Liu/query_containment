"""
Practical Example: Distributed Todo List Application using CRDTs

This shows how you'd actually build an application that works offline
and syncs across multiple devices without conflicts.
"""

from typing import Dict, List, Optional
from dataclasses import dataclass, field
from datetime import datetime
import uuid
import json


# Reusing the CRDT primitives from crdt_demo.py
from crdt_demo import ORSet, LWWRegister, LWWMap


@dataclass
class TodoItem:
    """Represents a single todo item"""
    id: str
    title: str
    completed: bool
    created_at: float
    
    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'title': self.title,
            'completed': self.completed,
            'created_at': self.created_at
        }
    
    @staticmethod
    def from_dict(data: dict) -> 'TodoItem':
        return TodoItem(
            id=data['id'],
            title=data['title'],
            completed=data['completed'],
            created_at=data['created_at']
        )


class DistributedTodoList:
    """
    A distributed todo list that can be edited offline on multiple devices
    and synced without conflicts.
    
    This uses CRDTs to solve the classic distributed sync problem:
    - User adds a todo on their phone (offline)
    - User completes a different todo on their laptop (offline)
    - When both devices come online and sync, both changes are preserved
    """
    
    def __init__(self, device_id: str):
        self.device_id = device_id
        
        # Use OR-Set to track which todo IDs exist
        # This handles add/remove conflicts properly
        self.todo_ids = ORSet(device_id)
        
        # Use LWW-Map to store the actual todo data
        # Each todo's fields are stored as separate LWW-Registers
        # This allows different fields to be updated independently
        self.todos: Dict[str, LWWMap] = {}
    
    def add_todo(self, title: str) -> str:
        """Add a new todo item"""
        # Generate a globally unique ID
        todo_id = f"{self.device_id}:{uuid.uuid4()}"
        
        # Add the ID to our set
        self.todo_ids.add(todo_id)
        
        # Create the todo data
        todo_map = LWWMap(self.device_id)
        todo_map.set('title', title)
        todo_map.set('completed', False)
        todo_map.set('created_at', datetime.now().timestamp())
        
        self.todos[todo_id] = todo_map
        
        return todo_id
    
    def update_todo(self, todo_id: str, title: Optional[str] = None, 
                    completed: Optional[bool] = None):
        """Update a todo's fields"""
        if not self.todo_ids.contains(todo_id):
            raise ValueError(f"Todo {todo_id} does not exist")
        
        if todo_id not in self.todos:
            self.todos[todo_id] = LWWMap(self.device_id)
        
        if title is not None:
            self.todos[todo_id].set('title', title)
        if completed is not None:
            self.todos[todo_id].set('completed', completed)
    
    def remove_todo(self, todo_id: str):
        """Remove a todo item"""
        self.todo_ids.remove(todo_id)
    
    def get_all_todos(self) -> List[TodoItem]:
        """Get all current todos"""
        result = []
        for todo_id in self.todo_ids.elements():
            if todo_id in self.todos:
                todo_data = self.todos[todo_id]
                result.append(TodoItem(
                    id=todo_id,
                    title=todo_data.get('title') or '',
                    completed=todo_data.get('completed') or False,
                    created_at=todo_data.get('created_at') or 0.0
                ))
        
        # Sort by creation time
        result.sort(key=lambda x: x.created_at)
        return result
    
    def merge(self, other: 'DistributedTodoList'):
        """
        Merge another device's todo list into this one.
        This is what happens when devices sync.
        """
        # Merge the set of todo IDs
        self.todo_ids.merge(other.todo_ids)
        
        # Merge each todo's data
        for todo_id, todo_map in other.todos.items():
            if todo_id not in self.todos:
                # We don't have this todo yet - create it
                self.todos[todo_id] = LWWMap(self.device_id)
            # Merge the todo's fields
            self.todos[todo_id].merge(todo_map)
    
    def to_json(self) -> str:
        """Export state to JSON for network transfer"""
        # This is simplified - in real apps you'd need proper serialization
        state = {
            'device_id': self.device_id,
            'todo_ids': {
                'added': {k: list(v) for k, v in self.todo_ids.added.items()},
                'removed': {k: list(v) for k, v in self.todo_ids.removed.items()}
            },
            'todos': {
                todo_id: todo_map.to_dict()
                for todo_id, todo_map in self.todos.items()
            }
        }
        return json.dumps(state, indent=2)
    
    def print_todos(self):
        """Display all todos nicely"""
        todos = self.get_all_todos()
        if not todos:
            print(f"[{self.device_id}] No todos")
            return
        
        print(f"[{self.device_id}] Todo List:")
        for todo in todos:
            status = "✓" if todo.completed else " "
            print(f"  [{status}] {todo.title}")


# ============================================================================
# DEMONSTRATION: Real-world sync scenario
# ============================================================================

def simulate_offline_sync():
    """
    Simulates a realistic scenario where two devices work offline
    and then sync their changes.
    """
    print("=" * 70)
    print("DISTRIBUTED TODO APP - OFFLINE SYNC SIMULATION")
    print("=" * 70)
    print()
    
    # Initial state - both devices start synced
    print("📱 Initial state - devices are synced")
    print()
    
    phone = DistributedTodoList("phone")
    laptop = DistributedTodoList("laptop")
    
    # Add some initial todos on phone
    phone.add_todo("Buy groceries")
    phone.add_todo("Write blog post")
    phone.add_todo("Call dentist")
    
    # Sync to laptop
    laptop.merge(phone)
    
    phone.print_todos()
    laptop.print_todos()
    print()
    
    # Now they go offline and make changes independently
    print("-" * 70)
    print("📡 Devices go OFFLINE - making independent changes")
    print("-" * 70)
    print()
    
    # Phone changes (on the subway)
    print("📱 Phone changes (while commuting):")
    phone.add_todo("Pick up dry cleaning")
    # Complete the first todo we can find
    todos = phone.get_all_todos()
    if todos:
        phone.update_todo(todos[0].id, completed=True)
        print(f"  - Added 'Pick up dry cleaning'")
        print(f"  - Completed '{todos[0].title}'")
    phone.print_todos()
    print()
    
    # Laptop changes (at home)
    print("💻 Laptop changes (at home):")
    laptop.add_todo("Review PR #42")
    laptop.add_todo("Update documentation")
    # Complete a different todo
    todos = laptop.get_all_todos()
    if len(todos) > 1:
        laptop.update_todo(todos[1].id, completed=True)
        print(f"  - Added 'Review PR #42'")
        print(f"  - Added 'Update documentation'")
        print(f"  - Completed '{todos[1].title}'")
    laptop.print_todos()
    print()
    
    # Now they come back online and sync
    print("-" * 70)
    print("🔄 Devices come ONLINE - syncing...")
    print("-" * 70)
    print()
    
    phone.merge(laptop)
    laptop.merge(phone)
    
    print("✅ After sync:")
    print()
    phone.print_todos()
    print()
    laptop.print_todos()
    print()
    
    print("Notice:")
    print("  • All todos from both devices are present")
    print("  • Both completion states are preserved")
    print("  • No data was lost")
    print("  • Both devices have identical state")
    print("  • This happened WITHOUT a central server deciding what to keep!")
    print()


def demonstrate_concurrent_modifications():
    """
    Shows what happens when the same todo is modified on both devices
    """
    print("=" * 70)
    print("CONCURRENT MODIFICATION OF THE SAME TODO")
    print("=" * 70)
    print()
    
    device1 = DistributedTodoList("device1")
    device2 = DistributedTodoList("device2")
    
    # Start synced
    todo_id = device1.add_todo("Draft proposal")
    device2.merge(device1)
    
    print("Initial state (both devices synced):")
    device1.print_todos()
    print()
    
    # Both devices modify the same todo offline
    print("Both devices modify the title concurrently:")
    device1.update_todo(todo_id, title="Draft Q1 proposal")
    print(f"  Device 1 changes title to: 'Draft Q1 proposal'")
    
    device2.update_todo(todo_id, title="Draft budget proposal")
    print(f"  Device 2 changes title to: 'Draft budget proposal'")
    print()
    
    # Sync
    print("After syncing:")
    device1.merge(device2)
    device2.merge(device1)
    
    device1.print_todos()
    device2.print_todos()
    print()
    
    print("Result: Last-Write-Wins strategy was used")
    print("  • The modification with the later timestamp won")
    print("  • Both devices converged to the same state")
    print("  • This is deterministic - doesn't depend on sync order")
    print()
    print("Note: LWW is simple but can lose data in true conflicts.")
    print("For critical fields, you might want to keep a version history")
    print("or use a more sophisticated CRDT like Multi-Value Register.")
    print()


if __name__ == "__main__":
    simulate_offline_sync()
    demonstrate_concurrent_modifications()
    
    print("=" * 70)
    print("COMPARISON WITH TRADITIONAL APPROACH")
    print("=" * 70)
    print()
    print("Traditional SQL approach with synchronization:")
    print("  1. All changes must go through a central server")
    print("  2. Offline mode requires complex conflict resolution code")
    print("  3. Last-write-to-server wins (network timing matters)")
    print("  4. Users often see 'Sync conflict' dialogs")
    print("  5. Data can be lost if users choose wrong conflict resolution")
    print()
    print("CRDT approach:")
    print("  1. Each device is autonomous - no central authority needed")
    print("  2. Offline mode works naturally")
    print("  3. Conflicts are resolved automatically and deterministically")
    print("  4. Users never see conflict dialogs")
    print("  5. All changes are preserved (according to CRDT semantics)")
    print()
    print("Trade-offs:")
    print("  • CRDTs use more memory (tracking metadata)")
    print("  • Some operations are more complex")
    print("  • You need to choose the right CRDT for your semantics")
    print("  • But you get true distributed, conflict-free operation!")
    print()
