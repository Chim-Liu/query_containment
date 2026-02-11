"""
Predicate expansion logic for dynamic cache updates.

This module combines Z3 expression analysis with data coverage statistics
to generate expanded predicates that reflect the actual data coverage.
All expansions are verified using Z3 to ensure semantic correctness.
"""

from z3 import *
from typing import Optional, Tuple, List
from data_analyzer import DataCoverage, ColumnStatistics
from z3_expression_analyzer import (
    Z3ExpressionAnalyzer, ExpressionAnalysis, ColumnConstraint, PredicateType
)


class PredicateExpander:
    """Expands Z3 predicates based on fetched data coverage."""

    def __init__(self, transformer):
        """
        Initialize the predicate expander.

        Args:
            transformer: The shared SqlToZ3Transformer instance
        """
        self.transformer = transformer
        self.analyzer = Z3ExpressionAnalyzer(transformer)

    def expand_predicate(
        self,
        original_expr: ExprRef,
        data_coverage: DataCoverage,
        table_name: str
    ) -> Tuple[Optional[ExprRef], bool, List[str]]:
        """
        Expand a Z3 predicate based on actual data coverage.

        Args:
            original_expr: The original Z3 expression
            data_coverage: Statistics from the fetched data
            table_name: Name of the table (for validation)

        Returns:
            Tuple of (expanded_expr, was_expanded, messages)
            - expanded_expr: The expanded Z3 expression (or original if not expanded)
            - was_expanded: True if expansion occurred
            - messages: List of informational/warning messages
        """
        messages = []

        # Validate table name
        if data_coverage.table_name != table_name:
            messages.append(f"Table mismatch: {data_coverage.table_name} != {table_name}")
            return original_expr, False, messages

        # Check if data is empty
        if data_coverage.row_count == 0:
            messages.append("Data is empty, skipping expansion")
            return original_expr, False, messages

        # Analyze the expression structure
        analysis = self.analyzer.analyze_expression(original_expr)

        if not analysis.is_expandable:
            messages.append("Expression is not expandable")
            if analysis.messages:
                messages.extend(analysis.messages)
            return original_expr, False, messages

        # Expand based on predicate type
        if analysis.predicate_type == PredicateType.SIMPLE_COMPARISON:
            return self._expand_simple_comparison(
                original_expr, analysis, data_coverage, messages
            )

        elif analysis.predicate_type == PredicateType.EQUALITY:
            return self._expand_equality(
                original_expr, analysis, data_coverage, messages
            )

        elif analysis.predicate_type == PredicateType.COMPLEX_AND:
            return self._expand_and_expression(
                original_expr, analysis, data_coverage, messages
            )

        else:
            messages.append(f"Unsupported predicate type: {analysis.predicate_type}")
            return original_expr, False, messages

    def _expand_simple_comparison(
        self,
        original_expr: ExprRef,
        analysis: ExpressionAnalysis,
        data_coverage: DataCoverage,
        messages: List[str]
    ) -> Tuple[ExprRef, bool, List[str]]:
        """Expand a simple comparison predicate."""
        # Should have exactly one column with one constraint
        if len(analysis.column_constraints) != 1:
            messages.append("Expected exactly one column in simple comparison")
            return original_expr, False, messages

        col_name = list(analysis.column_constraints.keys())[0]
        constraints = analysis.column_constraints[col_name]

        if len(constraints) != 1:
            messages.append("Expected exactly one constraint in simple comparison")
            return original_expr, False, messages

        constraint = constraints[0]

        # Get data statistics for this column
        if col_name not in data_coverage.column_stats:
            messages.append(f"No data statistics for column: {col_name}")
            return original_expr, False, messages

        col_stats = data_coverage.column_stats[col_name]

        # Expand based on constraint type
        expanded_expr = self._expand_constraint(constraint, col_stats, messages)

        if expanded_expr is not None:
            messages.append(f"Expanded {col_name}: {constraint} based on data range")
            return expanded_expr, True, messages
        else:
            return original_expr, False, messages

    def _expand_equality(
        self,
        original_expr: ExprRef,
        analysis: ExpressionAnalysis,
        data_coverage: DataCoverage,
        messages: List[str]
    ) -> Tuple[ExprRef, bool, List[str]]:
        """Expand an equality predicate to cover all distinct values in data."""
        col_name = list(analysis.column_constraints.keys())[0]

        if col_name not in data_coverage.column_stats:
            messages.append(f"No data statistics for column: {col_name}")
            return original_expr, False, messages

        col_stats = data_coverage.column_stats[col_name]

        # Only expand string equality to value sets
        if col_stats.data_type != 'str':
            messages.append("Equality expansion only for string columns in MVP")
            return original_expr, False, messages

        if col_stats.distinct_values is None:
            messages.append("Too many distinct values to expand equality")
            return original_expr, False, messages

        # Create OR of all distinct values
        z3_var = self.transformer.get_z3_var(col_name, 'str')
        value_exprs = [z3_var == StringVal(val) for val in col_stats.distinct_values]

        if len(value_exprs) == 1:
            expanded_expr = value_exprs[0]
        else:
            expanded_expr = Or(*value_exprs)

        messages.append(f"Expanded {col_name} equality to {len(value_exprs)} values")
        return expanded_expr, True, messages

    def _expand_and_expression(
        self,
        original_expr: ExprRef,
        analysis: ExpressionAnalysis,
        data_coverage: DataCoverage,
        messages: List[str]
    ) -> Tuple[ExprRef, bool, List[str]]:
        """Expand an AND expression by expanding each conjunct independently."""
        expanded_parts = []
        any_expanded = False

        for col_name, constraints in analysis.column_constraints.items():
            if col_name not in data_coverage.column_stats:
                messages.append(f"No data statistics for column: {col_name}")
                continue

            col_stats = data_coverage.column_stats[col_name]

            # Expand each constraint for this column
            for constraint in constraints:
                expanded = self._expand_constraint(constraint, col_stats, messages)
                if expanded is not None:
                    expanded_parts.append(expanded)
                    any_expanded = True
                    messages.append(f"Expanded constraint on {col_name}")

        if not any_expanded:
            messages.append("No constraints could be expanded")
            return original_expr, False, messages

        # Combine expanded parts with AND
        if len(expanded_parts) == 0:
            return original_expr, False, messages
        elif len(expanded_parts) == 1:
            return expanded_parts[0], True, messages
        else:
            return And(*expanded_parts), True, messages

    def _expand_constraint(
        self,
        constraint: ColumnConstraint,
        col_stats: ColumnStatistics,
        messages: List[str]
    ) -> Optional[ExprRef]:
        """
        Expand a single column constraint based on data statistics.

        Args:
            constraint: The constraint to expand
            col_stats: Statistics for the column
            messages: List to append messages to

        Returns:
            Expanded Z3 expression or None if expansion not possible
        """
        # Only expand numeric bounds for now
        if col_stats.data_type not in ['int', 'float']:
            messages.append(f"Skipping non-numeric column {constraint.column_name}")
            return None

        if col_stats.min_value is None or col_stats.max_value is None:
            messages.append(f"Missing min/max for {constraint.column_name}")
            return None

        z3_var = constraint.z3_var

        if constraint.constraint_type == 'lower_bound':
            # Original: x > 5 or x >= 5
            # Data has min = 2
            # Expand to: x >= 2 (always use >= for simplicity)
            return z3_var >= col_stats.min_value

        elif constraint.constraint_type == 'upper_bound':
            # Original: x < 100 or x <= 100
            # Data has max = 150
            # Expand to: x <= 150 (always use <= for simplicity)
            return z3_var <= col_stats.max_value

        elif constraint.constraint_type == 'equality':
            # For numeric equality, expand to range
            # Original: x = 10
            # Data has range [10, 50]
            # Expand to: x >= 10 AND x <= 50
            return And(z3_var >= col_stats.min_value, z3_var <= col_stats.max_value)

        else:
            messages.append(f"Unsupported constraint type: {constraint.constraint_type}")
            return None

    def verify_expansion(
        self,
        original_expr: ExprRef,
        expanded_expr: ExprRef
    ) -> Tuple[bool, Optional[str]]:
        """
        Verify that expanded predicate semantically contains the original.

        This checks that: original_expr => expanded_expr
        In other words, any row that satisfies the original predicate
        must also satisfy the expanded predicate.

        Args:
            original_expr: The original Z3 expression
            expanded_expr: The expanded Z3 expression

        Returns:
            Tuple of (is_valid, error_message)
            - is_valid: True if expanded contains original
            - error_message: Error message if validation failed, None otherwise
        """
        # Check: original => expanded
        # Equivalent to: NOT(original => expanded) is UNSAT
        # Which is: original AND NOT(expanded) is UNSAT

        solver = Solver()
        solver.add(original_expr)
        solver.add(Not(expanded_expr))

        result = solver.check()

        if result == unsat:
            # UNSAT means there's no counterexample, so the implication holds
            return True, None
        elif result == sat:
            # SAT means there's a counterexample
            model = solver.model()
            return False, f"Counterexample found: {model}"
        else:
            # Unknown result (timeout, etc.)
            return False, "Solver returned unknown"
