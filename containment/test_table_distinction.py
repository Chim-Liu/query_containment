"""
Test to verify that queries on different tables correctly MISS,
even if they have similar predicates and column names.
"""

import pandas as pd
from cache_manager import QueryCacheManager


def test_different_tables_miss():
    """
    Verify that queries on different tables don't incorrectly hit each other's caches.

    Scenario:
    - Table 1 (employees): columns (id, age, salary)
    - Table 2 (doctors): columns (name, birth_year, age)
    - Query 1: SELECT id FROM employees WHERE age > 10
    - Query 2: SELECT name FROM doctors WHERE age > 10

    Expected: Query 2 should MISS (different tables)
    """
    print("\n" + "="*70)
    print("TEST: Different Tables Should MISS")
    print("="*70)

    cache_system = QueryCacheManager()

    # Query 1: Cache from employees table
    print("\nStep 1: Add cache from 'employees' table")
    cache_system.add_cache(
        sql="SELECT id FROM employees WHERE age > 10",
        local_path="/data/employees_cache.parquet"
    )
    print("  Cached: table='employees', columns={id}, predicate=(age > 10)")

    # Verify the cache entry
    entry1 = cache_system.entries[0]
    print(f"  Cache entry: table='{entry1.table_name}', columns={entry1.columns}")

    # Query 2: Try to query from doctors table
    print("\nStep 2: Query from 'doctors' table")
    q2 = "SELECT name FROM doctors WHERE age > 10"
    path = cache_system.find_containment(q2)

    print(f"  Query: {q2}")
    print(f"  Result: {'HIT' if path else 'MISS'}")

    # Verify it's a MISS
    assert path is None, "Should MISS - different tables (employees vs doctors)"
    print("  ✓ Correctly MISS - tables don't match")

    print("\n" + "="*70)
    print("TEST PASSED ✓")
    print("="*70 + "\n")


def test_same_table_different_columns_miss():
    """
    Verify that queries on the SAME table but asking for different columns
    correctly MISS when those columns aren't in the cache.

    Scenario:
    - Table: employees with columns (id, age, salary, name)
    - Query 1: SELECT id, age FROM employees WHERE age > 10
    - Query 2: SELECT name FROM employees WHERE age > 10

    Expected: Query 2 should MISS (name column not cached)
    """
    print("\n" + "="*70)
    print("TEST: Same Table, Different Columns Should MISS")
    print("="*70)

    cache_system = QueryCacheManager()

    # Query 1: Cache with only {id, age} columns
    print("\nStep 1: Add cache with columns {id, age}")
    cache_system.add_cache(
        sql="SELECT id, age FROM employees WHERE age > 10",
        local_path="/data/employees_id_age.parquet"
    )
    print("  Cached: table='employees', columns={id, age}")

    # Verify the cache entry
    entry1 = cache_system.entries[0]
    print(f"  Cache entry: table='{entry1.table_name}', columns={entry1.columns}")

    # Query 2: Ask for 'name' column which isn't in cache
    print("\nStep 2: Query for column 'name' (not in cache)")
    q2 = "SELECT name FROM employees WHERE age > 10"
    path = cache_system.find_containment(q2)

    print(f"  Query: {q2}")
    print(f"  Result: {'HIT' if path else 'MISS'}")

    # Verify it's a MISS
    assert path is None, "Should MISS - 'name' column not in cache {id, age}"
    print("  ✓ Correctly MISS - requested column not in cache")

    print("\n" + "="*70)
    print("TEST PASSED ✓")
    print("="*70 + "\n")


def test_expansion_does_not_add_columns():
    """
    Critical test: Verify that when we expand a cache predicate with fetched data
    that has MORE columns, we don't incorrectly expand the column coverage.

    Scenario:
    - Cache: SELECT id, age FROM employees WHERE age > 30
    - Fetch data with columns: {id, age, salary, name}
    - Expand predicate based on data
    - Query for 'name' should still MISS (column not originally cached)

    Expected: Column coverage should NOT expand
    """
    print("\n" + "="*70)
    print("TEST: Expansion Should NOT Add Columns")
    print("="*70)

    cache_system = QueryCacheManager()

    # Add initial cache with {id, age} columns
    print("\nStep 1: Add cache with columns {id, age}")
    cache_system.add_cache(
        sql="SELECT id, age FROM employees WHERE age > 30",
        local_path="/data/employees_subset.parquet"
    )
    entry = cache_system.entries[0]
    print(f"  Initial columns: {entry.columns}")

    # Simulate fetching data with MORE columns
    print("\nStep 2: Fetch data with additional columns {salary, name}")
    fetched_data = pd.DataFrame({
        'id': [1, 2, 3],
        'age': [28, 35, 42],
        'salary': [50000, 60000, 70000],
        'name': ['Alice', 'Bob', 'Charlie']
    })
    print(f"  Fetched data columns: {set(fetched_data.columns)}")

    # Expand the cache
    print("\nStep 3: Expand cache predicate with fetched data")
    success, messages = cache_system.update_cache_from_fetch(0, fetched_data, verbose=False)
    print(f"  Expansion result: {'SUCCESS' if success else 'FAILED'}")
    print(f"  Columns after expansion: {entry.columns}")

    # CRITICAL CHECK: Columns should NOT have expanded
    assert entry.columns == {'id', 'age'}, f"Columns should remain {{id, age}}, but got {entry.columns}"
    print("  ✓ Columns did NOT expand (correct!)")

    # Query for 'name' column should MISS
    print("\nStep 4: Query for 'name' column (should MISS)")
    q = "SELECT name FROM employees WHERE age > 28"
    path = cache_system.find_containment(q)
    print(f"  Query: {q}")
    print(f"  Result: {'HIT' if path else 'MISS'}")

    assert path is None, "Should MISS - 'name' not in cached columns"
    print("  ✓ Correctly MISS - expansion didn't add 'name' column")

    # Query for cached columns should HIT
    print("\nStep 5: Query for cached columns {id, age} (should HIT)")
    q2 = "SELECT id, age FROM employees WHERE age > 28"
    path = cache_system.find_containment(q2)
    print(f"  Query: {q2}")
    print(f"  Result: {'HIT' if path else 'MISS'}")

    assert path is not None, "Should HIT - predicate expanded to cover age >= 28"
    print("  ✓ Correctly HIT - predicate expansion works")

    print("\n" + "="*70)
    print("TEST PASSED ✓")
    print("="*70 + "\n")


if __name__ == "__main__":
    test_different_tables_miss()
    test_same_table_different_columns_miss()
    test_expansion_does_not_add_columns()

    print("\n" + "="*70)
    print("ALL TABLE DISTINCTION TESTS PASSED ✓")
    print("="*70 + "\n")
