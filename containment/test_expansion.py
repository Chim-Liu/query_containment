"""
Comprehensive tests for dynamic cache predicate expansion.

Tests cover:
1. Simple interval expansion (age > 5 with data [2, 100])
2. AND expression expansion (multiple columns)
3. Equality expansion for string columns
4. OR expressions (should not expand)
5. Verification of expanded predicates
6. End-to-end cache miss -> expansion -> cache hit
"""

import pandas as pd
from cache_manager import QueryCacheManager


def test_simple_interval_expansion():
    """Test expanding a simple numeric interval predicate."""
    print("\n" + "="*70)
    print("TEST 1: Simple Interval Expansion")
    print("="*70)

    cache_system = QueryCacheManager()

    # Add initial cache: age > 30
    cache_system.add_cache(
        sql="SELECT * FROM patients WHERE age > 30",
        local_path="/data/cache1.parquet"
    )

    # Test query: age > 28 (should MISS initially - cache only has age > 30, not 29-30)
    q1 = "SELECT * FROM patients WHERE age > 28"
    path = cache_system.find_containment(q1)
    print(f"Query: {q1}")
    print(f"Result before expansion: {'HIT' if path else 'MISS'}")
    assert path is None, "Should be MISS before expansion (cache has age > 30, not age > 28)"

    # Simulate fetching data with broader range: age [28, 51]
    fetched_data = pd.DataFrame({
        'id': [1, 2, 3, 4],
        'name': ['Alice', 'Bob', 'Charlie', 'David'],
        'age': [28, 35, 42, 51]
    })

    # Expand cache based on actual data
    success, messages = cache_system.update_cache_from_fetch(0, fetched_data, verbose=True)
    assert success, f"Expansion should succeed. Messages: {messages}"

    # Test query again: age > 28 (should HIT now - cache expanded to age >= 28)
    path = cache_system.find_containment(q1)
    print(f"\nResult after expansion: {'HIT' if path else 'MISS'}")
    assert path is not None, "Should be HIT after expansion (cache now covers age >= 28)"

    # Test edge case: age > 27 (should HIT - cache covers age >= 28, so age > 27 is subset)
    q2 = "SELECT * FROM patients WHERE age > 27"
    path = cache_system.find_containment(q2)
    print(f"Query: {q2} -> {'HIT' if path else 'MISS'}")
    assert path is not None, "Should HIT (age > 27 subset of age >= 28)"

    # Test edge case: age > 25 (should MISS - cache only has age >= 28, not 26-27)
    q3 = "SELECT * FROM patients WHERE age > 25"
    path = cache_system.find_containment(q3)
    print(f"Query: {q3} -> {'HIT' if path else 'MISS'}")
    assert path is None, "Should MISS (age > 25 asks for 26-27 which cache doesn't have)"

    print("\n✓ Test 1 PASSED\n")


def test_and_expansion():
    """Test expanding AND-connected predicates with multiple columns."""
    print("\n" + "="*70)
    print("TEST 2: AND Expression Expansion")
    print("="*70)

    cache_system = QueryCacheManager()

    # Add cache: age > 50 AND salary > 90000
    cache_system.add_cache(
        sql="SELECT * FROM employees WHERE age > 50 AND salary > 90000",
        local_path="/data/cache2.parquet"
    )

    # Test query: age > 48 AND salary > 88000 (should MISS initially)
    q1 = "SELECT * FROM employees WHERE age > 48 AND salary > 88000"
    path = cache_system.find_containment(q1)
    print(f"Query: {q1}")
    print(f"Result before expansion: {'HIT' if path else 'MISS'}")
    assert path is None, "Should be MISS before expansion (cache has age > 50, not age > 48)"

    # Simulate fetching data with broader ranges
    fetched_data = pd.DataFrame({
        'id': [1, 2, 3],
        'name': ['Alice', 'Bob', 'Charlie'],
        'age': [48, 55, 62],
        'salary': [88000, 95000, 110000]
    })

    # Expand cache
    success, messages = cache_system.update_cache_from_fetch(0, fetched_data, verbose=True)
    assert success, f"Expansion should succeed. Messages: {messages}"

    # Test query again (should HIT now - cache expanded to age >= 48 AND salary >= 88000)
    path = cache_system.find_containment(q1)
    print(f"\nResult after expansion: {'HIT' if path else 'MISS'}")
    assert path is not None, "Should be HIT after expansion"

    # Test partial containment: age > 50 AND salary > 90000 (should HIT)
    q2 = "SELECT * FROM employees WHERE age > 50 AND salary > 90000"
    path = cache_system.find_containment(q2)
    print(f"Query: {q2} -> {'HIT' if path else 'MISS'}")
    assert path is not None, "Should HIT (subset of cache)"

    print("\n✓ Test 2 PASSED\n")


def test_equality_expansion():
    """Test expanding equality predicates for string columns."""
    print("\n" + "="*70)
    print("TEST 3: Equality Expansion for Strings")
    print("="*70)

    cache_system = QueryCacheManager()

    # Add cache: city = 'Beijing'
    cache_system.add_cache(
        sql="SELECT * FROM customers WHERE city = 'Beijing'",
        local_path="/data/cache3.parquet"
    )

    # Test query: city = 'Shanghai' (should MISS)
    q1 = "SELECT * FROM customers WHERE city = 'Shanghai'"
    path = cache_system.find_containment(q1)
    print(f"Query: {q1}")
    print(f"Result before expansion: {'HIT' if path else 'MISS'}")
    assert path is None, "Should be MISS before expansion"

    # Simulate fetching data with multiple cities
    fetched_data = pd.DataFrame({
        'id': [1, 2, 3, 4],
        'name': ['Alice', 'Bob', 'Charlie', 'David'],
        'city': ['Beijing', 'Shanghai', 'Beijing', 'Guangzhou']
    })

    # Expand cache
    success, messages = cache_system.update_cache_from_fetch(0, fetched_data, verbose=True)
    assert success, f"Expansion should succeed. Messages: {messages}"

    # Test query again: city = 'Shanghai' (should HIT now)
    path = cache_system.find_containment(q1)
    print(f"\nResult after expansion: {'HIT' if path else 'MISS'}")
    assert path is not None, "Should be HIT after expansion"

    # Test: city = 'Guangzhou' (should HIT)
    q2 = "SELECT * FROM customers WHERE city = 'Guangzhou'"
    path = cache_system.find_containment(q2)
    print(f"Query: {q2} -> {'HIT' if path else 'MISS'}")
    assert path is not None, "Should HIT"

    # Test: city = 'Shenzhen' (should MISS - not in data)
    q3 = "SELECT * FROM customers WHERE city = 'Shenzhen'"
    path = cache_system.find_containment(q3)
    print(f"Query: {q3} -> {'HIT' if path else 'MISS'}")
    assert path is None, "Should MISS (city not in fetched data)"

    print("\n✓ Test 3 PASSED\n")


def test_or_not_expanded():
    """Test that OR expressions are not expanded."""
    print("\n" + "="*70)
    print("TEST 4: OR Expressions Not Expanded")
    print("="*70)

    cache_system = QueryCacheManager()

    # Add cache with OR: age > 50 OR salary > 100000
    cache_system.add_cache(
        sql="SELECT * FROM employees WHERE age > 50 OR salary > 100000",
        local_path="/data/cache4.parquet"
    )

    # Simulate fetching data
    fetched_data = pd.DataFrame({
        'id': [1, 2, 3],
        'age': [45, 55, 60],
        'salary': [80000, 95000, 120000]
    })

    # Try to expand (should fail gracefully)
    success, messages = cache_system.update_cache_from_fetch(0, fetched_data, verbose=True)
    print(f"\nExpansion result: {'SUCCESS' if success else 'FAILED (expected)'}")
    print(f"Messages: {messages}")
    assert not success, "OR expressions should not be expandable"
    assert any("OR expressions" in msg for msg in messages), "Should mention OR not expandable"

    print("\n✓ Test 4 PASSED\n")


def test_expansion_history():
    """Test that expansion history is properly tracked."""
    print("\n" + "="*70)
    print("TEST 5: Expansion History Tracking")
    print("="*70)

    cache_system = QueryCacheManager()

    # Add cache
    entry = cache_system.add_cache(
        sql="SELECT * FROM products WHERE price > 100",
        local_path="/data/cache5.parquet"
    )

    # Check initial state
    info = entry.get_expansion_info()
    print(f"Initial expansion info: {info}")
    assert not info['was_expanded'], "Should not be expanded initially"
    assert info['expansion_count'] == 0, "Should have 0 expansions"

    # Fetch data and expand
    fetched_data = pd.DataFrame({
        'id': [1, 2, 3],
        'name': ['Product A', 'Product B', 'Product C'],
        'price': [95, 150, 200]
    })

    success, messages = cache_system.update_cache_from_fetch(0, fetched_data, verbose=True)
    assert success, "Expansion should succeed"

    # Check expansion info
    info = entry.get_expansion_info()
    print(f"\nExpansion info after update: {info}")
    assert info['was_expanded'], "Should be marked as expanded"
    assert info['expansion_count'] == 1, "Should have 1 expansion"
    assert len(info['history']) == 1, "Should have 1 history entry"

    # Check history details
    history_entry = info['history'][0]
    print(f"\nHistory entry: {history_entry}")
    assert 'timestamp' in history_entry, "Should have timestamp"
    assert 'old_expr' in history_entry, "Should have old expression"
    assert 'new_expr' in history_entry, "Should have new expression"
    assert history_entry['data_row_count'] == 3, "Should record row count"

    print("\n✓ Test 5 PASSED\n")


def test_end_to_end_workflow():
    """Test complete end-to-end workflow: miss -> fetch -> expand -> hit."""
    print("\n" + "="*70)
    print("TEST 6: End-to-End Workflow")
    print("="*70)

    cache_system = QueryCacheManager()

    # Step 1: Add initial cache
    print("Step 1: Adding initial cache (age > 30)")
    cache_system.add_cache(
        sql="SELECT * FROM patients WHERE age > 30",
        local_path="/data/initial.parquet"
    )

    # Step 2: Query that should miss (asks for age > 25, but cache only has age > 30)
    print("\nStep 2: Querying age > 25 (should MISS)")
    q1 = "SELECT * FROM patients WHERE age > 25"
    path = cache_system.find_containment(q1)
    assert path is None, "Should MISS (cache has age > 30, not age > 25)"

    # Step 3: Simulate database fetch for query age > 25
    print("\nStep 3: Simulating database fetch for age > 25")
    fetched_data = pd.DataFrame({
        'id': range(1, 11),
        'age': [26, 28, 30, 32, 35, 40, 45, 50, 55, 60]
    })
    print(f"Fetched {len(fetched_data)} rows with age range [{fetched_data['age'].min()}, {fetched_data['age'].max()}]")

    # Step 4: Add to cache with expansion
    print("\nStep 4: Adding to cache with expansion")
    cache_system.add_cache_with_data(
        sql=q1,
        local_path="/data/expanded.parquet",
        fetched_data=fetched_data
    )

    # Step 5: Re-query should now hit
    print("\nStep 5: Re-querying age > 25 (should HIT)")
    path = cache_system.find_containment(q1)
    assert path is not None, "Should HIT after expansion"
    print(f"✓ Cache hit! Path: {path}")

    # Step 6: Related queries should also hit
    print("\nStep 6: Testing related queries")
    test_queries = [
        ("SELECT * FROM patients WHERE age > 26", True, "age > 26 (subset of cache >= 26)"),
        ("SELECT * FROM patients WHERE age > 30", True, "age > 30 (subset of cache >= 26)"),
        ("SELECT * FROM patients WHERE age > 20", False, "age > 20 (asks for 21-25 not in cache)"),
    ]

    for sql, should_hit, desc in test_queries:
        path = cache_system.find_containment(sql)
        result = "HIT" if path else "MISS"
        expected = "HIT" if should_hit else "MISS"
        print(f"  {desc}: {result} (expected {expected})")
        if should_hit:
            assert path is not None, f"Expected HIT for {desc}"
        else:
            assert path is None, f"Expected MISS for {desc}"

    print("\n✓ Test 6 PASSED\n")


def run_all_tests():
    """Run all expansion tests."""
    print("\n" + "="*70)
    print("RUNNING ALL EXPANSION TESTS")
    print("="*70)

    try:
        test_simple_interval_expansion()
        test_and_expansion()
        test_equality_expansion()
        test_or_not_expanded()
        test_expansion_history()
        test_end_to_end_workflow()

        print("\n" + "="*70)
        print("ALL TESTS PASSED ✓")
        print("="*70 + "\n")

    except AssertionError as e:
        print(f"\n\n✗ TEST FAILED: {e}\n")
        raise
    except Exception as e:
        print(f"\n\n✗ TEST ERROR: {e}\n")
        raise


if __name__ == "__main__":
    run_all_tests()
