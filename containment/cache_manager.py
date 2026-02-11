from z3 import *
from z3_converter import SqlToZ3Transformer, parse_sql_to_z3
from datetime import datetime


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

        # Expansion tracking
        self.expansion_history = []  # List of expansion metadata dicts
        self.was_expanded = False
        self.expansion_messages = []

    def expand_with_data(self, data_coverage, transformer):
        """
        Expand this cache entry's predicate based on fetched data coverage.

        Args:
            data_coverage: DataCoverage object from analyzing fetched data
            transformer: The shared SqlToZ3Transformer instance

        Returns:
            Tuple of (success, messages)
        """
        from predicate_expander import PredicateExpander

        expander = PredicateExpander(transformer)

        expanded_expr, was_expanded, messages = expander.expand_predicate(
            self.z3_condition,
            data_coverage,
            self.table_name
        )

        if was_expanded:
            # Verify expansion is valid
            is_valid, error_msg = expander.verify_expansion(
                self.z3_condition,
                expanded_expr
            )

            if not is_valid:
                messages.append(f"Expansion validation failed: {error_msg}")
                return False, messages

            # Record expansion history
            self.expansion_history.append({
                'timestamp': datetime.now(),
                'old_expr': str(self.z3_condition),
                'new_expr': str(expanded_expr),
                'data_row_count': data_coverage.row_count
            })

            # Update the predicate
            self.z3_condition = expanded_expr
            self.was_expanded = True
            self.expansion_messages = messages

            return True, messages
        else:
            self.expansion_messages = messages
            return False, messages

    def get_expansion_info(self):
        """Get information about expansions for debugging/logging."""
        return {
            'was_expanded': self.was_expanded,
            'expansion_count': len(self.expansion_history),
            'latest_messages': self.expansion_messages,
            'history': self.expansion_history
        }


class QueryCacheManager:
    def __init__(self):
        self.entries = []
        # Share a single global transformer so Z3 variables are reused consistently
        self.transformer = SqlToZ3Transformer()
        # Data analyzer for processing fetched data
        from data_analyzer import DataAnalyzer
        self.data_analyzer = DataAnalyzer(max_distinct_values=100)

    def add_cache(self, sql, local_path):
        """
        Add a historical query record into the local cache index.
        """
        print(f"[Index] Indexing query: {sql}")
        entry = CacheEntry(sql, local_path, self.transformer)
        self.entries.append(entry)
        return entry

    def add_cache_with_data(self, sql, local_path, fetched_data=None):
        """
        Add a cache entry and optionally expand it with fetched data.

        Args:
            sql: SQL query string
            local_path: Path to cached data file
            fetched_data: Optional pandas DataFrame to expand the predicate

        Returns:
            The created CacheEntry
        """
        print(f"[Index] Indexing query: {sql}")
        entry = CacheEntry(sql, local_path, self.transformer)
        self.entries.append(entry)

        # If data is provided, expand the predicate
        if fetched_data is not None:
            self.update_cache_from_fetch(-1, fetched_data, verbose=True)

        return entry

    def update_cache_from_fetch(self, entry_index: int, fetched_data, verbose=True):
        """
        Update a cache entry with expanded predicates based on fetched data.

        This should be called after a cache miss when data is fetched from the database.

        Args:
            entry_index: Index of the cache entry to update (or -1 to update the most recent)
            fetched_data: pandas DataFrame containing the fetched data
            verbose: Whether to print detailed messages

        Returns:
            Tuple of (success, messages)
        """
        import pandas as pd

        if not isinstance(fetched_data, pd.DataFrame):
            return False, ["fetched_data must be a pandas DataFrame"]

        # Get the cache entry
        if entry_index == -1:
            entry_index = len(self.entries) - 1

        if entry_index < 0 or entry_index >= len(self.entries):
            return False, [f"Invalid entry index: {entry_index}"]

        entry = self.entries[entry_index]

        if verbose:
            print(f"\n[Expansion] Analyzing data for cache entry: {entry.original_sql}")

        # Analyze the fetched data
        data_coverage = self.data_analyzer.analyze_dataframe(
            fetched_data,
            entry.table_name
        )

        if verbose:
            print(f"[Expansion] Data coverage: {data_coverage.row_count} rows")
            for col_name, stats in data_coverage.column_stats.items():
                if stats.data_type in ['int', 'float']:
                    print(f"  - {col_name}: [{stats.min_value}, {stats.max_value}]")
                elif stats.distinct_values:
                    print(f"  - {col_name}: {stats.distinct_count} distinct values")

        # Expand the cache entry
        success, messages = entry.expand_with_data(data_coverage, self.transformer)

        if verbose:
            print(f"[Expansion] Result: {'SUCCESS' if success else 'FAILED'}")
            for msg in messages:
                print(f"  - {msg}")

        return success, messages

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
