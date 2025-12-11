from z3 import *
from z3_converter import SqlToZ3Transformer, parse_sql_to_z3


class CacheEntry:
    def __init__(self, sql, local_path, transformer):
        self.original_sql = sql
        self.local_path = local_path
        
        # Precompute: parse SQL and convert to Z3 when creating the cache entry
        table, cols, expr = parse_sql_to_z3(sql, transformer)
        
        self.table_name = table
        # Columns whose data is covered by this cache entry
        self.columns = cols
        self.z3_condition = expr


class QueryCacheManager:
    def __init__(self):
        self.entries = []
        # Share a single global transformer so Z3 variables are reused consistently
        self.transformer = SqlToZ3Transformer()

    def add_cache(self, sql, local_path):
        """
        Add a historical query record into the local cache index.
        """
        print(f"[Index] Indexing query: {sql}")
        entry = CacheEntry(sql, local_path, self.transformer)
        self.entries.append(entry)

    def find_containment(self, new_sql):
        """
        Check whether new_sql is fully contained by any existing cache entry.

        Returns:
            The local_path of the cache entry that contains this query, or None if no containment is found.
        """
        # 1. Parse the new query
        new_table, new_cols, new_condition = parse_sql_to_z3(new_sql, self.transformer)
        
        if new_condition is None:
            return None

        print(f"\n[Check] New Query: {new_sql}")
        
        # Iterate through cache entries.
        # (In a real system, you might index by table name for efficiency.)
        solver = Solver()
        
        for cached in self.entries:
            # --- First filter: table name must match ---
            if cached.table_name != new_table:
                continue
                
            # --- Second filter: column coverage ---
            # All columns required by the new query must be present in the cached query
            if not new_cols.issubset(cached.columns):
                # print(f"  - Miss (Column Mismatch): Need {new_cols} vs Have {cached.columns}")
                continue

            # --- Third filter: logical implication (using Z3) ---
            # We want to prove: New_Condition => Cached_Condition
            # This is logically equivalent to:
            #   New_Condition AND NOT(Cached_Condition) is UNSAT (no satisfying assignment).
            
            solver.reset()  # Clear the solver
            solver.add(new_condition)
            solver.add(Not(cached.z3_condition))
            
            result = solver.check()
            
            if result == unsat:
                print(f"  >>> HIT! Contained by: {cached.original_sql}")
                return cached.local_path
            else:
                # result == sat means there exists a counterexample:
                # a row that satisfies the new query but not the cached one
                pass
                
        print("  >>> MISS. No containment found.")
        return None
