"""
Z3 expression structure analysis for predicate expansion.

This module analyzes Z3 Boolean expressions to determine if they can be
safely expanded based on fetched data coverage. It extracts column-level
constraints and identifies expandable vs non-expandable expression patterns.
"""

from z3 import *
from typing import Dict, List, Optional, Set, Union
from dataclasses import dataclass, field
from enum import Enum


class PredicateType(Enum):
    """Types of predicates we can identify."""
    SIMPLE_COMPARISON = 1  # x > 5, x <= 10
    EQUALITY = 2           # x == 5
    INEQUALITY = 3         # x != 5
    COMPLEX_AND = 4        # And(x > 5, y < 10) - expandable
    COMPLEX_OR = 5         # Or(...) - not expandable
    COMPLEX_NOT = 6        # Not(...) - not expandable
    UNSUPPORTED = 7        # Unknown structure


@dataclass
class ColumnConstraint:
    """A constraint on a single column extracted from a Z3 expression."""
    column_name: str
    z3_var: ExprRef
    constraint_type: str  # 'lower_bound', 'upper_bound', 'equality', 'inequality'

    # For bounds
    bound_value: Optional[Union[int, float]] = None
    inclusive: bool = True  # >= vs >, <= vs <

    # For equality/inequality
    equal_value: Optional[Union[int, float, str]] = None

    # For string sets (IN-like predicates)
    value_set: Optional[Set[str]] = None

    def __repr__(self):
        if self.constraint_type == 'lower_bound':
            op = '>=' if self.inclusive else '>'
            return f"{self.column_name} {op} {self.bound_value}"
        elif self.constraint_type == 'upper_bound':
            op = '<=' if self.inclusive else '<'
            return f"{self.column_name} {op} {self.bound_value}"
        elif self.constraint_type == 'equality':
            return f"{self.column_name} == {self.equal_value}"
        else:
            return f"{self.column_name} ({self.constraint_type})"


@dataclass
class ExpressionAnalysis:
    """Result of analyzing a Z3 expression."""
    is_expandable: bool
    predicate_type: PredicateType

    # Map from column name to list of constraints
    column_constraints: Dict[str, List[ColumnConstraint]] = field(default_factory=dict)

    # For complex expressions
    sub_expressions: Optional[List['ExpressionAnalysis']] = None

    # Error/warning messages
    messages: List[str] = field(default_factory=list)

    def __repr__(self):
        return f"ExpressionAnalysis(expandable={self.is_expandable}, type={self.predicate_type}, cols={list(self.column_constraints.keys())})"


class Z3ExpressionAnalyzer:
    """Analyzes Z3 expressions to identify expandable predicates."""

    def __init__(self, transformer):
        """
        Initialize the analyzer.

        Args:
            transformer: The shared SqlToZ3Transformer instance
        """
        self.transformer = transformer
        # Reverse mapping: Z3 variable -> column name
        self.var_to_col = {str(v): k for k, v in transformer.z3_vars.items()}

    def analyze_expression(self, expr: ExprRef) -> ExpressionAnalysis:
        """
        Analyze a Z3 expression to determine if it's expandable.

        Args:
            expr: The Z3 expression to analyze

        Returns:
            ExpressionAnalysis with detailed breakdown
        """
        # Base case: True/False constants
        if is_true(expr):
            return ExpressionAnalysis(
                is_expandable=True,
                predicate_type=PredicateType.SIMPLE_COMPARISON,
                column_constraints={}
            )

        if is_false(expr):
            return ExpressionAnalysis(
                is_expandable=False,
                predicate_type=PredicateType.UNSUPPORTED,
                column_constraints={},
                messages=["Expression is always False"]
            )

        # Get the declaration (operator)
        decl = expr.decl()
        decl_name = decl.name()

        # Handle logical connectives
        if decl_name == 'and':
            return self._analyze_and(expr)

        elif decl_name == 'or':
            return self._analyze_or(expr)

        elif decl_name == 'not':
            return ExpressionAnalysis(
                is_expandable=False,
                predicate_type=PredicateType.COMPLEX_NOT,
                column_constraints={},
                messages=["NOT expressions are not expandable"]
            )

        # Handle comparison operators
        elif decl_name in ['>', '<', '>=', '<=', '=', '==', '!=']:
            return self._analyze_comparison(expr, decl_name)

        else:
            return ExpressionAnalysis(
                is_expandable=False,
                predicate_type=PredicateType.UNSUPPORTED,
                column_constraints={},
                messages=[f"Unsupported operator: {decl_name}"]
            )

    def _analyze_and(self, expr: ExprRef) -> ExpressionAnalysis:
        """Analyze an AND expression - these are expandable if all children are."""
        sub_analyses = []
        all_expandable = True
        combined_constraints = {}
        messages = []

        for i in range(expr.num_args()):
            sub_analysis = self.analyze_expression(expr.arg(i))
            sub_analyses.append(sub_analysis)

            if not sub_analysis.is_expandable:
                all_expandable = False
                messages.extend(sub_analysis.messages)
            else:
                # Merge constraints
                for col, constraints in sub_analysis.column_constraints.items():
                    if col not in combined_constraints:
                        combined_constraints[col] = []
                    combined_constraints[col].extend(constraints)

        return ExpressionAnalysis(
            is_expandable=all_expandable,
            predicate_type=PredicateType.COMPLEX_AND,
            column_constraints=combined_constraints,
            sub_expressions=sub_analyses,
            messages=messages if messages else []
        )

    def _analyze_or(self, expr: ExprRef) -> ExpressionAnalysis:
        """Analyze an OR expression - these are NOT expandable (too complex)."""
        return ExpressionAnalysis(
            is_expandable=False,
            predicate_type=PredicateType.COMPLEX_OR,
            column_constraints={},
            messages=["OR expressions are not expandable in MVP"]
        )

    def _analyze_comparison(self, expr: ExprRef, op: str) -> ExpressionAnalysis:
        """Analyze a simple comparison like x > 5."""
        # Get left and right sides
        if expr.num_args() != 2:
            return ExpressionAnalysis(
                is_expandable=False,
                predicate_type=PredicateType.UNSUPPORTED,
                column_constraints={},
                messages=[f"Comparison has {expr.num_args()} args, expected 2"]
            )

        left = expr.arg(0)
        right = expr.arg(1)

        # Determine which side is the variable and which is the constant
        var_expr, const_expr, is_flipped = self._identify_var_and_const(left, right)

        if var_expr is None:
            return ExpressionAnalysis(
                is_expandable=False,
                predicate_type=PredicateType.UNSUPPORTED,
                column_constraints={},
                messages=["Could not identify variable and constant in comparison"]
            )

        # Get column name
        var_str = str(var_expr)
        col_name = self.var_to_col.get(var_str)

        if col_name is None:
            return ExpressionAnalysis(
                is_expandable=False,
                predicate_type=PredicateType.UNSUPPORTED,
                column_constraints={},
                messages=[f"Unknown variable: {var_str}"]
            )

        # Extract constant value
        const_value = self._extract_constant_value(const_expr)

        if const_value is None:
            return ExpressionAnalysis(
                is_expandable=False,
                predicate_type=PredicateType.UNSUPPORTED,
                column_constraints={},
                messages=["Could not extract constant value"]
            )

        # Create constraint based on operator
        constraint = self._create_constraint(col_name, var_expr, op, const_value, is_flipped)

        if constraint is None:
            return ExpressionAnalysis(
                is_expandable=False,
                predicate_type=PredicateType.UNSUPPORTED,
                column_constraints={},
                messages=[f"Could not create constraint for operator: {op}"]
            )

        pred_type = PredicateType.EQUALITY if op in ['=', '=='] else PredicateType.SIMPLE_COMPARISON

        return ExpressionAnalysis(
            is_expandable=True,
            predicate_type=pred_type,
            column_constraints={col_name: [constraint]}
        )

    def _identify_var_and_const(self, left, right):
        """
        Identify which argument is the variable and which is the constant.

        Returns:
            Tuple of (var_expr, const_expr, is_flipped)
        """
        # Check if left is a variable (appears in our var mapping)
        if str(left) in self.var_to_col:
            return left, right, False

        # Check if right is a variable
        if str(right) in self.var_to_col:
            return right, left, True

        return None, None, False

    def _extract_constant_value(self, expr) -> Optional[Union[int, float, str]]:
        """Extract a constant value from a Z3 expression."""
        if is_int_value(expr):
            return expr.as_long()
        elif is_rational_value(expr):
            # Convert rational to float
            decimal_str = expr.as_decimal(10).rstrip('?')
            return float(decimal_str)
        elif is_string_value(expr):
            return expr.as_string()
        else:
            return None

    def _create_constraint(self, col_name, var_expr, op, const_value, is_flipped) -> Optional[ColumnConstraint]:
        """Create a ColumnConstraint from a comparison."""
        # Handle operator flipping (e.g., 5 < x becomes x > 5)
        if is_flipped:
            op = self._flip_operator(op)

        if op == '>':
            return ColumnConstraint(
                column_name=col_name,
                z3_var=var_expr,
                constraint_type='lower_bound',
                bound_value=const_value,
                inclusive=False
            )
        elif op == '>=':
            return ColumnConstraint(
                column_name=col_name,
                z3_var=var_expr,
                constraint_type='lower_bound',
                bound_value=const_value,
                inclusive=True
            )
        elif op == '<':
            return ColumnConstraint(
                column_name=col_name,
                z3_var=var_expr,
                constraint_type='upper_bound',
                bound_value=const_value,
                inclusive=False
            )
        elif op == '<=':
            return ColumnConstraint(
                column_name=col_name,
                z3_var=var_expr,
                constraint_type='upper_bound',
                bound_value=const_value,
                inclusive=True
            )
        elif op in ['=', '==']:
            return ColumnConstraint(
                column_name=col_name,
                z3_var=var_expr,
                constraint_type='equality',
                equal_value=const_value
            )
        elif op == '!=':
            return ColumnConstraint(
                column_name=col_name,
                z3_var=var_expr,
                constraint_type='inequality',
                equal_value=const_value
            )
        else:
            return None

    def _flip_operator(self, op: str) -> str:
        """Flip comparison operator for reversed operands."""
        flip_map = {
            '>': '<',
            '<': '>',
            '>=': '<=',
            '<=': '>=',
            '=': '=',
            '==': '==',
            '!=': '!='
        }
        return flip_map.get(op, op)
