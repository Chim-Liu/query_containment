from cache_manager import QueryCacheManager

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


if __name__ == "__main__":
    main()
