from cache_manager import QueryCacheManager
import pandas as pd


def main():
    # Initialize cache manager
    cache_system = QueryCacheManager()

    # ==========================================
    # 1. Simulate: system startup, load historical queries into memory
    # ==========================================
    # Assume these are rewritten SQL queries (after query rewrite + access policy enforcement)

    # Cache A: contains all patients with age > 10 (very large range)
    cache_system.add_cache(
        sql="SELECT id, name, age, city FROM patients WHERE age > 10",
        local_path="/data/cache_a.parquet"
    )

    # Cache B: contains only patients from Beijing
    cache_system.add_cache(
        sql="SELECT id, name, city FROM patients WHERE city = 'Beijing'",
        local_path="/data/cache_b.parquet"
    )

    # Cache C: contains a complex condition
    cache_system.add_cache(
        sql="SELECT id, name, age FROM patients WHERE (age > 50 OR city = 'Shanghai')",
        local_path="/data/cache_c.parquet"
    )

    # ==========================================
    # 2. Simulate: new incoming queries (test different cases)
    # ==========================================

    # Case 1: Simple subset query
    # New query: age > 20 (this is a subset of age > 10)
    # → Should HIT cache A
    q1 = "SELECT name, age FROM patients WHERE age > 20"
    path = cache_system.find_containment(q1)

    # Case 2: Range is too broad
    # New query: age > 5 (ages 6–9 are NOT in cache A, which stores only >10)
    # → Should MISS
    q2 = "SELECT name, age FROM patients WHERE age > 5"
    path = cache_system.find_containment(q2)

    # Case 3: Mixed logical conditions
    # New query: age > 60 AND city='Shanghai'
    # This is fully contained in (age > 50 OR city = 'Shanghai')
    # → Should HIT cache C
    q3 = "SELECT name FROM patients WHERE age > 60 AND city = 'Shanghai'"
    path = cache_system.find_containment(q3)

    # Case 4: Column mismatch
    # Even though age > 20 is contained in age > 10,
    # the query requires column 'diagnosis', which cache A does not store
    # → Should MISS
    q4 = "SELECT name, diagnosis FROM patients WHERE age > 20"
    path = cache_system.find_containment(q4)

    # ==========================================
    # 3. NEW FEATURE: Dynamic Cache Expansion
    # ==========================================
    print("\n" + "="*70)
    print("DEMONSTRATING DYNAMIC CACHE EXPANSION")
    print("="*70)

    # Scenario: A new cache entry that will be expanded based on fetched data
    print("\n--- Step 1: Add initial cache with restrictive predicate ---")
    cache_system.add_cache(
        sql="SELECT id, name, age FROM patients WHERE age > 30",
        local_path="/data/cache_restrictive.parquet"
    )

    # Test query that should initially MISS (cache has age > 30, query asks for age > 25)
    print("\n--- Step 2: Test query that should MISS initially ---")
    q_expand = "SELECT name, age FROM patients WHERE age > 25"
    path = cache_system.find_containment(q_expand)
    print(f"Query: {q_expand}")
    print(f"Result: {'HIT' if path else 'MISS'} (Expected: MISS - cache only has age > 30)")

    # Simulate fetching data from database
    # In a real system, this would be the result of executing the query on the database
    print("\n--- Step 3: Simulate database fetch (on cache miss) ---")
    print("Executing query 'age > 25' on database...")
    fetched_data = pd.DataFrame({
        'id': [1, 2, 3, 4, 5],
        'name': ['Alice', 'Bob', 'Charlie', 'David', 'Eve'],
        'age': [26, 28, 32, 35, 42]
    })
    print(f"Fetched {len(fetched_data)} rows")
    print(f"Age range in fetched data: [{fetched_data['age'].min()}, {fetched_data['age'].max()}]")

    # Expand the cache based on the fetched data
    print("\n--- Step 4: Expand cache predicate based on actual data ---")
    success, messages = cache_system.update_cache_from_fetch(
        entry_index=3,  # The cache we just added
        fetched_data=fetched_data,
        verbose=True
    )

    if success:
        print("\n✓ Cache expansion successful!")
        print("Cache predicate expanded from 'age > 30' to cover actual data range 'age >= 26'")

        # Test the same query again - should HIT now
        print("\n--- Step 5: Re-test the same query ---")
        path = cache_system.find_containment(q_expand)
        print(f"Query: {q_expand}")
        print(f"Result: {'HIT' if path else 'MISS'} (Expected: HIT after expansion)")
        if path:
            print(f"✓ Cache hit! Serving from: {path}")

        # Test related queries
        print("\n--- Step 6: Test related queries ---")
        related_queries = [
            ("SELECT * FROM patients WHERE age > 26", "Should HIT (subset of cache >= 26)"),
            ("SELECT * FROM patients WHERE age > 30", "Should HIT (subset of cache >= 26)"),
            ("SELECT * FROM patients WHERE age > 20", "Should MISS (asks for 21-25 not in cache)"),
        ]

        for sql, expected in related_queries:
            path = cache_system.find_containment(sql)
            print(f"  {sql}")
            print(f"    Result: {'HIT' if path else 'MISS'} - {expected}")

        # Show expansion history
        print("\n--- Step 7: View expansion history ---")
        entry = cache_system.entries[3]
        info = entry.get_expansion_info()
        print(f"Expansion count: {info['expansion_count']}")
        print(f"Was expanded: {info['was_expanded']}")
        if info['history']:
            print("\nExpansion history:")
            for i, hist in enumerate(info['history'], 1):
                print(f"  Expansion {i}:")
                print(f"    Timestamp: {hist['timestamp']}")
                print(f"    Rows analyzed: {hist['data_row_count']}")
                print(f"    Old predicate: {hist['old_expr']}")
                print(f"    New predicate: {hist['new_expr']}")

    else:
        print("\n✗ Cache expansion failed")
        print(f"Messages: {messages}")

    print("\n" + "="*70)
    print("DEMO COMPLETE")
    print("="*70 + "\n")


if __name__ == "__main__":
    main()
